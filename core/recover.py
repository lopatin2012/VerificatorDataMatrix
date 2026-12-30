"""Recovery of damaged / dotted DataMatrix ECC200 symbols.

zxing-cpp needs solid modules; dotted codes and codes with missing dots are
often not detected at all.  This module:

* finds a dense square/rectangular cluster of printed dots in a photo,
* fits an affine module lattice to the dot centres and samples the grid,
* parses ECC200 codewords, corrects Reed-Solomon errors/erasures and
* rebuilds a canonical DataMatrix and decodes the payload through zxing-cpp.

All 48 ECC200 versions (square, rectangular and DMRE) from ISO/IEC 16022 +
ISO/IEC 21471 are represented in ``VERSIONS``.  The interactive web UI uses
the same helpers: the user can toggle any module (dark / light / unknown) and
re-run the ECC check. Unknown cells are decoded as Reed-Solomon erasures, so
recovery is limited by the symbol's real error-correction capacity:
``erasures + 2 * errors <= ec_codewords``.
"""
from __future__ import annotations

from functools import lru_cache

import cv2
import numpy as np
import zxingcpp
from PIL import Image

# shape (rows, cols) -> (version_number, region_rows, region_cols,
#                        ec_codewords_per_block, ((block_count, data_cw), ...))
# Source: ISO/IEC 16022 Table 7 / ISO/IEC 21471 (DMRE) as laid out by zxing.
VERSIONS = {
    (10, 10): (1, 8, 8, 5, ((1, 3),)),
    (12, 12): (2, 10, 10, 7, ((1, 5),)),
    (14, 14): (3, 12, 12, 10, ((1, 8),)),
    (16, 16): (4, 14, 14, 12, ((1, 12),)),
    (18, 18): (5, 16, 16, 14, ((1, 18),)),
    (20, 20): (6, 18, 18, 18, ((1, 22),)),
    (22, 22): (7, 20, 20, 20, ((1, 30),)),
    (24, 24): (8, 22, 22, 24, ((1, 36),)),
    (26, 26): (9, 24, 24, 28, ((1, 44),)),
    (32, 32): (10, 14, 14, 36, ((1, 62),)),
    (36, 36): (11, 16, 16, 42, ((1, 86),)),
    (40, 40): (12, 18, 18, 48, ((1, 114),)),
    (44, 44): (13, 20, 20, 56, ((1, 144),)),
    (48, 48): (14, 22, 22, 68, ((1, 174),)),
    (52, 52): (15, 24, 24, 42, ((2, 102),)),
    (64, 64): (16, 14, 14, 56, ((2, 140),)),
    (72, 72): (17, 16, 16, 36, ((4, 92),)),
    (80, 80): (18, 18, 18, 48, ((4, 114),)),
    (88, 88): (19, 20, 20, 56, ((4, 144),)),
    (96, 96): (20, 22, 22, 68, ((4, 174),)),
    (104, 104): (21, 24, 24, 56, ((6, 136),)),
    (120, 120): (22, 18, 18, 68, ((6, 175),)),
    (132, 132): (23, 20, 20, 62, ((8, 163),)),
    (144, 144): (24, 22, 22, 62, ((8, 156), (2, 155))),
    (8, 18): (25, 6, 16, 7, ((1, 5),)),
    (8, 32): (26, 6, 14, 11, ((1, 10),)),
    (12, 26): (27, 10, 24, 14, ((1, 16),)),
    (12, 36): (28, 10, 16, 18, ((1, 22),)),
    (16, 36): (29, 14, 16, 24, ((1, 32),)),
    (16, 48): (30, 14, 22, 28, ((1, 49),)),
    (8, 48): (31, 6, 22, 15, ((1, 18),)),
    (8, 64): (32, 6, 14, 18, ((1, 24),)),
    (8, 80): (33, 6, 18, 22, ((1, 32),)),
    (8, 96): (34, 6, 22, 28, ((1, 38),)),
    (8, 120): (35, 6, 18, 32, ((1, 49),)),
    (8, 144): (36, 6, 22, 36, ((1, 63),)),
    (12, 64): (37, 10, 14, 27, ((1, 43),)),
    (12, 88): (38, 10, 20, 36, ((1, 64),)),
    (16, 64): (39, 14, 14, 36, ((1, 62),)),
    (20, 36): (40, 18, 16, 28, ((1, 44),)),
    (20, 44): (41, 18, 20, 34, ((1, 56),)),
    (20, 64): (42, 18, 14, 42, ((1, 84),)),
    (22, 48): (43, 20, 22, 38, ((1, 72),)),
    (24, 48): (44, 22, 22, 41, ((1, 80),)),
    (24, 64): (45, 22, 14, 46, ((1, 108),)),
    (26, 40): (46, 24, 18, 38, ((1, 70),)),
    (26, 48): (47, 24, 22, 42, ((1, 90),)),
    (26, 64): (48, 24, 14, 50, ((1, 118),)),
}

# Production acceptance threshold tied to ISO 15415 grade C (2): unused error
# correction must be >= 37% (at most 63% of EC codewords consumed).
RECOVERY_MIN_UEC_PCT = 37.0
_DEFAULT_MAX_UNKNOWN = 24

# ---------------------------------------------------------------- GF(256) / RS
_PRIM = 0x12D
_SIZE = 256
_ORDER = 255
_exp = [0] * (2 * _ORDER)
_log = [0] * _SIZE
_x = 1
for _i in range(_ORDER):
    _exp[_i] = _x
    _exp[_i + _ORDER] = _x
    _log[_x] = _i
    _x *= 2
    if _x >= _SIZE:
        _x ^= _PRIM
        _x &= _SIZE - 1


def _mul(a, b):
    if a == 0 or b == 0:
        return 0
    return _exp[_log[a] + _log[b]]


def _inv(a):
    return _exp[_ORDER - _log[a]] if a else 0


def _expv(a):
    return _exp[a % _ORDER]


def _syndrome(cw, n_ec):
    out = []
    for i in range(n_ec):
        a = _expv(1 + i)
        v = 0
        for c in cw:
            v = _mul(v, a) ^ c
        out.append(v)
    return out


def _berlekamp_massey(synd):
    C = [1] + [0] * len(synd)
    B = [1] + [0] * len(synd)
    L = 0
    m = 1
    b = 1
    for n in range(len(synd)):
        d = synd[n]
        for i in range(1, L + 1):
            d ^= _mul(C[i], synd[n - i])
        if d == 0:
            m += 1
        elif 2 * L <= n:
            T = C[:]
            coef = _mul(d, _inv(b))
            for i in range(len(B) - m):
                C[i + m] ^= _mul(coef, B[i])
            L = n + 1 - L
            B = T
            b = d
            m = 1
        else:
            coef = _mul(d, _inv(b))
            for i in range(len(B) - m):
                C[i + m] ^= _mul(coef, B[i])
            m += 1
    return C[:L + 1], L


def _poly_mul(a, b):
    out = [0] * (len(a) + len(b) - 1)
    for i, av in enumerate(a):
        if av:
            for j, bv in enumerate(b):
                if bv:
                    out[i + j] ^= _mul(av, bv)
    return out


def _rs_decode(cw, n_ec, erasures=None):
    """Correct RS errors and erasures.

    Returns (corrected, n_errors, n_erasures, ec_used) or (None, 0, 0, 0).
    ``ec_used = 2 * n_errors + n_erasures``; it must not exceed ``n_ec``.
    """
    cw = list(cw)
    n = len(cw)
    erase_idx = sorted({int(i) for i in (erasures or [])
                        if 0 <= int(i) < n})
    f = len(erase_idx)
    if f > n_ec:
        return None, 0, 0, 0
    syn = _syndrome(cw, n_ec)
    if not any(syn):
        return cw, 0, 0, 0
    if f:
        loc = [1]
        for idx in erase_idx:
            e = n - 1 - idx
            x = _expv(e)
            nxt = [0] * (len(loc) + 1)
            for i, c in enumerate(loc):
                nxt[i] ^= c
                nxt[i + 1] ^= _mul(c, x)
            loc = nxt
        # Forney/modified syndromes: coefficients f..n_ec-1 of S(x)*Lambda_e(x)
        tmp = []
        for i in range(n_ec):
            v = 0
            for j in range(min(i, len(loc) - 1) + 1):
                v ^= _mul(loc[j], syn[i - j])
            tmp.append(v)
        t_syn = tmp[f:]
        if any(t_syn):
            C, Lerr = _berlekamp_massey(t_syn)
        else:
            C, Lerr = [1], 0
        if Lerr > (n_ec - f) // 2:
            return None, 0, 0, 0
        locator = _poly_mul(C, loc)
    else:
        locator, Lerr = _berlekamp_massey(syn)
        if Lerr > n_ec // 2:
            return None, 0, 0, 0
    L = len(locator) - 1
    n_err = L - f
    ec_used = 2 * n_err + f
    if n_err < 0 or ec_used > n_ec:
        return None, 0, 0, 0
    roots = []
    for e in range(_ORDER):
        x = _expv(-e)
        val = 0
        xp = 1
        for c in locator:
            val ^= _mul(c, xp)
            xp = _mul(xp, x)
        if val == 0:
            roots.append(e)
    if len(roots) != L:
        return None, 0, 0, 0
    if L == 0:
        return cw, 0, 0, 0
    # Solve magnitudes from the first L syndromes.
    A = [[_expv(e * (k + 1)) for e in roots] for k in range(L)]
    rhs = syn[:L]
    M = [A[i] + [rhs[i]] for i in range(L)]
    for col in range(L):
        piv = next((r for r in range(col, L) if M[r][col]), None)
        if piv is None:
            return None, 0, 0, 0
        M[col], M[piv] = M[piv], M[col]
        iv = _inv(M[col][col])
        M[col] = [_mul(v, iv) for v in M[col]]
        for r in range(L):
            if r != col and M[r][col]:
                fcoef = M[r][col]
                M[r] = [M[r][c] ^ _mul(fcoef, M[col][c])
                        for c in range(L + 1)]
    for e, row in zip(roots, M):
        idx = n - 1 - e
        if not (0 <= idx < n):
            return None, 0, 0, 0
        cw[idx] ^= row[L]
    if any(_syndrome(cw, n_ec)):
        return None, 0, 0, 0
    return cw, n_err, f, ec_used


def _rs_correct(cw, n_ec, erasures=None):
    """Correct up to n_ec//2 errors (and erasures). Returns (corrected, n).

    Kept as a small compat wrapper; new code uses ``_rs_decode`` for stats.
    """
    corrected, n_err, n_erase, _used = _rs_decode(cw, n_ec, erasures)
    if corrected is None:
        return None, None
    return corrected, n_err + n_erase


def _rs_encode(data, n_ec):
    """Systematic RS encoder (used by synthetic tests and dataset builders)."""
    # Generator polynomial, descending powers: product(x + alpha^(1+i)).
    g = [1]
    for i in range(n_ec):
        root = _expv(1 + i)
        nxt = [0] * (len(g) + 1)
        for j, c in enumerate(g):
            nxt[j] ^= c
            nxt[j + 1] ^= _mul(c, root)
        g = nxt
    msg = list(data) + [0] * n_ec
    for i in range(len(data)):
        coef = msg[i]
        if coef:
            for j in range(1, len(g)):
                msg[i + j] ^= _mul(g[j], coef)
    return list(data) + msg[len(data):]


# ----------------------------------------------------------- ECC200 placement
def _version(shape):
    return VERSIONS.get(tuple(shape))


def _parse_symbol(grid):
    """Read ECC200 codewords (and full-grid bit coordinates) from a grid.

    Works for square, rectangular and multi-region symbols. ``grid`` may be
    bool (dark=True) or 0/1/2 cells (2 treated as a placeholder; callers pass
    an unknown mask separately when erasures are needed).
    """
    arr = np.asarray(grid)
    shape = arr.shape
    info = _version(shape)
    if info is None:
        return None, None
    _vno, region_h, region_w, _ec_cw, blocks = info
    rows, cols = shape
    if rows % (region_h + 2) or cols % (region_w + 2):
        return None, None
    nrh = rows // (region_h + 2)
    ncw = cols // (region_w + 2)
    nr = nrh * region_h
    nc = ncw * region_w
    m = np.zeros((nr, nc), dtype=np.uint8)
    for br in range(nrh):
        for bc in range(ncw):
            y0 = br * (region_h + 2) + 1
            x0 = bc * (region_w + 2) + 1
            block = arr[y0:y0 + region_h, x0:x0 + region_w]
            m[br * region_h:(br + 1) * region_h,
              bc * region_w:(bc + 1) * region_w] = \
                (block == 1).astype(np.uint8) if block.dtype != bool else \
                block.astype(np.uint8)
    visited = np.zeros_like(m, dtype=bool)
    cw = []
    coords = []
    cur = []

    def rm(row, col):
        if row < 0:
            row += nr
            col += 4 - ((nr + 4) & 7)
        if col < 0:
            col += nc
            row += 4 - ((nc + 4) & 7)
        if row >= nr:
            row -= nr
        if col >= nc:
            col -= nc
        if not (0 <= row < nr and 0 <= col < nc):
            raise IndexError("placement out of range")
        visited[row, col] = True
        fr = (row // region_h) * (region_h + 2) + 1 + row % region_h
        fc = (col // region_w) * (region_w + 2) + 1 + col % region_w
        cur.append((fr, fc))
        return bool(m[row, col])

    def utah(row, col):
        return [rm(row - 2, col - 2), rm(row - 2, col - 1),
                rm(row - 1, col - 2), rm(row - 1, col - 1),
                rm(row - 1, col), rm(row, col - 2),
                rm(row, col - 1), rm(row, col)]

    def corner1():
        return [rm(nr - 1, 0), rm(nr - 1, 1), rm(nr - 1, 2),
                rm(0, nc - 2), rm(0, nc - 1), rm(1, nc - 1),
                rm(2, nc - 1), rm(3, nc - 1)]

    def corner2():
        return [rm(nr - 3, 0), rm(nr - 2, 0), rm(nr - 1, 0),
                rm(0, nc - 4), rm(0, nc - 3), rm(0, nc - 2),
                rm(0, nc - 1), rm(1, nc - 1)]

    def corner3():
        return [rm(nr - 1, 0), rm(nr - 1, nc - 1),
                rm(0, nc - 3), rm(0, nc - 2), rm(0, nc - 1),
                rm(1, nc - 3), rm(1, nc - 2), rm(1, nc - 1)]

    def corner4():
        return [rm(nr - 3, 0), rm(nr - 2, 0), rm(nr - 1, 0),
                rm(0, nc - 2), rm(0, nc - 1), rm(1, nc - 1),
                rm(2, nc - 1), rm(3, nc - 1)]

    def add(vals):
        b = 0
        for v in vals:
            b = (b << 1) | (1 if v else 0)
        cw.append(b)
        coords.extend(cur[-8:])

    row, col = 4, 0
    c1 = c2 = c3 = c4 = False
    try:
        while True:
            if row == nr and col == 0 and not c1:
                add(corner1())
                row -= 2
                col += 2
                c1 = True
            elif row == nr - 2 and col == 0 and (nc & 3) != 0 and not c2:
                add(corner2())
                row -= 2
                col += 2
                c2 = True
            elif row == nr + 4 and col == 2 and (nc & 7) == 0 and not c3:
                add(corner3())
                row -= 2
                col += 2
                c3 = True
            elif row == nr - 2 and col == 0 and (nc & 7) == 4 and not c4:
                add(corner4())
                row -= 2
                col += 2
                c4 = True
            else:
                while True:
                    if row < nr and col >= 0 and not visited[row, col]:
                        add(utah(row, col))
                    row -= 2
                    col += 2
                    if not (row >= 0 and col < nc):
                        break
                row += 1
                col += 3
                while True:
                    if row >= 0 and col < nc and not visited[row, col]:
                        add(utah(row, col))
                    row += 2
                    col -= 2
                    if not (row < nr and col >= 0):
                        break
                row += 3
                col += 1
            if not (row < nr or col < nc):
                break
    except IndexError:
        return None, None
    total = sum(count * (data + _ec_cw) for count, data in blocks)
    if len(cw) != total:
        return None, None
    return cw, coords


@lru_cache(maxsize=64)
def _template(shape):
    """Canonical ECC200 template (fixed pattern + placement coordinates)."""
    info = _version(shape)
    if info is None:
        raise RuntimeError("Не удалось создать шаблон DataMatrix")
    vno = info[0]
    bc = zxingcpp.create_barcode("A", zxingcpp.BarcodeFormat.DataMatrix,
                                 version=vno)
    img = np.asarray(zxingcpp.write_barcode_to_image(
        bc, scale=1, add_quiet_zones=False))
    g = img if img.ndim == 2 else img[:, :, 0]
    grid = g < 128
    if grid.shape != tuple(shape):
        raise RuntimeError("Не удалось создать шаблон DataMatrix")
    _cw, coords = _parse_symbol(grid)
    if coords is None:
        raise RuntimeError("Не удалось разобрать шаблон DataMatrix")
    return grid, coords


def _grid_from_codewords(shape, cw):
    template, coords = _template(tuple(shape))
    g = template.copy()
    bits = []
    for b in cw:
        for k in range(7, -1, -1):
            bits.append((int(b) >> k) & 1)
    for (r, c), bit in zip(coords, bits):
        g[r, c] = bool(bit)
    return g


@lru_cache(maxsize=64)
def _fixed_mask(shape):
    """True for finder/timing modules, False for the data-region modules."""
    rows, cols = shape
    _vno, region_h, region_w, _ec, _blocks = _version(shape)
    mask = np.ones((rows, cols), dtype=bool)
    for br in range(rows // (region_h + 2)):
        for bc in range(cols // (region_w + 2)):
            y0 = br * (region_h + 2) + 1
            x0 = bc * (region_w + 2) + 1
            mask[y0:y0 + region_h, x0:x0 + region_w] = False
    return mask


def fixed_pattern_score(grid):
    """Fraction of known fixed-pattern modules matching the canonical template."""
    arr = np.asarray(grid)
    shape = tuple(arr.shape)
    if shape not in VERSIONS:
        return 0.0
    template, _coords = _template(shape)
    mask = _fixed_mask(shape)
    if arr.dtype == bool:
        known = mask
        dark = arr
    else:
        known = mask & (arr != 2)
        dark = (arr == 1)
    total = int(known.sum())
    if total == 0:
        return 0.0
    return float((dark[known] == template[known]).sum()) / total


@lru_cache(maxsize=64)
def _layout(shape):
    """Return (data_lengths, raw_index -> (block_index, pos_in_block))."""
    _vno, _dr, _dc, ec_cw, blocks = _version(shape)
    data_lens = []
    for count, data in blocks:
        data_lens.extend([data] * count)
    mapping = []
    longer = max(data_lens)
    for pos in range(longer):
        for bi, dl in enumerate(data_lens):
            if pos < dl:
                mapping.append((bi, pos))
    for pos in range(ec_cw):
        for bi, dl in enumerate(data_lens):
            mapping.append((bi, dl + pos))
    return tuple(data_lens), tuple(mapping)


def _correct_raw(raw, shape, erasures=None):
    """Correct raw symbol codewords across all RS blocks.

    ``erasures`` is a set/list of raw codeword indices that contain unknown
    modules. Returns (corrected_raw, data_codewords_flat, stats) or None.
    """
    info = _version(shape)
    if info is None:
        return None
    ec_cw = info[3]
    data_lens, mapping = _layout(tuple(shape))
    total = len(mapping)
    if len(raw) != total:
        return None
    blocks = [[0] * (dl + ec_cw) for dl in data_lens]
    for raw_idx, (bi, pos) in enumerate(mapping):
        blocks[bi][pos] = int(raw[raw_idx]) & 0xFF
    erase_raw = set(int(i) for i in (erasures or []))
    erase_by_block = {}
    for raw_idx in erase_raw:
        if 0 <= raw_idx < total:
            bi, pos = mapping[raw_idx]
            erase_by_block.setdefault(bi, []).append(pos)
    for positions in erase_by_block.values():
        if len(set(positions)) > ec_cw:
            return None
    corrected_blocks = []
    total_errors = 0
    total_erasures = 0
    total_used = 0
    for bi, block in enumerate(blocks):
        fixed, n_err, n_erase, used = _rs_decode(
            block, ec_cw, erase_by_block.get(bi))
        if fixed is None:
            return None
        corrected_blocks.append(fixed)
        total_errors += n_err
        total_erasures += n_erase
        total_used += used
    corrected_raw = [0] * total
    for raw_idx, (bi, pos) in enumerate(mapping):
        corrected_raw[raw_idx] = corrected_blocks[bi][pos]
    data = []
    for bi, dl in enumerate(data_lens):
        data.extend(corrected_blocks[bi][:dl])
    ec_capacity = len(data_lens) * ec_cw
    uec_pct = 100.0
    if ec_capacity > 0:
        uec_pct = max(0.0, (ec_capacity - total_used) / ec_capacity * 100.0)
    stats = {
        "errors_corrected": total_errors + total_erasures,
        "errors": total_errors,
        "erasures": total_erasures,
        "ec_used": total_used,
        "ec_capacity": ec_capacity,
        "uec_pct": round(uec_pct, 1),
        "recovery_ok": uec_pct >= RECOVERY_MIN_UEC_PCT,
    }
    return corrected_raw, data, stats


def _erased_codewords(unknown_mask, coords, total_cw):
    erased = []
    for ci in range(total_cw):
        chunk = coords[ci * 8:(ci + 1) * 8]
        if any(bool(unknown_mask[r, c]) for r, c in chunk):
            erased.append(ci)
    return erased


def _decode_standard_grid(grid, unknown_mask=None):
    """Decode one standard-orientation module grid. Returns dict or None."""
    arr = np.asarray(grid)
    shape = tuple(arr.shape)
    info = _version(shape)
    if info is None:
        return None
    # A wrong rotation/reflection must never pass as a valid symbol (it can
    # produce a valid RS codeword from garbage bits, especially with erasures).
    if fixed_pattern_score(arr) < 0.65:
        return None
    ec_cw = info[3]
    cw, coords = _parse_symbol(arr)
    if coords is None:
        return None
    total_cw = sum(count * (data + ec_cw) for count, data in info[4])
    erased = None
    if unknown_mask is not None:
        erased = _erased_codewords(unknown_mask, coords, total_cw)
        if len(erased) > sum(count for count, _ in info[4]) * ec_cw:
            return None
    res_corr = _correct_raw(cw, shape, erased)
    if res_corr is None:
        return None
    corrected_raw, data_cw, stats = res_corr
    canonical = _grid_from_codewords(shape, corrected_raw)
    img = np.where(canonical, 0, 255).astype(np.uint8)
    img = cv2.copyMakeBorder(img, 3, 3, 3, 3,
                             cv2.BORDER_CONSTANT, value=255)
    img = cv2.resize(img, None, fx=12, fy=12,
                     interpolation=cv2.INTER_NEAREST)
    found = zxingcpp.read_barcodes(
        Image.fromarray(img), formats=zxingcpp.BarcodeFormat.DataMatrix,
        is_pure=True)
    hit = next((b for b in found if b.valid and b.text), None)
    if hit is None:
        return None
    rows, cols = shape
    return {
        "content": hit.text,
        "content_raw": bytes(hit.bytes),
        "symbology": ("GS1 DataMatrix"
                      if getattr(hit, "symbology_identifier", "").startswith("]d2")
                      else "DataMatrix"),
        "size": rows if rows == cols else f"{rows}x{cols}",
        "rows": rows,
        "cols": cols,
        "errors_corrected": stats["errors_corrected"],
        "errors": stats["errors"],
        "erasures": stats["erasures"],
        "ec_used": stats["ec_used"],
        "ec_capacity": stats["ec_capacity"],
        "uec_pct": stats["uec_pct"],
        "recovery_ok": stats["recovery_ok"],
        "corrected_grid": canonical.astype(int).tolist(),
        "codewords": corrected_raw,
        "data_codewords": data_cw,
    }


def _symmetries(grid):
    """All 8 dihedral orientations (rotations + optional flip)."""
    for flip in (False, True):
        g0 = grid[:, ::-1] if flip else grid
        for k in range(4):
            r = np.rot90(g0, k)
            yield r
            yield r.T


def decode_grid(cells, try_unknown=True, max_unknown=None):
    """Decode a module grid whose cells are 0 (light), 1 (dark) or 2 (unknown).

    Tries all 8 orientations/reflections; unknown cells are Reed-Solomon
    erasures, bounded by each symbol's real ECC capacity. Returns a
    JSON-friendly dict.
    """
    arr = np.asarray(cells, dtype=np.int8)
    shape = tuple(arr.shape)
    if arr.ndim != 2 or shape not in VERSIONS:
        return {"ok": False, "error": "Неподдерживаемый размер матрицы"}
    rows, cols = shape
    size_val = rows if rows == cols else f"{rows}x{cols}"
    unknown = int(np.count_nonzero(arr == 2))
    if unknown and not try_unknown:
        return {
            "ok": False,
            "error": f"Код не сходится. Неизвестных ячеек: {unknown}",
            "size": size_val, "rows": rows, "cols": cols,
            "cells": arr.tolist(), "unknown": unknown,
        }
    if unknown and max_unknown is not None and unknown > max_unknown:
        return {
            "ok": False,
            "error": f"Код не сходится. Неизвестных ячеек: {unknown}",
            "size": size_val, "rows": rows, "cols": cols,
            "cells": arr.tolist(), "unknown": unknown,
        }
    for g in _symmetries(arr):
        unknown_mask = (g == 2)
        res = _decode_standard_grid(g, unknown_mask)
        if res is not None:
            res["ok"] = True
            res["cells"] = res.pop("corrected_grid")
            res["unknown"] = unknown
            return res
    return {
        "ok": False,
        "error": f"Код не сходится. Неизвестных ячеек: {unknown}",
        "size": size_val, "rows": rows, "cols": cols,
        "cells": arr.tolist(), "unknown": unknown,
    }


def decode_grid_data(grid):
    """Correct one canonical grid and return its data codewords + stats.

    Used by ``core.specials`` to inspect the corrected codewords without
    running zxing again.
    """
    arr = np.asarray(grid)
    shape = tuple(arr.shape)
    info = _version(shape)
    if info is None:
        return None
    if fixed_pattern_score(arr) < 0.65:
        return None
    cw, _coords = _parse_symbol(arr)
    if cw is None:
        return None
    return _correct_raw(cw, shape)


def estimate_uec(grid):
    """Return (uec_ratio, errors, ec_capacity) for a canonical grid, or None."""
    res = decode_grid_data(grid)
    if res is None:
        return None
    _raw, _data, stats = res
    return (stats["uec_pct"] / 100.0, stats["errors"],
            stats["ec_capacity"])


# ---------------------------------------------------- dotted grid extraction
def _dot_centers(gray):
    """Find centres of small dark dots via a Difference-of-Gaussians blob filter."""
    g = gray.astype(np.float32)
    s1 = cv2.GaussianBlur(g, (0, 0), 1.2)
    s2 = cv2.GaussianBlur(g, (0, 0), 3.0)
    resp = s2 - s1
    mx = cv2.dilate(resp, np.ones((3, 3), np.uint8))
    ys, xs = np.where((resp >= mx - 1e-3) & (resp > 8))
    order = np.argsort(-resp[ys, xs])
    pts = []
    min_d2 = 4.2 * 4.2
    for idx in order:
        x0, y0 = int(xs[idx]), int(ys[idx])
        if all((x0 - px) ** 2 + (y0 - py) ** 2 >= min_d2 for px, py in pts):
            pts.append((x0, y0))
    return np.array(pts, dtype=np.float64)


def _point_groups(pts):
    """Connected clusters of dot centres using the median nearest-neighbour step."""
    if len(pts) < 20:
        return []
    d = np.hypot(pts[:, None, 0] - pts[None, :, 0],
                 pts[:, None, 1] - pts[None, :, 1])
    np.fill_diagonal(d, np.inf)
    nn = d.min(axis=1)
    med = float(np.median(nn))
    if not (2.0 <= med <= 40.0):
        return []
    lim = 1.6 * med
    n = len(pts)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        for j in range(i + 1, n):
            if d[i, j] < lim:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[rj] = ri
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(pts[i])
    out = []
    for g in groups.values():
        if len(g) >= 40:
            p = np.array(g)
            lo, hi = p.min(axis=0), p.max(axis=0)
            w, h = hi - lo
            if w > 35 and h > 35 and 0.25 < w / max(h, 1) < 4.5:
                out.append((len(g), p))
    out.sort(key=lambda t: -t[0])
    return [p for _, p in out]


def _fit_lattice_raw(pts):
    """Fit an affine module lattice and return (affine, rows, cols) or None.

    Initial vectors come from the 2-D Fourier spectrum of the dot-centre
    impulse map, then refined by iterative closest-lattice-point least squares.
    The grid extent is measured from the fitted lattice, so the same fit works
    for square, rectangular and DMRE symbols.
    """
    N = 512
    dense = np.zeros((N, N), dtype=np.float32)
    for x, y in pts:
        xi, yi = int(round(x)), int(round(y))
        if 0 <= xi < N and 0 <= yi < N:
            dense[yi, xi] = 1.0
    F = np.abs(np.fft.fftshift(np.fft.fft2(dense))) ** 2
    c = N // 2
    P = F.copy()
    P[c - 4:c + 5, c - 4:c + 5] = 0
    yy, xx = np.mgrid[0:N, 0:N]
    rad = np.hypot(yy - c, xx - c)
    P[(rad < N / 60.0) | (rad > N / 4.0)] = 0
    peaks = []
    for _ in range(16):
        iy, ix = np.unravel_index(np.argmax(P), P.shape)
        val = float(P[iy, ix])
        if val <= 0:
            break
        P[max(0, iy - 3):iy + 4, max(0, ix - 3):ix + 4] = 0
        fx, fy = (ix - c) / N, (iy - c) / N
        peaks.append((val, fx, fy))
    best_pair = None
    for i in range(len(peaks)):
        for j in range(i + 1, len(peaks)):
            v1, fx1, fy1 = peaks[i]
            v2, fx2, fy2 = peaks[j]
            m1, m2 = np.hypot(fx1, fy1), np.hypot(fx2, fy2)
            if m1 < 1e-6 or m2 < 1e-6:
                continue
            cosang = abs(fx1 * fx2 + fy1 * fy2) / (m1 * m2)
            if cosang > 0.35:
                continue
            p1, p2 = 1 / m1, 1 / m2
            if not (4 <= p1 <= 80 and 4 <= p2 <= 80):
                continue
            score = v1 + v2
            if best_pair is None or score > best_pair[0]:
                best_pair = (score, peaks[i], peaks[j])
    if best_pair is None:
        return None
    _, p1, p2 = best_pair
    Fmat = np.array([[p1[1], p1[2]], [p2[1], p2[2]]], dtype=np.float64)
    if abs(np.linalg.det(Fmat)) < 1e-9:
        return None
    U = np.linalg.inv(Fmat)
    u = U[:, 0]
    v = U[:, 1]
    # u must be the column direction (mostly horizontal) and v the row
    # direction (mostly vertical), otherwise rectangular symbols come out
    # transposed.
    if abs(u[0]) < abs(u[1]):
        u, v = v, u
    if not (3 <= np.linalg.norm(u) <= 120 and 3 <= np.linalg.norm(v) <= 120):
        return None
    x0, y0 = pts.mean(axis=0)
    for iteration in range(12):
        B = np.column_stack([u, v])
        if abs(np.linalg.det(B)) < 1e-9:
            return None
        Binv = np.linalg.inv(B)
        gc = (pts - np.array([x0, y0])) @ Binv.T
        for axis in (0, 1):
            vals = gc[:, axis]
            ang = np.angle(np.mean(np.exp(2j * np.pi * vals)))
            phase = ang / (2 * np.pi)
            gc[:, axis] -= phase
        rc = np.round(gc)
        resid = np.hypot(gc[:, 0] - rc[:, 0], gc[:, 1] - rc[:, 1])
        tol = 0.42 if iteration < 4 else 0.28
        keep = resid < tol
        if keep.sum() < 15:
            return None
        src = rc[keep]
        dst = pts[keep]
        X = np.column_stack([src[:, 0], src[:, 1], np.ones(len(src))])
        sol, _, _, _ = np.linalg.lstsq(X, dst, rcond=None)
        u = sol[0]
        v = sol[1]
        x0, y0 = sol[2]
    B = np.column_stack([u, v])
    if abs(np.linalg.det(B)) < 1e-9:
        return None
    Binv = np.linalg.inv(B)
    gc = (pts - np.array([x0, y0])) @ Binv.T
    rc = np.round(gc)
    resid = np.hypot(gc[:, 0] - rc[:, 0], gc[:, 1] - rc[:, 1])
    keep = resid < 0.3
    if keep.sum() < 40:
        return None
    src = rc[keep]
    cmin = src.min(axis=0).astype(int)
    cmax = src.max(axis=0).astype(int)
    cols = int(cmax[0] - cmin[0] + 1)
    rows = int(cmax[1] - cmin[1] + 1)
    x0 += u[0] * cmin[0] + v[0] * cmin[1]
    y0 += u[1] * cmin[0] + v[1] * cmin[1]
    return (u[0], v[0], x0, u[1], v[1], y0), rows, cols


def _fit_lattice(pts, shape):
    """Compatibility helper: fit for a specific (rows, cols) shape."""
    got = _fit_lattice_raw(pts)
    if got is None:
        return None
    aff, rows, cols = got
    if tuple(shape) != (rows, cols):
        return None
    return aff


def _sample_grid(gray, affine, shape):
    ux, vx, x0, uy, vy, y0 = affine
    rows, cols = shape
    cc, rr = np.meshgrid(np.arange(cols, dtype=np.float32),
                         np.arange(rows, dtype=np.float32))
    X = (x0 + ux * cc + vx * rr).astype(np.float32)
    Y = (y0 + uy * cc + vy * rr).astype(np.float32)
    gb = cv2.GaussianBlur(gray, (3, 3), 0).astype(np.float32)
    vals = cv2.remap(gb, X, Y, cv2.INTER_LINEAR, borderValue=255)
    v8 = np.clip(vals, 0, 255).astype(np.uint8)
    t, _ = cv2.threshold(v8, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if t <= 0 or t >= 255:
        lo, hi = float(vals.min()), float(vals.max())
        t = 0.5 * (lo + hi)
    return vals <= t


def _try_decode_dotted(gray, pts, size_hint=None):
    """Fit a lattice to a dot group and try to decode it."""
    got = _fit_lattice_raw(pts)
    if got is None:
        return None, None, None
    aff, rows, cols = got
    shape = (rows, cols)
    if shape not in VERSIONS:
        return None, None, None
    if size_hint is not None and tuple(size_hint) != shape:
        return None, None, None
    grid = _sample_grid(gray, aff, shape)
    res = decode_grid(grid.astype(int).tolist(), try_unknown=False)
    if res.get("ok"):
        return res, grid, aff
    return None, None, None


def _label_candidates(img):
    """Candidate bright low-saturation label rectangles (usually white sticker)."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mask = ((hsv[:, :, 1] < 50) & (hsv[:, :, 2] > 150)).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes = []
    ih, iw = img.shape[:2]
    for c in cnts:
        x, y, w, h = cv2.boundingRect(c)
        area = cv2.contourArea(c)
        if (100 <= w <= min(900, iw) and 100 <= h <= min(900, ih)
                and 0.55 < w / max(h, 1) < 1.8 and area > 8000):
            boxes.append((area, x, y, w, h))
    boxes.sort(reverse=True)
    return boxes[:6]


def _parse_size_hint(value):
    if value is None:
        return None
    if isinstance(value, (tuple, list)) and len(value) == 2:
        return (int(value[0]), int(value[1]))
    text = str(value).strip().lower()
    if not text:
        return None
    if "x" in text:
        parts = text.split("x", 1)
        if parts[0].isdigit() and parts[1].isdigit():
            return (int(parts[0]), int(parts[1]))
    if text.isdigit():
        n = int(text)
        return (n, n)
    return None


def recover_image(img, crop=None, size_hint=None):
    """Attempt full recovery of a dotted / damaged DataMatrix in `img`.

    `crop` may be (x, y, w, h) in image pixels.  Returns a dict with `ok`,
    `size`, `cells` and, on success, decoded payload fields.
    """
    if img is None:
        return {"ok": False, "error": "Изображение не получено"}
    hint = _parse_size_hint(size_hint)
    gray_full = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    rois = []
    if crop is not None:
        try:
            cx, cy, cw, ch = [int(round(float(v))) for v in crop]
        except (TypeError, ValueError):
            return {"ok": False, "error": "Некорректная область"}
        cx, cy = max(0, cx), max(0, cy)
        cw = min(cw, img.shape[1] - cx)
        ch = min(ch, img.shape[0] - cy)
        if cw < 30 or ch < 30:
            return {"ok": False, "error": "Область слишком маленькая"}
        rois.append((gray_full[cy:cy + ch, cx:cx + cw], 0, 0))
    else:
        for _, x, y, w, h in _label_candidates(img):
            rois.append((gray_full[y:y + h, x:x + w], 0, 0))
        if not rois:
            rois.append((gray_full, 0, 0))

    partial = None
    for roi_gray, ox, oy in rois:
        pts = _dot_centers(roi_gray)
        groups = _point_groups(pts)
        for g in groups[:4]:
            res, grid, aff = _try_decode_dotted(roi_gray, g, hint)
            if res is not None:
                return res
            if partial is None:
                got = _fit_lattice_raw(g)
                if got is None:
                    continue
                aff2, rows, cols = got
                shape = (rows, cols)
                if shape not in VERSIONS:
                    continue
                grid = _sample_grid(roi_gray, aff2, shape)
                from .decode import _pattern_score_grid
                syms = list(_symmetries(grid))
                best = max(syms, key=_pattern_score_grid)
                partial = {
                    "ok": False,
                    "error": "Код не сходится — поправьте ячейки",
                    "size": rows if rows == cols else f"{rows}x{cols}",
                    "rows": rows,
                    "cols": cols,
                    "cells": best.astype(int).tolist(),
                    "unknown": 0,
                }
                break
        if partial is not None:
            break
    if partial is not None:
        return partial
    return {"ok": False, "error": "Точечный DataMatrix не найден"}

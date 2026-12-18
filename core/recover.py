"""Recovery of damaged / dotted DataMatrix ECC200 symbols.

zxing-cpp needs solid modules; dotted codes and codes with missing dots are
often not detected at all.  This module:

* finds a dense square cluster of printed dots in a photo (or a supplied crop),
* fits an affine module lattice to the dot centres and samples the grid,
* parses ECC200 codewords, corrects Reed-Solomon errors (and a small number of
  explicitly marked unknown cells),
* rebuilds a canonical DataMatrix and decodes the payload through zxing-cpp.

The interactive web UI uses the same helpers: the user can toggle any module
(dark / light / unknown) and re-run the ECC check.
"""
from __future__ import annotations

import itertools
from functools import lru_cache

import cv2
import numpy as np
import zxingcpp
from PIL import Image

# Supported square ECC200 versions: size -> (data region, data codewords, EC codewords)
VERSIONS = {
    10: (8, 3, 5),
    12: (10, 5, 7),
    14: (12, 8, 10),
    16: (14, 12, 12),
    18: (16, 18, 14),
    20: (18, 22, 18),
    22: (20, 30, 20),
    24: (22, 36, 24),
    26: (24, 44, 28),
}

# Minimal ASCII payload length that makes zxing-cpp emit each square size.
_TEMPLATE_PAYLOAD = {
    10: 1, 12: 4, 14: 7, 16: 14, 18: 23,
    20: 26, 22: 35, 24: 47, 26: 64,
}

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


def _rs_correct(cw, n_ec):
    """Correct up to n_ec//2 byte errors. Returns (corrected, error_count) or (None, None)."""
    cw = list(cw)
    syn = _syndrome(cw, n_ec)
    if not any(syn):
        return cw, 0
    C, L = _berlekamp_massey(syn)
    limit = n_ec // 2
    if L > limit:
        return None, None
    roots = []
    for e in range(_ORDER):
        x = _expv(-e)
        val = 0
        xp = 1
        for c in C:
            val ^= _mul(c, xp)
            xp = _mul(xp, x)
        if val == 0:
            roots.append(e)
    if len(roots) != L:
        return None, None
    # Solve magnitudes from the first L syndromes.
    A = [[_expv(e * (k + 1)) for e in roots] for k in range(L)]
    rhs = syn[:L]
    M = [A[i] + [rhs[i]] for i in range(L)]
    for col in range(L):
        piv = next((r for r in range(col, L) if M[r][col]), None)
        if piv is None:
            return None, None
        M[col], M[piv] = M[piv], M[col]
        iv = _inv(M[col][col])
        M[col] = [_mul(v, iv) for v in M[col]]
        for r in range(L):
            if r != col and M[r][col]:
                f = M[r][col]
                M[r] = [M[r][c] ^ _mul(f, M[col][c]) for c in range(L + 1)]
    n = len(cw)
    for e, row in zip(roots, M):
        idx = n - 1 - e
        if not (0 <= idx < n):
            return None, None
        cw[idx] ^= row[L]
    if any(_syndrome(cw, n_ec)):
        return None, None
    return cw, L


# ----------------------------------------------------------- ECC200 placement
def _parse_symbol(grid):
    """Read ECC200 codewords (and bit coordinates) from a standard-orientation grid.

    Returns (codewords, coords) where coords[i] is (row, col) in the full grid
    for the i-th bit (MSB first), or (None, None) on malformed input.
    """
    grid = np.asarray(grid, dtype=bool)
    n = grid.shape[0]
    if grid.shape != (n, n) or n not in VERSIONS:
        return None, None
    region, data_cw, ec_cw = VERSIONS[n]
    nr = nc = region
    m = grid[1:1 + nr, 1:1 + nc]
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
        cur.append((row + 1, col + 1))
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
    if len(cw) != data_cw + ec_cw:
        return None, None
    return cw, coords


@lru_cache(maxsize=8)
def _template(size):
    """Canonical ECC200 template (fixed pattern + placement coordinates)."""
    length = _TEMPLATE_PAYLOAD[size]
    bc = zxingcpp.create_barcode("A" * length, zxingcpp.BarcodeFormat.DataMatrix)
    img = np.asarray(zxingcpp.write_barcode_to_image(bc, scale=1, add_quiet_zones=False))
    g = img if img.ndim == 2 else img[:, :, 0]
    grid = g < 128
    if grid.shape != (size, size):
        raise RuntimeError("Не удалось создать шаблон DataMatrix")
    cw, coords = _parse_symbol(grid)
    if coords is None:
        raise RuntimeError("Не удалось разобрать шаблон DataMatrix")
    return grid, coords


def _grid_from_codewords(size, cw):
    template, coords = _template(size)
    g = template.copy()
    bits = []
    for b in cw:
        for k in range(7, -1, -1):
            bits.append((int(b) >> k) & 1)
    for (r, c), bit in zip(coords, bits):
        g[r, c] = bool(bit)
    return g


def _decode_standard_grid(grid):
    """Decode one standard-orientation module grid. Returns dict or None."""
    grid = np.asarray(grid, dtype=bool)
    n = grid.shape[0]
    if n not in VERSIONS or grid.shape != (n, n):
        return None
    _, _, ec_cw = VERSIONS[n]
    cw, coords = _parse_symbol(grid)
    if coords is None:
        return None
    corrected, n_err = _rs_correct(cw, ec_cw)
    if corrected is None:
        return None
    canonical = _grid_from_codewords(n, corrected)
    img = np.where(canonical, 0, 255).astype(np.uint8)
    img = cv2.copyMakeBorder(img, 3, 3, 3, 3, cv2.BORDER_CONSTANT, value=255)
    img = cv2.resize(img, None, fx=12, fy=12, interpolation=cv2.INTER_NEAREST)
    found = zxingcpp.read_barcodes(
        Image.fromarray(img), formats=zxingcpp.BarcodeFormat.DataMatrix, is_pure=True)
    hit = next((b for b in found if b.valid and b.text), None)
    if hit is None:
        return None
    return {
        "content": hit.text,
        "content_raw": bytes(hit.bytes),
        "symbology": "GS1 DataMatrix" if getattr(hit, "symbology_identifier", "").startswith("]d2") else "DataMatrix",
        "size": n,
        "errors_corrected": n_err,
        "corrected_grid": canonical.astype(int).tolist(),
        "codewords": corrected,
    }


def _symmetries(grid):
    """All 8 dihedral orientations (rotations + optional flip)."""
    for flip in (False, True):
        g0 = grid[:, ::-1] if flip else grid
        for k in range(4):
            r = np.rot90(g0, k)
            yield r
            yield r.T


def decode_grid(cells, try_unknown=True, max_unknown=12):
    """Decode a module grid whose cells are 0 (light), 1 (dark) or 2 (unknown).

    Tries all 8 orientations/reflections; returns a JSON-friendly dict.
    """
    arr = np.asarray(cells, dtype=np.int8)
    if arr.ndim != 2 or arr.shape[0] != arr.shape[1] or arr.shape[0] not in VERSIONS:
        return {"ok": False, "error": "Неподдерживаемый размер матрицы"}
    n = arr.shape[0]
    unknown = [(r, c) for r in range(n) for c in range(n) if arr[r, c] == 2]
    if unknown and (not try_unknown or len(unknown) > max_unknown):
        return {
            "ok": False,
            "error": f"Код не сходится. Неизвестных ячеек: {len(unknown)}",
            "size": n, "cells": arr.tolist(), "unknown": len(unknown),
        }
    best_partial = None
    combos = itertools.product((0, 1), repeat=len(unknown)) if unknown else [()]
    for bits in combos:
        g0 = (arr == 1).copy()
        for (r, c), bit in zip(unknown, bits):
            g0[r, c] = bool(bit)
        for g in _symmetries(g0):
            res = _decode_standard_grid(g)
            if res is not None:
                # Return the corrected grid in the orientation that decoded.
                res["ok"] = True
                res["cells"] = res.pop("corrected_grid")
                res["unknown"] = len(unknown)
                return res
            if best_partial is None:
                best_partial = g
    return {
        "ok": False,
        "error": f"Код не сходится. Неизвестных ячеек: {len(unknown)}",
        "size": n, "cells": arr.tolist(), "unknown": len(unknown),
    }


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
            if w > 35 and h > 35 and 0.55 < w / max(h, 1) < 1.8:
                out.append((len(g), p))
    out.sort(key=lambda t: -t[0])
    return [p for _, p in out]


def _fit_lattice(pts, size):
    """Fit an affine module lattice to dot centres for a given square size.

    Returns (ux, vx, x0, uy, vy, y0) or None.  The initial vectors come from
    the 2-D Fourier spectrum of the dot-centre impulse map, then refined by
    iterative closest-lattice-point least squares.
    """
    n = size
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
    # Find a pair of peaks roughly perpendicular (square module lattice).
    best_pair = None
    for i in range(len(peaks)):
        for j in range(i + 1, len(peaks)):
            v1, fx1, fy1 = peaks[i]
            v2, fx2, fy2 = peaks[j]
            m1, m2 = np.hypot(fx1, fy1), np.hypot(fx2, fy2)
            if m1 < 1e-6 or m2 < 1e-6:
                continue
            cosang = abs(fx1 * fx2 + fy1 * fy2) / (m1 * m2)
            if cosang > 0.35:  # angle not close to 90 degrees
                continue
            # Prefer peaks with a plausible module pitch (5..40 px) and strength.
            p1, p2 = 1 / m1, 1 / m2
            if not (4 <= p1 <= 50 and 4 <= p2 <= 50):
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
    U = np.linalg.inv(Fmat)  # columns are u (cols step) and v (rows step), pixels/module
    u = U[:, 0]
    v = U[:, 1]
    if not (3 <= np.linalg.norm(u) <= 80 and 3 <= np.linalg.norm(v) <= 80):
        return None
    # choose origin so fractional coordinates cluster near 0, then ICP fit
    x0, y0 = pts.mean(axis=0)
    for iteration in range(12):
        B = np.column_stack([u, v])
        if abs(np.linalg.det(B)) < 1e-9:
            return None
        Binv = np.linalg.inv(B)
        gc = ((pts - np.array([x0, y0])) @ Binv.T)
        # circular mean phase for x and y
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
    # final assignment and bounds check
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
    if tuple(cmax - cmin + 1) != (n, n):
        return None
    # shift so lattice indices are 0..n-1
    x0 += u[0] * cmin[0] + v[0] * cmin[1]
    y0 += u[1] * cmin[0] + v[1] * cmin[1]
    return (u[0], v[0], x0, u[1], v[1], y0)


def _sample_grid(gray, affine, size):
    ux, vx, x0, uy, vy, y0 = affine
    n = size
    cols, rows = np.meshgrid(np.arange(n, dtype=np.float32),
                             np.arange(n, dtype=np.float32))
    X = (x0 + ux * cols + vx * rows).astype(np.float32)
    Y = (y0 + uy * cols + vy * rows).astype(np.float32)
    gb = cv2.GaussianBlur(gray, (3, 3), 0).astype(np.float32)
    vals = cv2.remap(gb, X, Y, cv2.INTER_LINEAR, borderValue=255)
    # Otsu threshold on module-centre intensities
    v8 = np.clip(vals, 0, 255).astype(np.uint8)
    t, _ = cv2.threshold(v8, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    # dark dot => True
    return vals < t


def _try_decode_dotted(gray, pts, size_hint=None):
    """Fit a lattice to a dot group and try to decode it."""
    sizes = [size_hint] if size_hint in VERSIONS else list(VERSIONS.keys())
    for n in sizes:
        aff = _fit_lattice(pts, n)
        if aff is None:
            continue
        grid = _sample_grid(gray, aff, n)
        # Try all orientations; decode_grid itself expects the standard grid
        # orientation but tries syms again, so just hand it the sampled grid.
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


def recover_image(img, crop=None, size_hint=None):
    """Attempt full recovery of a dotted / damaged DataMatrix in `img`.

    `crop` may be (x, y, w, h) in image pixels.  Returns a dict with `ok`,
    `size`, `cells` and, on success, decoded payload fields.
    """
    if img is None:
        return {"ok": False, "error": "Изображение не получено"}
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
            res, grid, aff = _try_decode_dotted(roi_gray, g, size_hint)
            if res is not None:
                return res
            # keep a plausible 20x20 candidate for manual repair
            if partial is None:
                for n in ([size_hint] if size_hint in VERSIONS else [20, 18, 22, 16, 24, 26, 14, 12, 10]):
                    aff2 = _fit_lattice(g, n)
                    if aff2 is not None:
                        grid = _sample_grid(roi_gray, aff2, n)
                        # normalise orientation by pattern score
                        from .decode import _pattern_score_grid
                        syms = list(_symmetries(grid))
                        best = max(syms, key=_pattern_score_grid)
                        partial = {
                            "ok": False,
                            "error": "Код не сходится — поправьте ячейки",
                            "size": n,
                            "cells": best.astype(int).tolist(),
                            "unknown": 0,
                        }
                        break
                if partial is not None:
                    break
        if partial is not None:
            break
    if partial is not None:
        return partial
    return {"ok": False, "error": "Точечный DataMatrix не найден"}

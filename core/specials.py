"""Special-character detection in ECC200 DataMatrix codewords.

zxing-cpp normalises both an FNC1 function codeword (232) and a literal ASCII
GS character (0x1D, ASCII-encodation codeword 30) to the same ``\\x1d`` in
``Barcode.bytes``.  That hides the difference the UI needs to show: a leading
FNC1 marks a GS1 symbol, a middle separator may be either FNC1 (232) or GS
(30).  This module reads the corrected data codewords from the module grid and
returns the actual special characters in order.
"""
import numpy as np

from . import detect, recover


def _decode_ascii_tokens(data_cw):
    """Decode the ASCII encodation into ('text', char) / ('fnc1', None) /
    ('gs', None) / ('leading', None) tokens.

    Returns None for modes not handled here (C40/Text/Base256/X12/EDIFACT,
    ECI, macros) so callers can safely fall back to the old display.
    """
    tokens = []
    i = 0
    n = len(data_cw)
    while i < n:
        cw = int(data_cw[i])
        i += 1
        if cw == 129:            # PAD -> rest is padding
            break
        if cw == 232:            # FNC1 function codeword
            if not tokens:
                tokens.append(("leading", None))
            else:
                tokens.append(("fnc1", None))
        elif 1 <= cw <= 128:     # ASCII character (0x00..0x7F)
            ch = chr(cw - 1)
            if ch == "\x1d":
                tokens.append(("gs", None))
            else:
                tokens.append(("text", ch))
        elif 130 <= cw <= 229:   # compacted digit pair "00".."99"
            v = cw - 130
            tokens.append(("text", f"{v // 10}{v % 10}"))
        elif cw == 233:          # Structured Append: two following codewords
            i += 2
        elif cw == 234:          # Reader Programming: no data output
            continue
        elif cw == 235:          # Upper Shift: next char + 128
            if i >= n:
                return None
            c2 = int(data_cw[i])
            i += 1
            if not 1 <= c2 <= 128:
                return None
            tokens.append(("text", chr(c2 - 1 + 128)))
        else:
            return None
    return tokens


def specials_from_codewords(data_cw, raw_bytes):
    """Return {'leading': 'FNC1'|None, 'separators': ['FNC1'|'GS', ...]}
    if the codewords reproduce ``raw_bytes``; otherwise None.

    ``raw_bytes`` is zxing's decoded content bytes (leading FNC1 is omitted,
    both FNC1 and GS separators appear as 0x1D there).
    """
    tokens = _decode_ascii_tokens(data_cw)
    if tokens is None:
        return None
    payload = []
    for kind, ch in tokens:
        if kind == "text":
            payload.append(ch)
        elif kind in ("fnc1", "gs"):
            payload.append("\x1d")
    expected = raw_bytes if isinstance(raw_bytes, (bytes, bytearray)) else \
        str(raw_bytes or "").encode("latin-1", "ignore")
    if "".join(payload).encode("latin-1", "ignore") != bytes(expected):
        return None
    leading = "FNC1" if any(kind == "leading" for kind, _ in tokens) else None
    separators = ["FNC1" if kind == "fnc1" else "GS"
                  for kind, _ in tokens if kind in ("fnc1", "gs")]
    return {"leading": leading, "separators": separators}


def _orientations(grid):
    """The 8 dihedral orientations of a module grid."""
    g = np.asarray(grid, dtype=bool)
    for k in range(4):
        r = np.rot90(g, k)
        yield r
        yield r.T


def _from_grid(grid, ec_cw, data_cw, raw_bytes):
    for g in _orientations(grid):
        cw, coords = recover._parse_symbol(g)
        if cw is None:
            continue
        corrected, _errors = recover._rs_correct(cw, ec_cw)
        if corrected is None:
            continue
        result = specials_from_codewords(corrected[:data_cw], raw_bytes)
        if result is not None:
            return result
    return None


def _scaled_quad(quad, f):
    q = np.asarray(quad, dtype=np.float32).reshape(4, 2)
    c = q.mean(axis=0)
    return (q - c) * f + c


# Grid resampling can miss a module when the quad is slightly tight/loose.
# Retry around the decoded quad before giving up on special-char detection.
_RETRY_SCALES = (1.02, 0.98, 1.01, 0.99, 1.03, 0.97, 1.04, 1.05, 1.06,
                 1.08, 1.1, 0.95, 0.92, 1.12)


def specials_from_grid(grid, raw_bytes):
    """Extract specials from a canonical module grid (bool, dark=True)."""
    if grid is None:
        return None
    g = np.asarray(grid, dtype=bool)
    if g.ndim != 2 or g.shape[0] != g.shape[1]:
        return None
    rows = g.shape[0]
    if rows not in recover.VERSIONS:
        return None
    _region, data_cw, ec_cw = recover.VERSIONS[rows]
    return _from_grid(g, ec_cw, data_cw, raw_bytes)


def specials_from_symbol(gray, quad, sym, raw_bytes):
    """Extract leading/separator special characters for a decoded symbol.

    Works for square ECC200 sizes in ``recover.VERSIONS``; returns None when
    the size is unsupported or the codewords cannot be read/reproduced.
    """
    if sym is None or getattr(sym, "grid", None) is None:
        return None
    rows, cols = sym.grid.shape
    if rows != cols or rows not in recover.VERSIONS:
        return None
    _region, data_cw, ec_cw = recover.VERSIONS[rows]
    result = _from_grid(sym.grid, ec_cw, data_cw, raw_bytes)
    if result is not None:
        return result
    if gray is None or quad is None:
        return None
    size = (rows, cols)
    for f in _RETRY_SCALES:
        s2 = detect.extract_grid(gray, _scaled_quad(quad, f),
                                 known_size=size)
        if s2 is None or s2.grid is None:
            continue
        result = _from_grid(s2.grid, ec_cw, data_cw, raw_bytes)
        if result is not None:
            return result
    return None

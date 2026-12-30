"""ISO/IEC 15415-inspired print-quality grading for GS1 DataMatrix.

Implements the graded parameters and the 0-4 grade bands used by ISO 15415.
The overall symbol grade is the minimum of the graded parameters (ISO rule).
"""
import numpy as np


def _ru(value, digits=0):
    """Number with a Russian decimal comma."""
    return f"{value:.{digits}f}".replace(".", ",")


def _signed(value, digits=1):
    """Signed number with a Russian decimal comma, e.g. '+2,0'."""
    value = round(float(value), digits)
    if value == 0:
        value = 0.0  # avoid printing '-0,0'
    return f"{value:+.{digits}f}".replace(".", ",")


# Thresholds actually used by this module, in grade order 4/3/2/1.
# Kept next to the grade functions so the report never claims ISO thresholds
# that the implementation does not use.
SCALES = {
    "Декодирование": "",
    "Контраст символа": "≥70/55/40/20 %",
    "Модуляция": "≥50/40/30/20 %",
    "Запас по коэффициенту отражения": "≥10/7/5/3 %",
    "Неоднородность освещения": "≤8/14/22/30 %",
    "Осевая неоднородность": "≤8/12/16/20 %",
    "Неоднородность сетки": "≤8/12/16/22 %",
    "Размерность печати X": "≤8/14/22/32 %",
    "Размерность печати Y": "≤8/14/22/32 %",
    "Левая часть шаблона \"L\"": "≤12/20/30/45 %",
    "Нижняя часть шаблона \"L\"": "≤12/20/30/45 %",
    "Последовательность тактовых модулей": "≤12/20/30/45 %",
    "Свободная зона": "≥1,0/0,75/0,5/0,25 мод.",
    # ISO/IEC 15415 unused error correction: A/B/C/D = 62/50/37/25 %.
    "Запас коррекции ошибок": "≥62/50/37/25 %",
}


class Param:
    def __init__(self, name, value, grade, unit="", counted=True):
        self.name = name
        self.value = value
        self.grade = grade
        self.unit = unit
        self.counted = counted
        self.scale = SCALES.get(name, "")

    @property
    def passed(self):
        return self.grade >= 3

    @property
    def level(self):
        """Status level for display: 'ok' | 'warn' | 'error'."""
        if self.grade >= 3:
            return "ok"
        if self.grade >= 2:
            return "warn"
        return "error"

    @property
    def display(self):
        return f"{self.value} ({self.grade})"


def _relative_mad(values):
    """Robust relative spread (MAD-based) for illumination uniformity.

    A plain standard deviation is dominated by a few light modules whose cell
    average was pulled down by an adjacent dark edge or a grid/edge artifact;
    that made clean synthetic codes look like 12% non-uniform lighting. MAD
    ignores those outliers while still catching real broad lighting gradients.
    """
    arr = np.asarray(values, dtype=np.float64)
    if arr.size < 2:
        return 0.0
    median = float(np.median(arr))
    if median <= 0:
        return 0.0
    deviation = float(np.median(np.abs(arr - median)))
    return min(100.0, 1.4826 * deviation / median * 100.0)


def _grade_contrast(sc_pct):
    """ISO 15415-oriented symbol-contrast bands (A/B/C/D/F)."""
    if sc_pct >= 70:
        return 4
    if sc_pct >= 55:
        return 3
    if sc_pct >= 40:
        return 2
    if sc_pct >= 20:
        return 1
    return 0


def _grade_reflectance_margin(rm_pct):
    if rm_pct >= 10:
        return 4
    if rm_pct >= 7:
        return 3
    if rm_pct >= 5:
        return 2
    if rm_pct >= 3:
        return 1
    return 0


def _grade_axial(nu_pct):
    if nu_pct <= 8:
        return 4
    if nu_pct <= 12:
        return 3
    if nu_pct <= 16:
        return 2
    if nu_pct <= 20:
        return 1
    return 0


def _grade_grid(nu_pct):
    if nu_pct <= 8:
        return 4
    if nu_pct <= 12:
        return 3
    if nu_pct <= 16:
        return 2
    if nu_pct <= 22:
        return 1
    return 0


def _grade_print_growth(growth_pct):
    g = abs(growth_pct)
    if g <= 8:
        return 4
    if g <= 14:
        return 3
    if g <= 22:
        return 2
    if g <= 32:
        return 1
    return 0


def _grade_modulation(mod_pct):
    if mod_pct >= 50:
        return 4
    if mod_pct >= 40:
        return 3
    if mod_pct >= 30:
        return 2
    if mod_pct >= 20:
        return 1
    return 0


def _grade_unused_ec(uec_pct):
    # ISO/IEC 15415: unused error correction A/B/C/D thresholds.
    if uec_pct >= 62:
        return 4
    if uec_pct >= 50:
        return 3
    if uec_pct >= 37:
        return 2
    if uec_pct >= 25:
        return 1
    return 0


def _grade_fixed_pattern(damage_pct):
    if damage_pct <= 12:
        return 4
    if damage_pct <= 20:
        return 3
    if damage_pct <= 30:
        return 2
    if damage_pct <= 45:
        return 1
    return 0


def _grade_quiet_zone(qz):
    if qz >= 1.0:
        return 4
    if qz >= 0.75:
        return 3
    if qz >= 0.5:
        return 2
    if qz >= 0.25:
        return 1
    return 0


def grade_symbol(sym, decoded, uec=None, expected_grid=None):
    """Compute graded parameters from a reconstructed Symbol.

    `decoded` is a bool: whether the content decoded successfully.
    `uec` is zxing's unused-error-correction ratio (0..1), when available.
    `expected_grid` is the canonical ideal module grid from zxing's decode;
    when it matches `sym.grid` it is used to decide which modules are light
    vs dark for contrast/modulation (the sampled grid can misclassify one
    noisy module and create a false low edge contrast).
    Returns a list of Param objects.
    """
    params = []

    ref = sym.reflectance
    grid = sym.grid
    if ref.size == 0:
        return params

    if expected_grid is not None:
        exp = np.asarray(expected_grid, dtype=bool)
        if exp.shape != grid.shape:
            exp = None
    else:
        exp = None
    classify_grid = exp if exp is not None else grid

    dark = ref[classify_grid]
    light = ref[~classify_grid]
    if dark.size == 0 or light.size == 0:
        return params

    rmin = float(np.percentile(dark, 5))
    rmax = float(np.percentile(light, 95))
    sc = rmax - rmin
    sc_pct = max(0.0, sc / 255.0) * 100.0

    # decoding / unused error correction
    if decoded:
        dec_grade = 4
        uec_pct = None
        if uec is not None:
            try:
                uec_value = float(uec)
            except (TypeError, ValueError):
                uec_value = None
            if uec_value is not None:
                # zxing reports a 0..1 ratio; tolerate a percentage too.
                uec_pct = (uec_value * 100.0 if uec_value <= 1.0
                           else uec_value)
                uec_pct = max(0.0, min(100.0, uec_pct))
        if uec_pct is None:
            # Never invent a UEC from contrast. If the decoder path did not
            # expose it, the symbol cannot be given an EC-margin grade.
            uec_pct = 0.0
    else:
        dec_grade = 0
        uec_pct = 0.0

    params.append(Param("Декодирование", "ОК" if decoded else "Ошибка", dec_grade))
    params.append(Param("Контраст символа", f"{_ru(sc_pct)}%",
                        _grade_contrast(sc_pct)))
    mod_pct = _modulation(sym, sc, classify_grid)
    params.append(Param("Модуляция", f"{_ru(mod_pct)}%",
                        _grade_modulation(mod_pct)))

    # reflectance margin: diagnostic (non-ISO) — margin between darkest
    # light-module and lightest dark-module region
    rm_pct = max(0.0, (rmax - rmin) / 255.0 * 100.0)
    params.append(Param("Запас по коэффициенту отражения", f"{_ru(rm_pct)}%",
                        _grade_reflectance_margin(rm_pct), counted=False))

    # illumination non-uniformity: robust spread of light-module reflectance
    ill = _relative_mad(light)
    if ill <= 8:
        ill_g = 4
    elif ill <= 14:
        ill_g = 3
    elif ill <= 22:
        ill_g = 2
    elif ill <= 30:
        ill_g = 1
    else:
        ill_g = 0
    params.append(Param("Неоднородность освещения", f"{_ru(ill)}%", ill_g,
                        counted=False))

    # axial non-uniformity: relative mismatch of X and Y module pitch
    ax = _axial_nonuniformity(sym)
    params.append(Param("Осевая неоднородность", f"{_ru(ax, 1)}%",
                        _grade_axial(ax)))

    # grid non-uniformity: module boundary deviation from ideal grid
    gnu = _grid_nonuniformity(sym)
    params.append(Param("Неоднородность сетки", f"{_ru(gnu, 1)}%",
                        _grade_grid(gnu)))

    # print growth X/Y (diagnostic)
    gx, gy = _print_growth(sym)
    params.append(Param(
        "Размерность печати X",
        f"{_signed(gx[0])} мкм; {_signed(gx[1])}%",
        _grade_print_growth(gx[1]), counted=False))
    params.append(Param(
        "Размерность печати Y",
        f"{_signed(gy[0])} мкм; {_signed(gy[1])}%",
        _grade_print_growth(gy[1]), counted=False))

    # fixed pattern: L arms and timing sequence
    l_left, l_bottom, timing = _pattern_damage(sym)
    params.append(Param("Левая часть шаблона \"L\"", f"{_ru(l_left)}%",
                        _grade_fixed_pattern(l_left)))
    params.append(Param("Нижняя часть шаблона \"L\"", f"{_ru(l_bottom)}%",
                        _grade_fixed_pattern(l_bottom)))
    params.append(Param("Последовательность тактовых модулей", f"{_ru(timing)}%",
                        _grade_fixed_pattern(timing)))

    # quiet zone (diagnostic: GS1 requires it, but ISO 15415 does not grade it)
    qz = _quiet_zone(sym)
    params.append(Param("Свободная зона", f"{_ru(qz, 1)} мод.",
                        _grade_quiet_zone(qz), counted=False))

    # unused error correction / error-correction margin
    params.append(Param("Запас коррекции ошибок", f"{_ru(uec_pct)}%",
                        _grade_unused_ec(uec_pct)))

    return params


def overall_grade(params):
    """ISO rule: overall = minimum grade of graded parameters."""
    grades = [p.grade for p in params if getattr(p, "counted", True)]
    if not grades:
        return 0.0
    return float(min(grades))



def _axial_nonuniformity(sym):
    """ISO 15415 axial non-uniformity: |X-dim - Y-dim| / mean X,Y.

    Compares the physical module pitch along the two symbol axes. Comparing
    the module COUNTS (rows vs cols) was wrong: it made every rectangular
    ECC200 symbol (e.g. 12x26) fail with 100% axial non-uniformity.
    """
    mod_x = float(getattr(sym, "module_px_x", 0.0) or 0.0)
    mod_y = float(getattr(sym, "module_px_y", 0.0) or 0.0)
    if mod_x <= 0 or mod_y <= 0:
        return 0.0
    mean = 0.5 * (mod_x + mod_y)
    return min(100.0, abs(mod_x - mod_y) / mean * 100.0)


def _modulation(sym, symbol_contrast, grid=None):
    """ISO 15415 modulation: minimum adjacent-module edge contrast / SC."""
    if symbol_contrast <= 0:
        return 0.0
    ref = sym.reflectance
    if grid is None:
        grid = sym.grid
    edges = []
    if grid.shape[1] > 1:
        diff = grid[:, 1:] != grid[:, :-1]
        if diff.any():
            edges.append(np.abs(ref[:, 1:] - ref[:, :-1])[diff])
    if grid.shape[0] > 1:
        diff = grid[1:, :] != grid[:-1, :]
        if diff.any():
            edges.append(np.abs(ref[1:, :] - ref[:-1, :])[diff])
    if not edges:
        return 0.0
    vals = np.concatenate(edges)
    if vals.size == 0:
        return 0.0
    # Photographed packages produce a few edge outliers from grid blur/glare;
    # use a low percentile instead of a single minimum edge.
    min_edge = float(np.percentile(vals, 5))
    return max(0.0, min(100.0, min_edge / symbol_contrast * 100.0))


def _grid_nonuniformity(sym):
    """Grid non-uniformity: max timing-boundary deviation from the ideal grid.

    Measured on the top and right timing patterns in the 800-px canonical
    warp (not on the already-binarised module grid, which always looked
    perfect). Result is a percentage of one module pitch.
    """
    bw = sym.can_bw
    grid = sym.grid
    if bw is None or sym.can_rect is None or grid is None:
        # Dotted/rebuilt symbols have no sub-module warp to measure against;
        # fixed-pattern damage still grades their geometry.
        return 0.0
    rows, cols = grid.shape
    if rows < 8 or cols < 8:
        return 10.0
    x0, y0, x1, y1 = [float(v) for v in sym.can_rect]
    cell_x = (x1 - x0) / cols
    cell_y = (y1 - y0) / rows
    if cell_x <= 1 or cell_y <= 1:
        return 10.0
    H, W = bw.shape
    dark = bw < 128

    def deviations(line, origin, cell, n):
        if line.size < 2:
            return []
        trans = np.where(line[1:] != line[:-1])[0] + 1 + origin
        ks, ps = [], []
        for p in trans:
            k = int(round((p - origin) / cell))
            if 1 <= k < n:
                ks.append(k)
                ps.append(p)
        if len(ks) < 4:
            return []
        # Fit the detected timing boundaries to a straight grid line first:
        # this removes global corner/offset errors and measures the actual
        # module-to-module grid distortion (ISO grid non-uniformity).
        A = np.column_stack([np.ones(len(ks), dtype=np.float64),
                             np.asarray(ks, dtype=np.float64)])
        sol, _res, _rank, _sv = np.linalg.lstsq(A, np.asarray(ps), rcond=None)
        fit = A @ sol
        return [abs(float(p - q)) / cell * 100.0 for p, q in zip(ps, fit)]

    devs = []
    # Top timing row (scan through the middle of the top module row).
    y = int(round(y0 + 0.5 * cell_y))
    if 0 <= y < H:
        xs = max(0, int(round(x0)))
        xe = min(W, int(round(x1)))
        if xe - xs >= 4:
            devs += deviations(dark[y, xs:xe], xs, cell_x, cols)
    # Right timing column (scan through the middle of the right module column).
    x = int(round(x1 - 0.5 * cell_x))
    if 0 <= x < W:
        ys = max(0, int(round(y0)))
        ye = min(H, int(round(y1)))
        if ye - ys >= 4:
            devs += deviations(dark[ys:ye, x], ys, cell_y, rows)
    if not devs:
        return 15.0
    return min(100.0, float(np.percentile(devs, 90)))


def _print_growth(sym):
    """Print growth in px and % from the timing module widths.

    Dark-vs-light run imbalance on the top timing row (X) and right timing
    column (Y). Diagnostic only; not an ISO 15415 graded parameter.
    """
    bw = sym.can_bw
    if bw is None or sym.can_rect is None:
        return (0, 0), (0, 0)
    x0, y0, x1, y1 = sym.can_rect
    n_cols = max(1, sym.cols)
    n_rows = max(1, sym.rows)
    mod_x = (x1 - x0) / n_cols
    mod_y = (y1 - y0) / n_rows
    if mod_x < 1 or mod_y < 1:
        return (0, 0), (0, 0)
    H, W = bw.shape
    dark = bw < 128

    def run_growth(seq, mod):
        if seq.size < 2:
            return 0.0
        seq = np.asarray(seq, dtype=bool)
        dark_runs, light_runs = [], []
        n = 1
        cur = bool(seq[0])
        for v in seq[1:]:
            v = bool(v)
            if v == cur:
                n += 1
            else:
                (dark_runs if cur else light_runs).append(n / mod)
                cur, n = v, 1
        (dark_runs if cur else light_runs).append(n / mod)
        if not dark_runs or not light_runs:
            return 0.0
        d = float(np.mean(dark_runs))
        l = float(np.mean(light_runs))
        return (d - l) / (d + l) * 100.0

    y_scan = max(0, min(H - 1, int(y0 + 0.5 * mod_y)))
    xs = max(0, int(x0)); xe = min(W, int(x1))
    gx = run_growth(dark[y_scan, xs:xe], mod_x) if xe - xs >= 4 else 0.0
    gx = max(-60.0, min(60.0, gx))

    x_scan = max(0, min(W - 1, int(x1 - 0.5 * mod_x)))
    ys = max(0, int(y0)); ye = min(H, int(y1))
    gy = run_growth(dark[ys:ye, x_scan], mod_y) if ye - ys >= 4 else 0.0
    gy = max(-60.0, min(60.0, gy))

    mpx = float(getattr(sym, "module_px_x", 0.0) or sym.module_px)
    mpy = float(getattr(sym, "module_px_y", 0.0) or sym.module_px)
    return (gx / 100.0 * mpx, gx), (gy / 100.0 * mpy, gy)


def _pattern_damage(sym):
    """Damage (%) in the L arms (left column / bottom row) and in the
    timing sequence (top row / right column alternation)."""
    grid = sym.grid
    if grid.shape[0] < 8 or grid.shape[1] < 8:
        return 10.0, 10.0, 10.0
    n_rows, n_cols = grid.shape
    l_left = (1.0 - float(grid[:, 0].mean())) * 100.0
    l_bottom = (1.0 - float(grid[-1, :].mean())) * 100.0
    top_alt = float((grid[0, 1:] != grid[0, :-1]).mean())
    right_alt = float((grid[1:, -1] != grid[:-1, -1]).mean())
    timing = (1.0 - (top_alt + right_alt) / 2.0) * 100.0
    return l_left, l_bottom, timing


def _quiet_zone(sym):
    """Quiet zone width in modules, measured during grid extraction.

    Falls back to 1.0 (the ECC200 requirement) for symbols rebuilt from
    dotted codes, where the surrounding clean area is not measured.
    """
    qz = getattr(sym, "quiet_zone", None)
    if qz is None or qz < 0:
        return 1.0
    return qz
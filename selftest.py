"""Self-contained smoke tests for the verifier (no sample files needed).

Run with:  python main.py --selftest
"""
import os
import tempfile

import cv2
import numpy as np
import zxingcpp

import crpt
from report import build_pdf
from core.grade import _grade_contrast, _grade_modulation, _grade_unused_ec
from core.recover import (VERSIONS, _grid_from_codewords, _parse_symbol,
                          _rs_decode, _rs_encode, decode_grid,
                          recover_image)
from core.specials import specials_from_codewords
from gs1 import Element, is_gs1, parse, validate
from uip import parse_uip
from verifier import (_parse_growth, analyze, analyze_all, calibration_note,
                      hri_content, to_dict)


def _module_map(text):
    bc = zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.DataMatrix)
    img = zxingcpp.write_barcode_to_image(bc, scale=1, add_quiet_zones=False)
    return np.asarray(img)


def _forced_module_map(text, version):
    bc = zxingcpp.create_barcode(
        text, zxingcpp.BarcodeFormat.DataMatrix, version=version)
    img = zxingcpp.write_barcode_to_image(bc, scale=1, add_quiet_zones=False)
    return np.asarray(img)


def _gs1_module_map(text):
    """Build a real GS1 DataMatrix (leading FNC1) from raw AI data bytes."""
    cw = [232]
    for b in text.encode("latin-1"):
        if b == 0x1D:
            cw.append(232)  # FNC1 separator
        else:
            cw.append(b + 1)  # ASCII encodation
    shape = None
    for candidate, info in sorted(VERSIONS.items()):
        if candidate[0] != candidate[1]:
            continue
        total = sum(c * d for c, d in info[4])
        if len(cw) <= total:
            shape = candidate
            break
    info = VERSIONS[shape]
    total = sum(c * d for c, d in info[4])
    ec = info[3]
    cw.extend([129] * (total - len(cw)))  # PAD
    full = _rs_encode(cw, ec)
    grid = _grid_from_codewords(shape, full)
    return np.where(grid, 0, 255).astype(np.uint8)


def _render_solid(mod, cell=10, quiet=2):
    h, w = mod.shape
    canvas = np.full(((h + 2 * quiet) * cell, (w + 2 * quiet) * cell), 255,
                     np.uint8)
    big = cv2.resize((mod < 128).astype(np.uint8) * 255, (w * cell, h * cell),
                     interpolation=cv2.INTER_NEAREST)
    y0 = x0 = quiet * cell
    canvas[y0:y0 + h * cell, x0:x0 + w * cell] = 255 - big
    return canvas


def _render_dotted(mod, cell=12, quiet=2):
    r = max(2, int(cell * 0.32))
    h, w = mod.shape
    canvas = np.full(((h + 2 * quiet) * cell, (w + 2 * quiet) * cell), 255,
                     np.uint8)
    yy, xx = np.mgrid[0:2 * r + 1, 0:2 * r + 1]
    disk = (xx - r) ** 2 + (yy - r) ** 2 <= r * r
    for y in range(h):
        for x in range(w):
            if mod[y, x] < 128:
                cy = (y + quiet) * cell + cell // 2
                cx = (x + quiet) * cell + cell // 2
                canvas[cy - r:cy + r + 1, cx - r:cx + r + 1][disk] = 0
    return canvas


def _run_checks():
    checks = []

    def check(name, cond, detail=""):
        checks.append((name, bool(cond), detail))

    # --- GS1 parsing / validation ---
    els = parse("(01)00012345600012(21)ABC123(93)EXT1")
    check("gs1: valid content has no warnings", validate(els) == [],
          str(validate(els)))
    bad = parse("(01)00012345600013(21)ABC")  # wrong GTIN check digit
    check("gs1: bad GTIN check digit flagged",
          any("GTIN" in w for w in validate(bad)), str(validate(bad)))
    unk = parse("(9999)12345")
    check("gs1: unknown AI flagged",
          any("Неизвестный" in w for w in validate(unk)), str(validate(unk)))
    short = parse("(01)123")
    check("gs1: fixed-length mismatch flagged",
          any("14" in w for w in validate(short)), str(validate(short)))
    raw = parse(b"0100012345600012\x1d21SER\x1d93EXT")
    check("gs1: raw bytes with GS parse to same AIs",
          [e.ai for e in raw] == ["01", "21", "93"],
          str([(e.ai, e.value) for e in raw]))
    # A GS separator must end a variable field even when the value itself
    # contains digits that look like an AI.
    gs = parse(b"0100012345600012\x1d10LOT21X\x1d21SER")
    check("gs1: GS separator ends a variable-length field",
          [(e.ai, e.value) for e in gs]
          == [("01", "00012345600012"), ("10", "LOT21X"), ("21", "SER")],
          str([(e.ai, e.value) for e in gs]))
    check("gs1: HRI values keep their characters",
          [(e.ai, e.value) for e in parse("(01)00012345600012(10)LOT21X")]
          == [("01", "00012345600012"), ("10", "LOT21X")])
    # 4-digit measurement AI (310n = net weight) + fixed length.
    weight = parse(b"3103000123")
    valid_weight = parse(b"0100012345600012\x1d3103000123")
    check("gs1: pattern AI 310n parsed as fixed 6 digits",
          [(e.ai, e.value) for e in weight] == [("3103", "000123")]
          and any("требуется" in w for w in validate(weight))
          and validate(valid_weight) == [],
          str([(e.ai, e.value) for e in weight])
          + " " + str(validate(valid_weight)))
    bad_date = parse("(17)251332")
    check("gs1: impossible date flagged",
          any("некорректн" in w for w in validate(bad_date)),
          str(validate(bad_date)))
    ok_date = parse("(17)251231")
    check("gs1: valid date accepted",
          not any("некорректн" in w for w in validate(ok_date)),
          str(validate(ok_date)))
    check("gs1: date is human-readable",
          parse("(17)251231")[0].display_value() == "31.12.2025",
          parse("(17)251231")[0].display_value())
    check("gs1: DD=00 renders the last day of the month",
          parse("(17)251200")[0].display_value() == "31.12.2025",
          parse("(17)251200")[0].display_value())
    check("gs1: date-time AI 7003 is human-readable",
          parse("(7003)2512312359")[0].display_value()
          == "31.12.2025 23:59",
          parse("(7003)2512312359")[0].display_value())
    expired = validate(parse("(17)200101"))
    check("gs1: expired date is warned", any("истёк" in w for w in expired),
          str(expired))
    future = validate(parse("(17)491231"))
    check("gs1: future date is not marked expired",
          not any("истёк" in w for w in future), str(future))
    check("gs1: detection accepts GS1 and rejects plain data",
          is_gs1(b"0100012345600012\x1d21SER",
                 parse(b"0100012345600012\x1d21SER"))
          and not is_gs1(b"HELLO-DM", parse(b"HELLO-DM")))
    check("gs1: GSRN check digit is validated from the AI table",
          any("контрольная" in w for w in
              validate(parse("(8018)000000000000000001"))),
          str(validate(parse("(8018)000000000000000001"))))
    check("gs1: OCR/date AI 7250 is rendered as a date",
          parse("(7250)20260724")[0].display_value() == "24.07.2026",
          parse("(7250)20260724")[0].display_value())
    miss = parse(b"0100012345600012\x1d7003251231235917251231")
    check("gs1: missing FNC1 separator is warned",
          any("разделитель" in w for w in validate(miss)),
          str(validate(miss)))
    excl = parse("(01)00012345600012(37)5")
    check("gs1: excluded AI combination is warned",
          any("несовместим" in w for w in validate(excl)),
          str(validate(excl)))
    non_date = validate([Element("01", "00012345600012"),
                         Element("4300", "ACME")])
    check("gs1: non-date formats do not produce date warnings",
          not any("дата/время" in w for w in non_date), str(non_date))
    opt_date = validate([Element("01", "00012345600012"),
                         Element("7007", "251231")])
    check("gs1: optional trailing date component is not rejected",
          opt_date == [], str(opt_date))
    ranged = validate(parse(
        "(01)00012345600012(30)5(3103)000123(3920)100"))
    check("gs1: range in requires matches a real AI",
          ranged == [], str(ranged))

    # --- batch accounting (УИП): GTIN(14) + YYMMDD(6) + batch ---
    uip_text = "04601751029980260724143620000000"
    uip = parse_uip(uip_text)
    check("uip: GTIN, date and batch are parsed",
          uip is not None and uip["gtin"] == "04601751029980"
          and uip["date_text"] == "24.07.2026"
          and uip["batch"] == "143620000000", str(uip))
    check("uip: valid GTIN check digit has no warnings",
          bool(uip) and uip["warnings"] == [], str(uip))
    check("uip: 20-character code has an empty batch",
          (parse_uip("04601751029980260724") or {}).get("batch") == "")
    check("uip: impossible date is rejected",
          parse_uip("04601751029980261332") is None)
    check("uip: letters are not a UIP",
          parse_uip("0104605622007626215Gf>n9p") is None)
    check("uip: longer than 32 characters is rejected",
          parse_uip(uip_text + "0") is None)
    wrong = parse_uip("04601751029981260724143620000000")
    check("uip: bad GTIN check digit is reported",
          bool(wrong) and bool(wrong["warnings"]), str(wrong))
    natura = parse_uip("046017510248312609290000-2635798")
    check("uip: hyphenated batch (Natura) is kept",
          bool(natura) and natura["batch"] == "0000-2635798", str(natura))

    # --- end-to-end decode: solid + dotted + inverted synthetic symbols ---
    mod = _module_map("HELLO-DM")
    cases = (
        ("solid", _render_solid(mod)),
        ("dotted dark-on-light", _render_dotted(mod)),
        ("dotted white-on-dark", 255 - _render_dotted(mod)),
    )
    for tag, img in cases:
        res = analyze(img)
        check(f"decode {tag}", res.content == "HELLO-DM",
              f"content={res.content!r} validation={res.validation} "
              f"error={res.error}")

    # A party-accounting code is a plain 20..32 digit string, not AI GS1;
    # the parser must survive the full decode pipeline unchanged.
    uip_img = _render_solid(_module_map(uip_text), cell=8, quiet=2)
    uip_res = analyze(uip_img)
    check("uip: decoded code exposes the breakdown",
          uip_res.uip is not None
          and uip_res.uip["batch"] == "143620000000",
          f"content={uip_res.content!r} uip={uip_res.uip}")
    check("uip: party code is not misreported as GS1",
          uip_res.symbology == "DataMatrix", uip_res.symbology)

    # --- PDF report builds with long parameter names (Paragraph wrapping) ---
    pdf_img = cv2.cvtColor(_render_solid(mod, quiet=3), cv2.COLOR_GRAY2BGR)
    pdf_res = analyze(pdf_img)
    pdf_path = os.path.join(tempfile.gettempdir(), "dm_selftest_report.pdf")
    try:
        build_pdf(pdf_res, pdf_img, pdf_path)
        with open(pdf_path, "rb") as fpdf:
            pdf_head = fpdf.read(5)
        pdf_ok = pdf_head == b"%PDF-" and os.path.getsize(pdf_path) > 1000
    finally:
        try:
            os.unlink(pdf_path)
        except OSError:
            pass
    check("report: PDF builds with wrapped parameter table cells", pdf_ok,
          str(pdf_head if 'pdf_head' in locals() else ""))

    # --- real progress events for the streaming UI ---
    prog = []
    analyze_all(_render_solid(mod), progress=prog.append)
    stages = [ev.get("stage") for ev in prog]
    check("progress: real stages include decode, grade and done",
          "quick" in stages and "grading" in stages and stages[-1] == "done"
          and all("fraction" in ev for ev in prog),
          str(stages))

    # --- optional neural-network locator setup/status ---
    from core import nn_locator, nn_setup
    st = nn_locator.status()
    check("nn: status reports availability, reason and setup command",
          isinstance(st, dict) and "available" in st and "reason" in st
          and "--nn-setup" in st.get("setup_command", ""),
          str(st))
    plan_cpu = nn_setup.install_plan(force_cpu=True)
    plan_gpu = nn_setup.install_plan(force_cpu=False, cuda_index="cu128")
    check("nn: setup plan picks CPU or CUDA index locally",
          plan_cpu["index_url"].endswith("/cpu")
          and plan_cpu["device"] == "cpu"
          and plan_gpu["device"] in ("cpu", "cuda")
          and (("cu128" in plan_gpu["index_url"]) or
               plan_gpu["index_url"].endswith("/cpu")),
          f"{plan_cpu['index_url']} / {plan_gpu['index_url']}")
    check("nn: sidecar source compiles",
          bool(compile(nn_locator.SIDECAR_SOURCE, "nn_sidecar.py", "exec")))

    # --- geometry and grading regressions ---
    # 10 px modules at 10 um/px must report a 100 um X-dimension, not the
    # warp-space pitch (the old code reported ~550 um).
    res = analyze(_render_solid(mod, quiet=3))
    check("geometry: X/Y dimension is in source microns",
          res.x_dim_um is not None and abs(res.x_dim_um - 100) < 3
          and abs(res.y_dim_um - 100) < 3,
          f"x={res.x_dim_um} y={res.y_dim_um}")
    qz = next((p for p in res.params if p.name == "Свободная зона"), None)
    qz_value = None
    if qz is not None:
        try:
            qz_value = float(qz.value.split()[0].replace(",", "."))
        except (ValueError, IndexError):
            qz_value = None
    check("geometry: quiet zone measured from the image",
          qz_value is not None and qz_value >= 2.5 and qz.grade >= 3,
          f"{qz.value if qz else None} (grade {qz.grade if qz else None})")
    # A code printed flush to the image border must not look like it has a
    # 1-module quiet zone (the old fallback returned 1.0 for everything).
    tight = analyze(_render_solid(mod, quiet=0))
    tight_qz = next((p for p in tight.params
                     if p.name == "Свободная зона"), None)
    check("geometry: missing quiet zone is reported",
          tight_qz is not None and tight_qz.grade <= 2,
          f"{tight_qz.value if tight_qz else None} "
          f"(grade {tight_qz.grade if tight_qz else None})")

    # Rectangular ECC200 symbols used to grade 0 because rows/cols were
    # compared as if they were the X/Y module pitch.
    rect = analyze(_render_solid(_module_map("A" * 20)))
    check("geometry: rectangular symbol decodes", rect.content == "A" * 20,
          f"content={rect.content!r} error={rect.error}")
    check("grade: rectangular aspect does not zero the grade",
          rect.min_grade is not None and rect.min_grade >= 3,
          f"grade={rect.min_grade}")
    check("geometry: rectangular symbol has square modules",
          rect.x_dim_um is not None and abs(rect.x_dim_um - 100) < 3
          and abs(rect.y_dim_um - 100) < 3,
          f"x={rect.x_dim_um} y={rect.y_dim_um}")

    # --- calibration and report formatting ---
    check("calibration: default 10 um/px is flagged",
          res.calibration_default and res.um_per_px == 10.0,
          f"{res.um_per_px} default={res.calibration_default}")
    custom = analyze(_render_solid(mod, quiet=3), um_per_px=20.0)
    check("calibration: explicit value changes the scale",
          not custom.calibration_default and custom.um_per_px == 20.0
          and abs(custom.x_dim_um - 2 * res.x_dim_um) < 2,
          f"{custom.um_per_px} default={custom.calibration_default} "
          f"x={custom.x_dim_um} vs {res.x_dim_um}")
    check("calibration: note distinguishes default and custom",
          "по умолчанию" in calibration_note(res)
          and "задана" in calibration_note(custom),
          f"{calibration_note(res)} / {calibration_note(custom)}")
    check("report: class line is human-readable",
          "×" in res.overall_class and "мкм" in res.overall_class
          and "/" not in res.overall_class,
          res.overall_class)
    axial = next((p for p in res.params
                  if p.name == "Осевая неоднородность"), None)
    check("report: parameter values use a decimal comma",
          axial is not None and "," in axial.value, axial.value if axial else "")
    growth = next((p for p in res.params
                   if p.name == "Размерность печати X"), None)
    check("report: print growth is signed and keeps a unit",
          growth is not None and growth.value[0] in "+-"
          and "мкм" in growth.value, growth.value if growth else "")
    check("report: growth parser accepts a comma",
          _parse_growth("+1,8 мкм; +2,0%") == (1.8, 2.0))
    uec = next((p for p in res.params if p.name == "Запас коррекции ошибок"),
               None)
    check("grade: zxing UEC is used for unused error correction",
          uec is not None and uec.value == "100%" and uec.grade == 4,
          f"{uec.value if uec else None} ({uec.grade if uec else None})")
    check("grade: contrast thresholds follow the ISO-oriented scale",
          [_grade_contrast(v) for v in (70, 55, 40, 20, 19, 62)]
          == [4, 3, 2, 1, 0, 3])
    check("grade: UEC thresholds are ISO 62/50/37/25",
          [_grade_unused_ec(v) for v in
           (62, 61.9, 50, 49.9, 37, 36.9, 25, 24.9)]
          == [4, 3, 3, 2, 2, 1, 1, 0])
    check("grade: modulation thresholds are ISO 50/40/30/20",
          [_grade_modulation(v) for v in
           (50, 49.9, 40, 39.9, 30, 29.9, 20, 19.9)]
          == [4, 3, 3, 2, 2, 1, 1, 0])
    mod_param = next((p for p in res.params if p.name == "Модуляция"), None)
    check("grade: clean synthetic symbol has modulation and grade 4",
          mod_param is not None and mod_param.grade == 4,
          f"{mod_param.value if mod_param else None} "
          f"({mod_param.grade if mod_param else None})")
    diag = {p["name"]: p.get("counted")
            for p in to_dict(res)["params"]}
    check("grade: diagnostic parameters are marked non-counted",
          diag.get("Свободная зона") is False
          and diag.get("Размерность печати X") is False
          and diag.get("Контраст символа") is True,
          str(diag))
    illum = next((p for p in res.params
                  if p.name == "Неоднородность освещения"), None)
    check("grade: illumination uses a robust spread",
          illum is not None and illum.grade == 4
          and float(illum.value.rstrip("%").replace(",", ".")) <= 8.0,
          f"{illum.value if illum else None} "
          f"({illum.grade if illum else None})")

    # --- separated read / GS1 / quality statuses ---
    check("status: plain DataMatrix is not reported as GS1",
          res.gs1_status == "none" and not res.gs1_warnings
          and res.symbology == "DataMatrix",
          f"{res.symbology} {res.gs1_status} {res.gs1_warnings}")
    check("status: plain DataMatrix has no HRI",
          hri_content(res) == "", hri_content(res))
    check("status: read and quality flags are explicit",
          res.read_ok and res.quality_ok and res.quality_status == "good",
          f"read={res.read_ok} quality={res.quality_ok} "
          f"status={res.quality_status}")
    gs1_res = analyze(_render_solid(
        _gs1_module_map("0100012345600012\x1d17251332"), quiet=3))
    check("status: GS1 warnings are reported separately",
          gs1_res.gs1_status == "warn" and gs1_res.gs1_warnings
          and gs1_res.symbology == "GS1 DataMatrix",
          f"{gs1_res.symbology} {gs1_res.gs1_status} {gs1_res.gs1_warnings}")
    plain_gtin = analyze(_render_solid(_module_map("0100012345600012"), quiet=3))
    check("status: plain DataMatrix starting with a GTIN stays plain",
          plain_gtin.content == "0100012345600012"
          and plain_gtin.symbology == "DataMatrix"
          and plain_gtin.gs1_status == "none"
          and not plain_gtin.elements,
          f"{plain_gtin.symbology} {plain_gtin.gs1_status} "
          f"{plain_gtin.content!r}")
    check("gs1: HRI is generated for a GS1 result",
          hri_content(gs1_res).startswith("(01)")
          and "(17)" in hri_content(gs1_res), hri_content(gs1_res))
    payload = to_dict(res)
    check("report: JSON carries statuses and threshold scales",
          payload["read_ok"] and payload["quality_ok"]
          and payload["gs1_status"] == "none"
          and bool(payload["params"][1]["scale"]),
          f"{payload['gs1_status']} {payload['params'][1].get('scale')}")
    gs1_payload = to_dict(gs1_res)
    check("report: JSON carries HRI and AI display values",
          gs1_payload["content_hri"].startswith("(01)")
          and gs1_payload["elements"][0]["ai"] == "01"
          and gs1_payload["elements"][0]["display_value"]
          == "00012345600012"
          and payload["content_hri"] == "",
          str(gs1_payload["elements"][:1]))

    # --- Chestny Znak response normalization (no network) ---
    cz_raw = {
        "codeFounded": True, "checkResult": False, "category": "beer",
        "status": "wrong", "warning": "not_verified",
        "codeResolveData": {
            "gtin": "04605622007626", "cis": "5Gf>n9p",
            "verified": False, "valid": True, "isBlocked": False,
            "ais": {"gtin": "04605622007626", "serial": "5Gf>n9p"},
            "message": "Code is invalid (cryptoEnd missing or incorrect)",
        },
        "beerData": {
            "productName": "Пиво светлое",
            "producerName": "АО \"Завод\"",
            "status": "RETIRED",
            "expirationDate": "2024-04-19T00:00:00Z",
            "producedDate": 1709337600000,
        },
        "catalogData": [{"good_attrs": [
            {"attr_name": "Страна производства", "attr_value": "Россия"},
            {"attr_name": "Тип упаковки", "attr_value": "КЕГ"},
        ]}],
    }
    cz = crpt.parse_response(cz_raw)
    check("crpt: response normalized",
          cz["found"] and not cz["check"] and not cz["verified"]
          and cz["product_name"] == "Пиво светлое"
          and cz["producer"] == 'АО "Завод"'
          and cz["status_text"] == "Выведен из оборота"
          and cz["country"] == "Россия",
          f"{cz['product_name']} / {cz['status_text']} / {cz['country']}")
    check("crpt: dates and warning are human-readable",
          cz["expiry"] == "19.04.2024" and cz["produced"] == "02.03.2024"
          and "криптохвост" in (cz["warning_text"] or ""),
          f"{cz['expiry']} / {cz['produced']} / {cz['warning_text']}")
    cz_missing = crpt.parse_response({
        "codeFounded": False, "checkResult": False,
        "status": "not_found", "warning": "not_found",
    })
    check("crpt: not-found response stays non-fatal",
          not cz_missing["found"] and cz_missing["status_text"]
          == "Не найден", str(cz_missing["warning_text"]))
    cz_common = crpt.parse_response({
        "codeFounded": True, "checkResult": True, "status": "ok",
        "statusV2": "ok", "outerStatus": "INTRODUCED", "warning": "ok",
        "milkData": {"status": "EMITTED", "productName": "Набор"},
    })
    check("crpt: common outerStatus wins over category status",
          cz_common["status"] == "INTRODUCED"
          and cz_common["status_text"] == "В обороте",
          f"{cz_common['status']} / {cz_common['status_text']}")

    # --- damaged / dotted DataMatrix recovery (ECC200) ---
    payload20 = "A" * 26
    rec_grid = (_module_map(payload20) < 128).astype(int)
    broken = rec_grid.copy()
    broken[2, 2] ^= 1
    broken[3, 4] ^= 1
    rec_res = decode_grid(broken.tolist())
    check("recover: ECC200 corrects module errors",
          rec_res.get("ok") and rec_res.get("content") == payload20
          and rec_res.get("errors_corrected") == 2
          and rec_res.get("uec_pct") == 77.8
          and rec_res.get("recovery_ok") is True,
          str({k: rec_res.get(k) for k in
               ("ok", "error", "errors_corrected", "uec_pct")}))
    cells = broken.tolist()
    cells[1][1] = 2
    rec_unk = decode_grid(cells)
    check("recover: unknown modules are resolved",
          rec_unk.get("ok") and rec_unk.get("content") == payload20,
          str({k: rec_unk.get(k) for k in ("ok", "error", "unknown")}))

    # All 48 ECC200 / DMRE sizes round-trip through our own placement/RS code.
    all_ok = True
    for version in range(1, 49):
        img = _forced_module_map("A", version)
        g = (img < 128).astype(int)
        rv = decode_grid(g.tolist(), try_unknown=False)
        if not (rv.get("ok") and rv.get("content") == "A"):
            all_ok = False
            break
    check("recover: all 48 ECC200 and DMRE versions decode", all_ok)

    cw20, coords20 = _parse_symbol(rec_grid)
    g2 = rec_grid.copy()
    for i in range(2):
        rr, cc = coords20[i * 8]
        g2[rr, cc] ^= 1
    r2 = decode_grid(g2.tolist())
    check("recover: 2 errors -> UEC 77.8%, production threshold OK",
          r2.get("ok") and r2.get("content") == payload20
          and r2.get("uec_pct") == 77.8 and r2.get("recovery_ok") is True,
          str({k: r2.get(k) for k in ("ok", "uec_pct", "recovery_ok")}))
    g6 = rec_grid.copy()
    for i in range(6):
        rr, cc = coords20[i * 8]
        g6[rr, cc] ^= 1
    r6 = decode_grid(g6.tolist())
    check("recover: 6 errors decode but fail the 37% UEC production gate",
          r6.get("ok") and r6.get("content") == payload20
          and r6.get("uec_pct") == 33.3 and r6.get("recovery_ok") is False,
          str({k: r6.get(k) for k in ("ok", "uec_pct", "recovery_ok")}))
    g10 = rec_grid.copy()
    for i in range(10):
        rr, cc = coords20[i * 8]
        g10[rr, cc] ^= 1
    check("recover: errors beyond EC capacity are rejected",
          not decode_grid(g10.tolist()).get("ok"))

    # Unknown cells are erasures: 5 erasures fit, 18 exceed the 37% gate,
    # 19 exceed the 18-codeword EC budget.
    unk_cells = rec_grid.tolist()
    chosen = []
    for ci in range(len(cw20)):
        for rr, cc in coords20[ci * 8:(ci + 1) * 8]:
            if rec_grid[rr, cc] == 1:
                chosen.append((ci, rr, cc))
                break
        if len(chosen) >= 19:
            break
    for _ci, rr, cc in chosen[:5]:
        unk_cells[rr][cc] = 2
    r_unk5 = decode_grid(unk_cells)
    check("recover: 5 unknown codewords keep UEC above 37%",
          r_unk5.get("ok") and r_unk5.get("content") == payload20
          and r_unk5.get("recovery_ok") is True,
          str({k: r_unk5.get(k) for k in ("ok", "uec_pct", "erasures")}))
    cells18 = rec_grid.tolist()
    for _ci, rr, cc in chosen[:18]:
        cells18[rr][cc] = 2
    r_unk18 = decode_grid(cells18)
    check("recover: 18 erasures decode but fail the 37% UEC gate",
          r_unk18.get("ok") and r_unk18.get("recovery_ok") is False
          and r_unk18.get("uec_pct") == 0.0,
          str({k: r_unk18.get(k) for k in ("ok", "uec_pct", "recovery_ok")}))
    cells19 = rec_grid.tolist()
    for _ci, rr, cc in chosen[:19]:
        cells19[rr][cc] = 2
    check("recover: 19 unknown codewords exceed ECC capacity",
          not decode_grid(cells19).get("ok"))

    rect_grid = (_forced_module_map("A", 27) < 128).astype(int)
    rc, rcoords = _parse_symbol(rect_grid)
    for i in range(2):
        rr, cc = rcoords[i * 8]
        rect_grid[rr, cc] ^= 1
    r_rect = decode_grid(rect_grid.tolist())
    check("recover: rectangular 12x26 ECC200 recovery",
          r_rect.get("ok") and r_rect.get("content") == "A"
          and r_rect.get("size") == "12x26",
          f"{r_rect.get('ok')} {r_rect.get('size')} {r_rect.get('error')}")

    # Combined errors + erasures in one RS block: 2 errors + 3 erasures.
    rs_data = [131, 130, 131, 153, 232, 129, 129, 129]
    rs_cw = _rs_encode(rs_data, 18)
    rs_bad = list(rs_cw)
    for idx in (0, 1, 2):
        rs_bad[idx] ^= 0x5A          # erasures (unknown-looking values)
    for idx in (10, 11):
        rs_bad[idx] ^= 0x33          # unknown-position errors
    rs_fixed = _rs_decode(rs_bad, 18, erasures=[0, 1, 2])
    check("recover: RS fixes 2 errors + 3 erasures",
          rs_fixed[0] == rs_cw and rs_fixed[1:] == (2, 3, 7),
          str(rs_fixed[1:]))

    rect_dotted = cv2.cvtColor(
        _render_dotted(_forced_module_map("HELLO", 27), cell=14),
        cv2.COLOR_GRAY2BGR)
    r_dotted = recover_image(rect_dotted)
    check("recover: dotted rectangular 12x26 via dot lattice",
          r_dotted.get("ok") and r_dotted.get("content") == "HELLO"
          and r_dotted.get("size") == "12x26",
          str({k: r_dotted.get(k) for k in ("ok", "size", "error")}))

    # --- FNC1 vs GS special characters from raw codewords ---
    sp_fnc1 = specials_from_codewords([232, 41, 232, 42], b"(\x1d)")
    sp_gs = specials_from_codewords([232, 41, 30, 42], b"(\x1d)")
    check("specials: middle FNC1 codeword is reported as FNC1",
          sp_fnc1 == {"leading": "FNC1", "separators": ["FNC1"]},
          str(sp_fnc1))
    check("specials: ASCII GS separator is reported as GS",
          sp_gs == {"leading": "FNC1", "separators": ["GS"]},
          str(sp_gs))

    return checks


def run():
    checks = _run_checks()
    failed = [c for c in checks if not c[1]]
    for name, ok, detail in checks:
        line = f"[{'PASS' if ok else 'FAIL'}] {name}"
        if not ok and detail:
            line += f"  ({detail})"
        print(line)
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
    return 1 if failed else 0

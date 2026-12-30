# AGENTS.md

Python app for **GS1 DataMatrix verification**: locate symbols in photos, decode
with zxing-cpp, grade print quality ISO/IEC 15415-style, show results in a
Flask web UI or the CLI. All user-facing text (web, CLI, PDF) is Russian. Branch `master`; remote `origin` =
`https://github.com/lopatin2012/VerificatorDataMatrix.git`.

The working tree often carries uncommitted edits — run `git status` before
assuming it is clean. `README.md` is the (Russian) user documentation; update it
when user-facing behavior changes.

**After completing any task, call a subagent (`general`) to independently
verify the result** (inspect the diff, run `main.py --selftest` and any focused
checks) before reporting it as done.

## Commands

Always invoke the repo venv explicitly. Bare `python` is the system 3.14.5 with
none of the app's deps (README says the same).

```
# smoke tests — the ONLY test suite (no pytest/unittest); CI runs this
.venv\Scripts\python.exe main.py --selftest

# web service (default; Flask app served by waitress)
.venv\Scripts\python.exe main.py
.venv\Scripts\python.exe main.py --web --host 0.0.0.0 --port 8010

# one image / a directory of images (all codes; --json for automation)
.venv\Scripts\python.exe main.py --file samples/G4_1.jpg
.venv\Scripts\python.exe main.py --dir test_image_codes
.venv\Scripts\python.exe main.py --dir test_image_codes --json

# Docker image runs the web service on :8501 (not 8010)
docker build -t dm-verifier .
docker run --rm -p 8501:8501 dm-verifier

# standalone Windows exe (torch stays out; NN setup is local/optional)
.venv\Scripts\python.exe -m pip install pyinstaller
.\build.ps1

# optional neural locator: setup/status (source .venv; release exe creates
# .nn-venv + downloads models/dm_corners.pth + writes nn_config.json)
.venv\Scripts\python.exe main.py --nn-setup [--nn-cpu] [--nn-dry-run]
.venv\Scripts\python.exe main.py --nn-status
```

`--um-per-px` sets the calibration (omitted = 10.0 µm/px, flagged
approximate). There is no lint, typecheck, formatter, or codegen config — don't
invent one.

## Environment and local data

- Local `.venv` is Python 3.11.9 with core deps installed (README/CI/Docker
  say 3.13, and CI/Docker run 3.13); pin new libs with wheels for both. No
  torch by default, so the NN locator is skipped and progress shows `nn_skip`
  with the setup command. Use `main.py --nn-setup` (or `tools\setup_nn.bat`)
  for local setup: source mode installs torch/torchvision into `.venv`; frozen
  exe creates `.nn-venv` next to exe, downloads model from release asset
  `dm_corners.pth`, writes `nn_config.json` and runs inference via
  `core/nn_locator.py` sidecar (torch is NOT bundled into the exe).
  `nn_config.json`, `.nn-venv/`, `.nn-sidecar/` are gitignored local files.
  `--nn-status` / `GET /api/nn/status` report mode/device/model/reason.
- `samples/`, `training/`, `models/`, `docs/` present locally on this machine
  are `.gitignore`d: never commit them. `samples/` is the owner's calibration
  set (includes `new_codes/`); `docs/` holds CRPT API PDFs.
- `test_image_codes/` (real product-pack photos when present locally) is
  `.gitignore`d and not in git, so `git add .` cannot stage customer packaging;
  it also stays out of the Docker image. Use it for manual decode checks.
- `webui/` is served statically: never write generated files there. PDFs go to
  `PDF_DIR` (temp).
- Use `-X utf8` when capturing/piping Cyrillic or `--json` output (e.g.
  `... | Select-String`): Python's cp1251 stdout raises `UnicodeEncodeError`
  on `×` otherwise.
- `LICENSE` is MIT, Copyright (c) 2026 Maxim Lopatin; keep it and the README
  license section.

## Testing

`main.py --selftest` (`selftest.py`) is self-contained and builds its own
synthetic GS1 DataMatrix images (leading FNC1 codeword 232, real ECC200
placement/RS parity) rather than relying on external datasets: GS1 full-AI
parsing/validation, UIP party-account parsing, CRPT normalization, solid/
dotted/inverted decode, geometry/grading, UEC thresholds, RS error+erasure
recovery, all 48 ECC200/DMRE versions, rectangular dotted recovery,
non-date/optional-date/range-requires GS1 cases, progress-stage events, PDF
table wrapping and optional NN setup/status planning (87 checks). It asserts source-micron dimensions, rectangular 12x26 aspect,
default calibration warning, decimal comma, separate read/GS1/quality and
threshold scales, dates/expiry/HRI, and that a plain DataMatrix starting with
a valid GTIN stays plain. Real images are not in git, so still verify
decode/geometry changes manually against `test_image_codes/` or the owner's
`samples/`. CI (`.github/workflows/ci.yml`) runs the same command on Ubuntu
after installing `libgl1`/`libglib2.0-0`.

## Architecture

- `main.py` — argparse entry: web service (default when no `--file/--dir`),
  CLI, selftest. `--um-per-px` accepts a comma and defaults to `None`, which
  means 10 µm/px **marked as approximate** (never silently precise). The CLI
  prints **all** codes per image and exits 1 if any image has no successfully
  read code; `--json` emits `[{file, results:[to_dict]}]` (or
  `{file, error, results: []}` on read failure/exception) for automation;
  `--crpt` requires `--file`/`--dir` (rejected with `--web`).
- `tools/` — Windows drag-and-drop launchers (not bundled into the exe):
  `quick_check.bat` → console `main.py --file` with `pause`, `quick_web.bat` →
  `tools/quick_web.py` (`--port 8010` default, picks the next free port, opens
  the browser when the socket accepts connections, `--host 0.0.0.0` for LAN).
  They resolve the repo root as `..` and use the repo `.venv`. Keep paths quoted
  so Cyrillic/space paths work. Never auto-kill an existing server: the
  free-port pick avoids serving stale code. `evaluate_grades.py` compares
  `G0..G4` / `G_ERROR` filename labels with our grade (confusion matrix,
  `--csv`, `--json`, `--strict`); no network, no app changes.
- `verifier.analyze_all(img, um_per_px=None, progress=None)` is the pipeline
  entry: decode + grid + grades + GS1 for **every** symbol, returning a list of
  `Result` sorted best-first (highest grade first, decoded breaks ties);
  `analyze(img)` returns the first or an error Result. `progress` is an
  optional callback receiving `{stage, label, detail, fraction, eta}` events;
  stages are emitted by `core/decode.py` (`quick`, `grid`, `locate`, `dotted`,
  `tiles` per fragment, `nn`/`nn_skip`, `decode_done`) and by `verifier`
  (`prepare`, `grading`, `done`). Never fake a stage in the UI; show skipped
  NN when torch/model is unavailable. `um_per_px=None` selects `DEFAULT_UM_PER_PX` and sets
  `Result.calibration_default=True`; `calibration_note()`/`calibration_warning()`
  feed every report. `overall_class` is human-readable (`4,0 · 22×22 · 160 мкм`),
  while `class_code` keeps the compact `4.0/22/160`. Statuses are separate:
  `validation`/`read_ok` (decode), `gs1_status` (`ok|warn|none`),
  `quality_ok`/`quality_status` (`good|bad|unknown`), while `good` is the
  combined verdict. `to_dict()` carries all of them plus `um_per_px`,
  `calibration_default/note/warning`, `module_px_x/y`, the party-accounting
  `uip` dict and per-param `display`/`scale`/`counted`; `content_hri`,
  per-element `ai`/`label`/`display_value`, and `symbology` are here too.
  `hri_content()`, `score_of`, `is_good`, `plain_content`, and
  `problem_regions` live here too. GS1 vs plain is decided by leading FNC1
  (`content_specials.leading`) or `symbology_id` `]d2` (plus `is_gs1` only if
  neither is available); plain codes get no elements/warnings. If decoded
  `uec` is missing, `recover.estimate_uec(sym.grid)` computes it from the
  corrected codewords; `grade_symbol` receives `expected_grid=dec.barcode_grid`.
- `core/decode.py` — `decode_all` returns one `DecodeResult` per symbol,
  deduped by quad. zxing gets an RGB image, and gray comes from
  `cvtColor(BGR2GRAY)` — **never** `cv2.imread(..., IMREAD_GRAYSCALE)`, which
  yields different pixels on this machine and breaks zxing. Tries raw color,
  then thresholded passes (96/128/160/192), then grid rebuild + `is_pure`.
  Undecoded but located symbols are kept for grading only if the quad is
  plausible (>= 8 modules/side, >= 24 px, aspect <= 5, <= 80% of frame) and the
  L+timing pattern score is strong — the run-based locator emits whole-frame
  and tiny (4x4) false positives. `DecodeResult.symbology_id` carries zxing's
  AIM identifier (`]d1`, `]d2`, ...) and `DecodeResult.uec` its unused-error-
  correction ratio (from `extra['UEC']`); the dotted path keeps both.
- The zxing decode supplies the authoritative module count: `_barcode_size`
  reads it from `Barcode.to_image(scale=1)` and passes it as `size_hint`
  through `_symbol_for_quad`; a wrong grid can still decode (e.g. 20x4 for a
  22x22 symbol), so the hint wins. Without a hint, `_candidate_sizes` tries the
  auto-detected count and nearby even sizes, then 20x20/22x22 (samples are
  mostly those).
- Dotted / white-on-dark fallback (`_dotted_results`, only when nothing
  decoded): morphological close, zxing locate, warp `255 - closed`, resample to
  the decoded `barcode_grid` shape (square or rectangular; fallback uses the
  per-axis dot-pitch FFT counts `(cols, rows)`), not the first size that
  pure-decodes. Rejecting an inconsistent pitch keeps screen/moiré photos from
  becoming false positives. If full-frame detection found nothing at all,
  `_dotted_tiles` retries 2x2 crops with local Otsu. Symbol reflectance is
  inverted so `grade.py`'s "dark module = low reflectance" assumption holds.
  The explicit «Восстановить код» path uses `recover_image` (DoG dots + lattice
  fit) and supports rectangular symbols too.
- `core/detect.py` — L-pattern locator (zxing positions + run-based fallback)
  and perspective-warp grid extraction; tries both polarities. `module_px` and
  `module_px_x/y` are in **source image pixels**, not in the 800-px warp frame
  (the warp is an arbitrary square and must not leak into microns/aperture).
  `measure_quiet_zone()` re-warps with a margin and runs once per final symbol
  from `verifier._analyze_one`; `Symbol.quiet_zone` is in modules. For dotted
  symbols it stays `None` and `grade.py` falls back to 1.0.
- `core/nn_locator.py` — optional ResNet18 corner regressor, lazy `torch`
  import; missing torch is silently ignored. Loads model/config via
  `core/nn_config.py` relative to repo root or frozen exe dir. Supports
  in-process torch or a local sidecar process (`.nn-venv` Python + generated
  `.nn-sidecar/nn_sidecar.py`, raw RGB over stdin, 8 corner floats JSON out)
  for the release exe; detects NVIDIA hardware via `nvidia-smi` for setup
  planning. `core/nn_setup.py` implements `--nn-setup` (CPU/CUDA wheel index,
  venv creation, model download from `releases/latest/download/dm_corners.pth`,
  config write); `tools/setup_nn.bat` is the source launcher and
  `tools/setup_nn_release.bat` is the release-side launcher next to the exe.
  Last-resort crop-then-decode; `--nn-status` and `/api/nn/status` expose
  availability/reason/device/setup command.
- `core/recover.py` — damaged/dotted DataMatrix recovery for all 48 ECC200 +
  DMRE versions (`VERSIONS` keyed `(rows, cols)`: region size, EC codewords,
  RS blocks; multi-region placement ported from zxing). Multi-block RS
  deinterleave/correct, `_rs_encode` for synthetic tests, `_rs_decode` supports
  errors+erasures (`ec_used = 2*errors + erasures <= ec_cw`). `decode_grid`
  accepts cells `0/1/2` (light/dark/unknown), tries 8 orientations and rejects
  wrong orientations via `fixed_pattern_score` (>=0.65; prevents rotated grids
  from decoding garbage with many erasures). Unknown cells are erasures, not
  brute-forced bits. Result carries `errors_corrected`, `erasures`, `ec_used`,
  `ec_capacity`, `uec_pct`, `recovery_ok` (production gate
  `RECOVERY_MIN_UEC_PCT=37`, ISO grade C). Uses zxing `version=` templates for
  canonical grids; dotted lattice fit reports `(cols, rows)` separately and
  supports rectangular symbols (12x26/16x36/16x48/etc.).
- `core/grade.py` - parameter grades 0-4, overall = minimum of graded
  (`Param.counted=True`) parameters. ISO parameters counted: decode, symbol
  contrast (`70/55/40/20`), modulation (`50/40/30/20`, min adjacent edge
  contrast / SC), fixed-pattern L/timing, axial non-uniformity, grid
  non-uniformity (timing-boundary deviation from a fitted straight grid), UEC
  (`62/50/37/25`). Diagnostics `counted=False`, shown but excluded from overall
  grade: reflectance margin, illumination MAD, print growth X/Y, quiet zone.
  `grade_symbol(..., expected_grid=dec.barcode_grid)` uses zxing's canonical
  module values to classify light/dark for contrast/modulation; no `SC-20`
  UEC fallback (unknown UEC grades 0). Parameter names are exact Russian
  strings that `problem_regions`, UI and PDF match; renaming silently breaks
  them. Axial non-uniformity compares physical **module pitch** along X/Y, never
  row/column counts. Values use Russian decimal comma; print growth is signed
  (`+2,0 мкм; +2,0%`), quiet zone `2,8 мод.`. `SCALES` holds the **actual**
  4/3/2/1 thresholds; use `tools/evaluate_grades.py` before changing them.
  `verifier.is_good` treats decoded `min_grade > 1.5` as good — Chestny Znak
  threshold, so grade 2,0 passes; never call 2,0 a failure in UI/help/tips.
- `gs1.py` + `gs1_ai_data.py` — full GS1 Application Identifier syntax from
  `ref.gs1.org/ai/GS1_Application_Identifiers.jsonld` (generated static table:
  fixed/variable length, separator flag, regex, check-digit/date components,
  requires/excludes; regenerate data file rather than hand-editing). Parses
  raw bytes or HRI; FNC1/GS separator authoritative; fixed-length fields take
  exact width; warning if a separator-required fixed field is followed without
  FNC1. `validate()` returns Russian warnings: unknown AI, length/format,
  check digits (GTIN/SSCC/GSRN/GDTI/ITIP...), dates/time (`yymmd0`, `yymmdd`,
  `yyyymmdd`, `hhmm`), expiry 15/16/17, missing separator, incompatible and
  required AI combinations. `is_gs1()` is now only a fallback heuristic;
  `verifier` classifies GS1 by leading FNC1 from `core/specials.py` codewords
  or AIM `]d2`, so a plain DataMatrix starting with a valid GTIN stays plain.
  `Element.display_value()` renders dates `ДД.ММ.ГГГГ` (DD=00 -> last day),
  `display_label()` avoids duplicates, `format_gs1_date()` is shared with
  expiry checks.
- `uip.py` — party-accounting (УИП) parser. A УИП is a plain 20–32 digit
  string `GTIN(14) + YYMMDD(6) + batch(≤12)`, so it is **not** AI-formatted
  GS1 (usually `is_gs1` returns False and it stays a plain DataMatrix).
  `parse_uip()` needs digits in the first 20 positions and a real YYMMDD;
  a wrong GTIN mod-10 is a warning, not a rejection; the Natura batch keeps
  its hyphen (`0000-2635798`). `Result.uip` is serialized by `to_dict` and
  shown by the CLI, PDF and web report.
- `crpt.py` — opt-in Chestny Znak mobile API lookup (`lookup`/`parse_response`),
  no deps beyond `urllib`, 10 s timeout, normalized Russian statuses/warnings
  and dates. Product status prefers the common `outerStatus` over the
  category's `detail.status` (which can lag, e.g. `EMITTED` after the code is
  already `INTRODUCED`); `INTRODUCED` is shown as «В обороте». `/api/crpt`
  caches results in `CRPT_CACHE` for 60 s (`CRPT_CACHE_TTL`, max 100 entries,
  oldest evicted). Used by the Web «Товар» tab,
  `/api/crpt` and CLI `--crpt`; see the dedicated section below for the
  no-auto-call policy.
- Copy paths preserve the GS separator `\x1d` (only FS `\x1c`/RS `\x1e` are
  stripped): `plain_content()` feeds `content_raw`/`content_plain`. Don't
  strip `\x1d` — it is required to re-parse variable-length AIs.
- `core/specials.py` reads the corrected ECC200 data codewords to distinguish
  an FNC1 function codeword (232) from a literal ASCII GS (codeword 30) in the
  middle of a symbol: zxing-cpp normalises both to `\x1d` in `Barcode.bytes`.
  `Result.content_specials = {leading: 'FNC1'|None, separators: ['FNC1'|'GS']}`
  feeds `to_dict()` so the UI renders the real special character. Use zxing's
  `Barcode.to_image(scale=1)` grid (`DecodeResult.barcode_grid`), which
  preserves the original codewords — never re-encode from text/bytes to
  recover the distinction. Fallback is `sym.grid` + scaled-quad retries.
- `webapp.py` + `webui/` — Flask/waitress. **The server keeps no history or
  uploaded images** (so no auth is needed): REST is `/api/analyze` (returns
  `{image, results:[...]}`, one `result_id` per code; with no code it still
  returns `image` plus `error`), `/api/pdf` (multipart image + `um_per_px` +
  `result_index`/`code` + optional `crpt` JSON → re-runs `analyze_all` and
  builds the report), `/api/history.pdf` (POST `{items:[row,...]}` from the
  client, max 500 rows), `/api/crpt` (opt-in product lookup by `code`, 200
  with normalized data, 400/404/502 on error; normalized result cached in
  `CRPT_CACHE` for 60 s, max 100 entries), `/api/version`. Removed on
  purpose: `/api/history*`,
  `/api/result/<id>`, `/api/reanalyze`; `GET /api/nn/status` reports the optional
  neural locator status (no torch download/install over HTTP).
  `/api/analyze` accepts an optional `um_per_px` form field (comma or dot,
  must be > 0; invalid values return 400) and stores calibration fields in the
  payload; the calibration input is persisted in `localStorage`.
  `/api/analyze_stream` is the web-UI variant: same validation, NDJSON stream
  of `{type:"stage", stage, label, detail, fraction, eta, elapsed_ms}` lines
  followed by `{type:"result", payload}` (or `{type:"error"}`); the worker
  thread holds the image only in memory for that request (no history),
  `ANALYZE_LOCK` is still honoured and emits a `queue` stage if busy.
  `/api/analyze` remains plain JSON for automation/tests. `/api/recover`
  accepts multipart `image` (optional `size` as integer or `12x26`,
  `x/y/w/h`) for automatic dotted recovery, or JSON `{size, cells}` to
  re-check an edited `0/1/2` matrix; it returns `{ok, size, rows, cols, cells,
  content, content_raw, errors_corrected, erasures, ec_used, ec_capacity,
  uec_pct, recovery_ok, ...}` (raw/data codewords stripped by
  `_recover_payload`).
  `analyze_all` runs under `ANALYZE_LOCK` (one at a time). The UI has a HRI copy button and
  chips built with `textContent` (never innerHTML for barcode data). Upload cap
  is 25 MB (`MAX_CONTENT_LENGTH`); a 413
  returns JSON. PDFs go to `PDF_DIR` (a temp dir), never `webui/`.
  `@app.after_request` sets `Cache-Control: no-store`. Default listen is
  `127.0.0.1:8010` (8000 is often taken by Apache on the owner's machine).
- `webui/` — responsive dashboard: dark scene matte with camera preview,
  health card with measurement rows, and tabs `Данные / Товар / Дефекты /
  Отчёт`; history strip with time. Keep JS IDs stable or update `app.js`
  selectors together. Camera is open-then-capture (first click previews,
  second captures); tabs are wired by `data-tab`. Scene navigation: drag to
  pan, wheel to zoom at the cursor, Reset view, and fullscreen on the `.scene`
  card (`state.panX/panY` drive both drawImage and the overlay mapping).
  `analyze` POSTs to `api/analyze_stream`: XHR upload progress maps to 0–20%,
  then `xhr.onprogress` parses NDJSON lines, renders the real stage list
  (completed durations, active stage elapsed, `eta` hint), and handles the
  final `result` payload or a plain JSON error; there is no indeterminate
  progress bar. `PROCESS_TIPS` is a list of `{kind, label, text}` entries (`site`/`cz`/`fact`)
  rotated every 5 s with a colored badge — site capabilities, Честный Знак
  info and DataMatrix facts; the drop zone also shows four `dropfeats`
  capability chips. The Товар tab has a `<details>`
  help block. There is no server-side stage stream. History lives in the
  browser: IndexedDB `dm_verifier` / store `history`, up to 50 entries
  `{id, ts, thumb, payload, image (Blob), um, crpt, result_index, file_name}`;
  CSV/TXT are built in JS, history PDF posts those rows to `/api/history.pdf`.
  `state.lastFile`/`lastFileName` keep the current Blob so `/api/pdf` and
  re-analysis (including calibration changes, which just call `analyze` again
  with `replaceId`) work without server state. The `uiptoggle` checkbox
  («Партионный учёт», persisted as `dm_uip_mode`) renders `data.uip` in
  `#uipinfo`: three coloured blocks and coloured spans in `#contentdisplay`
  (GTIN `#6495ED`, date `#FABB1C`, party `#E06C9F`, the hues of the
  party-management project); with the toggle on and no match it shows a
  format hint instead. Key-parameter bars show ISO graded parameters
  (contrast, modulation, grid non-uniformity, UEC), are colour-coded (3–4
  green, 2 yellow/«допустимо», 0–1 red, no data grey) and carry a legend.
  UI/JavaScript filters `p.counted !== false` for worst-reason and defects;
  diagnostic parameters remain in the report as «Справочно». On wide screens
  the page is `100vh` with no body scroll; the health/diag cards scroll
  internally. At <=1400px it becomes a single scrolling column on purpose;
  the dialog uses `result.module_px_x`. The «🩹 Восстановить код» button opens
  `#recoverdialog`: it posts the current `state.lastFile` to `/api/recover`,
  renders the returned grid as clickable `.reccell` (dark/light/unknown,
  columns from `cells[0].length` so rectangular grids work), re-checks edits
  as JSON, shows UEC/erasure status and warns «ниже порога 37%» when
  `recovery_ok` is false, and offers copy raw/HRI. Editing a cell invalidates
  the displayed result; `recoverState` resets when a different file is loaded.
- `report.py` — `build_pdf` is used by the web service; it prints calibration
  (red warning + disclaimer), separates «Чтение: OK» from the quality verdict,
  adds the `Шкала 4/3/2/1` column, marks non-ISO diagnostic rows «Справочно»,
  wraps every parameter-table cell in `Paragraph` (long Russian names like
  «Последовательность тактовых модулей» must not overlap the value column),
  shows `res.symbology`, renders the GS1 table as
  AI/element/display value/description, adds a «Партионный учёт (УИП)»
  line when `res.uip` exists, optionally adds a «Сведения о товаре
  (Честный знак)» table when `crpt_info` is passed, and `build_history_pdf`
  builds the history export with read/GS1/quality columns.

## Versioning

`VERSION` in `version.py` (currently `1.0.75`) appears in the web header, CLI
`--version`, and PDF footer. Rules: bump **patch** after every `AGENTS.md`
edit, **minor** after a session with >30 user requests, **major** after >300.
`version.py` must be bumped alongside.

## Build and release

`build.spec` + `build.ps1` produce a single-file
`dist/DataMatrixVerifier.exe` (CLI/web in one). The spec bundles `webui/` and
`favicon.ico`, excludes torch/tkinter; `build/` and `dist/` are gitignored.
Releases are published with `gh release create v<version>` attaching the exe;
the tag must match `version.py`. Also attach `models/dm_corners.pth` (release
asset used by `--nn-setup` on user machines) and
`tools/setup_nn_release.bat` (rename to `NN-Setup.bat` next to exe). Docker
builds the web service only.
`deploy/docker-compose.yml` runs the server container `datamatrix-datamatrix-1`
(service `datamatrix`) from image `datamatrix-verifier:latest`, joined to the
external Caddy network `${WEB_NETWORK:-deploy_default}` and exposing port 8501
internally; Caddy proxies to `datamatrix:8501`. On the server the repo lives in
`/opt/datamatrix` and is bind-mounted as `..:/app:ro`, so a container recreate
picks up code without a rebuild (rebuild only when `requirements*.txt`,
`Dockerfile` or `.dockerignore` change). The Dockerfile installs
`fonts-dejavu-core` so Cyrillic PDF reports work on Linux (Windows fonts are
tried first).

Server deployment is automated by `.github/workflows/deploy.yml`: after `CI`
succeeds on `master` (or via manual `workflow_dispatch`) it SSHes to
`PUBLIC_HOST`, requires a clean tree, fast-forwards `/opt/datamatrix` to
`origin/master`, recreates/rebuilds the container, waits for `healthy`,
compares `https://etiketron.ru/api/version` with `version.py` and rolls back on
failure. Repo secrets: `DEPLOY_SSH_KEY_B64`, `PUBLIC_HOST`, optional
`DEPLOY_USER` (default `root`). See `deploy/README.md` for manual commands.

## Known gaps

- **Grade determination is the main remaining item.** `core/grade.py` is not
  calibrated to the Axicon reference; local `G0..G4` filename labels are the
  owner's reference grades, and our class often differs. Until a labeled
  calibration set exists, do not claim grade accuracy.
- No rule yet forces a read to be an error for very poor codes; e.g. local
  `samples/G_ERROR_9` still decodes here as class 0.
- Local samples `G0_5`, `G1_1`, `G1_2`, `G_ERROR_1`, `G_ERROR_3` and
  `samples/new_codes/G_ERROR_10` decode via no path (only `G_ERROR_3` reaches
  zxing, with a ChecksumError).
- Web history is browser-only (IndexedDB), so clearing site data loses it;
  `--web` has no auth (localhost by default) and stores nothing about uploads.

## Gotchas

- waitress has NO auto-reload: after editing `.py` or `webui/`, the old process
  keeps serving old code. A leftover server (possibly from another session) can
  sit on port 8010 and report a stale `/api/version`; check
  `Get-NetTCPConnection -LocalPort 8010` before debugging "changes don't apply".
- `cv2.imread` fails on Cyrillic paths; the CLI uses
  `verifier.imread_unicode` (`np.fromfile` + `imdecode`). Uploads are fine.
- Dotted/inverted decode runs only after normal decode fails, costs ~1 s per
  code (more when tiles run), and grades coarsely; product packs / dark
  backgrounds / strong perspective may still fail.

## Chestny Znak (ЧЗ) — opt-in product lookup

The app **never calls ЧЗ automatically**. Only an explicit action (Web button
«Проверить в ЧЗ» or CLI `--crpt`) calls the undocumented public mobile endpoint:

```
POST https://mobile.api.crpt.ru/mobile/check
{"code": "<raw marking code>", "codeType": "datamatrix"}
```

The request mimics the iOS app headers (`User-Agent`/`client`); plain GET is
often rejected with 403. No token/auth is used. The endpoint may be geo-blocked
outside RU or change without notice; `crpt.py` raises `CrptError`, the UI shows
the message and the app keeps working offline. Never request on startup or
analysis, never log codes, and never send codes automatically. True API token
endpoints (`/cises/info`, `/product/info`, …) remain out of scope.

`crpt.parse_response()` normalizes `codeFounded`/`checkResult`/`status`/
`warning`, nested `<category>Data`, `catalogData` and dates; `lookup()` does the
network call. `raw` stays server-side and is stripped from the Web API,
CLI JSON and PDF. Web caches results in memory.

# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [3.0.0] — Deep Upgrade (engine + API + Upload Lab v3)

### Added
- **Tunable Upload Lab v3**: detector settings (box/annulus, `z` sensitivity, min size, scales 1–8), persisted in
  `localStorage`; multi-file queue; zoom lightbox for overlay/strip; Copy JSON / Download JSON; searchable & sortable
  "My Uploads" vault (`GET /api/uploads?q=&sort=newest|oldest|score|candidates|name`); params + `elapsed_ms` stored per upload.
- **Published-data fallback**: on a fresh clone the API now serves the grouped dataset shipped in `site/results/`
  (2966 adjudicated → 2417 grouped anomalies, 962 leads) instead of returning zeros; local `data/anomalies` still wins.
- **Read-through caches** keyed by file mtime/size (`/api/stats` warm ≈ 12 ms, `/api/features` ≈ 16 ms,
  `/api/intelligence/query` ≈ 22 ms) + GZip responses.
- **`/api/features` filters**: comma-separated `verdict`, `band`, `polarity`, `min_score`, `max_score`, `min_contrast`,
  sort by `score|contrast|area|w`.
- **Detector API params** on `POST /api/analyze`: `z`, `method`, `scales`, `min_size`, `rin`, `rout` (validated, 400 on bad input).
- **Intelligence v2**: normalized accessors for flat + grouped shapes, real negation (`no artifacts`, `craters not on mars`),
  `top N` limits, `highest/lowest score|contrast`, `largest/smallest`, criteria explanation, `matched_total`/`took_ms`.
- `component_stats` vectorized detector statistics (3.2× faster on a 2200×1600 frame, parity-tested).
- `tests/test_intelligence.py`, `tests/test_upgrade_v3.py`; `docs/UPGRADE_V3.md`.

### Fixed
- `generate_insights` crashed (`TypeError`) whenever a feature had ≥2 bands.
- Score/contrast/area/band filters in `pipeline/intelligence.py` silently failed on flat CSV rows or grouped features.
- `llm_analyze_feature` crashed with `AI_LLM_ENDPOINT=None` when only `AI_LLM_KEY` was set.
- `common.audit` failed for bare filenames; `common.contain_path` returned False for every in-root path on Windows
  and raised on other drives; atomic writes collided between threads; image handles were left open.
- `analyze.measure` / `analyze_candidate` / `enhance_variants` / `contrast_stability` / `grid_energy` edge cases
  (empty boxes, constant crops, oversized windows, NaN) no longer crash or divide by zero.
- `detect.analyze_array` clamps boxes to image bounds on tiny frames, validates input shape/method.
- `launcher.py` reuses an already-running facility (or explains a busy port) instead of failing with an address-in-use traceback.
- PyInstaller specs bundle `app/local_ui`.

## [UNRELEASED] — Local Upload Lab

### Added
- **Upload Lab** on the locally served dossier (`app/launcher.py` / `app/server.py`): drag-drop, click-to-browse or paste
  (Ctrl+V) your own PNG/JPG/WebP/TIFF/BMP/GIF and run the real `detect → analyze` pipeline in-process. Results show the
  marked detection overlay, top-candidate enhancement strip, scores, verdicts and artifact flags
  (assets in `app/local_ui/`, injected only when served locally — the static GitHub Pages copy is unchanged).
- **Local upload vault** (`data/uploads/<id>/`): every analysed upload is saved with its original, `marked.png`,
  `strip.jpg` and `analysis.json`, and listed in a "My Uploads" history panel that can reopen or delete entries.
- **Upload API**: `POST /api/analyze` now persists the upload and returns `saved` URLs + image dimensions;
  `GET /api/uploads`, `GET /api/uploads/{id}` and `DELETE /api/uploads/{id}` manage the vault. `/api/analyze` now returns
  a marked preview even when zero candidates are found and validates images with a 400 instead of a 500.
- `tests/test_server_uploads.py` covering dossier injection, upload persistence, vault API, validation and traversal guards.

### Fixed
- `python app/server.py` / `python -m app.server` now actually start the server (`__main__` entry with `--host/--port`).
- stdlib fallback server: upload vault routes, DELETE support, MIME types for css/js/images (were `application/octet-stream`),
  path containment checks, threaded handling.
- `data/uploads/` added to `.gitignore`.

## [UNRELEASED] — v2.0 Upgrade

### Added
- **AI Intelligence Layer** (`pipeline/intelligence.py`)
  - Natural language query engine — ask "bright features on Mars" or "high contrast craters" and get filtered results with criteria breakdown
  - Smart anomaly categorization (crater, boulder, albedo, linear, artifact, irregular) based on flags, aspect ratio, compactness
  - AI-generated plain-language summaries of anomaly datasets
  - Actionable insights engine (top leads, cross-band patterns, artifact rates, rare types)
  - Vision LLM integration for per-anomaly reasoning (uses existing OpenRouter config from pipeline.json)
  - Full query pipeline: parse → filter → categorize → summarize → insight
- **Enhanced Showcase Gallery v2** (`showcase/template.html`)
  - Masonry grid layout with responsive breakpoints
  - Interactive lightbox viewer with keyboard navigation (←/→/Esc) and info panel
  - AI Query Engine widget with real-time API integration
  - Smart insights cards with priority indicators
  - Category filter bar with live counts
  - Glassmorphism design with backdrop blur effects
  - Animated transitions, hover effects, gradient accents
  - Scroll-triggered visibility and smooth page transitions
  - Enhanced card metadata with category tags, band strip colors
  - Touch-friendly responsive design (3→2→1 column breakpoints)
- **New API Endpoints** in `app/server.py`:
  - `GET /api/intelligence/query?q=...` — natural language query → features + summary + insights
  - `GET /api/intelligence/summary` — AI-generated dataset summary
  - `GET /api/intelligence/insights` — smart actionable insights
  - `POST /api/intelligence/analyze` — vision LLM analysis per feature
  - `GET /api/intelligence/status` — AI feature availability check
- **Keyboard shortcuts**: `/` to focus search, `Esc` to close lightbox, `←/→` to navigate
- ARIA labels for accessibility
- `UPGRADE.md` — full upgrade plan and implementation roadmap

### Changed
- `scripts/build_showcase.py` — now loads template from `showcase/template.html` (external) with inline fallback
- Enhanced dark sci-fi theme across gallery with CSS variables, transitions, glow effects

### Fixed
- None

### Removed
- None

---

## [1.4.50] - 2026-08-26

### Fixed
- **32 ruff lint errors** across scripts/ and tests/ (E702, E731, E402, F811, F841)
- **Dead dependency cleanup** — removed unused `requests`, moved `playwright` to optional
- **Doc drift** — corrected Python version (3.9→3.10), test counts (69→88), removed nonexistent extras references
- **CI hardening** — removed `|| true` from ruff check, added Python 3.13 to matrix

## [1.0.95] - 2026-08-25

### Added
- **Text overlay detection** module (`pipeline/overlay.py`)
- **Border exclusion** — `--border-frac` flag in detect.py
- **Edge contrast floor** — `EDGE_CONTRAST_FLOOR=5.0` in analyze.py
- **8 new unit tests** for overlay detection and border exclusion
- **Pipeline orchestrator** with `--from X --to Y` step-level control

### Fixed
- **Bounding box scaling** in `make_strip()`
- **Version mismatch** — app package version aligned with pyproject.toml

### Changed
- Detection pipeline now uses multi-pass scoring with overlay filtering

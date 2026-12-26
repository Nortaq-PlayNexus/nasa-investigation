# v3.0 Upgrade — "Deep Upgrade" pass

A full-program hardening and feature pass over the local facility: analysis engine, HTTP API,
AI intelligence layer, Upload Lab UI, launcher and packaging. Everything below is verified by
the test suite (`python -m pytest tests -q` → **203 passed, 35 subtests**) and browser checks.

## 1. Analysis engine

### `pipeline/detect.py`
| Function | Upgrade |
|---|---|
| `component_stats` (new) | Vectorized per-component statistics (`bincount` + `minimum.at`/`maximum.at`) replacing per-component fancy indexing. **3.2× faster** on a 2200×1600 frame with 3149 components, bit-parity verified. |
| `analyze_array` | Uses `component_stats`; validates 2-D input + method name, tolerates empty arrays, ignores non-positive scales, and clamps boxes to the image bounds on tiny frames (no out-of-bounds boxes). |
| `local_contrast_field` / `box_blur` / `dedupe` | Unchanged semantics, covered by existing + new tests. |
| `mask_components` | Pure-python fallback retained; scipy path unchanged. |

### `pipeline/analyze.py`
| Function | Upgrade |
|---|---|
| `measure` | Clamps the box to the crop, guards empty foreground/background (returns zeroed features instead of NaN/crash), float64 accumulation for stable means/stds. |
| `analyze_candidate` | Rejects empty images/boxes with clear `ValueError`, clamps crops to the image, clips values before uint8 conversion, handles 1-px boxes safely. |
| `enhance_variants` | Guards empty / non-2-D / constant / NaN crops (`hi - lo < 1` handled before division). |
| `grid_energy` | NaN-safe, exception-safe (returns 0.0 instead of failing a candidate). |
| `contrast_stability` | Window sizes are clamped to the crop (tiny crops no longer produce negative slice indices). |

### `pipeline/common.py`
| Function | Upgrade |
|---|---|
| `audit` | Works with bare filenames (`audit("audit.jsonl")` no longer fails on `makedirs("")`). |
| `atomic_text_write`, `atomic_csv_write` | Unique temp sibling per process **and thread** (`_tmp_sibling`) so concurrent writers cannot collide. |
| `load_gray`, `load_image` | Images are opened with context managers (Windows file locks released immediately). |
| `contain_path` | Fixed Windows case-sensitivity bug (`normcase` on both sides) and returns `False` for different drives instead of raising `ValueError`. |

## 2. AI intelligence layer — `pipeline/intelligence.py` (rewritten)

| Function | Upgrade |
|---|---|
| `feature_score/contrast/area/verdicts/bands/flags/body` (new) | Normalization layer that works on **both** flat pipeline CSV rows (`score`, `contrast`, `verdict`) and grouped API features (`max_score`, `max_contrast`, `verdicts`, `bands`, `variants`). Previously score/area/band filters silently failed on one of the two shapes. |
| `parse_natural_query` | Word-boundary keyword matching with plural tolerance (no more `"bw"` in `"brown"`-style false hits), real negation (`no artifacts`, `craters not on mars`, `dark not artifact` → `not_*` criteria), `top N`/`show N` limits, `highest/lowest score|contrast`, `largest/smallest` sort intents, tighter range/comparison merging. |
| `apply_filters` | Uses normalized accessors; supports `not_*` exclusions, `has_flag`, category via `categorize`, score/contrast/area on either shape. |
| `sort_features`, `explain_criteria` (new) | Deterministic sorting (`score|contrast|area` + `_asc`) and a human-readable criteria explanation returned to the UI. |
| `categorize` | Considers the maximum aspect/compactness across member variants, artifact flags (`streak`, `compression`, `column_smear`, …) and deterministic tie-breaking. |
| `generate_summary` | Works on both shapes; adds score range/mean, artifact-flag count, body distribution, pipeline stats, rich top-3. |
| `generate_insights` | **Fixed crash** (`TypeError` when any feature had ≥2 bands — `len(set(list) for …)`); adds flag coverage insight, correct priority sort, body concentration. |
| `llm_analyze_feature` / `_llm_config` | Fixed `AI_LLM_ENDPOINT=None` crash when only `AI_LLM_KEY` was set; env → `config/pipeline.json` → defaults; returns `model`, `elapsed_ms`, structured `error`. |
| `enrich_features` | No longer mutates shared/cached feature lists (returns shallow copies). |
| `query_features` | Adds `matched_total`, `returned` handling, `explanation`, `took_ms`; respects `limit` and `sort`. |

## 3. Local server — `app/server.py`

| Area | Upgrade |
|---|---|
| Data fallback | A fresh clone has no gitignored `data/anomalies`, so every API used to return zeros. `_resolve_data_path` now falls back to the published `site/results/*.csv`: `/api/stats` → 2966 adjudicated / 962 leads / 2417 grouped anomalies, `/api/features`, `/api/intelligence/*` all work out of the box (`data_source: "published"`), local pipeline output still takes priority when present. |
| Caching | `_safe_read_csv` + `_cached_grouped` read-through caches keyed by `(path, mtime_ns, size)` with lock; warm `/api/stats` ≈ 12 ms, `/api/features` ≈ 16 ms, `/api/intelligence/query` ≈ 22 ms. |
| `_group_features` | Faster, readable union-find; carries `path`, `aspect`, `compactness`, `persistence`, `edge_sharpness`, `fdr_q`, `size_m`, solar geometry and member metrics so AI categorization and the API have full context. |
| `GET /api/features` | New filters: comma-separated `verdict`, `band`, `polarity`, `min_score`, `max_score`, `min_contrast`; sort by `score|contrast|area|w`; validated `limit`/`offset`; flat mode no longer mutates the cached rows. |
| `GET /api/intelligence/*` | Now run on the grouped dataset (2417 anomalies, 412 confirmed leads); `/query` returns `explanation`, `matched_total`, `returned`, `took_ms`, `data_source`; `/summary` and `/insights` use grouped + copy-on-enrich features (no crashes); `/status` reports categories and model. |
| `POST /api/analyze` | New tunable detector form/query params: `z` (1.5–6.0), `method` (`box|annulus`), `scales` (`1,2,4,8`), `min_size` (4–400), `rin`, `rout`; validated by `parse_analysis_params` (400 on bad input, never 500); returns `params` + `elapsed_ms`; persists them with the upload. |
| Upload vault | Thread-safe `save_upload`/`delete_upload` (`_UPLOAD_LOCK`), atomic `analysis.json` written last (a temp file never masquerades as complete), optional `q` search + `sort` (`newest|oldest|score|candidates|name`) on `GET /api/uploads`, params/elapsed stored per record. |
| `GET /api/health` | Returns version, data source, feature count, upload count, cache stats. |
| Compression | `GZipMiddleware` (≥1 KB) — `/api/features` responses drop to ~15% size on the wire. |
| `render_index_html` | Resolves `local_ui` in dev and frozen layouts (`_local_ui_dir`). |
| stdlib fallback | Raw-bytes analyze honours detector query params; `/api/uploads` supports `q`/`sort`; MIME types; path containment; threaded server. |

## 4. Upload Lab UI — `app/local_ui/` (v3)

- **Detector settings panel**: method (box blur / annulus ring), sensitivity `z` slider (1.5–6.0), min size (4–200 px), scale checkboxes (1× 2× 4× 8×), persisted in `localStorage`, reset-defaults button.
- **Multi-file queue**: drop/browse several images at once; sequential analysis with live "analyzing X · N more queued".
- **Richer results**: parameter + elapsed-time chips, click-to-zoom lightbox for overlay and strip, `Download JSON`, `Copy JSON` (clipboard with fallback), `Strip`/`Original`/`Open marked PNG`, per-candidate metrics incl. fill and box, actionable empty-state hint when nothing crosses threshold.
- **Searchable My Uploads**: live filename/metadata filter, sort selector (newest/oldest/score/candidates/name), detector + evidence-class pills, reopen/delete.
- Preserves the dossier's explorer/dossier behaviour (all classes scoped `#upload` / `up-*`).

## 5. Launcher, packaging, metadata

- `app/launcher.py`: friendly port handling (`_probe_server`): if the facility is already running it reuses it and opens the browser instead of crashing; if another program owns the port it says so and suggests `--port N`; banner shows version and upload/API URLs.
- `app/server.py`: real `__main__` entry (`--host`, `--port`, `--reload`), version 3.0.0.
- `app/__init__.py`, `pyproject.toml`: version 3.0.0.
- `packaging/nasa-fullstack.spec`, `nasa-fullstack-onefile.spec`: bundle `app/local_ui` as `local_ui`.

## 6. Tests added

- `tests/test_intelligence.py` (10 tests): normalization, keyword boundaries/plurals, negation/ranges/comparisons/sort/limit, filters on both shapes, summary, multi-band insight regression, categorization, offline LLM helpers.
- `tests/test_upgrade_v3.py` (13 tests): vectorized stats parity, detector validation/bounds, audit/cwd, threaded atomic writes, `contain_path`, analyze edge cases, published-data fallback + cache invalidation, feature filters/pagination, intelligence API, param validation, analyze endpoint params, upload vault search/sort, repo dataset availability.
- Existing 180 tests + 7 upload tests still pass (203 total, 35 subtests).

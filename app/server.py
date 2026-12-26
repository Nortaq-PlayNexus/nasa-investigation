"""Full-stack HTTP API + static server for NASA Investigation.

Serves:
 - Frontend at /  (app/static/index.html) and /showcase (showcase/index.html)
 - REST API at /api/*  (health, stats, features, analyze, pipeline)
 - Static data mounts at /data/* and /showcase/img/*

Designed to run both as:
   python app/server.py
   python -m app.server
   nasa-fullstack.exe  (PyInstaller frozen, sys._MEIPASS)

No external deps required for fallback; prefers FastAPI+uvicorn when available,
otherwise falls back to stdlib http.server for single-file EXE portability.
"""

import base64
import csv
import hashlib
import io
import json
import os
import re
import sys
import threading
import time
import traceback
import urllib.parse
from pathlib import Path

# ---------------------------------------------------------------------------
# Project root resolution (dev vs PyInstaller frozen)
# ---------------------------------------------------------------------------

def get_project_root() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        # PyInstaller bundle: data is extracted to _MEIPASS, but writable data
        # stays next to the exe. Prefer exe-dir for data/config.
        exe_dir = Path(sys.executable).resolve().parent
        # If exe_dir contains data/, use it; otherwise use _MEIPASS for bundled template
        if (exe_dir / "config" / "pipeline.json").exists() or (exe_dir / "data").exists():
            return exe_dir
        return Path(sys._MEIPASS)  # type: ignore
    # dev: app/server.py -> project root is parent of app/
    return Path(__file__).resolve().parents[1]


ROOT = get_project_root()
PIPELINE_DIR = ROOT / "pipeline"
SCRIPTS_DIR = ROOT / "scripts"
APP_VERSION = "3.0.0"

# Local Upload Lab: UI assets injected into the dossier when served by this server.
LOCAL_UI_DIR = Path(__file__).resolve().parent / "local_ui"


def _local_ui_dir():
    """Locate app/local_ui in dev and frozen (PyInstaller) layouts."""
    cands = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        cands.append(Path(sys._MEIPASS) / "local_ui")
    cands.append(Path(__file__).resolve().parent / "local_ui")
    cands.append(ROOT / "app" / "local_ui")
    for c in cands:
        if c.is_dir():
            return c
    return None


# Saved user uploads (original + marked PNG + enhancement strip + analysis.json per id).
UPLOADS_DIR = ROOT / "data" / "uploads"
MAX_UPLOAD_BYTES = 30 * 1024 * 1024
_UPLOAD_ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,80}$")
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp", ".gif"}

# Thread-safety + read-through caches (invalidated automatically by file mtime/size).
_CACHE_LOCK = threading.RLock()
_UPLOAD_LOCK = threading.Lock()
_CSV_CACHE: dict[str, tuple[tuple, list[dict]]] = {}
_GROUP_CACHE: dict[str, tuple[tuple, list[dict]]] = {}

# Make pipeline imports work regardless of frozen/dev
for p in (str(ROOT), str(PIPELINE_DIR), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

# ---------------------------------------------------------------------------
# Helpers: safe reads with graceful empty fallbacks + caching
# ---------------------------------------------------------------------------

def _file_sig(path: Path) -> tuple:
    """Cache signature for a file: (absolute path, mtime_ns, size)."""
    try:
        st = Path(path).stat()
        return (str(Path(path).resolve()), int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (str(path), 0, 0)


def _safe_read_jsonl(path: Path, limit: int = 500) -> list[dict]:
    if not path.exists():
        return []
    out = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                continue
            if len(out) >= limit:
                break
    except Exception:
        pass
    return out


def _safe_read_csv(path: Path, limit: int | None = None) -> list[dict]:
    """Read a CSV (cached by mtime/size when no row limit is requested).

    Cached row lists are shared: callers must treat them as read-only.
    """
    path = Path(path)
    if not path.exists():
        return []
    key = str(path.resolve())
    sig = _file_sig(path)
    if limit is None:
        with _CACHE_LOCK:
            hit = _CSV_CACHE.get(key)
            if hit and hit[0] == sig:
                return hit[1]
    try:
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except Exception:
        return []
    if limit is not None:
        return rows[:limit]
    with _CACHE_LOCK:
        _CSV_CACHE[key] = (sig, rows)
    return rows


def _resolve_data_path(rel: str, published_name: str | None = None) -> Path:
    """Prefer local pipeline output under data/, else fall back to the published site/results copy.

    A fresh clone has no gitignored data/anomalies outputs; the dossier ships the
    adjudicated results in site/results/, so the APIs stay useful out of the box.
    """
    local = ROOT / "data" / rel
    if local.exists():
        return local
    pub = ROOT / "site" / "results" / (published_name or Path(rel).name)
    return pub if pub.exists() else local


def _leads_path() -> Path:
    return _resolve_data_path("anomalies/conclusions/leads.csv", "leads.csv")


def _adjudicated_path() -> Path:
    return _resolve_data_path("anomalies/conclusions/adjudicated.csv", "adjudicated.csv")


def _is_using_published_data() -> bool:
    return not (ROOT / "data" / "anomalies" / "conclusions" / "leads.csv").exists() and _leads_path().exists()


def _data_source() -> str:
    if (ROOT / "data" / "anomalies" / "conclusions" / "leads.csv").exists() or \
       (ROOT / "data" / "anomalies" / "conclusions" / "adjudicated.csv").exists():
        return "local"
    return "published" if _leads_path().exists() or _adjudicated_path().exists() else "none"


def _cached_grouped(rows_path: Path, cache_key: str) -> list[dict]:
    """Grouped features for a CSV, cached until the file's mtime/size changes."""
    sig = _file_sig(rows_path)
    with _CACHE_LOCK:
        hit = _GROUP_CACHE.get(cache_key)
        if hit and hit[0] == sig:
            return hit[1]
    rows = _safe_read_csv(rows_path)
    feats = _group_features(rows) if rows else []
    with _CACHE_LOCK:
        _GROUP_CACHE[cache_key] = (sig, feats)
    return feats


def _grouped_leads() -> list[dict]:
    return _cached_grouped(_leads_path(), "leads")


def _grouped_adjudicated() -> list[dict]:
    return _cached_grouped(_adjudicated_path(), "adjudicated")


def _intelligence_features() -> list[dict]:
    """Grouped features for the intelligence layer (full adjudicated set, leads fallback)."""
    feats = _grouped_adjudicated()
    return feats if feats else _grouped_leads()


def _upload_count() -> int:
    try:
        if not UPLOADS_DIR.is_dir():
            return 0
        return sum(1 for d in UPLOADS_DIR.iterdir() if d.is_dir() and _safe_upload_id(d.name) and (d / "analysis.json").is_file())
    except Exception:
        return 0


def _num(v, default=0.0):
    try:
        return float(v or default)
    except Exception:
        return default

def _band_of(image: str) -> str:
    import re
    m = re.search(r"_(MIRB|MRGB|RED)\.", image or "")
    return m.group(1) if m else ""

def _base_of(image: str) -> str:
    import re
    return re.sub(r"_(MIRB|MRGB|RED)\.(browse|abrowse|thumb)_enh\.png$", "", image or "") or (image or "").split(".")[0]


# ---------------------------------------------------------------------------
# Local upload vault: data/uploads/<id>/ (original + marked.png + strip.jpg + analysis.json)
# ---------------------------------------------------------------------------

def _safe_upload_id(uid: str) -> bool:
    return bool(uid and _UPLOAD_ID_RE.match(str(uid)))


def _clean_upload_name(filename: str | None) -> str:
    name = Path(str(filename or "upload.png").replace("\\", "/")).name.strip()
    name = "".join(ch for ch in name if ch.isprintable() and ch not in '<>:"|?*')
    return (name or "upload.png")[:160]


def _upload_urls(record: dict) -> dict:
    """Add browser-facing URLs (served by the /uploads static mount) to an upload record."""
    rec = dict(record)
    uid = rec.get("id", "")
    def _u(fname):
        return f"/uploads/{uid}/{fname}" if (uid and fname) else None
    rec["original_url"] = _u(rec.get("original_file"))
    rec["marked_url"] = _u(rec.get("marked_file"))
    rec["strip_url"] = _u(rec.get("strip_file"))
    return rec


def save_upload(image_bytes: bytes, filename: str, result: dict) -> dict:
    """Persist an analysed upload (original + marked/strip images + analysis JSON) under data/uploads/<id>/."""
    digest = hashlib.sha256(image_bytes).hexdigest()
    safe_name = _clean_upload_name(filename)
    ext = Path(safe_name).suffix.lower()
    if ext not in _IMAGE_EXTS:
        ext = ".png"
    with _UPLOAD_LOCK:
        UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        base_id = f"{stamp}-{digest[:6]}"
        uid, n = base_id, 1
        while (UPLOADS_DIR / uid).exists():
            n += 1
            uid = f"{base_id}-{n}"
        d = UPLOADS_DIR / uid
        d.mkdir(parents=True, exist_ok=False)

    original_file = f"original{ext}"
    marked_file = None
    strip_file = None
    if result.get("marked_b64"):
        (d / "marked.png").write_bytes(base64.b64decode(result["marked_b64"]))
        marked_file = "marked.png"
    if result.get("strip_b64"):
        (d / "strip.jpg").write_bytes(base64.b64decode(result["strip_b64"]))
        strip_file = "strip.jpg"
    (d / original_file).write_bytes(image_bytes)

    top = result.get("top") or []
    record = {
        "id": uid,
        "filename": safe_name,
        "uploaded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "size_bytes": len(image_bytes),
        "sha256": digest,
        "width": result.get("width"),
        "height": result.get("height"),
        "candidates": result.get("candidates", 0),
        "top_score": top[0].get("score") if top else None,
        "top_cls": top[0].get("cls") if top else None,
        "top_verdict": top[0].get("verdict") if top else None,
        "message": result.get("message"),
        "params": result.get("params") or {},
        "elapsed_ms": result.get("elapsed_ms"),
        "original_file": original_file,
        "marked_file": marked_file,
        "strip_file": strip_file,
    }
    slim = {k: result.get(k) for k in
            ("candidates", "top", "all_boxes", "message", "width", "height", "params", "elapsed_ms")}
    try:
        # Write analysis.json last (it marks a complete upload directory) and atomically.
        tmp = d / "analysis.json.tmp"
        tmp.write_text(json.dumps({"upload": record, "result": slim}, ensure_ascii=False, default=str),
                       encoding="utf-8")
        os.replace(tmp, d / "analysis.json")
    except Exception:
        traceback.print_exc()
    return _upload_urls(record)


def _read_upload_dir(d: Path) -> dict | None:
    f = d / "analysis.json"
    if not f.is_file():
        return None
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or "upload" not in data:
        return None
    return data


_UPLOAD_SORTS = ("newest", "oldest", "score", "candidates", "name")


def list_uploads(limit: int = 24, offset: int = 0, q: str | None = None, sort: str = "newest") -> dict:
    """List saved uploads with optional text filter and sort order."""
    records = []
    if UPLOADS_DIR.is_dir():
        for d in sorted(UPLOADS_DIR.iterdir()):
            if not d.is_dir() or not _safe_upload_id(d.name):
                continue
            data = _read_upload_dir(d)
            if data and data["upload"].get("id"):
                records.append(_upload_urls(data["upload"]))
    if q:
        ql = str(q).lower().strip()
        records = [r for r in records if ql in json.dumps(r, default=str).lower()]
    sort = str(sort or "newest").lower()
    if sort == "oldest":
        records.sort(key=lambda r: (r.get("uploaded_at") or "", r.get("id") or ""))
    elif sort == "score":
        records.sort(key=lambda r: (r.get("top_score") if r.get("top_score") is not None else -1,
                                    r.get("uploaded_at") or ""), reverse=True)
    elif sort == "candidates":
        records.sort(key=lambda r: (r.get("candidates") or 0, r.get("uploaded_at") or ""), reverse=True)
    elif sort == "name":
        records.sort(key=lambda r: str(r.get("filename") or "").lower())
    else:
        sort = "newest"
        records.sort(key=lambda r: (r.get("uploaded_at") or "", r.get("id") or ""), reverse=True)
    total = len(records)
    try:
        limit = max(1, min(int(limit), 100))
        offset = max(0, int(offset))
    except Exception:
        limit, offset = 24, 0
    return {"total": total, "limit": limit, "offset": offset, "sort": sort,
            "q": q or "", "uploads": records[offset: offset + limit]}


def get_upload(uid: str) -> dict | None:
    if not _safe_upload_id(uid):
        return None
    d = UPLOADS_DIR / uid
    if not d.is_dir():
        return None
    data = _read_upload_dir(d)
    if not data:
        return None
    return {"upload": _upload_urls(data["upload"]), "result": data.get("result") or {}}


def delete_upload(uid: str) -> bool:
    import shutil
    if not _safe_upload_id(uid):
        return False
    with _UPLOAD_LOCK:
        d = UPLOADS_DIR / uid
        if not d.is_dir():
            return False
        shutil.rmtree(d)
        return True


# ---------------------------------------------------------------------------
# Local UI injection: add the Upload Lab section to the dossier when served here
# ---------------------------------------------------------------------------

def render_index_html(base_html: str) -> str:
    """Inject the local Upload Lab panel (HTML/CSS/JS from app/local_ui/) into the dossier page.

    The public GitHub Pages copy (static site/) is left untouched; uploads need this
    local server for the Python detect -> analyze pipeline.
    """
    ui_dir = _local_ui_dir()
    try:
        if ui_dir is None:
            return base_html
        css = (ui_dir / "upload.css").read_text(encoding="utf-8")
        js = (ui_dir / "upload.js").read_text(encoding="utf-8")
        panel = (ui_dir / "upload.html").read_text(encoding="utf-8")
    except Exception:
        traceback.print_exc()
        return base_html
    out = base_html
    if "id='upload'" in out or 'id="upload"' in out:
        return out  # already injected (or upstream added it)
    overview_link = "<a href='#overview' role='menuitem'>Overview</a>"
    if overview_link in out:
        out = out.replace(overview_link, overview_link + "<a href='#upload' role='menuitem'>Upload</a>", 1)
    hero_btn = "<a class='btn primary' href='#explorer'>Explore the leads &rarr;</a>"
    if hero_btn in out:
        out = out.replace(hero_btn, hero_btn + "\n    <a class='btn' href='#upload'>Upload an image &uarr;</a>", 1)
    for marker in ("<section id='explorer'>", '<section id="explorer">'):
        if marker in out:
            out = out.replace(marker, panel + "\n" + marker, 1)
            break
    else:
        if "</main>" in out:
            out = out.replace("</main>", panel + "\n</main>", 1)
    if "</head>" in out:
        out = out.replace("</head>", f"<style id='local-upload-css'>{css}</style></head>", 1)
    if "</body>" in out:
        out = out.replace("</body>", f"<script id='local-upload-js'>{js}</script></body>", 1)
    return out

_GROUP_PASSTHROUGH = ("path", "aspect", "compactness", "persistence", "edge_sharpness",
                      "grid_energy", "contrast_stability", "fdr_q", "size_m",
                      "solar_elevation_deg", "solar_azimuth_deg", "pixel_scale_m",
                      "inferred_height_m", "near_edge", "fill", "area_px")


def _group_features(rows: list[dict]) -> list[dict]:
    """Group the same physical anomaly across band variants / nearby detections (<=8 px, same base).

    Mirrors the site grouping: one physical anomaly = one feature carrying every
    band view in ``variants`` / ``members`` (one card, all images).
    """
    from collections import defaultdict
    bybase: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        bybase[_base_of(r.get("image", ""))].append(r)

    def _xy(r):
        return int(round(_num(r.get("x")))), int(round(_num(r.get("y"))))

    def union_find(items):
        parent = list(range(len(items)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def union(i, j):
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[rj] = ri

        coords = [_xy(it) for it in items]
        for i in range(len(items)):
            xi, yi = coords[i]
            for j in range(i + 1, len(items)):
                xj, yj = coords[j]
                if abs(xi - xj) <= 8 and abs(yi - yj) <= 8:
                    union(i, j)
        groups: dict[int, list] = {}
        for i in range(len(items)):
            groups.setdefault(find(i), []).append(items[i])
        return list(groups.values())

    features: list[dict] = []
    for members in bybase.values():
        for grp in union_find(members):
            grp.sort(key=lambda r: (-_num(r.get("score")), r.get("image", "")))
            rep = grp[0]
            variants = []
            bands = set()
            for m in grp:
                band = _band_of(m.get("image", ""))
                bands.add(band)
                v = {
                    "image": m.get("image", ""), "x": m.get("x"), "y": m.get("y"),
                    "w": m.get("w"), "h": m.get("h"),
                    "contrast": round(_num(m.get("contrast")), 2),
                    "score": round(_num(m.get("score")), 1),
                    "verdict": m.get("verdict", ""), "polarity": m.get("polarity", ""),
                    "flags": m.get("flags", ""), "band": band,
                }
                for k in ("aspect", "compactness", "area_px", "evidence_class", "fdr_q", "strip"):
                    if m.get(k) not in (None, ""):
                        v[k] = m.get(k)
                variants.append(v)
            variants.sort(key=lambda v: -v["score"])
            feat = {
                "base": _base_of(rep.get("image", "")), "image": rep.get("image", ""),
                "x": rep.get("x"), "y": rep.get("y"), "w": rep.get("w"), "h": rep.get("h"),
                "contrast": round(_num(rep.get("contrast")), 2),
                "score": round(_num(rep.get("score")), 1),
                "max_score": max(v["score"] for v in variants),
                "max_contrast": max(v["contrast"] for v in variants),
                "verdict": rep.get("verdict", ""),
                "verdicts": sorted({m.get("verdict", "") for m in grp if m.get("verdict")}),
                "confidence": rep.get("confidence", ""),
                "evidence_class": rep.get("evidence_class", ""),
                "polarity": rep.get("polarity", ""),
                "flags": rep.get("flags", ""),
                "area_px": rep.get("area_px", ""),
                "agrees": rep.get("agrees", ""), "disagrees": rep.get("disagrees", ""),
                "bands": sorted(b for b in bands if b),
                "members": variants, "variants": variants, "variant_count": len(variants),
            }
            for k in _GROUP_PASSTHROUGH:
                if k not in feat and rep.get(k) not in (None, ""):
                    feat[k] = rep.get(k)
            features.append(feat)
    features.sort(key=lambda f: -f["max_score"])
    return features

def _build_stats() -> dict:
    """Compute stats — grouped: one distinct anomaly = one entry with all band views.

    Uses local pipeline outputs under data/anomalies when present, otherwise the
    published results shipped in site/results. Row reads and grouping are cached.
    """
    eval_path = ROOT / "data" / "anomalies" / "analysis" / "evaluated.csv"
    catalog_path = ROOT / "data" / "catalog" / "catalog.csv"
    audit_path = ROOT / "data" / "anomalies" / "audit.jsonl"
    marked = ROOT / "data" / "anomalies" / "marked"
    processed = ROOT / "data" / "processed"

    leads = _safe_read_csv(_leads_path())
    adj = _safe_read_csv(_adjudicated_path())
    catalog = _safe_read_csv(catalog_path)

    # grouped distinct anomalies (dedup band variants) — cached by file signature
    adj_grouped = _grouped_adjudicated() if adj else []
    leads_grouped = _grouped_leads() if leads else []

    verdicts: dict[str, int] = {}
    bodies: dict[str, int] = {}
    bands: dict[str, int] = {}
    for r in adj or leads:
        v = r.get("verdict", "UNKNOWN")
        verdicts[v] = verdicts.get(v, 0) + 1
        img = r.get("image", "")
        path = r.get("path", "")
        body = "Mars" if "mars" in path.lower() or "ESP_" in img else ("Moon" if "moon" in path.lower() or img.startswith("M") else "")
        if body:
            bodies[body] = bodies.get(body, 0) + 1
        for band in ("MIRB", "MRGB", "RED", "IRB", "RGB"):
            if f"_{band}." in img:
                bands[band] = bands.get(band, 0) + 1

    marked_count = 0
    if marked.is_dir():
        marked_count = len([p for p in marked.iterdir() if p.suffix.lower() == ".png"])

    sources_count = 0
    if processed.is_dir():
        sources_count = len(list(processed.rglob("*.png"))) + len(list(processed.rglob("*.jpg"))) + len(list(processed.rglob("*.jpeg")))

    audit = _safe_read_jsonl(audit_path, limit=20)
    catalog_rows = len(catalog)
    evaluated_rows = len(_safe_read_csv(eval_path))

    return {
        "version": APP_VERSION,
        "data_source": _data_source(),
        "leads_total": len(leads),
        "features": len(leads_grouped) or len(leads),
        "adjudicated_total": len(adj),
        "distinct_anomalies": len(adj_grouped),
        "grouped_features": len(leads_grouped),
        "leads_grouped": len(leads_grouped),
        "verdicts": verdicts,
        "bodies": bodies,
        "bands": bands,
        "marked": marked_count,
        "sources": sources_count,
        "catalog_rows": catalog_rows,
        "uploads": _upload_count(),
        "audit_recent": audit,
        "evaluated_total": evaluated_rows or len(adj),
        "evaluated_local": evaluated_rows,
        "loop": "grouped + infinite carousel",
    }


# ---------------------------------------------------------------------------
# Analysis helper: reuse pipeline modules in-process (like discord_bot.py)
# ---------------------------------------------------------------------------

_DETECTOR_SCALES = (1, 2, 4, 8)


def parse_analysis_params(z=None, method=None, scales=None, min_size=None,
                          rin=None, rout=None) -> dict:
    """Validate/normalize Upload Lab detector settings; raises ValueError on bad input."""
    def _f(v, default, name, lo, hi):
        if v is None or v == "":
            return float(default)
        try:
            x = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be a number") from None
        if not (lo <= x <= hi):
            raise ValueError(f"{name} must be between {lo} and {hi}")
        return x

    def _i(v, default, name, lo, hi):
        if v is None or v == "":
            return int(default)
        try:
            x = int(float(v))
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be an integer") from None
        if not (lo <= x <= hi):
            raise ValueError(f"{name} must be between {lo} and {hi}")
        return x

    p = {}
    p["z"] = round(_f(z, 3.0, "z", 1.5, 6.0), 2)
    m = str(method).strip().lower() if method not in (None, "") else "box"
    if m not in ("box", "annulus"):
        raise ValueError("method must be 'box' or 'annulus'")
    p["method"] = m
    if scales in (None, ""):
        sc = [1, 2, 4]
    elif isinstance(scales, (list, tuple, set)):
        try:
            sc = [int(s) for s in scales]
        except (TypeError, ValueError):
            raise ValueError("scales must be integers from 1,2,4,8") from None
    else:
        try:
            sc = [int(float(s)) for s in str(scales).replace("x", "").split(",") if str(s).strip()]
        except (TypeError, ValueError):
            raise ValueError("scales must be a comma-separated list like 1,2,4") from None
    sc = sorted({s for s in sc if s in _DETECTOR_SCALES})
    if not sc:
        raise ValueError("scales must be a subset of 1,2,4,8")
    p["scales"] = sc
    p["min_size"] = _i(min_size, 12, "min_size", 4, 400)
    p["rin"] = _i(rin, 5, "rin", 1, 40)
    default_rout = max(15, p["rin"] + 10) if rout in (None, "") else rout
    p["rout"] = _i(default_rout, default_rout, "rout", p["rin"] + 1, 80)
    return p


def run_image_analysis(image_bytes: bytes, filename: str = "upload.png",
                       max_pixels: int = 4_000_000, z: float = 3.0,
                       scales=(1, 2, 4), min_size: int = 12, method: str = "box",
                       rin: int = 5, rout: int = 15) -> dict:
    """Analyze raw image bytes with the real detect -> analyze pipeline (in-memory).

    Optional detector settings mirror the CLI flags (z threshold, scales,
    min_size, method, annulus radii) so callers can tune sensitivity.
    """
    import analyze

    # Lazy imports to keep server startup fast
    import detect
    import numpy as np
    from PIL import Image, ImageDraw, UnidentifiedImageError

    started = time.time()
    params = parse_analysis_params(z=z, method=method, scales=list(scales),
                                   min_size=min_size, rin=rin, rout=rout)

    # Decode & downscale
    try:
        im = Image.open(io.BytesIO(image_bytes))
        im.load()
        im = im.convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as e:
        raise ValueError("Unsupported or corrupt image file - use PNG, JPG, WebP, TIFF, BMP or GIF") from e

    orig_w, orig_h = im.size
    if orig_w * orig_h > max_pixels:
        k = (max_pixels / float(orig_w * orig_h)) ** 0.5
        im = im.resize((max(8, int(orig_w * k)), max(8, int(orig_h * k))), Image.BILINEAR)
    arr = np.asarray(im.convert("L"), dtype=np.float32)

    cands = detect.analyze_array(arr, scales=params["scales"], z=params["z"],
                                 min_size=params["min_size"], method=params["method"],
                                 rin=params["rin"], rout=params["rout"],
                                 max_scale_pixels=12_000_000, path=filename)

    def _png_b64(img):
        b = io.BytesIO()
        img.save(b, format="PNG")
        return base64.b64encode(b.getvalue()).decode()

    base = {"params": params, "elapsed_ms": int((time.time() - started) * 1000),
            "width": orig_w, "height": orig_h}

    if not cands:
        return {
            "candidates": 0,
            "top": [],
            "all_boxes": [],
            "message": "No anomalies above threshold. Expected for most imagery.",
            "marked_b64": _png_b64(im),
            "strip_b64": None,
            **base,
        }

    # Evaluate candidates
    evaluated = []
    for row in cands:
        try:
            crop, feats = analyze.analyze_candidate(row, arr, max_crop=256)
        except ValueError:
            continue
        flags = analyze.artifact_flags(feats)
        score = analyze.interest_score(feats, flags, 0)
        cls = analyze.evidence_class(flags, 0)
        evaluated.append({
            "score": score, "row": row, "feats": feats,
            "flags": flags, "cls": cls, "crop": crop
        })
    evaluated.sort(key=lambda x: x["score"], reverse=True)
    top = evaluated[:3]

    # Draw boxes on copy
    marked = im.copy()
    draw = ImageDraw.Draw(marked)
    for e in top:
        x, y, w, h = e["row"]["x"], e["row"]["y"], e["row"]["w"], e["row"]["h"]
        draw.rectangle([x, y, x + w, y + h], outline=(255, 32, 32), width=2)
        draw.text((x, max(0, y - 12)), f"{e['score']:.0f}%", fill=(255, 32, 32))
    buf = io.BytesIO()
    marked.save(buf, format="PNG")
    marked_b64 = base64.b64encode(buf.getvalue()).decode()

    # Enhancement strip for #1
    strip_b64 = None
    if top:
        variants = analyze.enhance_variants(top[0]["crop"])
        strip_img = analyze.make_strip(variants)
        buf2 = io.BytesIO()
        strip_img.save(buf2, format="JPEG", quality=90)
        strip_b64 = base64.b64encode(buf2.getvalue()).decode()

    top_json = []
    for e in top:
        top_json.append({
            "score": e["score"],
            "cls": e["cls"],
            "verdict": analyze.verdict_text(e["flags"], e["cls"], 0),
            "flags": list(e["flags"].keys()),
            "flags_detail": e["flags"],
            "feats": e["feats"],
            "box": e["row"],
        })

    return {
        "candidates": len(cands),
        "top": top_json,
        "marked_b64": marked_b64,
        "strip_b64": strip_b64,
        "all_boxes": cands[:50],
        **base,
    }


# ---------------------------------------------------------------------------
# AI helper: resolve a feature by ID from the leads/adjudicated data
# ---------------------------------------------------------------------------

def _resolve_feature(feature_id: str) -> dict | None:
    if not feature_id:
        return None
    for path in (_leads_path(), _adjudicated_path()):
        for row in _safe_read_csv(path):
            if (row.get("image", "") == feature_id or
                    row.get("path", "") == feature_id or
                    feature_id in ((row.get("base", "") or "") + " " + row.get("image", ""))):
                return row
    return None


# ---------------------------------------------------------------------------
# FastAPI app (preferred)
# ---------------------------------------------------------------------------

def create_fastapi_app():
    try:
        import uvicorn  # noqa: F401
        from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
        from fastapi.middleware.cors import CORSMiddleware
        from fastapi.middleware.gzip import GZipMiddleware
        from fastapi.responses import HTMLResponse, JSONResponse
        from fastapi.staticfiles import StaticFiles
    except ImportError:
        return None

    app = FastAPI(
        title="NASA Moon & Mars Investigation — Full Stack",
        description="Acquire, catalog, enhance, analyze & adjudicate Moon/Mars imagery. Grouped anomalies (one card = all band views) + Upload Lab + AI intelligence API.",
        version=APP_VERSION,
    )
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ---- health ----
    @app.get("/api/health")
    def health():
        return {
            "status": "ok",
            "version": APP_VERSION,
            "root": str(ROOT),
            "has_data": (ROOT / "data").exists(),
            "data_source": _data_source(),
            "features": len(_intelligence_features()),
            "uploads": _upload_count(),
            "cache": {"csv": len(_CSV_CACHE), "grouped": len(_GROUP_CACHE)},
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }

    @app.get("/api/stats")
    def stats():
        return _build_stats()

    @app.get("/api/features")
    def features(limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
                 verdict: str | None = None, q: str | None = None, sort: str = "score",
                 grouped: int = 1, band: str | None = None, polarity: str | None = None,
                 min_score: float | None = None, max_score: float | None = None,
                 min_contrast: float | None = None):
        """Grouped (default): one distinct anomaly per entry with all band views (loops).

        Filters: verdict (comma-separated allowed), band, polarity, min_score,
        max_score, min_contrast, free-text q. Sort: score | contrast | area | w.
        Set grouped=0 for flat rows.
        """
        verdicts = [v.strip().upper() for v in verdict.split(",") if v.strip()] if verdict else []
        if grouped:
            feats = _grouped_leads() or _grouped_adjudicated()
            if verdicts:
                feats = [f for f in feats
                         if any(v in [x.upper() for x in (f.get("verdicts") or [f.get("verdict")])]
                                for v in verdicts)]
            if band:
                want_band = band.strip().upper()
                feats = [f for f in feats if want_band in [str(b).upper() for b in (f.get("bands") or [])]]
            if polarity:
                want_pol = polarity.strip().lower()
                feats = [f for f in feats if str(f.get("polarity", "")).lower() == want_pol]
            if min_score is not None:
                feats = [f for f in feats if _num(f.get("max_score", f.get("score", 0))) >= min_score]
            if max_score is not None:
                feats = [f for f in feats if _num(f.get("max_score", f.get("score", 0))) <= max_score]
            if min_contrast is not None:
                feats = [f for f in feats if _num(f.get("max_contrast", f.get("contrast", 0))) >= min_contrast]
            if q:
                ql = q.lower()
                feats = [f for f in feats if ql in json.dumps(f, default=str).lower()]
            sort = (sort or "score").lower()
            if sort == "contrast":
                feats = sorted(feats, key=lambda r: _num(r.get("max_contrast", r.get("contrast", 0))), reverse=True)
            elif sort == "area":
                feats = sorted(feats, key=lambda r: int(_num(r.get("area_px", 0))), reverse=True)
            elif sort == "w":
                feats = sorted(feats, key=lambda r: int(_num(r.get("w", 0))), reverse=True)
            else:
                sort = "score"
                feats = sorted(feats, key=lambda r: _num(r.get("max_score", r.get("score", 0))), reverse=True)
            total = len(feats)
            # LOOP: offset wraps around (infinite loop pagination)
            if total:
                offset = offset % total
            sliced = [feats[(offset + i) % total] for i in range(min(limit, total))] if total else []
            return {"total": total, "limit": limit, "offset": offset, "rows": sliced,
                    "grouped": True, "loop": True, "sort": sort}
        # flat fallback
        rows = _safe_read_csv(_leads_path()) or _safe_read_csv(_adjudicated_path())
        if verdicts:
            rows = [r for r in rows if str(r.get("verdict", "")).upper() in verdicts]
        if band:
            want_band = band.strip().upper()
            rows = [r for r in rows if ("_%s." % want_band) in str(r.get("image", "")).upper()]
        if polarity:
            want_pol = polarity.strip().lower()
            rows = [r for r in rows if str(r.get("polarity", "")).lower() == want_pol]
        if min_score is not None:
            rows = [r for r in rows if _num(r.get("score", 0)) >= min_score]
        if max_score is not None:
            rows = [r for r in rows if _num(r.get("score", 0)) <= max_score]
        if min_contrast is not None:
            rows = [r for r in rows if _num(r.get("contrast", 0)) >= min_contrast]
        if q:
            ql = q.lower()
            rows = [r for r in rows if ql in json.dumps(r, default=str).lower()]
        sort = (sort or "score").lower()
        if sort == "contrast":
            rows = sorted(rows, key=lambda r: _num(r.get("contrast", 0)), reverse=True)
        elif sort == "area":
            rows = sorted(rows, key=lambda r: int(_num(r.get("area_px", 0))), reverse=True)
        elif sort == "w":
            rows = sorted(rows, key=lambda r: int(_num(r.get("w", 0))), reverse=True)
        else:
            sort = "score"
            rows = sorted(rows, key=lambda r: _num(r.get("score", 0)), reverse=True)
        total = len(rows)
        if total:
            offset = offset % total
        sliced = [rows[(offset + i) % total] for i in range(min(limit, total))] if total else []
        return {"total": total, "limit": limit, "offset": offset, "rows": sliced,
                "grouped": False, "loop": True, "sort": sort}

    @app.get("/api/audit")
    def audit(limit: int = 100):
        path = ROOT / "data" / "anomalies" / "audit.jsonl"
        return {"audit": _safe_read_jsonl(path, limit=limit)}

    @app.get("/api/catalog")
    def catalog(limit: int = 100, offset: int = 0):
        path = ROOT / "data" / "catalog" / "catalog.csv"
        rows = _safe_read_csv(path)
        total = len(rows)
        return {"total": total, "rows": rows[offset: offset + limit]}

    # ---- AI Intelligence endpoints ----

    @app.get("/api/intelligence/query")
    def ai_query(q: str = "", limit: int = Query(100, ge=1, le=500)):
        """Natural language query → filtered features + summary + insights.

        Works on grouped features from local pipeline data or the published
        dossier dataset (site/results) on a fresh clone.
        """
        if not q or not q.strip():
            return {"error": "Query parameter 'q' required", "usage": "/api/intelligence/query?q=bright+mars+craters"}
        try:
            from intelligence import query_features
            feats = _intelligence_features()
            if not feats:
                return {"query": q, "criteria": {}, "explanation": "", "matched": 0, "matched_total": 0,
                        "total": 0, "features": [], "summary": "No data available. Run the pipeline first.",
                        "insights": []}
            result = query_features(feats, q)
            out_features = result["features"][:limit]
            return {
                "query": q,
                "criteria": result["criteria"],
                "explanation": result["explanation"],
                "matched": result["matched"],
                "matched_total": result["matched_total"],
                "total": result["total"],
                "returned": len(out_features),
                "features": out_features,
                "summary": result["summary"],
                "insights": result["insights"],
                "took_ms": result["took_ms"],
                "data_source": _data_source(),
            }
        except Exception as e:
            traceback.print_exc()
            raise HTTPException(status_code=500, detail=str(e))

    @app.get("/api/intelligence/summary")
    def ai_summary():
        """AI-generated plain-language summary of the grouped dataset."""
        try:
            from intelligence import enrich_features, generate_insights, generate_summary
            enriched = enrich_features(_intelligence_features())
            summary = generate_summary(enriched, _build_stats())
            insights = generate_insights(enriched)
            return {"summary": summary, "insights": insights, "total": len(enriched),
                    "data_source": _data_source()}
        except Exception as e:
            traceback.print_exc()
            raise HTTPException(status_code=500, detail=str(e))

    @app.get("/api/intelligence/insights")
    def ai_insights():
        """Smart actionable insights from the grouped dataset."""
        try:
            from intelligence import enrich_features, generate_insights
            enriched = enrich_features(_intelligence_features())
            return {"insights": generate_insights(enriched), "total": len(enriched)}
        except Exception as e:
            traceback.print_exc()
            raise HTTPException(status_code=500, detail=str(e))

    @app.post("/api/intelligence/analyze")
    async def ai_analyze(request: Request):
        """Run LLM analysis on a specific anomaly.

        Body: {"feature_id": "..."} or {"feature": {...}}
        """
        body = {}
        try:
            body = await request.json()
        except Exception:
            pass
        try:
            from intelligence import has_llm_config, llm_analyze_feature
            if not has_llm_config():
                return {"error": "AI LLM not configured. Set AI_LLM_KEY (and optionally AI_LLM_MODEL / AI_LLM_ENDPOINT).",
                        "llm_available": False}
            feat = body.get("feature") or _resolve_feature(body.get("feature_id", ""))
            if not feat:
                return {"error": "Feature not found", "llm_available": True}
            result = llm_analyze_feature(feat)
            return result
        except Exception as e:
            traceback.print_exc()
            raise HTTPException(status_code=500, detail=str(e))

    @app.get("/api/intelligence/status")
    def ai_status():
        """Check what AI features are available."""
        from intelligence import CATEGORY_RULES, DEFAULT_LLM_MODEL, _llm_config, has_llm_config
        cfg = _llm_config()
        return {
            "nlp_query": True,
            "smart_categorization": True,
            "summary_generation": True,
            "insights_generation": True,
            "negation_and_ranges": True,
            "sort_and_limit": True,
            "categories": list(CATEGORY_RULES.keys()),
            "vision_llm": has_llm_config(),
            "vision_llm_configured": has_llm_config(),
            "model": cfg.get("model") or DEFAULT_LLM_MODEL,
        }

    @app.get("/map")
    def map_page():
        """Serve the interactive anomaly map."""
        map_path = ROOT / "site" / "map.html"
        if map_path.exists():
            return map_path.read_text(encoding="utf-8", errors="replace")
        return HTMLResponse("<h1>Map</h1><p>map.html not found</p>")

    @app.post("/api/analyze")
    async def analyze_upload(file: UploadFile = File(...),
                             z: str | None = Form(None),
                             method: str | None = Form(None),
                             scales: str | None = Form(None),
                             min_size: str | None = Form(None),
                             rin: str | None = Form(None),
                             rout: str | None = Form(None)):
        """Run detect -> analyze on an uploaded image and save it to the local vault.

        Optional detector settings (form fields or query params): z sensitivity,
        method (box|annulus), scales (e.g. "1,2,4"), min_size, rin, rout.
        """
        try:
            params = parse_analysis_params(z=z, method=method, scales=scales,
                                           min_size=min_size, rin=rin, rout=rout)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        try:
            data = await file.read()
            if not data:
                raise HTTPException(status_code=400, detail="Empty file — nothing to analyze.")
            if len(data) > MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail="File too large (max 30 MB).")
            try:
                result = run_image_analysis(data, filename=file.filename or "upload.png", **params)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e)) from e
            # Persist to the local vault so the upload can be reopened later.
            try:
                result["saved"] = save_upload(data, file.filename or "upload.png", result)
            except Exception:
                traceback.print_exc()
                result["saved"] = None
            return JSONResponse(result)
        except HTTPException:
            raise
        except Exception as e:
            traceback.print_exc()
            raise HTTPException(status_code=500, detail=str(e))

    @app.get("/api/uploads")
    def uploads_list(limit: int = Query(24, ge=1, le=100), offset: int = Query(0, ge=0),
                     q: str | None = None, sort: str = "newest"):
        """List saved uploads (filter with q; sort: newest|oldest|score|candidates|name)."""
        return list_uploads(limit=limit, offset=offset, q=q, sort=sort)

    @app.get("/api/uploads/{uid}")
    def uploads_get(uid: str):
        data = get_upload(uid)
        if not data:
            raise HTTPException(status_code=404, detail="Upload not found")
        return data

    @app.delete("/api/uploads/{uid}")
    def uploads_delete(uid: str):
        if not delete_upload(uid):
            raise HTTPException(status_code=404, detail="Upload not found")
        return {"deleted": True, "id": uid}

    @app.post("/api/pipeline/run")
    async def pipeline_run(request: Request):
        """Trigger pipeline steps in-process (async thread)."""
        body = {}
        try:
            body = await request.json()
        except Exception:
            pass
        step_from = body.get("from", "enhance")
        step_to = body.get("to", "adjudicate")
        query = body.get("query", "moon")

        # Run in background thread so request returns quickly
        def _run():
            try:
                # Build argparse-like object
                class A:
                    start = step_from
                    end = step_to
                    query = query
                    raw = body.get("raw", "data/raw")
                    no_enhance_flags = False
                    selftest = False
                # monkey-patch run_pipeline.MODULES flow manually
                from run_pipeline import MODULES, STEPS, run, step_args
                start_i = STEPS.index(step_from) if step_from in STEPS else 3
                end_i = STEPS.index(step_to) if step_to in STEPS else len(STEPS) - 1
                for s in STEPS[start_i: end_i + 1]:
                    if s == "verify":
                        continue  # skip network-heavy steps in API mode
                    if s == "download" or s == "catalog":
                        continue
                    aobj = A()
                    argv = step_args(s, aobj)
                    rc = run(MODULES[s].main, argv)
                    if rc:
                        break
            except Exception:
                traceback.print_exc()

        th = threading.Thread(target=_run, daemon=True)
        th.start()
        return {"started": True, "from": step_from, "to": step_to, "query": query}

    @app.post("/api/showcase/rebuild")
    def rebuild_showcase():
        try:
            import build_showcase
            build_showcase.main()
            return {"ok": True, "showcase": str(ROOT / "showcase" / "index.html")}
        except Exception as e:
            traceback.print_exc()
            raise HTTPException(status_code=500, detail=str(e))

    @app.get("/api/showcase/data")
    def showcase_data():
        """Return the embedded showcase DATA payload dynamically (no need to prebuild)."""
        # Try to build payload on the fly by invoking build_showcase logic or reading showcase/index.html
        showcase_html = ROOT / "showcase" / "index.html"
        if showcase_html.exists():
            text = showcase_html.read_text(encoding="utf-8", errors="replace")
            # Extract const DATA = {...};  - first occurrence
            import re
            m = re.search(r'const DATA\s*=\s*(\{.*?\});', text, re.S)
            if m:
                try:
                    # The showcase JSON is already a JS object; try to parse as JSON
                    blob = m.group(1)
                    # Replace escaped </
                    data = json.loads(blob.replace("<\\/", "</"))
                    return data
                except Exception:
                    pass
        # Fallback: build minimal stats
        return {"stats": _build_stats(), "features": [], "findings": [], "sources": [], "marked": []}

    # ---- static mounts ----
    # Frontend: the dossier site/ is the single source of truth. The PyInstaller
    # spec bundles site/ as app/static, so the frozen exe serves it from app/static.
    frontend_dir = ROOT / "site" if (ROOT / "site" / "index.html").exists() else (ROOT / "app" / "static")
    # dossier root-relative assets (assets/, results/, report/) -> served at /
    if (frontend_dir / "assets").exists():
        app.mount("/assets", StaticFiles(directory=str(frontend_dir / "assets")), name="assets")
    if (frontend_dir / "results").exists():
        app.mount("/results", StaticFiles(directory=str(frontend_dir / "results")), name="results")
    if (frontend_dir / "report").exists():
        app.mount("/report", StaticFiles(directory=str(frontend_dir / "report"), html=True), name="report")
    # legacy dashboard assets (kept for backward compatibility)
    static_dir = ROOT / "app" / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static-app")
    # showcase static (img/, index.html)
    showcase_dir = ROOT / "showcase"
    if showcase_dir.exists():
        app.mount("/showcase", StaticFiles(directory=str(showcase_dir), html=True), name="showcase")
    # data mounts (read-only)
    data_dir = ROOT / "data"
    if data_dir.exists():
        app.mount("/data", StaticFiles(directory=str(data_dir)), name="data")
    # local upload vault (originals, marked PNGs, strips) -> data/uploads/<id>/...
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/uploads", StaticFiles(directory=str(UPLOADS_DIR)), name="uploads")

    # ---- root: serve the full-stack dashboard, fallback to showcase ----
    @app.get("/", response_class=HTMLResponse)
    def root():
        # Prefer new dossier frontend
        dash = frontend_dir / "index.html"
        if dash.exists():
            return render_index_html(dash.read_text(encoding="utf-8", errors="replace"))
        sh = ROOT / "showcase" / "index.html"
        if sh.exists():
            return sh.read_text(encoding="utf-8", errors="replace")
        return HTMLResponse("<h1>NASA Investigation</h1><p>No frontend found. API at /api/health, /api/docs</p>")

    @app.get("/dashboard", response_class=HTMLResponse)
    def dashboard():
        return root()

    return app


# ---------------------------------------------------------------------------
# stdlib fallback server (when FastAPI not installed)
# ---------------------------------------------------------------------------

def _guess_ctype(path: Path) -> str:
    import mimetypes
    ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    if ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml"):
        ctype += "; charset=utf-8"
    return ctype


def run_stdlib_server(host: str = "127.0.0.1", port: int = 8000):
    import http.server
    import socketserver

    class Handler(http.server.SimpleHTTPRequestHandler):
        def _serve(self, path: Path) -> bool:
            if path.is_dir():
                path = path / "index.html"
            if path.exists() and path.is_file():
                self.send_file(path, _guess_ctype(path))
                return True
            return False

        def _within(self, path: Path, base: Path) -> bool:
            try:
                path.resolve().relative_to(base.resolve())
                return True
            except Exception:
                return False

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)

            def qint(name, default):
                try:
                    return int((qs.get(name) or [default])[0])
                except Exception:
                    return default

            if parsed.path == "/api/health":
                self.send_json({"status": "ok", "root": str(ROOT), "mode": "stdlib"})
                return
            if parsed.path == "/api/stats":
                self.send_json(_build_stats())
                return
            if parsed.path == "/api/audit":
                self.send_json({"audit": _safe_read_jsonl(ROOT / "data" / "anomalies" / "audit.jsonl")})
                return
            if parsed.path == "/api/uploads":
                self.send_json(list_uploads(limit=qint("limit", 24), offset=qint("offset", 0),
                                            q=(qs.get("q") or [None])[0],
                                            sort=(qs.get("sort") or ["newest"])[0]))
                return
            if parsed.path.startswith("/api/uploads/"):
                data = get_upload(urllib.parse.unquote(parsed.path[len("/api/uploads/"):]))
                if data:
                    self.send_json(data)
                else:
                    self.send_json({"detail": "Upload not found"}, 404)
                return
            if parsed.path in ("/", "/dashboard", "/index.html"):
                frontend = ROOT / "site" / "index.html" if (ROOT / "site" / "index.html").exists() else (ROOT / "app" / "static" / "index.html")
                target = frontend if frontend.exists() else (ROOT / "showcase" / "index.html")
                if target.exists():
                    html = render_index_html(target.read_text(encoding="utf-8", errors="replace"))
                    self.send_bytes(html.encode("utf-8"), "text/html; charset=utf-8")
                else:
                    self.send_json({"detail": "frontend not found"}, 404)
                return
            # saved upload vault files: /uploads/<id>/<file>
            if parsed.path.startswith("/uploads/"):
                rel = urllib.parse.unquote(parsed.path[len("/uploads/"):])
                fs = UPLOADS_DIR / rel
                if not self._within(fs, UPLOADS_DIR):
                    self.send_error(403, "Forbidden")
                    return
                if self._serve(fs):
                    return
                self.send_error(404, "Not found")
                return
            # dossier frontend paths (assets/, results/, report/) -> site/ or app/static
            frontend = ROOT / "site" if (ROOT / "site" / "index.html").exists() else (ROOT / "app" / "static")
            for prefix, sub in (("/assets/", "assets"), ("/results/", "results"), ("/report/", "report")):
                if parsed.path.startswith(prefix):
                    rel = urllib.parse.unquote(parsed.path[len(prefix):])
                    fs = frontend / sub / rel
                    if not self._within(fs, frontend / sub):
                        self.send_error(403, "Forbidden")
                        return
                    if self._serve(fs):
                        return
            # serve showcase / data / legacy static
            # map /showcase/* -> showcase/* , /data/* -> data/* , /static/* -> app/static/*
            if parsed.path.startswith(("/showcase/", "/data/", "/static/")):
                rel = urllib.parse.unquote(parsed.path.lstrip("/"))
                fs = ROOT / rel
                if not self._within(fs, ROOT):
                    self.send_error(403, "Forbidden")
                    return
                if self._serve(fs):
                    return
            self.send_error(404, "Not found")

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/api/analyze":
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length) if length else b""
                # multipart needs FastAPI; raw image bytes work here (POST --data-binary)
                if b"multipart/form-data" in self.headers.get("Content-Type", "").encode():
                    self.send_json({"detail": "Multipart uploads need FastAPI: pip install fastapi uvicorn python-multipart"}, 400)
                    return
                if len(body) > MAX_UPLOAD_BYTES:
                    self.send_json({"detail": "File too large (max 30 MB)."}, 413)
                    return
                try:
                    qs = urllib.parse.parse_qs(parsed.query)
                    result = run_image_analysis(
                        body, filename="upload.png",
                        z=(qs.get("z") or [None])[0], method=(qs.get("method") or [None])[0],
                        scales=(qs.get("scales") or [None])[0], min_size=(qs.get("min_size") or [None])[0],
                        rin=(qs.get("rin") or [None])[0], rout=(qs.get("rout") or [None])[0])
                except ValueError as e:
                    self.send_json({"detail": str(e)}, 400)
                    return
                except Exception as e:
                    self.send_json({"detail": str(e)}, 500)
                    return
                try:
                    result["saved"] = save_upload(body, "upload.png", result)
                except Exception:
                    traceback.print_exc()
                    result["saved"] = None
                self.send_json(result)
                return
            self.send_error(404, "Not found")

        def do_DELETE(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path.startswith("/api/uploads/"):
                uid = urllib.parse.unquote(parsed.path[len("/api/uploads/"):])
                if delete_upload(uid):
                    self.send_json({"deleted": True, "id": uid})
                else:
                    self.send_json({"detail": "Upload not found"}, 404)
                return
            self.send_error(404, "Not found")

        def send_json(self, obj, code=200):
            data = json.dumps(obj, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)

        def send_bytes(self, data: bytes, ctype: str):
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def send_file(self, path: Path, ctype: str):
            self.send_bytes(path.read_bytes(), ctype)

        def log_message(self, format, *args):
            sys.stdout.write("%s - - [%s] %s\n" % (self.client_address[0],
                                                     self.log_date_time_string(),
                                                     format % args))

    class _Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    with _Server((host, port), Handler) as httpd:
        print(f"Serving stdlib fallback at http://{host}:{port}/  (install fastapi+uvicorn for full API)")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


# ---------------------------------------------------------------------------
# main entry for uvicorn / fallback
# ---------------------------------------------------------------------------

def run(host: str = "127.0.0.1", port: int = 8000, reload: bool = False):
    app = create_fastapi_app()
    if app is not None:
        try:
            import uvicorn
            print(f"Starting full-stack server v{APP_VERSION} at http://{host}:{port}/  (docs at http://{host}:{port}/docs)")
            print(f"Project root: {ROOT}  |  data source: {_data_source()}")
            uvicorn.run(app, host=host, port=port, reload=reload, log_level="info")
            return
        except Exception as e:
            print(f"FastAPI/uvicorn failed ({e}), falling back to stdlib server", file=sys.stderr)
            traceback.print_exc()
    run_stdlib_server(host, port)


if __name__ == "__main__":
    import argparse
    _ap = argparse.ArgumentParser(description="NASA Investigation local server — dossier + upload API")
    _ap.add_argument("--host", default=os.environ.get("NASA_HOST", "127.0.0.1"))
    _ap.add_argument("--port", type=int, default=int(os.environ.get("NASA_PORT", "8000")))
    _ap.add_argument("--reload", action="store_true")
    _args, _ = _ap.parse_known_args()
    run(host=_args.host, port=_args.port, reload=_args.reload)

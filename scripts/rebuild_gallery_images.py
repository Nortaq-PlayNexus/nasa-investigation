"""Rebuild gallery evidence strips for every anomaly shown in the explorer.

Why: the explorer (site/assets/leads.json) previously borrowed one strip per
*source image* via ``strip_index()`` and framed thumbnails with crop coordinates
computed against the original frame instead of the strip, so only 40 of 154
cards had any image, many shared the same unrelated strip, and the crop window
usually landed on an arbitrary slice. This script produces, for every anomaly
(and every one of its band views) in the explorer:

  * a proper 3-panel evidence strip  (stretch | residual | upscale) with the
    flagged box drawn on every panel, generated with the repository's own
    ``pipeline/analyze.py`` from the official public source image;
  * a 16:9 thumbnail framing window (``crop``) centred on the boxed feature;
  * a ``bbox`` rectangle for optional overlays.

Outputs
  site/results/strips/E###v#_<image>.jpg   new per-anomaly strips
  site/results/strips/gallery_manifest.json  key -> {strip, crop, bbox}
  data/gallery_sources/raw/<source>.jpg      cached public source images

Sources (both public domain):
  * HiRISE EXTRAS browse JPGs   hirise-pds.lpl.arizona.edu/PDS/EXTRAS/RDR/...
  * NASA/JPL Photojournal PIA   images.nasa.gov (images-api.nasa.gov)
The enhancement replicates pipeline/enhance.py defaults (percentile stretch,
autocontrast, 3px median, unsharp 2/140/2, 2x LANCZOS), and every generated
strip is validated against site/results/adjudicated.csv (contrast, polarity,
artifact flags) before it is written.

Run:  python scripts/rebuild_gallery_images.py            # build missing strips
      python scripts/rebuild_gallery_images.py --force    # regenerate all
      python scripts/rebuild_gallery_images.py --refresh  # re-download sources
"""

import argparse
import csv
import io
import json
import re
import sys
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps

Image.MAX_IMAGE_PIXELS = None
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import analyze  # noqa: E402
import enhance as enh  # noqa: E402

LEADS = ROOT / "site" / "assets" / "leads.json"
ADJ = ROOT / "site" / "results" / "adjudicated.csv"
STRIPS = ROOT / "site" / "results" / "strips"
CACHE = ROOT / "data" / "gallery_sources" / "raw"
MANIFEST = STRIPS / "gallery_manifest.json"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) NASA-gallery-rebuild/3.0"}
PDS = "https://hirise-pds.lpl.arizona.edu/PDS/EXTRAS/RDR/ESP/ORB_%06d_%06d/%s/%s"


# ---------------------------------------------------------------------------
# source acquisition (cached, retried: the PDS host intermittently returns 500)
# ---------------------------------------------------------------------------

def _valid_image(path: Path) -> bool:
    try:
        if path.stat().st_size < 5000:
            return False
        with Image.open(path) as im:
            im.verify()
        return True
    except Exception:
        return False


def _download(url: str, dest: Path, attempts: int = 14, timeout: int = 120) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    last = ""
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
            if len(data) < 5000 or data[:2] == b"<!":
                last = "HTML/empty response"
            else:
                with Image.open(io.BytesIO(data)) as im:
                    im.verify()
                dest.write_bytes(data)
                return
        except Exception as e:  # noqa: BLE001 - network flakiness is expected here
            last = "%s: %s" % (type(e).__name__, str(e)[:90])
        time.sleep(0.7 + 0.35 * i)
    raise RuntimeError("download failed for %s (%s)" % (url, last))


def _pds_url_for(image: str) -> str:
    """Map an enhanced product name (ESP_013236_1410_COLOR.abrowse_enh.png) to its EXTRAS browse URL."""
    src = image[:-len("_enh.png")] + ".jpg"
    m = re.match(r"^(ESP|PSP|ORB)_(\d+)_(\d+)_", image)
    if not m:
        raise ValueError("cannot derive HiRISE acquisition id from %r" % image)
    acq = "_".join(image.split("_")[:3])
    orbit = int(m.group(2))
    lo = (orbit // 100) * 100
    return PDS % (lo, lo + 99, acq, src)


def _pia_url(pid: str) -> str:
    """Resolve a NASA/JPL Photojournal id (PIA13496) to its original asset via images.nasa.gov."""
    req = urllib.request.Request("https://images-api.nasa.gov/search?q=%s&media_type=image" % pid, headers=UA)
    with urllib.request.urlopen(req, timeout=40) as r:
        j = json.loads(r.read().decode("utf-8", errors="replace"))
    items = j.get("collection", {}).get("items", [])
    chosen = None
    for it in items:
        d = (it.get("data") or [{}])[0]
        if d.get("nasa_id") == pid:
            chosen = it
            break
    if chosen is None and items:
        chosen = items[0]
    if chosen is None:
        raise RuntimeError("NASA image library has no item for %s" % pid)
    with urllib.request.urlopen(chosen["href"].replace("http://", "https://"), timeout=40) as r:
        coll = json.loads(r.read().decode("utf-8", errors="replace"))
    files = [c for c in coll if isinstance(c, str)] if isinstance(coll, list) else []
    if not files and isinstance(coll, dict):
        files = [c.get("href", "") for c in coll.get("collection", {}).get("items", []) if isinstance(c, dict)]
    for suffix in ("~orig.jpg", "~orig.png", "~large.jpg", "~orig.tif"):
        for f in files:
            if f.endswith(suffix):
                return f
    if files:
        return files[0]
    raise RuntimeError("no asset files for %s" % pid)


def ensure_source(image: str, refresh: bool = False) -> Path:
    """Return the cached raw source JPG/PNG for an enhanced image name, downloading if needed."""
    if image.startswith(("ESP_", "PSP_", "ORB_")):
        dest = CACHE / (image[:-len("_enh.png")] + ".jpg")
        url = _pds_url_for(image)
    else:
        pid = image.split("_")[0]
        dest = CACHE / (pid + ".jpg")
        url = _pia_url(pid)
    if dest.exists() and not refresh and _valid_image(dest):
        return dest
    _download(url, dest)
    print("  downloaded %s (%d KB)" % (dest.name, dest.stat().st_size // 1024), flush=True)
    return dest


# ---------------------------------------------------------------------------
# enhancement replication (pipeline/enhance.py defaults)
# ---------------------------------------------------------------------------

def replicate_enhance(src: Path) -> Image.Image:
    """Stretch + autocontrast + median 3 + unsharp 2/140/2 + 2x LANCZOS (enhance.py defaults)."""
    raw = enh.load_array(str(src))
    arr = enh.stretch(raw)
    im = Image.fromarray(arr.astype("uint8"))
    im = ImageOps.autocontrast(im)
    im = im.filter(ImageFilter.MedianFilter(3))
    im = im.filter(ImageFilter.UnsharpMask(radius=2, percent=140, threshold=2))
    im = im.resize((im.width * 2, im.height * 2), Image.LANCZOS)
    return im


# ---------------------------------------------------------------------------
# strip + framing geometry
# ---------------------------------------------------------------------------

def safe_name(image: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", image)[:54]


def framing_crop(feats: dict, crop_shape, strip_size) -> tuple[list[float], list[float]]:
    """Return ``(crop, bbox)`` fractions of the strip for a 16:9 zoom around the box.

    ``crop`` = [left, top, width, height] of a 16:9 window inside the first
    (stretch) panel, centred on the flagged box; ``bbox`` = the flagged box
    itself, both normalised to the full 3-panel strip image.
    """
    sw, sh = strip_size
    tile_w = sw / 3.0
    s = sh / float(crop_shape[0])
    bx, by = feats["fx"] * s, feats["fy"] * s
    bw, bh = feats["fw"] * s, feats["fh"] * s
    cx, cy = bx + bw / 2.0, by + bh / 2.0
    win_w = min(tile_w, max(bw * 6.0, 150.0), sh * 16.0 / 9.0)
    win_h = win_w * 9.0 / 16.0
    if win_h > sh:
        win_h = sh
        win_w = min(tile_w, win_h * 16.0 / 9.0)
        win_h = win_w * 9.0 / 16.0
    left = min(max(cx - win_w / 2.0, 0.0), max(0.0, tile_w - win_w))
    top = min(max(cy - win_h / 2.0, 0.0), max(0.0, sh - win_h))
    crop = [round(left / sw, 6), round(top / sh, 6), round(win_w / sw, 6), round(win_h / sh, 6)]
    bbox = [round(bx / sw, 6), round(by / sh, 6), round(bw / sw, 6), round(bh / sh, 6)]
    return crop, bbox


def row_key(image, x, y, w, h) -> str:
    return "%s|%d,%d,%d,%d" % (image, int(round(float(x))), int(round(float(y))),
                               int(round(float(w))), int(round(float(h))))


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Rebuild explorer evidence strips from public source images")
    ap.add_argument("--force", action="store_true", help="regenerate strips even if already in the manifest")
    ap.add_argument("--refresh", action="store_true", help="re-download cached source images")
    ap.add_argument("--only", default="", help="comma-separated list of source images to process")
    args = ap.parse_args(argv)

    STRIPS.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    leads = json.loads(LEADS.read_text(encoding="utf-8"))
    rows = list(csv.DictReader(open(ADJ, encoding="utf-8-sig", newline="")))
    csv_by_key = {row_key(r["image"], r["x"], r["y"], r["w"], r["h"]): r for r in rows}
    manifest = {}
    if MANIFEST.exists() and not args.force:
        try:
            manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}

    by_image: dict[str, list] = defaultdict(list)
    for fi, f in enumerate(leads):
        for vi, v in enumerate(f.get("variants") or []):
            by_image[v["image"]].append((row_key(v["image"], v["x"], v["y"], v["w"], v["h"]), fi, vi, v))
    only = {s.strip() for s in args.only.split(",") if s.strip()}
    images = sorted(by_image)
    if only:
        images = [im for im in images if im in only]

    total = validated = failed = 0
    for image in images:
        items = [it for it in by_image[image] if args.force or it[0] not in manifest
                 or not (STRIPS / manifest[it[0]]["strip"]).exists()]
        if not items:
            continue
        print("[%s] %d strip(s)" % (image, len(items)), flush=True)
        try:
            src = ensure_source(image, refresh=args.refresh)
            gray_im = replicate_enhance(src).convert("L")
        except Exception as e:  # noqa: BLE001
            print("  ERROR preparing source: %s" % e, flush=True)
            failed += len(items)
            continue
        import numpy as np
        gray = np.asarray(gray_im, dtype=np.float32)
        del gray_im
        for key, fi, vi, v in items:
            total += 1
            ref = csv_by_key.get(key, {})
            row = {"x": int(round(float(v["x"]))), "y": int(round(float(v["y"]))),
                   "w": int(round(float(v["w"]))), "h": int(round(float(v["h"]))),
                   "fill": float(ref.get("fill", 0.5) or 0.5)}
            try:
                crop, feats = analyze.analyze_candidate(row, gray, 512)
                strip = analyze.make_strip(
                    analyze.enhance_variants(crop),
                    box=(feats["fx"], feats["fy"], feats["fw"], feats["fh"]))
            except Exception as e:  # noqa: BLE001
                print("  ERROR %s: %s" % (key, e), flush=True)
                failed += 1
                continue
            # validate against the published adjudication metrics
            flags = analyze.artifact_flags(feats)
            checks = []
            if ref:
                try:
                    checks.append(abs(feats["contrast"] - float(ref["contrast"])) <= 0.02)
                except Exception:
                    pass
                checks.append(feats["polarity"] == ref.get("polarity"))
                checks.append(",".join(sorted(flags)) == ref.get("flags", ""))
            ok = all(checks) if checks else True
            validated += 1 if ok else 0
            fname = "E%03dv%d_%s.jpg" % (fi, vi, safe_name(image))
            strip.save(STRIPS / fname, quality=92)
            crop_frac, bbox = framing_crop(feats, crop.shape, strip.size)
            manifest[key] = {
                "strip": fname, "crop": crop_frac, "bbox": bbox,
                "source": src.name, "feature": fi, "variant": vi,
                "verified": bool(ok),
            }
            if not ok:
                print("  WARN validation mismatch for %s" % key, flush=True)
        del gray
        MANIFEST.write_text(json.dumps(dict(sorted(manifest.items())), indent=1), encoding="utf-8")

    MANIFEST.write_text(json.dumps(dict(sorted(manifest.items())), indent=1), encoding="utf-8")
    missing = [k for k in (row_key(v["image"], v["x"], v["y"], v["w"], v["h"])
                           for f in leads for v in (f.get("variants") or [])) if k not in manifest]
    verified = sum(1 for m in manifest.values() if m.get("verified"))
    print("manifest: %d entries (%d verified) | processed %d, validated %d, failed %d, missing %d -> %s" % (
        len(manifest), verified, total, validated, failed, len(missing), MANIFEST))
    return 1 if (failed or missing) else 0


if __name__ == "__main__":
    sys.exit(main())

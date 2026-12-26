import argparse
import os
import re
import sys

import common
import numpy as np
from PIL import Image

try:
    from scipy.ndimage import label as _scipy_label

    HAS_SCIPY = True
except ImportError:
    HAS_SCIPY = False

def box_blur(arr, size):
    """Mean over a size x size box at every pixel (running-sum / cumsum trick)."""
    pad = size // 2
    arr = np.asarray(arr, dtype=np.float32)
    if pad == 0:
        return arr
    padded = np.pad(arr, ((pad, pad), (pad, pad)), mode="edge")
    h, w = arr.shape
    cs = np.zeros((h + 2 * pad + 1, w + 2 * pad + 1), dtype=np.float64)
    cs[1:, 1:] = np.cumsum(np.cumsum(padded, axis=0), axis=1)
    k = 2 * pad + 1
    a = cs[k:k + h, k:k + w]
    b = cs[:h, k:k + w]
    c = cs[k:k + h, :w]
    d = cs[:h, :w]
    return ((a - b - c + d) / float(k * k)).astype(np.float32)


def mask_components(mask):
    """Connected-component labeling (8-connectivity) of a boolean mask.

    Uses scipy.ndimage.label when available; otherwise a pure-Python
    flood fill so the detector still runs without optional dependencies.
    Returns (labels int array, component count).
    """
    if HAS_SCIPY:
        labels, n = _scipy_label(mask.astype(np.uint8))
        return labels, int(n)
    h, w = mask.shape
    labels = np.zeros((h, w), dtype=np.int32)
    label = 0
    for y in range(h):
        for x in range(w):
            if mask[y, x] and labels[y, x] == 0:
                label += 1
                stack = [(y, x)]
                labels[y, x] = label
                while stack:
                    cy, cx = stack.pop()
                    for dy in (-1, 0, 1):
                        for dx in (-1, 0, 1):
                            ny, nx = cy + dy, cx + dx
                            if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and labels[ny, nx] == 0:
                                labels[ny, nx] = label
                                stack.append((ny, nx))
    return labels, label


def _overlap_frac(a, b):
    ax0, ay0, ax1, ay1 = a["x"], a["y"], a["x"] + a["w"], a["y"] + a["h"]
    bx0, by0, bx1, by1 = b["x"], b["y"], b["x"] + b["w"], b["y"] + b["h"]
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    return inter / float(min(a["w"] * a["h"], b["w"] * b["h"]))


def dedupe(found):
    """Drop boxes overlapping >50% (relative to the smaller box) an earlier one.

    Multi-scale detection flags the same feature at several downsamples;
    the coarsest scale (sorted first) wins.
    """
    kept = []
    for box in sorted(found, key=lambda b: b["scale"]):
        if any(_overlap_frac(box, k) > 0.5 for k in kept):
            continue
        kept.append(box)
    return kept


def component_pixels(mask, labels):
    """Foreground (ys, xs) pixel index arrays, grouped by component label."""
    ys_all, xs_all = np.where(mask)
    if len(ys_all) == 0:
        return []
    lab = labels[ys_all, xs_all]
    order = np.argsort(lab, kind="stable")
    ys_s, xs_s, lab_s = ys_all[order], xs_all[order], lab[order]
    cuts = np.flatnonzero(np.diff(lab_s)) + 1
    idx = np.split(np.arange(len(lab_s)), cuts)
    return [(ys_s[s], xs_s[s]) for s in idx]


def component_stats(mask, labels, detail):
    """Vectorized per-component statistics: {label: (count, mean_detail, y0, x0, y1, x1)}.

    Same numbers as looping over :func:`component_pixels` and taking min/max/mean,
    but bounding boxes and intensity sums are accumulated with ``bincount`` /
    ``minimum.at`` / ``maximum.at`` in a single pass over the foreground pixels
    instead of fancy-indexing every component separately (large speed-up on
    megapixel frames with hundreds of blobs).
    """
    m = np.asarray(mask, dtype=bool)
    out = {}
    if m.size == 0 or not m.any():
        return out
    ys, xs = np.nonzero(m)
    lbl = np.asarray(labels[ys, xs], dtype=np.int64)
    n = int(lbl.max()) if lbl.size else 0
    if n <= 0:
        return out
    counts = np.bincount(lbl, minlength=n + 1)
    sums = np.bincount(lbl, weights=np.asarray(detail[ys, xs], dtype=np.float64), minlength=n + 1)
    big = np.iinfo(np.int64).max
    ymin = np.full(n + 1, big, dtype=np.int64)
    xmin = np.full(n + 1, big, dtype=np.int64)
    ymax = np.full(n + 1, -1, dtype=np.int64)
    xmax = np.full(n + 1, -1, dtype=np.int64)
    np.minimum.at(ymin, lbl, ys)
    np.minimum.at(xmin, lbl, xs)
    np.maximum.at(ymax, lbl, ys)
    np.maximum.at(xmax, lbl, xs)
    for lab_id in range(1, n + 1):
        count = int(counts[lab_id])
        if count == 0:
            continue
        out[lab_id] = (count, float(sums[lab_id] / count),
                       int(ymin[lab_id]), int(xmin[lab_id]),
                       int(ymax[lab_id]), int(xmax[lab_id]))
    return out


def analyze(path, scales, z, min_size, max_scale_pixels):
    """Load the image at `path` and flag anomaly regions; see analyze_array."""
    arr = common.load_gray(path)
    return analyze_array(arr, scales, z, min_size, max_scale_pixels, path=path)


def local_contrast_field(arr, rin=5, rout=15):
    """Local contrast of each pixel vs. an annular background ring.

    The classic 'military-grade' background estimator: instead of a flat blur,
    each pixel is compared to the mean/std of the ring around it, so a feature
    is only flagged when it stands out against *its immediate surroundings*,
    not against the coarse image mean. Implemented with running sums.
    """
    a = np.asarray(arr, dtype=np.float64)
    rin = max(1, int(rin))
    rout = max(rin + 1, int(rout))
    h, w = a.shape
    pad = rout
    padded = np.pad(a, ((pad, pad), (pad, pad)), mode="edge")
    cs = np.zeros((h + 2 * pad + 1, w + 2 * pad + 1), dtype=np.float64)
    cs2 = np.zeros_like(cs)
    p2 = padded * padded
    cs[1:, 1:] = np.cumsum(np.cumsum(padded, axis=0), axis=1)
    cs2[1:, 1:] = np.cumsum(np.cumsum(p2, axis=0), axis=1)

    def box(r):
        k = 2 * r + 1
        a_ = cs[k:k + h, k:k + w]
        b_ = cs[:h, k:k + w]
        c_ = cs[k:k + h, :w]
        d_ = cs[:h, :w]
        a2 = cs2[k:k + h, k:k + w]
        b2 = cs2[:h, k:k + w]
        c2 = cs2[k:k + h, :w]
        d2 = cs2[:h, :w]
        return (a_ - b_ - c_ + d_), (a2 - b2 - c2 + d2), float(k * k)

    so, s2o, no = box(rout)
    si, s2i, ni = box(rin)
    # ring = outer box minus inner box
    rs, rs2 = so - si, s2o - s2i
    ra = no - ni
    mean = rs / ra
    var = rs2 / ra - mean * mean
    var = np.clip(var, 0, None)
    field = (a - mean) / (np.sqrt(var) + 1e-6)
    return field.astype(np.float32)


def analyze_array(arr, scales, z, min_size, max_scale_pixels, method="box",
                  rin=5, rout=15, path="", border_frac=0.0, exclude_boxes=None):
    """Run the local-contrast detector on a loaded array.

    method:
      box     absolute deviation from a box blur (default, matches original)
      annulus local contrast vs. an annular ring background
    border_frac: fraction of each dimension kept clear along image borders
      (calibration strips, dark trailing bands and vignetting live there).
    exclude_boxes: overlay regions [(x, y, w, h), ...] whose candidates are
      dropped (text labels, scale bars).
    Returns a list of candidate dicts in the original (downscale-scaled)
    coordinate space.
    """
    arr = np.asarray(arr, dtype=np.float32)
    if arr.size == 0:
        return []
    if arr.ndim != 2:
        raise ValueError("analyze_array expects a 2-D grayscale array, got shape %r" % (arr.shape,))
    if method not in ("box", "annulus"):
        raise ValueError("unknown detector method %r (expected 'box' or 'annulus')" % (method,))
    scales = sorted({int(s) for s in (scales or [1]) if int(s) > 0}, reverse=True)
    if not scales:
        scales = [1]
    im = Image.fromarray(arr.astype(np.float32))
    w0, h0 = im.size
    found = []
    for scale in scales:
        sw, sh = max(8, w0 // scale), max(8, h0 // scale)
        if sw * sh > max_scale_pixels:
            continue
        im_small = im.resize((sw, sh), Image.BILINEAR)
        a = np.asarray(im_small, dtype=np.float32)
        if method == "annulus":
            detail = np.abs(local_contrast_field(a, rin, rout))
        else:
            smooth = box_blur(a, 9)
            detail = np.abs(a - smooth)
        dmean, dstd = float(detail.mean()), float(detail.std()) + 1e-6
        mask = detail > (dmean + z * dstd)
        labels, n = mask_components(mask)
        if n == 0:
            continue
        stats = component_stats(mask, labels, detail)
        for count, mean_d, y0, x0, y1, x1 in stats.values():
            if count < min_size:
                continue
            box_area = (y1 - y0 + 1) * (x1 - x0 + 1)
            fill = count / float(box_area)
            score = float((mean_d - dmean) / dstd)
            x = min(x0 * scale, max(0, w0 - 1))
            y = min(y0 * scale, max(0, h0 - 1))
            w = max(1, min((x1 - x0 + 1) * scale, w0 - x))
            h = max(1, min((y1 - y0 + 1) * scale, h0 - y))
            found.append({
                "image": os.path.basename(path), "path": path, "scale": scale,
                "x": x, "y": y, "w": w, "h": h,
                "fill": round(fill, 3), "score": round(score, 2),
            })
    found = dedupe(found)
    if border_frac > 0:
        bx, by = int(w0 * border_frac), int(h0 * border_frac)
        found = [b for b in found
                 if b["x"] >= bx and b["y"] >= by
                 and b["x"] + b["w"] <= w0 - bx and b["y"] + b["h"] <= h0 - by]
    if exclude_boxes:
        import overlay
        found = [b for b in found
                 if not overlay.box_overlaps_any(
                     (b["x"], b["y"], b["w"], b["h"]), exclude_boxes, 0.3)]
    return found


def sun_shadow_sanity(arr, x, y, w, h, solar_azimuth_deg, solar_elevation_deg,
                      north_up=True, polarity="bright"):
    """How well a candidate's elongation/shadow matches the solar geometry.

    Thin wrapper over pipeline/photometry; returns a dict with score, angle,
    expected shadow direction, and a flag for 'no shadow where physics says
    there should be one'. A genuine elevated object leaves a shadow aligned
    with the sun's azimuth; a flat albedo patch or processing artifact does
    not.
    """
    import photometry
    margin = int(0.5 * max(w, h))
    H, W = arr.shape
    x0, y0 = max(0, x - margin), max(0, y - margin)
    x1, y1 = min(W, x + w + margin), min(H, y + h + margin)
    crop = arr[y0:y1, x0:x1]
    fx, fy = x - x0, y - y0
    align = photometry.shadow_alignment(
        crop, solar_azimuth_deg, solar_elevation_deg, north_up, polarity)
    shadow_px, conf = photometry.measure_shadow(
        crop, fx, fy, w, h, solar_azimuth_deg, north_up)
    return {
        "shadow_alignment": align.get("score"),
        "alignment_skipped": align.get("skipped"),
        "feature_angle_deg": align.get("angle_deg"),
        "expected_shadow_deg": align.get("shadow_deg"),
        "shadow_px": shadow_px,
        "shadow_confidence": conf,
    }


def main(argv=None):
    cfg = common.load_config()
    p = argparse.ArgumentParser(description="Flag local contrast anomalies and emit a candidates CSV")
    p.add_argument("--dir", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--scales", default=common.option_default(cfg, "detect_scales", "4"),
                   help="downsample factors; finer scales find smaller features")
    p.add_argument("--z", type=float, default=common.option_default(cfg, "detect_z", 3.0),
                   help="z-score threshold on the detail map (lower = more candidates)")
    p.add_argument("--min-size", type=int, default=common.option_default(cfg, "detect_min_size", 12),
                   help="min blob area in downsampled pixels")
    p.add_argument("--max-scale-pixels", type=int,
                   default=common.option_default(cfg, "detect_max_scale_pixels", 8000000),
                   help="skip a scale if it would process more pixels than this")
    p.add_argument("--method", choices=("box", "annulus"), default="box",
                   help="background estimator: box blur vs annular ring contrast")
    p.add_argument("--rin", type=int, default=5, help="annulus inner radius (pixels)")
    p.add_argument("--rout", type=int, default=15, help="annulus outer radius (pixels)")
    p.add_argument("--exts", default=".png")
    p.add_argument("--border-frac", type=float,
                   default=common.option_default(cfg, "detect_border_frac", 0.04),
                   help="fraction of each dimension kept clear along image "
                        "borders (0 disables); edges host calibration strips, "
                        "dark bands and vignetting, not anomalies")
    p.add_argument("--overlay-threshold", type=float,
                   default=common.option_default(cfg, "detect_overlay_threshold", 0.5),
                   help="text/annotation overlay confidence that marks an "
                        "image as annotated (0 disables overlay skipping)")
    p.add_argument("--keep-overlays", action="store_true",
                   help="do not skip images with text overlays (still masks "
                        "the overlay regions from detection)")
    p.add_argument("--exclude-patterns", default="",
                   help="comma-separated regexes; any image whose basename matches any "
                        "pattern is skipped (e.g. annotated press graphics, infographics)")
    p.add_argument("--only", default="",
                   help="comma-separated exact basenames to scan; everything else in "
                        "--dir is skipped. Used to point detection at one specific "
                        "rendering of a footprint (e.g. the B&W RED reference).")
    a = p.parse_args(argv)

    scales = sorted({int(s) for s in a.scales.split(",") if s.strip()})
    exts = tuple(a.exts.split(","))
    exclude = [re.compile(pat) for pat in a.exclude_patterns.split(",") if pat.strip()]
    os.makedirs(a.out, exist_ok=True)
    candidates = []
    scanned = 0
    skipped_overlays = 0
    files = []
    for root, dirs, names in os.walk(a.dir):
        for n in names:
            if n.lower().endswith(exts):
                files.append(os.path.join(root, n))
    only = {s.strip().lower() for s in a.only.split(",") if s.strip()}
    if only:
        files = [p for p in files if os.path.basename(p).lower() in only]
    for path in sorted(files):
        base = os.path.basename(path)
        if any(pat.search(base) for pat in exclude):
            print(f"exclude {base} (annotated/press graphic)")
            continue
        try:
            arr = common.load_gray(path)
            ov = {"boxes": [], "flagged": False, "score": 0.0}
            if a.overlay_threshold > 0:
                import overlay
                ov = overlay.text_overlay_score(arr)
                if ov["flagged"] and not a.keep_overlays:
                    skipped_overlays += 1
                    print(f"skip {base} (text/annotation overlay, "
                          f"confidence {ov['score']:.2f}, {ov['lines']} line(s))")
                    continue
            found = analyze_array(arr, scales, a.z, a.min_size,
                                  a.max_scale_pixels,
                                  method=a.method, rin=a.rin, rout=a.rout,
                                  path=path, border_frac=a.border_frac,
                                  exclude_boxes=ov["boxes"])
        except Exception as e:
            print(f"skip {path} ({e})")
            continue
        scanned += 1
        candidates.extend(found)
        print(f"{base}: {len(found)} candidates"
              + (f" [{len(ov['boxes'])} overlay region(s) masked]" if ov["boxes"] else ""))

    for box in candidates:
        box.pop("scale", None)
    common.atomic_csv_write(
        os.path.join(a.out, "candidates.csv"), candidates,
        ["image", "path", "x", "y", "w", "h", "fill", "score"])
    print(f"scanned {scanned} images, {len(candidates)} candidate regions "
          f"({skipped_overlays} skipped as text overlays) -> {a.out}")
    common.audit({
        "event": "detect",
        "cmd": " ".join(sys.argv),
        "images": scanned,
        "candidates": len(candidates),
        "skipped_overlays": skipped_overlays,
        "border_frac": a.border_frac,
        "overlay_threshold": a.overlay_threshold,
        "out": os.path.abspath(a.out),
    })


if __name__ == "__main__":
    main()

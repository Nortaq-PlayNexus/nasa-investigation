import sys
import tempfile
from collections import Counter
from pathlib import Path

from PIL import Image

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import build_site as bs  # noqa: E402


def test_crop_box_centers_feature():
    im = Image.new("RGB", (200, 100), (10, 10, 10))
    for xx in range(90, 110):
        for yy in range(40, 60):
            im.putpixel((xx, yy), (240, 240, 240))
    p = Path(tempfile.NamedTemporaryFile(suffix=".jpg", delete=False).name)
    im.save(p)
    try:
        cb = bs.crop_box(p, 100, 50, 20, 20)
        assert cb is not None
        assert all(0.0 <= v <= 1.0 for v in cb)
        assert cb[2] > 0 and cb[3] > 0
        assert abs((cb[0] + cb[2] / 2) - 0.5) < 0.05
    finally:
        p.unlink(missing_ok=True)


def test_crop_box_missing_file():
    assert bs.crop_box(Path("does_not_exist.jpg"), 1, 1, 2, 2) is None


def test_dedupe_collapses_and_keeps_best():
    rows = [
        {
            "image": "ESP_013236_1410_MIRB.abrowse_enh.png",
            "verdict": "CONFIRMED-LEAD",
            "score": "80",
            "x": "5",
            "y": "5",
            "w": "10",
            "h": "10",
            "contrast": "2",
        },
        {
            "image": "ESP_013236_1410_RED.browse_enh.png",
            "verdict": "CONFIRMED-LEAD",
            "score": "100",
            "x": "5",
            "y": "5",
            "w": "10",
            "h": "10",
            "contrast": "2",
        },
        {
            "image": "ESP_013948_1410_RED.browse_enh.png",
            "verdict": "CONFIRMED-LEAD",
            "score": "90",
            "x": "9",
            "y": "9",
            "w": "10",
            "h": "10",
            "contrast": "2",
        },
    ]
    dd = bs.dedupe(rows)
    assert len(dd) == 2
    kept = [r for r in dd if r["image"].startswith("ESP_013236_1410")][0]
    assert kept["score"] == "100"


def test_group_features_uses_gallery_manifest(monkeypatch):
    row = {
        "image": "PIA13496_enh.png", "x": "10", "y": "20", "w": "30", "h": "40",
        "score": "77.5", "contrast": "3.1", "verdict": "PROMISING", "polarity": "bright",
        "flags": "", "area_px": "1200", "aspect": "1.33", "evidence_class": "2",
        "confidence": "medium", "agrees": "0", "disagrees": "0",
    }
    entry = {"strip": "E010v0_PIA13496_enh.png.jpg", "crop": [0.0, 0.3, 0.333, 0.4],
             "bbox": [0.12, 0.25, 0.1, 0.5]}
    monkeypatch.setattr(bs, "load_gallery_manifest",
                        lambda: {"PIA13496_enh.png|10,20,30,40": entry})
    feats = bs.group_features([row], {})
    assert len(feats) == 1
    f = feats[0]
    assert f["strip"] == entry["strip"] and f["crop"] == entry["crop"] and f["bbox"] == entry["bbox"]
    v = f["variants"][0]
    assert v["strip"] == entry["strip"] and v["crop"] == entry["crop"] and v["bbox"] == entry["bbox"]


def test_gallery_manifest_covers_every_explorer_feature():
    """Every card in the explorer must have a real, existing evidence strip + framing."""
    import json

    repo = Path(__file__).resolve().parents[1]
    leads = json.loads((repo / "site" / "assets" / "leads.json").read_text(encoding="utf-8"))
    manifest = json.loads((repo / "site" / "results" / "strips" / "gallery_manifest.json").read_text(encoding="utf-8"))
    strips_dir = repo / "site" / "results" / "strips"
    assert len(leads) == 154
    for f in leads:
        assert f.get("strip") and f.get("crop") and f.get("bbox"), f.get("image")
        assert (strips_dir / f["strip"]).is_file(), f["strip"]
        for v in f.get("variants", []):
            key = "%s|%d,%d,%d,%d" % (v["image"], int(float(v["x"])), int(float(v["y"])),
                                      int(float(v["w"])), int(float(v["h"])))
            assert key in manifest, key
            assert (strips_dir / v["strip"]).is_file(), v["strip"]


def test_diverse_preview_spreads_and_caps():
    big = [
        {
            "image": f"IMG_{i % 3}.png",
            "verdict": "CONFIRMED-LEAD",
            "score": str(i),
            "x": "1",
            "y": "1",
            "w": "4",
            "h": "4",
            "contrast": "2",
        }
        for i in range(20)
    ]
    prev = bs.diverse_preview(big, 6, 2)
    cnt = Counter(r["image"] for r in prev)
    assert len(prev) == 6
    assert all(v <= 2 for v in cnt.values())


def test_verdict_counts():
    rows = [{"image": "a", "verdict": "CONFIRMED-LEAD"}] * 3
    assert bs.verdict_counts(rows).get("CONFIRMED-LEAD", 0) == 3

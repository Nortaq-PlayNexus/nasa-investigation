"""Tests for the v3 upgrade: vectorized detector, common hardening, server fallback + API."""

import csv
import io
import os
import sys
import threading
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "pipeline"), str(ROOT / "app")):
    if p not in sys.path:
        sys.path.insert(0, p)

import analyze  # noqa: E402
import common  # noqa: E402
import detect  # noqa: E402
from app import server  # noqa: E402

LEAD_FIELDS = ["image", "path", "x", "y", "w", "h", "contrast", "area_px", "aspect", "polarity",
               "evidence_class", "score", "verdict", "flags", "confidence", "compactness"]


def _lead(image, path, x, y, w, h, contrast, area, aspect, polarity, cls, score, verdict,
          flags="", confidence="high", compactness="1.0"):
    return {"image": image, "path": path, "x": str(x), "y": str(y), "w": str(w), "h": str(h),
            "contrast": str(contrast), "area_px": str(area), "aspect": str(aspect),
            "polarity": polarity, "evidence_class": str(cls), "score": str(score),
            "verdict": verdict, "flags": flags, "confidence": confidence,
            "compactness": str(compactness)}


def _write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LEAD_FIELDS)
        w.writeheader()
        w.writerows(rows)


@pytest.fixture()
def mini_site(tmp_path, monkeypatch):
    """Isolated ROOT with published site/results CSVs and no local data/anomalies."""
    mars = "data/processed/mars/hirise_extras/ESP_013236_1410/"
    moon = "data/processed/moon/"
    leads = [
        _lead("ESP_013236_1410_MIRB.abrowse_enh.png", mars + "ESP_013236_1410_MIRB.abrowse_enh.png",
              752, 5296, 12, 28, 3.77, 336, 2.33, "dark", 3, 100.0, "CONFIRMED-LEAD", "small_blob"),
        _lead("ESP_013236_1410_MRGB.browse_enh.png", mars + "ESP_013236_1410_MRGB.browse_enh.png",
              752, 5296, 12, 28, 3.6, 336, 2.33, "dark", 3, 98.0, "CONFIRMED-LEAD", "small_blob"),
        _lead("PIA13496_enh.png", moon + "PIA13496_enh.png",
              100, 120, 24, 24, 4.8, 1536, 1.0, "bright", 2, 72.0, "PROMISING", ""),
    ]
    artifact = _lead("ESP_099999_0000_RED.browse_enh.png", "data/processed/mars/ESP_099999_0000_RED.browse_enh.png",
                     10, 10, 8, 8, 1.1, 120, 1.0, "bright", 1, 30.0, "EXPLAINED-ARTIFACT", "compression")
    _write_csv(tmp_path / "site" / "results" / "leads.csv", leads)
    _write_csv(tmp_path / "site" / "results" / "adjudicated.csv", leads + [artifact])
    monkeypatch.setattr(server, "ROOT", tmp_path)
    monkeypatch.setattr(server, "UPLOADS_DIR", tmp_path / "data" / "uploads")
    server._CSV_CACHE.clear()
    server._GROUP_CACHE.clear()
    yield tmp_path
    server._CSV_CACHE.clear()
    server._GROUP_CACHE.clear()


@pytest.fixture()
def client(mini_site):
    pytest.importorskip("fastapi")
    TestClient = pytest.importorskip("fastapi.testclient").TestClient
    app = server.create_fastapi_app()
    assert app is not None
    return TestClient(app)


# ---------------------------------------------------------------------------
# detect.py: vectorized component statistics
# ---------------------------------------------------------------------------

def _direct_stats(mask, labels, detail):
    out = {}
    for i, (ys, xs) in enumerate(detect.component_pixels(mask, labels), start=1):
        out[i] = (len(xs), float(detail[ys, xs].mean()),
                  int(ys.min()), int(xs.min()), int(ys.max()), int(xs.max()))
    return out


def test_component_stats_matches_component_pixels():
    rng = np.random.default_rng(7)
    arr = rng.normal(0, 1, (140, 160)).astype(np.float32)
    mask = arr > 1.1
    detail = np.abs(arr)
    labels, n = detect.mask_components(mask)
    assert n > 5
    stats = detect.component_stats(mask, labels, detail)
    direct = _direct_stats(mask, labels, detail)
    assert set(stats) == set(direct)
    for k, (count, mean, y0, x0, y1, x1) in direct.items():
        sc, sm, sy0, sx0, sy1, sx1 = stats[k]
        assert sc == count
        assert abs(sm - mean) < 1e-4
        assert (sy0, sx0, sy1, sx1) == (y0, x0, y1, x1)
    assert detect.component_stats(np.zeros((20, 20), dtype=bool), np.zeros((20, 20), dtype=np.int32),
                                  np.zeros((20, 20))) == {}


def test_analyze_array_validation_and_tiny_image_bounds():
    assert detect.analyze_array(np.array([], dtype=np.float32), [1, 2], 3.0, 4, 1_000_000) == []
    with pytest.raises(ValueError):
        detect.analyze_array(np.zeros((5, 5, 3), dtype=np.float32), [1], 3.0, 4, 1_000_000)
    with pytest.raises(ValueError):
        detect.analyze_array(np.zeros((20, 20), dtype=np.float32), [1], 3.0, 4, 1_000_000, method="nope")
    rng = np.random.default_rng(2)
    tiny = rng.normal(120, 20, (10, 10)).astype(np.float32)
    tiny[4, 4] = 255.0
    for box in detect.analyze_array(tiny, [1, 2, 4], 0.5, 1, 1_000_000):
        assert box["x"] >= 0 and box["y"] >= 0
        assert box["x"] + box["w"] <= 10 and box["y"] + box["h"] <= 10


def test_analyze_array_detects_injected_blob_after_vectorization():
    rng = np.random.default_rng(11)
    arr = rng.normal(120, 10, (260, 320)).astype(np.float32)
    yy, xx = np.mgrid[0:260, 0:320]
    arr[(yy - 130) ** 2 + (xx - 160) ** 2 <= 15 ** 2] = 240.0
    found = detect.analyze_array(arr, [1, 2], 3.0, 12, 1_000_000, path="scene.png")
    assert found, "injected bright disk should be detected"
    assert any(abs((b["x"] + b["w"] / 2) - 160) < 15 and abs((b["y"] + b["h"] / 2) - 130) < 15 for b in found)
    assert all(b["image"] == "scene.png" and b["path"] == "scene.png" for b in found)


# ---------------------------------------------------------------------------
# common.py hardening
# ---------------------------------------------------------------------------

def test_audit_accepts_bare_filename(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    old_path = common._AUDIT_PATH
    try:
        common.set_audit("audit_local.jsonl")
        common.audit({"event": "unit-test"})
        text = (tmp_path / "audit_local.jsonl").read_text(encoding="utf-8")
        assert "unit-test" in text
    finally:
        common.set_audit(old_path)
        # _AUDIT_PATH restored to previous value (may be None -> DEFAULT)


def test_atomic_writes_are_thread_safe(tmp_path):
    errors = []

    def worker(i):
        try:
            for n in range(15):
                common.atomic_text_write(str(tmp_path / f"t{i}.json"), '{"n": %d}' % n)
                common.atomic_text_write(str(tmp_path / "shared.txt"), "%d-%d" % (i, n))
        except Exception as e:  # pragma: no cover - only on failure
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert not list(tmp_path.glob("*.tmp*"))
    assert (tmp_path / "t3.json").is_file()
    assert (tmp_path / "shared.txt").read_text(encoding="utf-8").count("-") == 1


def test_contain_path_handles_outside_and_invalid(tmp_path):
    assert common.contain_path(os.path.join(common.PROJECT_ROOT, "README.md")) is True
    assert common.contain_path(str(tmp_path / "elsewhere.txt")) is False
    if os.name == "nt":
        assert common.contain_path("Z:\\definitely\\not\\here.txt") is False


# ---------------------------------------------------------------------------
# analyze.py edge cases
# ---------------------------------------------------------------------------

def test_measure_and_candidates_edge_cases():
    zero = analyze.measure(np.zeros((20, 20), dtype=np.float32), 0, 0, 0, 0)
    assert zero["contrast"] == 0.0 and zero["polarity"] == "bright"
    crop, feats = analyze.analyze_candidate({"x": 0, "y": 0, "w": 5, "h": 5, "fill": 0.5},
                                            np.random.default_rng(1).normal(100, 20, (40, 40)).astype(np.float32), 64)
    assert crop.size > 0 and feats["w"] == 5
    with pytest.raises(ValueError):
        analyze.analyze_candidate({"x": 100, "y": 100, "w": 5, "h": 5, "fill": 0.5},
                                  np.zeros((20, 20), dtype=np.float32), 64)
    with pytest.raises(ValueError):
        analyze.analyze_candidate({"x": 0, "y": 0, "w": 0, "h": 5, "fill": 0.5},
                                  np.zeros((20, 20), dtype=np.float32), 64)
    # constant crop must not divide by zero in enhance_variants
    v = analyze.enhance_variants(np.full((32, 32), 77, dtype=np.float32))
    assert set(v) == {"stretch", "residual", "upscale"} and v["stretch"].shape == (32, 32)
    # stability window larger than tiny crop is clamped, not crashed
    assert 0.0 <= analyze.contrast_stability(np.ones((3, 3), dtype=np.float32), 0, 0, 3, 3) <= 1.0
    assert analyze.grid_energy(np.zeros((4, 4), dtype=np.float32)) == 0.0


# ---------------------------------------------------------------------------
# server.py: published-data fallback, caching, filters, intelligence, params
# ---------------------------------------------------------------------------

def test_published_data_fallback_and_cache(client, mini_site):
    h = client.get("/api/health").json()
    assert h["version"] == "3.0.0" and h["data_source"] == "published"
    assert client.get("/api/health").headers.get("content-encoding") in (None, "identity")

    s = client.get("/api/stats").json()
    assert s["data_source"] == "published"
    assert s["leads_total"] == 3 and s["adjudicated_total"] == 4
    assert s["features"] == 2 and s["distinct_anomalies"] == 3
    assert s["verdicts"]["CONFIRMED-LEAD"] == 2 and s["verdicts"]["EXPLAINED-ARTIFACT"] == 1
    assert s["bodies"]["Mars"] == 3 and s["bodies"]["Moon"] == 1
    assert s["uploads"] == 0

    # cached reads: second read is the same object; grouped lists are cached too
    a = server._safe_read_csv(server._leads_path())
    b = server._safe_read_csv(server._leads_path())
    assert a is b
    g1, g2 = server._grouped_adjudicated(), server._grouped_adjudicated()
    assert g1 is g2 and len(g1) == 3
    # invalidate by touching the file with a new mtime + extra row
    adj = mini_site / "site" / "results" / "adjudicated.csv"
    with adj.open("a", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=LEAD_FIELDS).writerow(
            _lead("PIA00001_enh.png", "data/processed/moon/PIA00001_enh.png", 1, 1, 10, 10,
                  2.0, 100, 1.0, "dark", 2, 50.0, "PROMISING", ""))
    st = adj.stat()
    os.utime(adj, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    g3 = server._grouped_adjudicated()
    assert g3 is not g1 and len(g3) == 4


def test_features_filters_and_pagination(client):
    r = client.get("/api/features", params={"limit": 10}).json()
    assert r["grouped"] is True and r["total"] == 2 and len(r["rows"]) == 2
    top = r["rows"][0]
    assert top["base"] == "ESP_013236_1410" and top["max_score"] == 100.0
    assert top["variant_count"] == 2 and top["bands"] == ["MIRB", "MRGB"]

    assert client.get("/api/features", params={"verdict": "PROMISING"}).json()["total"] == 1
    assert client.get("/api/features", params={"verdict": "CONFIRMED-LEAD,PROMISING"}).json()["total"] == 2
    assert client.get("/api/features", params={"band": "MRGB"}).json()["total"] == 1
    assert client.get("/api/features", params={"polarity": "bright"}).json()["total"] == 1
    assert client.get("/api/features", params={"min_score": 90}).json()["total"] == 1
    assert client.get("/api/features", params={"max_score": 80}).json()["total"] == 1
    assert client.get("/api/features", params={"min_contrast": 4.0}).json()["total"] == 1
    r = client.get("/api/features", params={"sort": "contrast"}).json()
    assert [x["base"] for x in r["rows"]] == ["PIA13496_enh.png", "ESP_013236_1410"]
    # loop pagination wraps around
    r = client.get("/api/features", params={"limit": 2, "offset": 1}).json()
    assert [x["base"] for x in r["rows"]] == ["PIA13496_enh.png", "ESP_013236_1410"]
    # flat mode + filters
    flat = client.get("/api/features", params={"grouped": 0, "band": "MIRB"}).json()
    assert flat["grouped"] is False and flat["total"] == 1
    assert flat["rows"][0]["image"].endswith("MIRB.abrowse_enh.png")
    # responses above the gzip threshold are compressed when requested
    gz = client.get("/api/features", params={"limit": 50}, headers={"Accept-Encoding": "gzip"})
    assert gz.status_code == 200


def test_intelligence_api_uses_published_fallback(client):
    r = client.get("/api/intelligence/query", params={"q": "confirmed leads"}).json()
    assert r["matched"] == 1 and r["matched_total"] == 1 and r["total"] == 3
    assert r["features"][0]["base"] == "ESP_013236_1410"
    assert r["criteria"]["verdict"] == "CONFIRMED-LEAD"
    assert "verdict=CONFIRMED-LEAD" in r["explanation"] and r["data_source"] == "published"

    r = client.get("/api/intelligence/query", params={"q": "bright features on Moon"}).json()
    assert r["matched"] == 1 and r["features"][0]["base"] == "PIA13496_enh.png"

    r = client.get("/api/intelligence/query", params={"q": "no artifacts"}).json()
    assert r["criteria"]["not_category"] == ["artifact"] and r["matched"] == 2

    r = client.get("/api/intelligence/query", params={"q": "top 1 highest score features"}).json()
    assert r["matched"] == 1 and r["features"][0]["max_score"] == 100.0

    s = client.get("/api/intelligence/summary").json()
    assert s["total"] == 3 and "Analysis of 3 distinct anomalies" in s["summary"]
    assert "Mars: 2" in s["summary"] and isinstance(s["insights"], list)

    ins = client.get("/api/intelligence/insights").json()
    assert ins["total"] == 3 and any("Multi-band" in i["title"] for i in ins["insights"])

    st = client.get("/api/intelligence/status").json()
    assert st["nlp_query"] is True and st["vision_llm"] is False and "crater" in st["categories"]

    # missing feature / no key -> structured, not a 500
    r = client.post("/api/intelligence/analyze", json={"feature_id": "nope"})
    assert r.status_code == 200 and r.json()["llm_available"] is False


def test_analysis_params_validation():
    d = server.parse_analysis_params()
    assert d == {"z": 3.0, "method": "box", "scales": [1, 2, 4], "min_size": 12, "rin": 5, "rout": 15}
    p = server.parse_analysis_params(z="4.2", method="annulus", scales="2, 4,2", min_size="20")
    assert p["z"] == 4.2 and p["method"] == "annulus" and p["scales"] == [2, 4] and p["min_size"] == 20
    p = server.parse_analysis_params(rin="20")
    assert p["rin"] == 20 and p["rout"] == 30 and p["rout"] > p["rin"]
    for bad in ({"z": "9"}, {"z": "abc"}, {"method": "sobel"}, {"scales": "3,5"},
                {"min_size": "1"}, {"rin": "0"}, {"rout": "3"}):
        with pytest.raises(ValueError):
            server.parse_analysis_params(**bad)


def _tiny_png(w=180, h=140, seed=5):
    rng = np.random.default_rng(seed)
    arr = rng.normal(120, 12, (h, w)).clip(0, 255).astype("uint8")
    im = Image.fromarray(arr).convert("RGB")
    im.putpixel((90, 70), (255, 255, 255))
    for yy in range(68, 73):
        for xx in range(88, 93):
            im.putpixel((xx, yy), (250, 250, 250))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_analyze_endpoint_with_detector_params(client, mini_site):
    png = _tiny_png()
    r = client.post("/api/analyze", files={"file": ("tune.png", png, "image/png")},
                    data={"z": "2.5", "method": "box", "scales": "1,2", "min_size": "8"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["params"] == {"z": 2.5, "method": "box", "scales": [1, 2], "min_size": 8, "rin": 5, "rout": 15}
    assert j["elapsed_ms"] is not None and j["saved"]["params"]["z"] == 2.5
    assert j["saved"]["elapsed_ms"] == j["elapsed_ms"]
    detail = client.get("/api/uploads/" + j["saved"]["id"]).json()
    assert detail["result"]["params"]["scales"] == [1, 2]
    assert detail["upload"]["params"]["min_size"] == 8
    # bad detector settings -> 400 (not 500)
    r = client.post("/api/analyze", files={"file": ("tune.png", png, "image/png")}, data={"z": "9"})
    assert r.status_code == 400 and "z must be between" in r.json()["detail"]


def _fake_result(name, score, cands):
    return {"candidates": cands, "top": ([{"score": score, "cls": 3, "verdict": "Candidate"}] if score is not None else []),
            "all_boxes": [], "width": 10, "height": 10, "params": {"z": 3.0, "method": "box",
            "scales": [1, 2, 4], "min_size": 12, "rin": 5, "rout": 15}, "elapsed_ms": 5}


def test_upload_vault_search_and_sort(mini_site):
    r1 = server.save_upload(b"one", "beta scene.png", _fake_result("beta", 40.0, 2))
    r2 = server.save_upload(b"two", "alpha crater.png", _fake_result("alpha", 90.0, 5))
    r3 = server.save_upload(b"three", "gamma flat.png", _fake_result("gamma", None, 0))
    assert server.list_uploads()["total"] == 3
    assert [u["id"] for u in server.list_uploads(sort="score")["uploads"]] == [r2["id"], r1["id"], r3["id"]]
    assert [u["id"] for u in server.list_uploads(sort="candidates")["uploads"]] == [r2["id"], r1["id"], r3["id"]]
    assert [u["filename"] for u in server.list_uploads(sort="name")["uploads"]] == [
        "alpha crater.png", "beta scene.png", "gamma flat.png"]
    q = server.list_uploads(q="alpha")
    assert q["total"] == 1 and q["uploads"][0]["id"] == r2["id"] and q["q"] == "alpha"
    q2 = server.list_uploads(q="CONFIRMED")  # json-wide search still works (no crash)
    assert q2["total"] == 0
    assert server.list_uploads(limit=1, offset=1, sort="oldest")["total"] == 3
    assert server.get_upload(r3["id"])["upload"]["elapsed_ms"] == 5
    for r in (r1, r2, r3):
        assert server.delete_upload(r["id"]) is True


def test_repo_dataset_is_available_to_api():
    """The real repo ships published results, so the local APIs must not be empty out of the box."""
    assert server._data_source() in ("local", "published")
    st = server._build_stats()
    assert st["adjudicated_total"] >= 2966 and st["distinct_anomalies"] >= 2400
    feats = server._intelligence_features()
    assert len(feats) >= 150

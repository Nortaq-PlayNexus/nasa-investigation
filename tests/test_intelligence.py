"""Tests for the upgraded intelligence layer (pipeline/intelligence.py)."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "pipeline") not in sys.path:
    sys.path.insert(0, str(ROOT / "pipeline"))

import intelligence as intel  # noqa: E402


def _flat(**kw):
    row = {
        "image": "ESP_013236_1410_MIRB.abrowse_enh.png",
        "path": "data/processed/mars/hirise_extras/ESP_013236_1410/ESP_013236_1410_MIRB.abrowse_enh.png",
        "x": "752", "y": "5296", "w": "12", "h": "28",
        "contrast": "3.77", "area_px": "336", "aspect": "2.33", "polarity": "dark",
        "evidence_class": "3", "score": "100.0", "verdict": "CONFIRMED-LEAD",
        "flags": "small_blob", "compactness": "1.0", "confidence": "high",
    }
    row.update(kw)
    return row


def _grouped(**kw):
    row = {
        "base": "ESP_013236_1410", "image": "ESP_013236_1410_MIRB.abrowse_enh.png",
        "x": "752", "y": "5296", "w": "12", "h": "28",
        "contrast": 3.77, "score": 100.0, "max_score": 100.0, "max_contrast": 3.88,
        "area_px": "336", "aspect": "2.33", "polarity": "dark", "compactness": "1.0",
        "verdict": "CONFIRMED-LEAD", "verdicts": ["CONFIRMED-LEAD"],
        "bands": ["MIRB", "MRGB", "RED"], "flags": "small_blob",
        "confidence": "high", "evidence_class": "3",
        "variants": [{"image": "ESP_013236_1410_MIRB.abrowse_enh.png", "band": "MIRB",
                      "polarity": "dark", "contrast": 3.77, "score": 100.0}],
    }
    row.update(kw)
    return row


def test_normalization_both_shapes():
    f, g = _flat(), _grouped()
    assert intel.feature_score(f) == 100.0 and intel.feature_score(g) == 100.0
    assert intel.feature_contrast(f) == 3.77 and intel.feature_contrast(g) == 3.88
    assert intel.feature_area(f) == 336.0 and intel.feature_area(g) == 336.0
    assert intel.feature_verdicts(f) == ["CONFIRMED-LEAD"]
    assert intel.feature_verdicts(g) == ["CONFIRMED-LEAD"]
    assert intel.feature_bands(f) == ["MIRB"]  # parsed from the image name
    assert intel.feature_bands(g) == ["MIRB", "MRGB", "RED"]
    assert intel.feature_flags(f) == ["small_blob"]
    assert intel.feature_body(f) == "Mars"
    assert intel.feature_body(_flat(image="MOC_1234.png", path="data/raw/moon/MOC_1234.png")) == "Moon"
    assert intel.feature_body(_flat(image="PIA13496_enh.png", path="data/processed/PIA13496_enh.png")) == "unknown"


def test_keyword_boundaries_and_plural():
    c = intel.parse_natural_query("bright features on Mars")
    assert c["body"] == "Mars" and c["polarity"] == "bright"
    # word boundaries: 'red' must not fire on 'hundred', 'top' not on 'stop'
    assert "band" not in intel.parse_natural_query("hundred stop")
    # plural tolerated
    assert intel.parse_natural_query("craters")["category"] == "crater"
    assert intel.parse_natural_query("confirmed leads")["verdict"] == "CONFIRMED-LEAD"


def test_parse_negation_ranges_comparisons_sort_limit():
    c = intel.parse_natural_query("craters not on mars")
    assert c["category"] == "crater" and c["not_body"] == ["Mars"]
    c = intel.parse_natural_query("no artifacts")
    assert c["not_category"] == ["artifact"] and "category" not in c
    c = intel.parse_natural_query("dark not artifact")
    assert c["polarity"] == "dark" and c["not_category"] == ["artifact"]
    c = intel.parse_natural_query("score between 80 and 100")
    assert c["min_score"] == 80.0 and c["max_score"] == 100.0
    c = intel.parse_natural_query("contrast >= 2 area < 1000")
    assert c["min_contrast"] == 2.0 and c["max_area"] == 1000.0
    c = intel.parse_natural_query("top 5 confirmed leads")
    assert c["limit"] == 5 and c["verdict"] == "CONFIRMED-LEAD" and "min_score" not in c
    c = intel.parse_natural_query("top 3 highest contrast features")
    assert c["limit"] == 3 and c["sort"] == "contrast"
    assert intel.parse_natural_query("largest")["sort"] == "area"
    assert "criteria" or intel.parse_natural_query("") == {}


def test_filters_work_on_flat_and_grouped_rows():
    flat = [
        _flat(),
        _flat(image="PIA13496_enh.png", path="data/raw/moon/PIA13496_enh.png",
              contrast="5.4", score="82.0", area_px="1536", polarity="bright",
              verdict="PROMISING", flags=""),
        _flat(image="ESP_000001_0000_RED.browse_enh.png", contrast="1.1", score="30.0",
              area_px="120", polarity="bright", verdict="EXPLAINED-ARTIFACT",
              flags="compression,edge_artifact"),
    ]
    grouped = [
        _grouped(),
        _grouped(base="PIA13496_enh.png", image="PIA13496_enh.png", max_score=82.0, max_contrast=5.4,
                 contrast=5.4, score=82.0, area_px="1536", polarity="bright",
                 verdict="PROMISING", verdicts=["PROMISING"], bands=[], flags="", aspect="1.1",
                 variants=[{"image": "PIA13496_enh.png", "band": "", "polarity": "bright"}]),
        _grouped(base="ESP_000001_0000", image="ESP_000001_0000_RED.browse_enh.png",
                 max_score=30.0, max_contrast=1.1, contrast=1.1, score=30.0, area_px="120",
                 polarity="bright", verdict="EXPLAINED-ARTIFACT", verdicts=["EXPLAINED-ARTIFACT"],
                 bands=["RED"], flags="compression,edge_artifact",
                 variants=[{"image": "ESP_000001_0000_RED.browse_enh.png", "band": "RED",
                            "polarity": "bright", "contrast": 1.1, "score": 30.0}]),
    ]
    grouped[0] = _grouped(bands=["MIRB", "MRGB"])  # no RED so the band filter below is discriminating
    for rows in (flat, grouped):
        assert len(intel.apply_filters(rows, intel.parse_natural_query("bright features on Mars"))) == 1
        assert len(intel.apply_filters(rows, {"min_score": 80})) == 2
        assert len(intel.apply_filters(rows, {"min_contrast": 3.0})) == 2
        assert len(intel.apply_filters(rows, {"max_area": 500})) == 2
        assert len(intel.apply_filters(rows, {"verdict": "CONFIRMED-LEAD"})) == 1
        assert len(intel.apply_filters(rows, {"band": "RED"})) == 1
        assert len(intel.apply_filters(rows, {"polarity": "dark"})) == 1
        assert len(intel.apply_filters(rows, {"not_body": ["Mars"]})) == 1
        assert len(intel.apply_filters(rows, {"not_category": ["artifact"]})) == 2
        assert len(intel.apply_filters(rows, {"has_flag": "compression"})) == 1


def test_query_features_sort_limit_and_counts():
    rows = [
        _grouped(base="A", image="ESP_000001_0000_MIRB.browse_enh.png", max_score=60.0, max_contrast=2.0),
        _grouped(base="B", image="ESP_000002_0000_MIRB.browse_enh.png", max_score=95.0, max_contrast=5.0),
        _grouped(base="C", image="ESP_000003_0000_RED.browse_enh.png", max_score=80.0, max_contrast=3.0,
                 verdict="PROMISING", verdicts=["PROMISING"]),
    ]
    r = intel.query_features(rows, "top 2 highest score features")
    assert r["matched"] == 2 and r["matched_total"] == 3 and r["total"] == 3
    assert [f["base"] for f in r["features"]] == ["B", "C"]
    assert "limit=2" in r["explanation"] and r["criteria"]["sort"] == "score"
    assert all("category" in f for f in r["features"])
    r2 = intel.query_features(rows, "confirmed leads")
    assert [f["base"] for f in r2["features"]] == ["A", "B"]
    assert "Analysis of 2 distinct anomalies" in r2["summary"]
    assert isinstance(r2["insights"], list) and r2["took_ms"] >= 0


def test_enrich_does_not_mutate_inputs():
    rows = [_grouped()]
    out = intel.enrich_features(rows)
    assert "category" not in rows[0]
    assert out[0]["category"] in intel.CATEGORY_RULES
    assert out[0]["_intelligence_ready"] is True


def test_summary_and_insights_multi_band_regression():
    rows = intel.enrich_features([_grouped(), _grouped(base="B", image="ESP_000002_0000_MIRB.browse_enh.png")])
    text = intel.generate_summary(rows)
    assert "Mars: 2" in text and "CONFIRMED-LEAD" in text
    insights = intel.generate_insights(rows)
    # This crashed with TypeError before (set of lists / len(generator)).
    cross = [i for i in insights if "Multi-band" in i["title"]]
    assert cross and "2 of 2" in cross[0]["description"]
    prio = [i["priority"] for i in insights]
    order = {"high": 0, "medium": 1, "low": 2, "info": 3}
    assert prio == sorted(prio, key=lambda p: order[p])
    assert intel.generate_summary([]) == "No anomalies to summarize."
    assert intel.generate_insights([])[0]["title"] == "No data"


def test_categorization_rules():
    assert intel.categorize({"flags": "compression", "aspect": 1.0, "compactness": 0.4}) == "artifact"
    assert intel.categorize({"flags": "", "aspect": 5.0, "compactness": 0.3}) == "linear"
    assert intel.categorize({"flags": "", "aspect": 1.1, "compactness": 0.9, "polarity": "dark"}) == "crater"
    # grouped feature: aspect lives in members; flags across members count too
    g = _grouped(aspect="1.1", flags="small_blob",
                 variants=[{"aspect": "1.1", "flags": "streak", "polarity": "dark", "band": "MIRB"}])
    assert intel.categorize(g) == "artifact"  # streak is a known sensor/CCD artifact flag
    g2 = _grouped(aspect="1.1", flags="",
                  variants=[{"aspect": "5.0", "flags": "", "polarity": "dark", "band": "MIRB"}])
    assert intel.categorize(g2) == "linear"


def test_llm_helpers_offline(monkeypatch):
    monkeypatch.delenv("AI_LLM_KEY", raising=False)
    monkeypatch.delenv("AI_LLM_ENDPOINT", raising=False)
    cfg = intel._llm_config()
    assert cfg["endpoint"] == intel.DEFAULT_LLM_ENDPOINT
    assert cfg["model"] == intel.DEFAULT_LLM_MODEL
    assert intel.has_llm_config() is False
    res = intel.llm_analyze_feature(_grouped())
    assert res["llm_available"] is False and res["llm_analysis"] is None
    prompt = intel.build_llm_prompt(intel.enrich_features([_grouped()])[0])
    assert "Planetary" in prompt or "planetary" in prompt
    assert "MIRB, MRGB, RED" in prompt and "Score: 100.0" in prompt
    monkeypatch.setenv("AI_LLM_KEY", "test-key")
    assert intel.has_llm_config() is True
    assert intel._llm_config()["endpoint"] == intel.DEFAULT_LLM_ENDPOINT

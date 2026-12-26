"""AI-powered intelligence layer for NASA Investigation (v3).

Provides:
- Natural language query parsing -> filter criteria (with negation, ranges,
  comparisons, sorting and limits)
- Smart anomaly categorization (crater, boulder, albedo, linear, artifact, irregular)
- Semantic search across findings and metadata
- Vision LLM integration for per-anomaly reasoning
- AI-generated summary generation
- Smart recommendations and insights

Works on BOTH data shapes used in this project:
  * flat pipeline CSV rows  (score, contrast, area_px, verdict, image, flags, ...)
  * grouped API features    (max_score, max_contrast, area_px, verdicts, bands, variants, ...)

All AI features work offline (local rules) unless an LLM API key is configured.
"""

import json
import os
import re
import sys
import time
from pathlib import Path


# ---------------------------------------------------------------------------
# Project root (works in dev and frozen modes)
# ---------------------------------------------------------------------------

def _root():
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        p = Path(sys._MEIPASS)
        if (p / "config" / "pipeline.json").exists():
            return p
        return Path(sys.executable).resolve().parent if hasattr(sys, "executable") else p
    return Path(__file__).resolve().parents[1]

ROOT = _root()
PIPELINE_DIR = ROOT / "pipeline"
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

DEFAULT_LLM_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_LLM_MODEL = "meta-llama/llama-3.2-90b-vision-instruct"


# ---------------------------------------------------------------------------
# 0. Feature normalization (works on flat CSV rows and grouped API features)
# ---------------------------------------------------------------------------

def _fnum(value):
    """Float or None; empty strings and booleans are not numbers."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _tokens(value):
    """Flatten a string / list / nested list into a list of non-empty tokens."""
    if not value:
        return []
    if isinstance(value, (list, tuple, set)):
        out = []
        for item in value:
            out.extend(_tokens(item))
        return out
    return [t for t in re.split(r"[,\s;/]+", str(value)) if t]


_BAND_RE = re.compile(r"_(MIRB|MRGB|RED|IRB|RGB)(?:\.|_)", re.IGNORECASE)


def feature_score(feature):
    """Best interest/adjudication score for either data shape."""
    v = _fnum(feature.get("max_score"))
    if v is None:
        v = _fnum(feature.get("score"))
    return 0.0 if v is None else v


def feature_contrast(feature):
    """Best contrast for either data shape."""
    v = _fnum(feature.get("max_contrast"))
    if v is None:
        v = _fnum(feature.get("contrast"))
    return 0.0 if v is None else v


def feature_area(feature):
    """Pixel area for either data shape (``area_px`` preferred, ``area`` fallback)."""
    v = _fnum(feature.get("area_px"))
    if v is None:
        v = _fnum(feature.get("area"))
    return 0.0 if v is None else v


def feature_verdicts(feature):
    """All verdicts attached to a feature (grouped features may carry several)."""
    out = []
    for v in _tokens(feature.get("verdicts")):
        if v and v not in out:
            out.append(v)
    if not out:
        v = feature.get("verdict")
        if v:
            out.append(str(v))
    if not out:
        for m in feature.get("variants") or feature.get("members") or []:
            v = m.get("verdict") if isinstance(m, dict) else None
            if v and v not in out:
                out.append(str(v))
    return out


def feature_bands(feature):
    """All band/variant names attached to a feature (falls back to parsing the image name)."""
    out = []
    for b in _tokens(feature.get("bands")):
        if b.upper() not in out:
            out.append(b.upper())
    for m in feature.get("variants") or feature.get("members") or []:
        if isinstance(m, dict):
            for b in _tokens(m.get("band")):
                if b.upper() not in out:
                    out.append(b.upper())
    if not out:
        for name in (feature.get("image"), feature.get("base")):
            m = _BAND_RE.search(str(name or ""))
            if m:
                out.append(m.group(1).upper())
                break
    return out


def feature_flags(feature):
    """All artifact flags (including members' flags) as lower-case tokens."""
    out = []
    for fl in _tokens(feature.get("flags")):
        fl = fl.lower()
        if fl not in out:
            out.append(fl)
    for m in feature.get("variants") or feature.get("members") or []:
        if isinstance(m, dict):
            for fl in _tokens(m.get("flags")):
                fl = fl.lower()
                if fl not in out:
                    out.append(fl)
    return out


def feature_body(feature):
    """'Mars', 'Moon' or 'unknown' derived from explicit body or image/path names."""
    explicit = feature.get("_body") or feature.get("body")
    if explicit:
        return str(explicit)
    hay = ("%s %s" % (feature.get("image", ""), feature.get("path", ""))).lower()
    image = str(feature.get("image", ""))
    if re.match(r"^(ESP|PSP|ORB)_", image) or "hirise" in hay or "mars" in hay:
        return "Mars"
    if "moon" in hay or "lunar" in hay or "lroc" in hay or image.startswith(("MOC_", "MET_", "ML_")):
        return "Moon"
    return "unknown"


def _member_polarities(feature):
    pols = []
    for m in [feature] + list(feature.get("variants") or []) + list(feature.get("members") or []):
        if isinstance(m, dict) and m.get("polarity"):
            pols.append(str(m["polarity"]).lower())
    return pols


# ---------------------------------------------------------------------------
# 1. Natural Language Query Engine
# ---------------------------------------------------------------------------

# Keyword -> field/value mapping for deterministic query parsing.
# Matching uses word boundaries (with optional plural 's'), longest phrases first.
QUERY_KEYWORDS = {
    # Body / target
    "mars": {"body": "Mars"},
    "moon": {"body": "Moon"},
    "lunar": {"body": "Moon"},
    "red planet": {"body": "Mars"},
    "earth neighbor": {"body": "Moon"},

    # Verdicts
    "confirmed": {"verdict": "CONFIRMED-LEAD"},
    "lead": {"verdict": "CONFIRMED-LEAD"},
    "leads": {"verdict": "CONFIRMED-LEAD"},
    "promising": {"verdict": "PROMISING"},
    "terrain": {"verdict": "TERRAIN"},
    "noise": {"verdict": "NOISE"},
    "weak": {"verdict": "WEAK"},
    "explained": {"verdict": "EXPLAINED-ARTIFACT"},
    "explained-artifact": {"verdict": "EXPLAINED-ARTIFACT"},
    "artifact": {"category": "artifact"},
    "artifacts": {"category": "artifact"},
    "debunked": {"verdict": "EXPLAINED-ARTIFACT"},
    "fake": {"verdict": "EXPLAINED-ARTIFACT"},
    "real": {"verdict": "CONFIRMED-LEAD"},

    # Band / variant
    "mirb": {"band": "MIRB"},
    "mrgb": {"band": "MRGB"},
    "red": {"band": "RED"},
    "black white": {"band": "MIRB"},
    "bw": {"band": "MIRB"},
    "color": {"band": "MRGB"},
    "colour": {"band": "MRGB"},

    # Polarity
    "bright": {"polarity": "bright"},
    "dark": {"polarity": "dark"},
    "light": {"polarity": "bright"},

    # Scoring
    "high score": {"min_score": 80},
    "top": {"min_score": 80},
    "excellent": {"min_score": 90},
    "good": {"min_score": 60},
    "poor": {"max_score": 40},

    # Size descriptors
    "small": {"max_area": 500},
    "tiny": {"max_area": 200},
    "large": {"min_area": 5000},
    "huge": {"min_area": 20000},
    "big": {"min_area": 5000},
    "medium": {"min_area": 500, "max_area": 5000},

    # Feature categories (see CATEGORY_RULES)
    "crater": {"category": "crater"},
    "craters": {"category": "crater"},
    "boulder": {"category": "boulder"},
    "boulders": {"category": "boulder"},
    "albedo": {"category": "albedo"},
    "shadow": {"category": "shadow"},
    "linear": {"category": "linear"},
    "streak": {"category": "linear"},
    "grid": {"category": "artifact"},
    "irregular": {"category": "irregular"},
    "round": {"category": "crater"},
    "roundish": {"category": "crater"},

    # Quality
    "sharp": {"min_contrast": 3.0},
    "fuzzy": {"max_contrast": 1.5},
    "high contrast": {"min_contrast": 3.0},
    "low contrast": {"max_contrast": 1.5},

    # Sorting intents
    "highest score": {"sort": "score"},
    "best score": {"sort": "score"},
    "lowest score": {"sort": "score_asc"},
    "highest contrast": {"sort": "contrast"},
    "lowest contrast": {"sort": "contrast_asc"},
    "largest": {"sort": "area"},
    "biggest": {"sort": "area"},
    "smallest": {"sort": "area_asc"},

    # Compound / intent
    "interesting": {"min_score": 70, "min_contrast": 2.0},
    "suspicious": {"min_score": 60},
    "everything": {},
}

_NEGATION_PREFIXES = ("not", "no", "without", "excluding", "exclude", "minus")


def _kw_pattern(keyword):
    """Word-boundary regex for a keyword (allows a plural 's' on the last word)."""
    words = [re.escape(w) for w in keyword.split()]
    return r"\b" + r"\s+".join(words) + r"s?\b"


_KEYWORD_PATTERNS = [(kw, _kw_pattern(kw)) for kw in QUERY_KEYWORDS]


def _parse_keywords(text):
    """Return criteria contributed by keywords in ``text`` (longest phrases win)."""
    criteria = {}
    q = " ".join(str(text or "").lower().split())
    if not q:
        return criteria
    order = sorted(_KEYWORD_PATTERNS, key=lambda kv: (-len(kv[0]), kv[0]))
    for kw, pattern in order:
        if not re.search(pattern, q):
            continue
        entry = QUERY_KEYWORDS[kw]
        if not entry:
            continue
        for field, val in entry.items():
            if field in criteria and isinstance(criteria[field], (int, float)) and isinstance(val, (int, float)):
                # Numeric bounds merge to the tightest window.
                if field.startswith("min"):
                    criteria[field] = max(criteria[field], val)
                elif field.startswith("max"):
                    criteria[field] = min(criteria[field], val)
            elif field not in criteria:
                criteria[field] = val
    return criteria


def _extract_negations(q):
    """Split "not X / no X / without X / exclude X" spans into (positive_text, [negated_text])."""
    pattern = r"\b(?:%s)\s+([a-z][a-z0-9 _-]*)" % "|".join(_NEGATION_PREFIXES)
    negated = []
    removed = []

    def _collect(match):
        span = match.group(0)
        removed.append((match.start(), match.start() + len(span)))
        negated.append(match.group(1).strip())
        return " "

    # Find non-overlapping negated spans; keep the remainder as the positive query.
    pos_q = re.sub(pattern, _collect, q)
    return pos_q, negated


def parse_natural_query(query):
    """Parse a natural language query into filter criteria.

    Supports:
      - keywords:  "bright features on Mars" -> {"body": "Mars", "polarity": "bright"}
      - negation:  "craters not on mars" / "no artifacts" -> not_body / not_category
      - ranges:    "score between 50 and 80", "contrast 2 to 4", "area 100-500"
      - compares:  "score > 50", "contrast >= 2", "area < 1000", "score = 90"
      - sorting:   "highest score", "lowest contrast", "largest"
      - limits:    "top 5 craters", "show me 10 bright features"

    Returns a criteria dict; keys starting with "_" are internal.
    """
    if not query:
        return {}
    q = " ".join(str(query).lower().split())
    criteria = {}

    # 1. Negation spans first so their terms do not leak into positive criteria.
    pos_q, negated = _extract_negations(q)

    # 2. Explicit "top N" / "first N" / "show N" limits (also removes bare "top").
    limit_match = re.search(r"\b(?:top|first|show(?:\s+me)?|limit|best)\s+(\d{1,3})\b", pos_q)
    if limit_match:
        n = int(limit_match.group(1))
        if n > 0:
            criteria["limit"] = min(n, 500)
        pos_q = pos_q[:limit_match.start()] + " " + pos_q[limit_match.end():]

    # 3. Ranges & comparisons.
    criteria.update(_parse_ranges(pos_q))
    criteria.update(_parse_comparisons(pos_q))

    # 4. Positive keywords.
    pos = _parse_keywords(pos_q)
    for field, val in pos.items():
        if field in criteria and isinstance(criteria[field], (int, float)) and isinstance(val, (int, float)):
            if field.startswith("min"):
                criteria[field] = max(criteria[field], val)
            elif field.startswith("max"):
                criteria[field] = min(criteria[field], val)
            else:
                criteria[field] = val
        elif field not in criteria:
            criteria[field] = val

    # 5. Negated keywords -> not_<field> lists.
    for neg_text in negated:
        neg_criteria = _parse_keywords(neg_text)
        neg_criteria.update(_parse_ranges(neg_text))
        neg_criteria.update(_parse_comparisons(neg_text))
        for field, val in neg_criteria.items():
            key = "not_" + field
            criteria.setdefault(key, [])
            if val not in criteria[key]:
                criteria[key].append(val)

    criteria["_query_text"] = q
    return criteria


def _parse_ranges(q):
    """Parse 'score between 50 and 80', 'contrast 2 to 4', 'area 100-500'."""
    criteria = {}
    pattern = (r"\b(score|contrast|area)\b\s*(?:between\s+)?(\d+(?:\.\d+)?)"
               r"\s*(?:and|to|-|\.\.)\s*(\d+(?:\.\d+)?)")
    for m in re.finditer(pattern, q):
        field = m.group(1)
        lo, hi = float(m.group(2)), float(m.group(3))
        if lo > hi:
            lo, hi = hi, lo
        key_lo, key_hi = "min_" + field, "max_" + field
        criteria[key_lo] = max(criteria.get(key_lo, lo), lo)
        criteria[key_hi] = min(criteria.get(key_hi, hi), hi)
    return criteria


def _parse_comparisons(q):
    """Parse 'score > 50', 'contrast >= 2', 'area < 1000', 'score = 90'."""
    criteria = {}
    patterns = [
        (r"\b(score|contrast|area)\b\s*>=\s*(\d+(?:\.\d+)?)", "min"),
        (r"\b(score|contrast|area)\b\s*<=\s*(\d+(?:\.\d+)?)", "max"),
        (r"\b(score|contrast|area)\b\s*>\s*(\d+(?:\.\d+)?)", "min"),
        (r"\b(score|contrast|area)\b\s*<\s*(\d+(?:\.\d+)?)", "max"),
        (r"\b(score|contrast|area)\b\s*(?:=|==)\s*(\d+(?:\.\d+)?)", "exact"),
    ]
    for pattern, prefix in patterns:
        m = re.search(pattern, q)
        if not m:
            continue
        field = m.group(1)
        val = float(m.group(2))
        if prefix == "exact":
            criteria["min_" + field] = val
            criteria["max_" + field] = val
        else:
            key = "%s_%s" % (prefix, field)
            if prefix == "min":
                criteria[key] = max(criteria.get(key, val), val)
            else:
                criteria[key] = min(criteria.get(key, val), val)
    return criteria


def _match_positive(feature, field, val):
    """Does one feature satisfy a single positive criterion?"""
    if field == "body":
        return feature_body(feature).lower() == str(val).lower()
    if field == "verdict":
        wanted = str(val).upper()
        return any(v.upper() == wanted for v in feature_verdicts(feature))
    if field == "band":
        wanted = str(val).upper()
        return any(b.upper() == wanted for b in feature_bands(feature))
    if field == "polarity":
        return str(val).lower() in _member_polarities(feature)
    if field == "category":
        cat = feature.get("category") or categorize(feature)
        return str(cat).lower() == str(val).lower()
    if field == "min_score":
        return feature_score(feature) >= float(val)
    if field == "max_score":
        return feature_score(feature) <= float(val)
    if field == "min_contrast":
        return feature_contrast(feature) >= float(val)
    if field == "max_contrast":
        return feature_contrast(feature) <= float(val)
    if field == "min_area":
        return feature_area(feature) >= float(val)
    if field == "max_area":
        return feature_area(feature) <= float(val)
    if field == "has_flag":
        return str(val).lower() in feature_flags(feature)
    return True


def _matches(feature, criteria):
    for field, val in criteria.items():
        if field.startswith("_") or field in ("sort", "limit"):
            continue
        if field.startswith("not_"):
            base = field[4:]
            vals = val if isinstance(val, (list, tuple, set)) else [val]
            if any(_match_positive(feature, base, v) for v in vals):
                return False
            continue
        if val is None:
            continue
        if not _match_positive(feature, field, val):
            return False
    return True


def apply_filters(features, criteria):
    """Apply parsed filter criteria (positive + not_*) to a list of features."""
    if not criteria:
        return list(features)
    return [f for f in features if _matches(f, criteria)]


def sort_features(features, sort_key):
    """Sort features in place-ish (returns a new list) by a criteria sort key."""
    if not sort_key:
        return list(features)
    key = str(sort_key).lower()
    reverse = not key.endswith("_asc")
    base = key[:-4] if key.endswith("_asc") else key
    fn = {"score": feature_score, "contrast": feature_contrast, "area": feature_area}.get(base)
    if fn is None:
        return list(features)
    return sorted(features, key=fn, reverse=reverse)


def explain_criteria(criteria):
    """Human-readable one-line interpretation of parsed criteria."""
    parts = []
    for field, val in (criteria or {}).items():
        if field.startswith("_") or field == "limit":
            continue
        if field.startswith("not_"):
            vals = val if isinstance(val, (list, tuple, set)) else [val]
            parts.append("not %s=%s" % (field[4:], "/".join(map(str, vals))))
        else:
            parts.append("%s=%s" % (field, val))
    if (criteria or {}).get("limit"):
        parts.append("limit=%s" % criteria["limit"])
    return " · ".join(parts) if parts else "no filters (matches everything)"


# ---------------------------------------------------------------------------
# 2. Smart Anomaly Categorization
# ---------------------------------------------------------------------------

CATEGORY_RULES = {
    "crater": {
        "keywords": ["circular", "round", "bowl", "depression", "impact", "rim"],
        "metrics": {"aspect_max": 1.8, "compactness_min": 0.7},
        "description": "Circular or bowl-shaped depression, likely impact origin",
    },
    "boulder": {
        "keywords": ["block", "rock", "stone", "pebble", "clast", "lump", "chunk"],
        "metrics": {"aspect_max": 3.0, "compactness_min": 0.5},
        "description": "Compact raised feature, likely rock or boulder",
    },
    "albedo": {
        "keywords": ["bright patch", "dark patch", "albedo", "reflectance", "tone", "shade"],
        "metrics": {"aspect_max": 8.0},
        "description": "Area of different brightness, likely albedo variation",
    },
    "linear": {
        "keywords": ["line", "streak", "ridge", "groove", "track", "scar", "crack", "fissure"],
        "metrics": {"aspect_min": 2.5},
        "description": "Elongated feature, linear or arc-shaped",
    },
    "artifact": {
        "keywords": ["grid", "pixel", "hot", "stripe", "band", "compression", "sensor", "bloom", "bleed"],
        "metrics": {},
        "description": "Known sensor or processing artifact",
    },
    "irregular": {
        "keywords": ["irregular", "complex", "amorphous", "blob", "patch", "cluster"],
        "metrics": {},
        "description": "Amorphous or complex shape without clear class",
    },
}

# Detection flags that strongly imply an artifact regardless of shape.
_ARTIFACT_FLAGS = {
    "streak", "hot_pixel", "compression", "saturation", "edge_artifact",
    "dark_band", "column_smear", "corner", "elongated_large",
}

def categorize(feature):
    """Auto-classify an anomaly into a category based on its properties.

    Uses artifact flags, aspect ratio, compactness and textual clues.
    Returns one of the CATEGORY_RULES keys (defaults to "irregular").
    """
    flags = set(feature_flags(feature))
    flags_str = " ".join(flags)

    def _metric_max(key):
        vals = []
        v = _fnum(feature.get(key))
        if v is not None:
            vals.append(v)
        for m in feature.get("variants") or feature.get("members") or []:
            if isinstance(m, dict):
                mv = _fnum(m.get(key))
                if mv is not None:
                    vals.append(mv)
        return max(vals) if vals else None

    aspect = _metric_max("aspect")
    aspect = aspect if aspect else 1.0
    compact = _metric_max("compactness") or 0.0

    scores = {}
    for cat, rules in CATEGORY_RULES.items():
        score = 0
        for kw in rules["keywords"]:
            if kw in flags_str:
                score += 3
        metrics = rules["metrics"]
        if "aspect_max" in metrics and aspect <= metrics["aspect_max"]:
            score += 2
        if "aspect_min" in metrics and aspect >= metrics["aspect_min"]:
            score += 2
        if "compactness_min" in metrics and compact >= metrics["compactness_min"]:
            score += 2
        if cat == "artifact" and flags & _ARTIFACT_FLAGS:
            score += 4
        if cat == "artifact" and flags:
            score += 1
        if cat == "irregular" and not flags and aspect < 2.5 and (compact == 0.0 or compact < 0.5):
            # Unflagged, unremarkable blobs are the base case, not a strong class.
            score += 1
        scores[cat] = score

    # Deterministic tie-break: preserve CATEGORY_RULES declaration order priority
    # (artifact > linear > crater > boulder > albedo > irregular on equal scores).
    priority = {"artifact": 6, "linear": 5, "crater": 4, "boulder": 3, "albedo": 2, "irregular": 1}
    best = max(scores, key=lambda c: (scores[c], priority.get(c, 0)))
    if scores[best] == 0:
        return "irregular"
    return best


def categorize_all(features):
    """Add ``category`` and ``category_desc`` to each feature in place and return it."""
    for f in features:
        f["category"] = categorize(f)
        f["category_desc"] = CATEGORY_RULES.get(f["category"], {}).get("description", "")
    return features


# ---------------------------------------------------------------------------
# 3. AI Summary Generation
# ---------------------------------------------------------------------------

def _sorted_by_score(features):
    return sorted(features, key=feature_score, reverse=True)


def generate_summary(features, stats=None):
    """Generate a plain-language summary of the anomaly dataset."""
    if not features:
        return "No anomalies to summarize."

    total = len(features)
    verdict_counts = {}
    for f in features:
        for v in feature_verdicts(f) or ["UNKNOWN"]:
            verdict_counts[v] = verdict_counts.get(v, 0) + 1
    conf = verdict_counts.get("CONFIRMED-LEAD", 0)
    prom = verdict_counts.get("PROMISING", 0)

    cats = {}
    for f in features:
        c = f.get("category") or categorize(f)
        cats[c] = cats.get(c, 0) + 1
    cat_str = ", ".join("%s: %d" % (k, v) for k, v in sorted(cats.items(), key=lambda kv: (-kv[1], kv[0])))

    bodies = {}
    for f in features:
        b = feature_body(f)
        bodies[b] = bodies.get(b, 0) + 1
    body_str = ", ".join("%s: %d" % (k, v) for k, v in sorted(bodies.items(), key=lambda kv: (-kv[1], kv[0])))

    flagged = sum(1 for f in features if feature_flags(f))
    scores = [feature_score(f) for f in features]

    lines = [
        "Analysis of %d distinct anomalies found:" % total,
        "- %d CONFIRMED-LEAD and %d PROMISING features with strong evidence" % (conf, prom),
        "- %d with artifact flags; score range %.0f-%.0f (mean %.1f)" % (
            flagged, min(scores), max(scores), sum(scores) / total),
        "- Distribution: %s" % (cat_str or "n/a"),
        "- Bodies: %s" % (body_str or "unknown"),
    ]
    if stats:
        for key in ("distinct_anomalies", "adjudicated_total", "leads_total"):
            if stats.get(key) is not None:
                lines.append("- Pipeline %s: %s" % (key.replace("_", " "), stats[key]))

    top3 = _sorted_by_score(features)[:3]
    if top3:
        lines.append("")
        lines.append("Top 3 candidates:")
        for i, f in enumerate(top3, 1):
            name = f.get("base") or f.get("image") or "unnamed"
            cat = f.get("category") or categorize(f)
            lines.append("  %d. %s — score %.0f, contrast %.2f, category: %s" % (
                i, name, feature_score(f), feature_contrast(f), cat))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 4. Vision LLM Integration
# ---------------------------------------------------------------------------

def _llm_config():
    """Resolve LLM settings from env vars, then config/pipeline.json, then defaults."""
    cfg = {}
    try:
        cfg_path = ROOT / "config" / "pipeline.json"
        if cfg_path.exists():
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        cfg = {}

    def _int(name, default):
        try:
            return int(os.environ.get(name) or cfg.get(name) or default)
        except (TypeError, ValueError):
            return default

    return {
        "endpoint": os.environ.get("AI_LLM_ENDPOINT") or cfg.get("llm_endpoint") or DEFAULT_LLM_ENDPOINT,
        "model": os.environ.get("AI_LLM_MODEL") or cfg.get("llm_model") or DEFAULT_LLM_MODEL,
        "key": os.environ.get("AI_LLM_KEY", ""),
        "max_tokens": _int("AI_LLM_MAX_TOKENS", cfg.get("llm_max_tokens", 300)),
        "timeout": _int("AI_LLM_TIMEOUT", cfg.get("llm_timeout", 60)),
        "temperature": float(os.environ.get("AI_LLM_TEMPERATURE") or 0.3),
    }


def has_llm_config():
    """True when an LLM API key is configured (endpoint always has a default)."""
    cfg = _llm_config()
    return bool(cfg["key"] and cfg["endpoint"])


def build_llm_prompt(feature):
    """Build a vision/text LLM prompt for a single anomaly."""
    cat = feature.get("category") or categorize(feature)
    cat_desc = feature.get("category_desc") or CATEGORY_RULES.get(cat, {}).get("description", "")
    bands = feature_bands(feature)
    metrics = [
        "Score: %.1f" % feature_score(feature),
        "Contrast: %.2f" % feature_contrast(feature),
        "Area: %.0f px" % feature_area(feature),
        "Aspect ratio: %s" % (feature.get("aspect") or "N/A"),
        "Polarity: %s" % (feature.get("polarity") or "N/A"),
        "Band variants: %s" % (", ".join(bands) or "none"),
        "Evidence class: %s" % (feature.get("evidence_class") or "N/A"),
        "Flags: %s" % (", ".join(feature_flags(feature)) or "none"),
    ]
    recommendation = feature.get("recommendation", "")

    return """You are a planetary geologist expert in NASA Mars/Moon orbital imagery analysis.

An anomaly detection system has identified a candidate feature in HiRISE or similar orbital imagery.

FEATURE ANALYSIS:
- Category: %s (%s)
- %s
- Cross-band confirmation: %s
- Adjudication verdict: %s

SCIENTIFIC ASSESSMENT:
%s

Based on the metrics and context above, provide a brief (2-3 sentence) scientific assessment:
1. Is this likely a real geological feature or an instrument/processing artifact?
2. What geological process might explain it if real?
3. What additional data would confirm or refute this?

Respond in plain language, suitable for a non-specialist audience. Be honest about uncertainty.
""" % (
        cat, cat_desc, " | ".join(metrics),
        "yes" if len(bands) > 1 else "no",
        feature.get("verdict") or (" / ".join(feature_verdicts(feature)) or "N/A"),
        recommendation,
    )


def llm_analyze_feature(feature):
    """Run an LLM assessment on a single feature (only when an API key is configured).

    Returns a dict ``{llm_available, llm_analysis, model, elapsed_ms}`` on success,
    or the same keys with ``error`` and ``llm_analysis=None`` on failure.
    """
    cfg = _llm_config()
    if not (cfg["key"] and cfg["endpoint"]):
        return {"llm_available": False, "llm_analysis": None,
                "reason": "No API key configured (set AI_LLM_KEY)"}

    started = time.time()
    try:
        import urllib.request

        body = {
            "model": cfg["model"],
            "messages": [{"role": "user", "content": build_llm_prompt(feature)}],
            "max_tokens": cfg["max_tokens"],
            "temperature": cfg["temperature"],
        }
        req = urllib.request.Request(
            cfg["endpoint"],
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + cfg["key"],
            },
        )
        with urllib.request.urlopen(req, timeout=cfg["timeout"]) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        choices = result.get("choices") or []
        msg = (choices[0].get("message") or {}) if choices else {}
        analysis = (msg.get("content") or "").strip()
        if not analysis:
            return {"llm_available": True, "llm_analysis": None, "model": cfg["model"],
                    "error": "LLM returned an empty response",
                    "elapsed_ms": int((time.time() - started) * 1000)}
        return {"llm_available": True, "llm_analysis": analysis, "model": cfg["model"],
                "elapsed_ms": int((time.time() - started) * 1000)}
    except Exception as e:  # network/API errors are reported, never raised
        return {"llm_available": True, "llm_analysis": None, "model": cfg["model"],
                "error": str(e), "elapsed_ms": int((time.time() - started) * 1000)}


# ---------------------------------------------------------------------------
# 5. Smart Recommendations & Insights
# ---------------------------------------------------------------------------

_PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}


def generate_insights(features):
    """Generate actionable insight dicts (title, description, priority) from the dataset."""
    if not features:
        return [{"title": "No data", "description": "Run the pipeline (or upload an image) to generate insights.",
                 "priority": "info"}]

    insights = []

    # High-confidence leads
    conf = [f for f in features if "CONFIRMED-LEAD" in feature_verdicts(f)]
    if conf:
        top = max(conf, key=feature_score)
        insights.append({
            "title": "Top confirmed lead identified",
            "description": "%s scored %.0f%% — highest-confidence candidate. Recommend independent verification pass." % (
                top.get("base") or top.get("image") or "unnamed", feature_score(top)),
            "priority": "high",
            "feature": top.get("base") or top.get("image") or "",
        })

    # Cross-band agreement
    band_lists = [feature_bands(f) for f in features]
    multi_band = [b for b in band_lists if len(b) >= 2]
    if multi_band:
        all_bands = sorted({b for bl in band_lists for b in bl})
        insights.append({
            "title": "Multi-band confirmations found",
            "description": "%d of %d anomalies persist across multiple band variants (%s) — pixel-level agreement is stronger evidence than a single view." % (
                len(multi_band), len(features), ", ".join(all_bands)),
            "priority": "medium",
        })

    # Artifact prevalence
    artifacts = [f for f in features if (f.get("category") or categorize(f)) == "artifact"]
    if artifacts and len(features) > 10:
        pct = len(artifacts) / len(features) * 100.0
        insights.append({
            "title": "Artifact rate at %.0f%%" % pct,
            "description": "%d of %d anomalies classified as known artifacts. The debunk-first methodology is working as expected." % (
                len(artifacts), len(features)),
            "priority": "info",
        })

    # Body concentration
    by_body = {}
    for f in features:
        by_body.setdefault(feature_body(f), []).append(f)
    for body, feats in sorted(by_body.items()):
        if len(feats) >= 5:
            top_3 = _sorted_by_score(feats)[:3]
            avg_score = sum(feature_score(x) for x in top_3) / len(top_3)
            if avg_score > 50:
                insights.append({
                    "title": "%s shows concentrated activity" % body,
                    "description": "%d anomalies in %s, top 3 average score %.0f%%. Consider a focused investigation of this region." % (
                        len(feats), body, avg_score),
                    "priority": "medium",
                })

    # Rare categories
    cats = {}
    for f in features:
        cats.setdefault(f.get("category") or categorize(f), []).append(f)
    rare = sorted(k for k, v in cats.items() if len(v) <= 2 and k != "irregular")
    if rare:
        insights.append({
            "title": "Rare anomaly types detected",
            "description": "Categories with <=2 instances: %s. These may represent new classes requiring expert review." % ", ".join(rare),
            "priority": "low",
        })

    # Flagged candidates
    flagged = [f for f in features if feature_flags(f)]
    if flagged:
        insights.append({
            "title": "%d flagged candidates" % len(flagged),
            "description": "%.0f%% of anomalies carry at least one known-artifact flag (compression, small_blob, edge, smear...). Review the flags before treating them as leads." % (
                len(flagged) / len(features) * 100.0),
            "priority": "info",
        })

    insights.sort(key=lambda i: _PRIORITY_ORDER.get(i.get("priority", "info"), 3))
    return insights


# ---------------------------------------------------------------------------
# 6. Pipeline Integration Helpers
# ---------------------------------------------------------------------------

def enrich_features(features):
    """Return shallow copies of features with all AI enrichment (category, desc).

    Copies keep shared/cached feature lists free of cross-request mutation.
    """
    out = []
    for f in features:
        g = dict(f)
        g["category"] = categorize(g)
        g["category_desc"] = CATEGORY_RULES.get(g["category"], {}).get("description", "")
        g["_intelligence_ready"] = True
        out.append(g)
    return out


def query_features(features, raw_query):
    """Full NLP query pipeline: parse -> filter -> enrich -> sort/limit -> summarize."""
    started = time.time()
    criteria = parse_natural_query(raw_query)
    filtered = apply_filters(features, criteria)
    total_matched = len(filtered)
    enriched = enrich_features(filtered)
    if criteria.get("sort"):
        enriched = sort_features(enriched, criteria["sort"])
    limit = criteria.get("limit")
    if isinstance(limit, int) and limit > 0:
        enriched = enriched[:limit]
    summary = generate_summary(enriched)
    insights = generate_insights(enriched)
    return {
        "query": raw_query,
        "criteria": criteria,
        "explanation": explain_criteria(criteria),
        "matched": len(enriched),
        "matched_total": total_matched,
        "total": len(features),
        "features": enriched,
        "summary": summary,
        "insights": insights,
        "took_ms": int((time.time() - started) * 1000),
    }

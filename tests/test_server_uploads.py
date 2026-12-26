"""Tests for the local Upload Lab: dossier injection, analyze+save, upload vault API."""

import io
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import server  # noqa: E402

# The upload API tests need FastAPI + httpx (optional extras, not in requirements.txt).
TestClient = pytest.importorskip("fastapi.testclient").TestClient


def _blob_png(w=320, h=240, seed=3):
    rng = np.random.default_rng(seed)
    arr = rng.normal(120, 14, (h, w)).clip(0, 255).astype("uint8")
    im = Image.fromarray(arr).convert("RGB")
    d = ImageDraw.Draw(im)
    d.ellipse([150, 90, 172, 112], fill=(245, 245, 245))
    d.ellipse([60, 140, 88, 168], fill=(8, 8, 8))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    up = tmp_path / "uploads"
    monkeypatch.setattr(server, "UPLOADS_DIR", up)
    return up


@pytest.fixture()
def client(vault):
    app = server.create_fastapi_app()
    assert app is not None, "FastAPI is required for the upload API tests"
    return TestClient(app)


def test_index_injects_upload_lab(client):
    r = client.get("/")
    assert r.status_code == 200
    html = r.text
    assert html.count("id='upload'") == 1
    assert "local-upload-css" in html and "local-upload-js" in html
    assert "href='#upload' role='menuitem'" in html
    # dossier content is preserved
    assert "id='explorer'" in html and "id='findings'" in html
    assert "assets/app.js" in html


def test_render_index_html_is_idempotent():
    base = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    once = server.render_index_html(base)
    twice = server.render_index_html(once)
    assert once.count("id='upload'") == 1
    assert twice == once


def test_analyze_persists_upload_and_vault_api(client, vault):
    png = _blob_png()
    r = client.post("/api/analyze", files={"file": ("../my capture.png", png, "image/png")})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["candidates"] >= 1
    assert data["width"] == 320 and data["height"] == 240
    assert data["marked_b64"] and data["strip_b64"]
    saved = data["saved"]
    assert saved and saved["id"]
    assert saved["filename"] == "my capture.png"  # path components stripped
    assert saved["sha256"] == server.hashlib.sha256(png).hexdigest()

    uid = saved["id"]
    d = vault / uid
    assert (d / "original.png").read_bytes() == png
    assert (d / "marked.png").is_file()
    assert (d / "strip.jpg").is_file()
    assert (d / "analysis.json").is_file()

    listing = client.get("/api/uploads").json()
    assert listing["total"] == 1
    assert listing["uploads"][0]["id"] == uid
    assert listing["uploads"][0]["filename"] == "my capture.png"

    detail = client.get(f"/api/uploads/{uid}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["upload"]["id"] == uid
    assert body["result"]["candidates"] == data["candidates"]
    assert len(body["result"]["top"]) == len(data["top"])
    assert "marked_b64" not in body["result"]

    marked = client.get(saved["marked_url"])
    assert marked.status_code == 200 and marked.headers["content-type"] == "image/png"
    strip = client.get(saved["strip_url"])
    assert strip.status_code == 200 and strip.headers["content-type"] == "image/jpeg"
    original = client.get(saved["original_url"])
    assert original.status_code == 200 and original.content == png

    deleted = client.delete(f"/api/uploads/{uid}")
    assert deleted.status_code == 200 and deleted.json()["deleted"] is True
    assert not d.exists()
    assert client.get(f"/api/uploads/{uid}").status_code == 404
    assert client.get("/api/uploads").json()["total"] == 0


def test_analyze_rejects_bad_files(client):
    r = client.post("/api/analyze", files={"file": ("bad.png", b"not an image", "image/png")})
    assert r.status_code == 400
    assert "image" in r.json()["detail"].lower()
    r = client.post("/api/analyze", files={"file": ("empty.png", b"", "image/png")})
    assert r.status_code == 400


def test_upload_ids_are_validated(client, vault):
    assert client.get("/api/uploads/does-not-exist").status_code == 404
    assert client.delete("/api/uploads/does-not-exist").status_code == 404
    assert client.get("/api/uploads/..%2F..%2Fetc").status_code == 404
    assert server.get_upload("../secrets") is None
    assert server.delete_upload("../secrets") is False


def test_upload_helpers_roundtrip_and_limits(vault):
    result = {"candidates": 0, "top": [], "all_boxes": [], "message": "none",
              "marked_b64": None, "strip_b64": None, "width": 16, "height": 16}
    rec = server.save_upload(b"rawbytes", r"C:\fakepath\weird<>name.png", result)
    assert rec["filename"] == "weirdname.png"
    assert rec["id"].startswith("20")
    got = server.get_upload(rec["id"])
    assert got and got["upload"]["id"] == rec["id"]
    assert got["result"]["candidates"] == 0
    page = server.list_uploads(limit=1, offset=0)
    assert page["total"] == 1 and len(page["uploads"]) == 1
    assert server.delete_upload(rec["id"]) is True


def test_upload_marks_plain_image_when_no_candidates(vault):
    """No-candidate images still return a marked preview image (the unaltered frame)."""
    flat = io.BytesIO()
    Image.new("RGB", (96, 64), (90, 90, 90)).save(flat, format="PNG")
    res = server.run_image_analysis(flat.getvalue(), "flat.png")
    assert res["candidates"] == 0
    assert res["top"] == []
    assert res["marked_b64"]
    assert res["strip_b64"] is None
    assert (res["width"], res["height"]) == (96, 64)

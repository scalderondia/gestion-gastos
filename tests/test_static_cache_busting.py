from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app


def _extract_importmap(html: str) -> dict:
    match = re.search(
        r'<script\s+type="importmap"\s*>\s*(\{.*?\})\s*</script>',
        html,
        re.DOTALL,
    )
    assert match is not None, "Expected <script type=\"importmap\"> in GET / HTML"
    return json.loads(match.group(1))


def test_index_contains_valid_importmap_before_module_script(tmp_path, monkeypatch):
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "t.db"))
    with TestClient(app) as client:
        res = client.get("/")
        assert res.status_code == 200
        assert res.headers.get("cache-control") == "no-store, no-cache, must-revalidate"
        html = res.text

        importmap_pos = html.find('<script type="importmap">')
        module_pos = html.find('<script type="module"')
        assert importmap_pos != -1
        assert module_pos != -1
        assert importmap_pos < module_pos

        data = _extract_importmap(html)
        assert "imports" in data and isinstance(data["imports"], dict)


def test_importmap_covers_all_js_modules_and_assets_return_200(tmp_path, monkeypatch):
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "t.db"))
    js_dir = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
    js_files = sorted(p.name for p in js_dir.glob("*.js"))
    assert len(js_files) >= 15

    with TestClient(app) as client:
        res = client.get("/")
        assert res.status_code == 200
        html = res.text
        imports = _extract_importmap(html)["imports"]

        for name in js_files:
            key = f"/static/js/{name}"
            assert key in imports, f"Missing {key} in importmap"
            mapped = imports[key]
            expected_hash = hashlib.sha256((js_dir / name).read_bytes()).hexdigest()[:10]
            assert mapped == f"{key}?v={expected_hash}"
            asset_res = client.get(mapped)
            assert asset_res.status_code == 200

        styles_hash = hashlib.sha256((js_dir.parent / "styles.css").read_bytes()).hexdigest()[:10]
        main_hash = hashlib.sha256((js_dir / "main.js").read_bytes()).hexdigest()[:10]
        assert f'href="/static/styles.css?v={styles_hash}"' in html
        assert f'src="/static/js/main.js?v={main_hash}"' in html


def test_importmap_updates_hash_when_file_changes(tmp_path, monkeypatch):
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "t.db"))
    static_dir = tmp_path / "static"
    js_dir = static_dir / "js"
    js_dir.mkdir(parents=True)
    (static_dir / "styles.css").write_text("body { color: #000; }", encoding="utf-8")
    (js_dir / "main.js").write_text("import './state.js';\nconsole.log(1);\n", encoding="utf-8")
    (js_dir / "state.js").write_text("export const state = { v: 1 };\n", encoding="utf-8")
    (static_dir / "index.html").write_text(
        '<!DOCTYPE html><html><head><link rel="stylesheet" href="/static/styles.css?v=1" />'
        '<!-- IMPORTMAP --></head><body>'
        '<script type="module" src="/static/js/main.js?v=1"></script></body></html>',
        encoding="utf-8",
    )

    import app.main as main_mod
    import app.static_assets as static_assets_mod

    monkeypatch.setattr(main_mod, "STATIC_DIR", static_dir)
    monkeypatch.setattr(static_assets_mod, "_HASH_CACHE", {})

    with TestClient(app) as client:
        html1 = client.get("/").text
        imports1 = _extract_importmap(html1)["imports"]
        state_hash1 = imports1["/static/js/state.js"]
        main_hash1 = imports1["/static/js/main.js"]

        # Modify state.js (different content and size)
        (js_dir / "state.js").write_text("export const state = { v: 2, changed: true };\n", encoding="utf-8")
        html2 = client.get("/").text
        imports2 = _extract_importmap(html2)["imports"]
        state_hash2 = imports2["/static/js/state.js"]
        main_hash2 = imports2["/static/js/main.js"]

        assert state_hash2 != state_hash1
        assert main_hash2 == main_hash1
        assert f'src="{main_hash2}"' in html2

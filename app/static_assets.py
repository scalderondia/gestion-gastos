from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

_HASH_CACHE: dict[Path, tuple[int, int, str]] = {}
_STYLES_RE = re.compile(r'/static/styles\.css(?:\?v=[^"\'\s]+)?')
_MAIN_JS_RE = re.compile(r'/static/js/main\.js(?:\?v=[^"\'\s]+)?')


def get_asset_hash(path: Path) -> str:
    """Return a 10-char SHA-256 content hash for a static file, cached by (mtime_ns, size)."""
    st = path.stat()
    cached = _HASH_CACHE.get(path)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:10]
    _HASH_CACHE[path] = (st.st_mtime_ns, st.st_size, digest)
    return digest


def build_importmap(static_dir: Path) -> dict[str, dict[str, str]]:
    """Build a WHATWG importmap mapping every /static/js/*.js module to its ?v=<hash> URL."""
    js_dir = static_dir / "js"
    imports: dict[str, str] = {}
    if js_dir.is_dir():
        for js_file in sorted(js_dir.glob("*.js")):
            url = f"/static/js/{js_file.name}"
            imports[url] = f"{url}?v={get_asset_hash(js_file)}"
    return {"imports": imports}


def render_index_html(static_dir: Path) -> str:
    """Render index.html with an inline importmap and hashed styles.css / main.js URLs."""
    html = (static_dir / "index.html").read_text(encoding="utf-8")

    styles_path = static_dir / "styles.css"
    if styles_path.is_file():
        styles_hash = get_asset_hash(styles_path)
        html = _STYLES_RE.sub(f"/static/styles.css?v={styles_hash}", html)

    main_js_path = static_dir / "js" / "main.js"
    if main_js_path.is_file():
        main_hash = get_asset_hash(main_js_path)
        html = _MAIN_JS_RE.sub(f"/static/js/main.js?v={main_hash}", html)

    importmap_json = json.dumps(build_importmap(static_dir), separators=(",", ":"))
    importmap_tag = f'<script type="importmap">{importmap_json}</script>'
    if "<!-- IMPORTMAP -->" in html:
        html = html.replace("<!-- IMPORTMAP -->", importmap_tag, 1)
    else:
        html = html.replace("</head>", f"  {importmap_tag}\n</head>", 1)

    return html

"""Local-only visual editor for pending microcourse series masters."""

import argparse
import base64
from io import BytesIO
import json
import mimetypes
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import re
import subprocess
import sys
from PIL import Image
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
WORKFLOW = HERE.parent
SERIES = WORKFLOW / "系列母版"
sys.path.insert(0, str(WORKFLOW / "scripts"))
import flow  # noqa: E402

STYLES = {"soft_light", "dark_practice", "mixed_gradient"}
MAX_REQUEST = 20_000_000
BACKGROUND_CSS = re.compile(r"/\* background image:begin \*/[\s\S]*?/\* background image:end \*/")


def selected(style, version):
    if style not in STYLES or not re.fullmatch(r"v\d+", version or ""):
        raise ValueError("风格或版本无效")
    registry_path = SERIES / style / "registry.json"
    registry, entry = flow.template_entry(registry_path, version)
    return registry_path, registry, entry


def source_info(style, version):
    registry_path, _, entry = selected(style, version)
    root = registry_path.parent
    config = json.loads((root / entry["reference_content"]).read_text(encoding="utf-8"))
    return {
        "style": style,
        "version": version,
        "status": entry["status"],
        "preview_kind": entry.get("preview_kind", "rendered_html"),
        "has_background_image": any(a.get("role") == "background_image" for a in entry.get("assets", [])),
        "shell_html": (root / entry["shell_html"]).read_text(encoding="utf-8"),
        "body_html": (root / config["body_file"]).read_text(encoding="utf-8"),
        "theme_css": (root / entry["source_css"]).read_text(encoding="utf-8"),
        "reference": config,
        "preview_url": f"/series/{style}/{version}/sample.png",
        "template_url": f"/series/{style}/{version}/template.html",
    }


def save_revision(payload):
    style = payload.get("style")
    from_version = payload.get("from_version")
    registry_path, registry, entry = selected(style, from_version)
    flow.verify_template(registry_path, entry)
    shell = payload.get("shell_html")
    body = payload.get("body_html")
    css = payload.get("theme_css")
    header = payload.get("header_text")
    caption = payload.get("caption_text")
    if not all(isinstance(x, str) for x in (shell, body, css, header, caption)):
        raise ValueError("编辑数据不完整")
    expected = {"{{HEADER_TEXT}}": 2, "{{SCENE_CSS_LINK}}": 1, "{{THEME_CSS}}": 1,
                "{{LOGO_SRC}}": 1, "{{BODY_HTML}}": 1, "{{CAPTION_TEXT}}": 1,
                "{{MOTION_SCRIPT}}": 1}
    mismatch = {token: shell.count(token) for token, count in expected.items() if shell.count(token) != count}
    if mismatch:
        raise ValueError(f"固定母版占位符缺失或重复：{mismatch}")
    if not header.startswith("淘课 · AI落地官赋能营 · ") or len(header) > 90:
        raise ValueError("页眉格式不符合课程规范")
    if re.search(r"<\s*(script|style|iframe|link)\b|\bprogress\b", body, re.I):
        raise ValueError("主体不能嵌入脚本、样式、进度条或外部页面")
    if re.search(r"@import|url\s*\(\s*['\"]?https?://", css, re.I):
        raise ValueError("母版 CSS 不能加载外部资源")
    encoded = payload.get("background_image_data_url")
    remove_background = payload.get("remove_background") is True
    background = None
    if encoded:
        match = re.fullmatch(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", encoded)
        if not match:
            raise ValueError("背景图格式无效")
        raw = base64.b64decode(match.group(2), validate=True)
        if len(raw) > 10_000_000:
            raise ValueError("背景图超过 10 MB")
        with Image.open(BytesIO(raw)) as picture:
            picture.verify()
            if picture.format.lower() != match.group(1).replace("jpeg", "jpeg"):
                raise ValueError("背景图内容与格式不符")
        background = ("jpg" if match.group(1) == "jpeg" else match.group(1), raw)
    latest = max(int(item["version"][1:]) for item in registry["versions"])
    new_version = f"v{latest + 1}"
    flow.template_revise(type("Args", (), {"registry": str(registry_path),
                                            "source_version": from_version, "new_version": new_version})())
    target = registry_path.parent / new_version
    if background or remove_background:
        for old_image in (target / "assets").glob("background.*"):
            old_image.unlink()
        css = BACKGROUND_CSS.sub("", css).rstrip()
        updated = json.loads(registry_path.read_text(encoding="utf-8"))
        next_entry = next(item for item in updated["versions"] if item["version"] == new_version)
        next_entry["assets"] = [a for a in next_entry["assets"] if a.get("role") != "background_image"]
        if background:
            ext, raw = background
            image_path = target / "assets" / f"background.{ext}"
            image_path.write_bytes(raw)
            next_entry["assets"].append({"id": "BACKGROUND-" + flow.digest(image_path)[:12],
                                          "file": f"{new_version}/assets/{image_path.name}",
                                          "role": "background_image", "sha256": flow.digest(image_path)})
            url = f"./assets/{image_path.name}"
            if style == "mixed_gradient":
                rule = f".background-image{{background-image:url('{url}');opacity:1}}"
            else:
                tint = "rgba(244,248,245,.85)" if style == "soft_light" else "rgba(41,63,54,.84)"
                rule = f"body{{background-image:linear-gradient({tint},{tint}),url('{url}');background-size:cover;background-position:center}}"
            css += f"\n/* background image:begin */\n{rule}\n/* background image:end */\n"
        registry_path.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (target / "shell.html").write_text(shell, encoding="utf-8")
    (target / "demo-body.html").write_text(body, encoding="utf-8")
    (target / "theme.css").write_text(css, encoding="utf-8")
    config_path = target / "reference-content.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config.update(header_text=header, caption_text=caption)
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    flow.template_build(type("Args", (), {"registry": str(registry_path), "version": new_version})())
    subprocess.run([sys.executable, str(SERIES / "render_reference.py"),
                    "--html", str(target / "template.html"), "--output", str(target / "sample.png")],
                   check=True, timeout=90, capture_output=True)
    flow.template_refresh(type("Args", (), {"registry": str(registry_path), "version": new_version})())
    updated = json.loads(registry_path.read_text(encoding="utf-8"))
    next_entry = next(item for item in updated["versions"] if item["version"] == new_version)
    next_entry["preview_kind"] = "rendered_html"
    registry_path.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"version": new_version, "status": "pending_review",
            "preview_url": f"/series/{style}/{new_version}/sample.png"}


class Handler(BaseHTTPRequestHandler):
    def json_response(self, status, value):
        raw = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/styles":
            result = []
            for style in sorted(STYLES):
                registry = json.loads((SERIES / style / "registry.json").read_text(encoding="utf-8-sig"))
                result.append({"style": style, "active_version": registry.get("active_version"),
                               "versions": [{"version": e["version"], "status": e["status"]}
                                            for e in registry["versions"]]})
            return self.json_response(200, {"styles": result})
        if parsed.path == "/api/source":
            query = parse_qs(parsed.query)
            try:
                return self.json_response(200, source_info(query.get("style", [""])[0], query.get("version", [""])[0]))
            except (ValueError, OSError, KeyError) as exc:
                return self.json_response(400, {"error": str(exc)})
        if parsed.path in ("/", "/index.html", "/editor.js", "/editor.css"):
            name = "index.html" if parsed.path == "/" else parsed.path[1:]
            file = HERE / name
        elif parsed.path.startswith("/series/"):
            parts = parsed.path.split("/")
            valid_core = len(parts) >= 5 and parts[2] in STYLES and bool(re.fullmatch(r"v\d+", parts[3]))
            valid_file = len(parts) == 5 and parts[4] in {"template.html", "sample.png", "theme.css"}
            valid_asset = (len(parts) == 6 and parts[4] == "assets" and
                           parts[5] in {"logo.png", "graduate-female.png", "NotoSansSC.ttf"})
            if not valid_core or not (valid_file or valid_asset):
                return self.send_error(404)
            file = SERIES / parts[2] / parts[3] / Path(*parts[4:])
        else:
            return self.send_error(404)
        if not file.is_file():
            return self.send_error(404)
        raw = file.read_bytes()
        mime = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", mime + ("; charset=utf-8" if mime.startswith("text/") else ""))
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        if self.path != "/api/save":
            return self.send_error(404)
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_REQUEST:
            return self.json_response(413, {"error": "编辑数据大小无效"})
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            result = save_revision(payload)
            return self.json_response(200, result)
        except Exception as exc:
            return self.json_response(400, {"error": str(exc)})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    httpd = HTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Visual editor: http://127.0.0.1:{args.port}/", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()

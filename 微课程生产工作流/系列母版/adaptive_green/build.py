"""Build an editable 1920x1080 HTML reference from content and background settings."""
import argparse
import html
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent
VERSION = ROOT / "v1"
MODES = {"cognition": "light", "practice": "dark", "mixed": "gradient"}


def build(mode_arg: str, output: Path) -> str:
    if output.parent != VERSION:
        raise ValueError("输出 HTML 必须保存在 v1 目录，确保图片与字体相对路径有效")
    config = json.loads((VERSION / "background-config.json").read_text(encoding="utf-8"))
    content_type = config.get("content_type")
    if content_type not in MODES:
        raise ValueError("content_type 必须是 cognition、practice 或 mixed")
    mode = mode_arg if mode_arg != "auto" else config.get("background_mode", "auto")
    mode = MODES[content_type] if mode == "auto" else mode
    if mode not in MODES.values():
        raise ValueError("background_mode 必须是 auto、light、dark 或 gradient")
    background = config.get("background_image", "")
    style = ""
    has_image = "false"
    if background:
        source = (ROOT / background).resolve()
        if not source.is_file() or not source.is_relative_to(ROOT):
            raise ValueError("背景图必须是 adaptive_green 目录内的现有文件")
        if source.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise ValueError("背景图仅支持 PNG、JPEG 或 WebP")
        dest = VERSION / "assets" / f"background{source.suffix.lower()}"
        if source != dest:
            shutil.copy2(source, dest)
        style = f"background-image:url('./assets/{dest.name}')"
        has_image = "true"
    body_path = (VERSION / config["body_file"]).resolve()
    if not body_path.is_file() or not body_path.is_relative_to(VERSION):
        raise ValueError("主体文件缺失或超出版本目录")
    replacements = {
        "{{HEADER_TEXT}}": html.escape(config["header_text"]),
        "{{CAPTION_TEXT}}": html.escape(config["caption_text"]),
        "{{BODY_HTML}}": body_path.read_text(encoding="utf-8"),
        "{{MODE}}": mode,
        "{{HAS_IMAGE}}": has_image,
        "{{BACKGROUND_STYLE}}": html.escape(style, quote=True),
    }
    document = (VERSION / "shell.html").read_text(encoding="utf-8")
    for key, value in replacements.items():
        document = document.replace(key, value)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(document, encoding="utf-8")
    return mode


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["auto", "light", "dark", "gradient"], default="auto")
    parser.add_argument("--output", type=Path, default=VERSION / "template.html")
    args = parser.parse_args()
    selected = build(args.mode, args.output.resolve())
    print(f"{args.output.resolve()} | {selected}")

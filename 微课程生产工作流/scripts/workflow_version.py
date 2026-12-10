"""Publish and verify the current local workflow source snapshot."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "微课程生产工作流" / "workflow-current.json"
TEXT_SUFFIXES = {".md", ".py", ".json", ".yaml", ".yml", ".mjs", ".js", ".css", ".html", ".cmd"}
EXCLUDED_PARTS = {"node_modules", "__pycache__", ".git", ".chrome-reference-profile", "dist", "build"}
SCOPES = {
    "microcourse": [ROOT / ".agents/skills/ppt-teacher-narration", ROOT / ".agents/skills/ppt-microcourse", ROOT / ".agents/skills/taoke-course-intro", ROOT / "微课程生产工作流"],
    "video-shotcraft": [ROOT / ".agents/skills/video-shotcraft"],
}
COMMON = [ROOT / "AGENTS.md", Path(__file__).resolve()]
REQUIRED_ASSETS = {
    "microcourse": [
        ROOT / ".agents/skills/taoke-course-intro/assets/intro_bell_3s.wav",
        ROOT / ".agents/skills/taoke-course-intro/assets/intro_a3_plate_8s.mp4",
        ROOT / ".agents/skills/taoke-course-intro/assets/intro_a3_soft_performance_8s.wav",
    ],
    "video-shotcraft": [],
}


def tracked_files(scope: str) -> dict[str, str]:
    files = set(COMMON)
    for asset in REQUIRED_ASSETS[scope]:
        if not asset.is_file():
            raise ValueError(f"缺少工作流资产：{asset}")
        files.add(asset)
    for folder in SCOPES[scope]:
        if not folder.is_dir():
            raise ValueError(f"缺少工作流目录：{folder}")
        for path in folder.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
                continue
            if any(part in EXCLUDED_PARTS for part in path.relative_to(folder).parts):
                continue
            if path == MANIFEST:
                continue
            files.add(path)
    return {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(files, key=lambda item: item.as_posix())}


def read_manifest() -> dict:
    if not MANIFEST.is_file():
        return {"schema_version": 1, "scopes": {}}
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1 or not isinstance(data.get("scopes"), dict):
        raise ValueError("workflow-current.json 格式不正确")
    return data


def verify(scope: str) -> tuple[bool, str]:
    data = read_manifest().get("scopes", {}).get(scope)
    if not data:
        return False, f"{scope} 尚无发布版本"
    expected = data.get("files", {})
    actual = tracked_files(scope)
    if not isinstance(expected, dict):
        return False, f"{scope} 的文件清单格式不正确"
    added = sorted(actual.keys() - expected.keys())
    removed = sorted(expected.keys() - actual.keys())
    changed = sorted(name for name in actual.keys() & expected.keys() if actual[name] != expected[name])
    if added or removed or changed:
        details = [f"当前 {scope} 发布版本 {data['version']} 与工作区不一致"]
        details += [f"新增：{name}" for name in added]
        details += [f"缺失：{name}" for name in removed]
        details += [f"修改：{name}" for name in changed]
        return False, "\n".join(details)
    return True, f"{scope} 当前发布版本 {data['version']}：{len(actual)} 个流程文件一致"


def publish(scope: str, version: str) -> str:
    data = read_manifest()
    previous = data["scopes"].get(scope, {}).get("version")
    if not version.strip() or version == previous:
        raise ValueError("发布需要不同于上一版的新版本号")
    files = tracked_files(scope)
    data["scopes"][scope] = {"version": version, "published_at_utc": datetime.now(timezone.utc).isoformat(), "files": files}
    MANIFEST.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return f"已发布 {scope} {version}：{len(files)} 个流程文件"


def main() -> int:
    parser = argparse.ArgumentParser(description="校验或发布本工作区的当前工作流版本")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("verify")
    check.add_argument("--scope", choices=SCOPES, required=True)
    release = sub.add_parser("publish")
    release.add_argument("--scope", choices=SCOPES, required=True)
    release.add_argument("--version", required=True)
    args = parser.parse_args()
    try:
        if args.command == "publish":
            print(publish(args.scope, args.version))
            return 0
        okay, message = verify(args.scope)
        print(message)
        return 0 if okay else 2
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"工作流版本错误：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

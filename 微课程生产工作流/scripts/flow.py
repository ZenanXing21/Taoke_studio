"""Initialize and preflight a ppt-teacher-narration -> ppt-microcourse segment.

This script checks evidence and media files. It never grants human approval or
automatically adds a candidate asset to the formal library.
"""

from __future__ import annotations

import argparse
import contextlib
from datetime import date
from datetime import datetime
import hashlib
import html
import io
import json
import math
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import zipfile


def png_dimensions(path: Path) -> tuple[int, int]:
    header = path.read_bytes()[:24]
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        raise ValueError(f"不是有效 PNG：{path}")
    return int.from_bytes(header[16:20], "big"), int.from_bytes(header[20:24], "big")


def compare_locked_regions(reference: Path, frame: Path) -> dict[str, float]:
    """Compare only immutable frame areas; episode text and body stay flexible."""
    try:
        from PIL import Image, ImageChops, ImageStat
    except ImportError as exc:
        raise RuntimeError("样图对照需要 Pillow：pip install pillow") from exc
    if png_dimensions(reference) != (1920, 1080) or png_dimensions(frame) != (1920, 1080):
        raise ValueError("样图和关键帧都必须是 1920×1080 PNG")
    regions = {
        "logo": (1760, 30, 1870, 135),
        "header_rule": (70, 141, 1850, 146),
        "caption_gap": (70, 845, 1850, 890),
        "left_margin": (0, 0, 50, 1080),
        "top_margin": (0, 0, 1920, 30),
    }
    with Image.open(reference) as source, Image.open(frame) as target:
        source = source.convert("RGB")
        target = target.convert("RGB")
        scores = {}
        for name, bounds in regions.items():
            difference = ImageChops.difference(source.crop(bounds), target.crop(bounds))
            scores[name] = round(sum(ImageStat.Stat(difference).mean) / 3, 3)
    return scores

BASE = Path(__file__).resolve().parents[1]
FOLDERS = [
    "01输入/课件与参考", "01输入/口播稿", "01输入/音频", "01输入/字幕",
    "02制作工程", "03交付", "04检查", "05历史版本",
]


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def tags_digest(tags: list[str]) -> str:
    encoded = json.dumps(tags, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def generated_asset_review_valid(asset: dict) -> bool:
    """Bind the user's role and tag approval to the exact generated image."""
    if asset.get("origin") != "new_generated":
        return True  # Existing indexed assets retain their recorded approval history.
    tags = asset.get("tags")
    review = asset.get("tag_review") or {}
    person = asset.get("kind", "人物") == "人物"
    return (asset.get("approval_schema_version") == 2
            and (not person or (isinstance(asset.get("role_id"), str) and bool(asset["role_id"].strip())
                                and isinstance(asset.get("role_name"), str) and bool(asset["role_name"].strip())))
            and isinstance(asset.get("identity_description"), str) and bool(asset["identity_description"].strip())
            and "<" not in asset["identity_description"]
            and isinstance(tags, list) and bool(tags)
            and all(isinstance(tag, str) and bool(tag.strip()) and "<" not in tag for tag in tags)
            and len(set(tags)) == len(tags)
            and review.get("status") == "approved" and bool(review.get("evidence"))
            and review.get("image_sha256") == asset.get("sha256")
            and review.get("tags_sha256") == tags_digest(tags))


def character_master_shown(scene_text: str, master_id: str, approved_ids: set[str]) -> bool:
    """Accept a character cutout or an approved scene derived from that master."""
    for tag in re.findall(r"<img\b[^>]*>", scene_text, re.I):
        attrs = dict(re.findall(r'([\w-]+)=["\']([^"\']*)["\']', tag))
        image_id = attrs.get("data-asset-id")
        if image_id not in approved_ids:
            continue
        if image_id == master_id or master_id in attrs.get("data-character-masters", "").split():
            return True
    return False


def inside(root: Path, relative: str | None) -> Path | None:
    if not relative or not isinstance(relative, str):
        return None
    path = Path(relative)
    if path.is_absolute():
        return None
    resolved = (root / path).resolve()
    return resolved if resolved.is_relative_to(root.resolve()) else None


def media_info(path: Path) -> dict:
    exe = shutil.which("ffprobe")
    if not exe:
        raise RuntimeError("ffprobe 未安装或不在 PATH")
    cmd = [exe, "-v", "error", "-show_entries",
           "format=duration:stream=codec_name,codec_type,duration,width,height,pix_fmt,r_frame_rate,sample_rate,channels",
           "-of", "json", str(path)]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "ffprobe 失败")
    return json.loads(result.stdout)


def srt_cues(path: Path) -> list[tuple[float, float, str]]:
    source = path.read_text(encoding="utf-8-sig").strip()
    blocks = re.split(r"\r?\n\s*\r?\n", source)
    cues = []

    def seconds(value: str) -> float:
        hour, minute, rest = value.replace(",", ".").split(":")
        return int(hour) * 3600 + int(minute) * 60 + float(rest)

    for number, block in enumerate(blocks, 1):
        lines = block.splitlines()
        if lines and lines[0].strip().isdigit():
            lines = lines[1:]
        if len(lines) < 2 or " --> " not in lines[0]:
            raise ValueError(f"SRT 第 {number} 段格式无效")
        start, end = map(seconds, lines[0].split(" --> ", 1))
        text = "".join(x.strip() for x in lines[1:])
        if not text or start < 0 or end <= start:
            raise ValueError(f"SRT 第 {number} 段内容或时间无效")
        if cues and start < cues[-1][1] - 0.001:
            raise ValueError(f"SRT 第 {number} 段与前段重叠")
        cues.append((start, end, text))
    if not cues:
        raise ValueError("SRT 没有字幕段")
    return cues


def spoken_key(value: str) -> str:
    return "".join(char.lower() for char in value if char.isalnum())


def screen_srt_issues(spoken_path: Path, screen_path: Path) -> list[str]:
    """Accept only the screen_text.py punctuation treatment of the spoken SRT."""
    helper = BASE.parent / ".agents/skills/ppt-microcourse/scripts/screen_text.py"
    if not helper.is_file():
        return ["缺少屏显字幕标点检查脚本"]
    strip_punctuation = runpy.run_path(str(helper))["strip_terminal_punctuation"]
    spoken_blocks = re.split(r"\r?\n\s*\r?\n", spoken_path.read_text(encoding="utf-8-sig").strip())
    screen_blocks = re.split(r"\r?\n\s*\r?\n", screen_path.read_text(encoding="utf-8-sig").strip())
    if len(spoken_blocks) != len(screen_blocks):
        return ["屏显字幕段数与已校准语音字幕不一致"]
    issues = []
    for number, (spoken_block, screen_block) in enumerate(zip(spoken_blocks, screen_blocks), 1):
        def parts(block: str) -> tuple[tuple[str, ...], list[str]]:
            lines = block.splitlines()
            heading = lines[:2] if lines and lines[0].strip().isdigit() else lines[:1]
            return tuple(line.strip() for line in heading), lines[len(heading):]

        spoken_heading, spoken_lines = parts(spoken_block)
        screen_heading, screen_lines = parts(screen_block)
        if spoken_heading != screen_heading:
            issues.append(f"第 {number} 条屏显字幕编号或时间与校准字幕不一致")
        expected_text = "".join(strip_punctuation(line.strip()) for line in spoken_lines)
        screen_text = "".join(line.strip() for line in screen_lines)
        if screen_text != expected_text or any(strip_punctuation(line) != line.rstrip() for line in screen_lines):
            issues.append(f"第 {number} 条屏显字幕文字须只去除允许的句末标点")
    return issues


def alignment_report_issues(report: dict, audio_hash: str, srt_hash: str,
                            audio_length: float, cues: list[tuple[float, float, str]]) -> list[str]:
    """Check recorded audio-derived cue observations against the caption track.

    The report's provenance and listening review remain human responsibilities;
    file metadata or SRT syntax alone cannot prove speech alignment.
    """
    issues = []
    if (report.get("schema_version") != 1 or report.get("audio_sha256") != audio_hash or
            report.get("srt_sha256") != srt_hash):
        issues.append("对齐记录未绑定当前正式音频与字幕")
    if report.get("method") not in {"forced_alignment", "asr_reviewed", "manual_listening"} or not str(report.get("source_evidence") or "").strip():
        issues.append("对齐记录须注明音频测时方法与原始依据")
    observations = report.get("cues")
    if not isinstance(observations, list) or len(observations) != len(cues):
        return issues + ["对齐记录须逐条覆盖当前 SRT"]
    for number, (observation, cue) in enumerate(zip(observations, cues), 1):
        if not isinstance(observation, dict) or observation.get("number") != number:
            issues.append(f"第 {number} 条字幕的音频对齐记录缺失或乱序")
            continue
        measured_start, measured_end = observation.get("audio_start"), observation.get("audio_end")
        if (any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                for value in (measured_start, measured_end)) or measured_start < 0 or
                measured_end <= measured_start or measured_end > audio_length + 0.15):
            issues.append(f"第 {number} 条字幕的音频实测时间无效")
            continue
        if abs(measured_start - cue[0]) > 0.15 or abs(measured_end - cue[1]) > 0.15:
            issues.append(f"第 {number} 条字幕与音频实测起止相差超过 0.15 秒")
        heard_text = observation.get("heard_text")
        if not isinstance(heard_text, str) or spoken_key(heard_text) != spoken_key(cue[2]):
            issues.append(f"第 {number} 条字幕与听到的语音文字不一致")
    return issues


def storyboard_issues(board: dict, audio_hash: str, srt_hash: str,
                      script_text: str, audio_length: float,
                      cues: list[tuple[float, float, str]]) -> list[str]:
    """Check that the shot plan is tied to the measured voice track."""
    issues = []
    if board.get("schema_version") != 1 or board.get("audio_sha256") != audio_hash or board.get("srt_sha256") != srt_hash:
        issues.append("分镜版本未绑定当前正式音频与校准字幕")
    if not isinstance(board.get("granularity_instruction"), str) or not board["granularity_instruction"].strip():
        issues.append("分镜未记录用户指定的拆镜细粒度")
    policy = board.get("template_policy")
    if (not isinstance(policy, dict) or policy.get("mode") not in {"unified", "varied"} or
            not isinstance(policy.get("reason"), str) or not policy["reason"].strip()):
        issues.append("分镜须按内容逻辑说明主体版式统一或变化的理由")
    scenes = board.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        return issues + ["分镜至少包含一镜"]
    previous_end = 0.0
    seen_ids = set()
    mapped_cues = set()
    spoken = []
    srt_matches_script = spoken_key(script_text) == spoken_key("".join(cue[2] for cue in cues))
    for number, scene in enumerate(scenes, 1):
        if not isinstance(scene, dict):
            issues.append(f"第 {number} 镜不是对象")
            continue
        shot_id = str(scene.get("id") or "")
        if not shot_id or shot_id in seen_ids:
            issues.append(f"第 {number} 镜 ID 缺失或重复")
        seen_ids.add(shot_id)
        start, duration = scene.get("start"), scene.get("duration")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
               for v in (start, duration)) or duration <= 0 or start < 0:
            issues.append(f"第 {number} 镜起点或时长无效")
            continue
        if abs(start - previous_end) > 0.15:
            issues.append(f"第 {number} 镜与上一镜时间不连续")
        previous_end = start + duration
        cue_numbers = scene.get("cue_numbers")
        valid_cue_numbers = []
        if not isinstance(cue_numbers, list) or not cue_numbers:
            issues.append(f"第 {number} 镜未关联 SRT 字幕段")
        else:
            for cue_number in cue_numbers:
                if isinstance(cue_number, bool) or not isinstance(cue_number, int) or not 1 <= cue_number <= len(cues):
                    issues.append(f"第 {number} 镜字幕段编号无效")
                    continue
                cue_start, cue_end, _ = cues[cue_number - 1]
                if start >= cue_end + 0.15 or start + duration <= cue_start - 0.15:
                    issues.append(f"第 {number} 镜与字幕段 {cue_number} 时间不相交")
                mapped_cues.add(cue_number)
                valid_cue_numbers.append(cue_number)
        if not isinstance(scene.get("screen_text"), str):
            issues.append(f"第 {number} 镜画面文案须为文字；无屏显文字时填空字符串")
        for field, label in [("narration", "旁白"),
                             ("visual", "画面动作"), ("transition", "转场/收束"),
                             ("logic_role", "教学逻辑作用"), ("logic_link", "前后逻辑关系"),
                             ("layout_id", "主体版式"), ("effect", "动效"),
                             ("effect_reason", "动效服务内容的理由")]:
            if not isinstance(scene.get(field), str) or not scene[field].strip():
                issues.append(f"第 {number} 镜缺少{label}")
        if isinstance(scene.get("narration"), str):
            spoken.append(scene["narration"])
            if srt_matches_script and valid_cue_numbers:
                cue_text = spoken_key("".join(cues[index - 1][2] for index in sorted(set(valid_cue_numbers))))
                if spoken_key(scene["narration"]) not in cue_text:
                    issues.append(f"第 {number} 镜旁白与所关联 SRT 字幕段不一致")
        visual_beats = scene.get("visual_beats")
        if not isinstance(visual_beats, list) or not visual_beats:
            issues.append(f"第 {number} 镜至少需要一个随声音触发的画面动作")
        else:
            for beat_number, beat in enumerate(visual_beats, 1):
                label = f"第 {number} 镜第 {beat_number} 个画面动作"
                if not isinstance(beat, dict):
                    issues.append(label + "格式无效")
                    continue
                moment = beat.get("time")
                if (isinstance(moment, bool) or not isinstance(moment, (int, float)) or
                        not math.isfinite(moment) or not start <= moment < start + duration):
                    issues.append(label + "时间须位于本镜内")
                cue_number = beat.get("cue_number")
                if (isinstance(cue_number, bool) or not isinstance(cue_number, int) or
                        cue_number not in valid_cue_numbers):
                    issues.append(label + "须关联本镜的字幕段")
                    cue = None
                else:
                    cue = cues[cue_number - 1]
                    if isinstance(moment, (int, float)) and not isinstance(moment, bool) and math.isfinite(moment):
                        if not cue[0] - 0.15 <= moment <= cue[1] + 0.15:
                            issues.append(label + "时间与触发词所在字幕段不相交")
                trigger = beat.get("spoken_trigger")
                trigger_key = spoken_key(trigger) if isinstance(trigger, str) else ""
                narration_key = spoken_key(scene.get("narration")) if isinstance(scene.get("narration"), str) else ""
                cue_key = spoken_key(cue[2]) if cue else ""
                if not trigger_key or (trigger_key not in narration_key and trigger_key not in cue_key):
                    issues.append(label + "触发词须来自本镜旁白或所关联字幕")
                for field, field_label in (("element", "画面元素"), ("action", "入场/强调/移动/退场动作")):
                    if not isinstance(beat.get(field), str) or not beat[field].strip():
                        issues.append(label + "缺少" + field_label)
        if not isinstance(scene.get("asset_ids"), list):
            issues.append(f"第 {number} 镜资产 ID 清单格式无效")
    if abs(previous_end - audio_length) > 0.5:
        issues.append("分镜末镜时间与正式音频时长不符")
    if mapped_cues != set(range(1, len(cues) + 1)):
        issues.append("分镜未覆盖所有 SRT 字幕段")
    if spoken_key("".join(spoken)) != spoken_key(script_text):
        issues.append("分镜各镜旁白未完整覆盖已确认正文")
    if isinstance(policy, dict) and policy.get("mode") == "unified":
        layouts = {scene.get("layout_id") for scene in scenes if isinstance(scene, dict) and isinstance(scene.get("layout_id"), str)}
        if len(layouts) > 1:
            issues.append("选择统一主体版式时，各镜 layout_id 应一致")
    if isinstance(policy, dict) and policy.get("mode") == "varied":
        layouts = {scene.get("layout_id") for scene in scenes if isinstance(scene, dict) and isinstance(scene.get("layout_id"), str)}
        if len(layouts) < 2:
            issues.append("选择变化主体版式时，至少两镜使用不同 layout_id")
    return issues


def exception_recorded(state: dict, kind: str) -> bool:
    return any(isinstance(item, dict) and item.get("type") == kind and item.get("reason")
               for item in state.get("accepted_exceptions", []))


def init(args) -> int:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.id):
        raise ValueError("片段 ID 只能使用字母、数字、下划线和连字符")
    if not args.title.strip() or re.search(r'[<>:"/\\|?*]', args.title):
        raise ValueError("标题为空或包含路径保留字符")
    root = Path(args.root).resolve()
    target = root / f"{args.date}_{args.id}_{args.title.strip()}"
    if target.exists():
        raise FileExistsError(f"目录已存在，不覆盖：{target}")
    target.mkdir(parents=True)
    for folder in FOLDERS:
        (target / folder).mkdir(parents=True)
    state = json.loads((BASE / "templates/production-state.template.json").read_text(encoding="utf-8"))
    released = json.loads((BASE / "workflow-current.json").read_text(encoding="utf-8"))
    state["workflow_release"]["version"] = released["scopes"]["microcourse"]["version"]
    state["segment_id"] = args.id
    state["title"] = args.title.strip()
    (target / "production-state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    shutil.copyfile(BASE / "templates/片段简报.md", target / "片段简报.md")
    (target / "先读我.txt").write_text("先填写片段简报与 production-state.json；按微课程生产工作流/README.md 逐关口制作。\n", encoding="utf-8")
    print(target)
    return 0


def assets(args) -> int:
    index, _, _ = asset_source(args)
    found = 0
    for asset in index.get("assets", []):
        roles = asset.get("roles", [])
        if args.role and args.role not in roles and args.role != asset.get("role_name"):
            continue
        print(f"{asset.get('id')}\t{asset.get('status')}\t{asset.get('title')}\t{asset.get('file')}\t{','.join(asset.get('tags', []))}")
        found += 1
    print(f"共 {found} 件；只读查询，未改变正式资产库。")
    return 0


def asset_source(args):
    if getattr(args, "library", None):
        library = Path(args.library).resolve()
        index_path = library / "资产索引.json"
        index = json.loads(index_path.read_text(encoding="utf-8"))

        def read_asset(asset):
            file = inside(library, asset["file"])
            if not file or not file.is_file():
                raise ValueError("资产文件不在正式资产库内")
            return file.read_bytes()

        return index, read_asset, str(library)
    archive = Path(args.zip).resolve()
    with zipfile.ZipFile(archive) as z:
        index_name = next((name for name in z.namelist() if name.endswith("资产索引.json")), None)
        if not index_name:
            raise ValueError("ZIP 内没有资产索引.json")
        index = json.loads(z.read(index_name))

    def read_asset(asset):
        with zipfile.ZipFile(archive) as z:
            archive_name = index_name.rsplit("/", 1)[0] + "/" + asset["file"].replace("\\", "/")
            if archive_name not in z.namelist() or ".." in Path(asset["file"]).parts:
                raise ValueError("资产文件不在 ZIP 的安全路径内")
            return z.read(archive_name)

    return index, read_asset, str(archive)


def asset_copy(args) -> int:
    """Copy a reviewed asset from the live library or a historical ZIP."""
    root = Path(args.segment).resolve()
    state_path = root / "production-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    index, read_asset, source = asset_source(args)
    asset = next((item for item in index.get("assets", []) if item.get("id") == args.id), None)
    if not asset:
        raise ValueError(f"资产 ID 不在索引中：{args.id}")
    if asset.get("status") not in {"已使用", "用户已批准", "已批准", "已确认", "当前采用", "approved"} or asset.get("approved_for_reuse") is False:
        raise ValueError("该资产未获批准，不能直接复用")
    if not generated_asset_review_valid(asset):
        raise ValueError("新生成资产的角色或标签审核记录无效")
    data = read_asset(asset)
    found = hashlib.sha256(data).hexdigest()
    if found.lower() != asset["sha256"].lower():
        raise ValueError("资产文件与索引 SHA-256 不一致")
    rel = f"02制作工程/assets/{args.id}_{Path(asset['file']).name}"
    target = inside(root, rel)
    if not target:
        raise ValueError("资产目标路径不安全")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and digest(target) != found:
        raise FileExistsError("同名资产内容不同，不覆盖")
    if not target.exists():
        target.write_bytes(data)
    visual = state.setdefault("visual", {})
    records = visual.setdefault("assets", [])
    if not any(item.get("id") == args.id for item in records):
        record = {"id": args.id, "status": "approved", "source_status": asset["status"],
                  "file": rel, "sha256": found, "source_index": source}
        if asset.get("origin") == "new_generated":
            for key in ("origin", "approval_schema_version", "kind", "title", "role_id", "role_name",
                        "identity_description", "tags", "tag_review"):
                if key in asset:
                    record[key] = asset[key]
        records.append(record)
    if args.brand:
        brands = visual.setdefault("brand_asset_ids", [])
        if args.id not in brands:
            brands.append(args.id)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已复用 {args.id}: {target} ({found})")
    return 0


def asset_register(args) -> int:
    """Register an explicitly approved candidate in the live asset library."""
    candidate_path = Path(args.candidate).resolve()
    candidate = json.loads(candidate_path.read_text(encoding="utf-8"))
    if not args.evidence.strip():
        raise ValueError("需要用户确认图片、角色和最终标签的审核依据")
    prompt = candidate.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or "<" in prompt:
        raise ValueError("新生成资产须保留实际生成提示词")
    kind = candidate.get("kind", "人物")
    folders = {"人物": "01人物", "场景": "02场景与道具", "道具": "02场景与道具", "图形": "03图形与品牌"}
    if kind not in folders:
        raise ValueError("新资产 kind 须为人物、场景、道具或图形")
    category_id = candidate.get("role_id" if kind == "人物" else "category_id", "")
    if not isinstance(category_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", category_id):
        raise ValueError("人物 role_id 或其他资产 category_id 只能用字母、数字、下划线和连字符")
    image = inside(candidate_path.parent, candidate.get("image"))
    if not image or not image.is_file() or image.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise ValueError("候选图片缺失或格式不支持")
    image_sha = digest(image)
    asset_id = candidate.get("id") or "VIS-" + image_sha[:12]
    if not re.fullmatch(r"VIS-[A-Za-z0-9_-]+", asset_id):
        raise ValueError("资产 ID 格式无效")
    tags = candidate.get("tags")
    review = {"status": "approved", "evidence": args.evidence.strip(),
              "image_sha256": image_sha,
              "tags_sha256": tags_digest(tags) if isinstance(tags, list) else None}
    entry = {"id": asset_id, "title": candidate.get("title") or candidate.get("role_name"),
             "kind": kind, "file": f"{folders[kind]}/{category_id}/{asset_id}{image.suffix.lower()}",
             "sha256": image_sha, "bytes": image.stat().st_size,
             "status": "用户已批准", "approved_for_reuse": True,
             "origin": "new_generated", "approval_schema_version": 2,
             "role_id": candidate.get("role_id"), "role_name": candidate.get("role_name"),
             "identity_description": candidate.get("identity_description"),
             "tags": tags, "tag_review": review,
             "roles": [candidate.get("role_name")] if kind == "人物" else [],
             "style_id": candidate.get("style_id"),
             "note": candidate.get("use_cases"), "version": candidate.get("version") or "v1",
             "registered_on": date.today().isoformat(),
             "generation_method": candidate.get("generation_method") or "待审候选，经用户确认"}
    prompt_rel = f"06来源与提示词/{asset_id}/生成提示词.txt"
    entry["related_files"] = [prompt_rel]
    if not generated_asset_review_valid(entry):
        raise ValueError("候选的角色、形象描述或最终标签不完整")
    library = Path(args.library).resolve()
    index_path = library / "资产索引.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    if any(item.get("id") == asset_id or item.get("sha256") == image_sha for item in index.get("assets", [])):
        raise ValueError("资产 ID 或图片指纹已在正式索引中；请复用或建立明确的新版本")
    target = inside(library, entry["file"])
    if not target or target.exists():
        raise ValueError("正式库目标路径无效或已存在")
    history = library / "索引历史"
    history.mkdir(parents=True, exist_ok=True)
    backup = history / f"资产索引_入库前_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.json"
    shutil.copy2(index_path, backup)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(image, target)
    if digest(target) != image_sha:
        target.unlink()
        raise ValueError("复制后的图片指纹不符")
    prompt_target = inside(library, prompt_rel)
    prompt_target.parent.mkdir(parents=True, exist_ok=True)
    prompt_target.write_text(prompt, encoding="utf-8")
    index.setdefault("assets", []).append(entry)
    if kind == "人物":
        roles = index.setdefault("roles", [])
        role = next((item for item in roles if item.get("role") == entry["role_name"]), None)
        if role:
            role.setdefault("asset_ids", []).append(asset_id)
            role["status"] = "已有已批准母版"
        else:
            roles.append({"role": entry["role_name"], "status": "已有已批准母版", "asset_ids": [asset_id]})
    index["updated"] = date.today().isoformat()
    temporary = index_path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(index_path)
    print(f"已入库 {asset_id}；图片 {image_sha}；标签 {review['tags_sha256']}；旧索引 {backup}")
    return 0


def template_entry(registry_path: Path, version: str | None = None):
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    selected = version or registry.get("active_version")
    entry = next((item for item in registry.get("versions", []) if item.get("version") == selected), None)
    if not entry:
        raise ValueError(f"母版版本不存在或尚无启用版本：{selected}")
    return registry, entry


def reference_document(registry_path: Path, entry: dict) -> tuple[str, Path, Path]:
    root = registry_path.parent
    config_path = inside(root, entry.get("reference_content"))
    if not config_path or not config_path.is_file():
        raise ValueError("缺少样图内容配置")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    body_path = inside(root, config.get("body_file"))
    shell_path = inside(root, entry.get("shell_html"))
    if not body_path or not body_path.is_file() or not shell_path or not shell_path.is_file():
        raise ValueError("样图主体或母版外框缺失")
    header = config.get("header_text")
    if not header or not isinstance(header, str):
        raise ValueError("样图页眉文字未填写")
    document = shell_path.read_text(encoding="utf-8")
    replacements = {
        "{{HEADER_TEXT}}": html.escape(header), "{{SCENE_CSS_LINK}}": "",
        "{{THEME_CSS}}": "./theme.css", "{{LOGO_SRC}}": "./assets/logo.png",
        "{{BODY_HTML}}": body_path.read_text(encoding="utf-8"),
        "{{CAPTION_TEXT}}": html.escape(config.get("caption_text", "")),
        "{{MOTION_SCRIPT}}": "",
    }
    for key, value in replacements.items():
        document = document.replace(key, value)
    if "{{" in document:
        raise ValueError("样图外框有未填占位符")
    return document, config_path, body_path


def template_build(args) -> int:
    registry_path = Path(args.registry).resolve()
    _, entry = template_entry(registry_path, args.version)
    if entry.get("status") == "approved":
        raise ValueError("已批准母版不可原地重建；请创建修订版")
    document, _, _ = reference_document(registry_path, entry)
    source = inside(registry_path.parent, entry.get("source_html"))
    if not source:
        raise ValueError("样图 HTML 目标路径越界")
    source.write_text(document, encoding="utf-8")
    print(f"已从锁定外框与示例主体重建：{source}；请重新渲染 PNG")
    return 0


def verify_template(registry_path: Path, entry: dict) -> None:
    root = registry_path.parent
    for field, hash_field in [("source_html", "source_html_sha256"),
                              ("shell_html", "shell_html_sha256"),
                              ("source_css", "source_css_sha256"), ("preview_png", "preview_png_sha256")]:
        path = inside(root, entry.get(field))
        expected = entry.get(hash_field)
        if not path or not path.is_file() or not expected or digest(path) != expected:
            raise ValueError(f"母版 {field} 缺失或 SHA-256 不符")
    preview = inside(root, entry["preview_png"])
    if png_dimensions(preview) != (1920, 1080):
        raise ValueError("母版样图不是 1920×1080 PNG")
    for asset in entry.get("assets", []):
        path = inside(root, asset.get("file"))
        if not path or not path.is_file() or digest(path) != asset.get("sha256"):
            raise ValueError(f"母版资产缺失或指纹不符：{asset.get('id')}")
    expected, config, body = reference_document(registry_path, entry)
    if digest(config) != entry.get("reference_content_sha256") or digest(body) != entry.get("demo_body_sha256"):
        raise ValueError("样图内容配置或示例主体的指纹不符")
    if root.joinpath(entry["source_html"]).read_text(encoding="utf-8") != expected:
        raise ValueError("样图 HTML 与锁定外框/示例主体不一致，请先 template-build")


def template_refresh(args) -> int:
    registry_path = Path(args.registry).resolve()
    registry, entry = template_entry(registry_path, args.version)
    if entry.get("status") == "approved":
        raise ValueError("已批准版本不可原地刷新；请先创建修订版")
    _, config_path, body_path = reference_document(registry_path, entry)
    entry["reference_content_sha256"] = digest(config_path)
    entry["demo_body_sha256"] = digest(body_path)
    for field, hash_field in [("source_html", "source_html_sha256"),
                              ("shell_html", "shell_html_sha256"),
                              ("source_css", "source_css_sha256"), ("preview_png", "preview_png_sha256")]:
        path = inside(registry_path.parent, entry.get(field))
        if not path or not path.is_file():
            raise FileNotFoundError(f"缺少母版文件：{field}")
        entry[hash_field] = digest(path)
    verify_template(registry_path, entry)
    registry_path.write_text(json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已刷新 {entry['version']} 的源文件与样图指纹；状态仍为待审")
    return 0


def template_approve(args) -> int:
    registry_path = Path(args.registry).resolve()
    registry, entry = template_entry(registry_path, args.version)
    if not args.evidence.strip() or entry.get("status") != "pending_review":
        raise ValueError("缺少用户明确确认依据或版本状态不可批准")
    if entry.get("preview_kind") == "conceptual_mockup":
        raise ValueError("当前仅有配色示意图；先生成实际 HTML 渲染样图并刷新母版记录")
    verify_template(registry_path, entry)
    entry["status"] = "approved"
    entry["user_approval_evidence"] = args.evidence.strip()
    registry["active_version"] = entry["version"]
    registry_path.write_text(json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已记录用户批准，并启用母版 {entry['version']}")
    return 0


def template_revise(args) -> int:
    registry_path = Path(args.registry).resolve()
    registry, old = template_entry(registry_path, args.source_version)
    if any(item.get("version") == args.new_version for item in registry.get("versions", [])):
        raise FileExistsError("新母版版本已存在，不覆盖")
    if not re.fullmatch(r"v[0-9]+", args.new_version):
        raise ValueError("新版本号格式应为 v2、v3 等")
    source_dir = registry_path.parent / old["version"]
    target_dir = registry_path.parent / args.new_version
    if target_dir.exists():
        raise FileExistsError("新版本目录已存在，不覆盖")
    target_dir.mkdir()
    for filename in ["template.html", "shell.html", "theme.css", "reference-content.json", "demo-body.html"]:
        shutil.copy2(source_dir / filename, target_dir / filename)
    shutil.copytree(source_dir / "assets", target_dir / "assets")
    if (source_dir / "sample.png").is_file():
        shutil.copy2(source_dir / "sample.png", target_dir / "source-reference.png")
    new = json.loads(json.dumps(old))
    new["version"] = args.new_version
    new["status"] = "pending_review"
    new["user_approval_evidence"] = None
    for key in ["source_html_sha256", "shell_html_sha256", "source_css_sha256", "preview_png_sha256",
                "reference_content_sha256", "demo_body_sha256"]:
        new[key] = None
    for key in ["source_html", "shell_html", "reference_content", "source_css", "preview_png", "source_reference"]:
        if new.get(key):
            new[key] = new[key].replace(old["version"] + "/", args.new_version + "/", 1)
    for asset in new.get("assets", []):
        asset["file"] = asset["file"].replace(old["version"] + "/", args.new_version + "/", 1)
    config_path = target_dir / "reference-content.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["body_file"] = f"{args.new_version}/demo-body.html"
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    registry["versions"].append(new)
    registry_path.write_text(json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已创建待审 {args.new_version}：修改源文件后重新渲染 sample.png，再刷新指纹")
    return 0


def template_use(args) -> int:
    registry_path = Path(args.registry).resolve()
    registry, entry = template_entry(registry_path, args.version)
    if entry.get("status") != "approved" or not entry.get("user_approval_evidence"):
        raise ValueError("只能调用有用户明确确认依据的母版版本")
    verify_template(registry_path, entry)
    segment = Path(args.segment).resolve()
    state_path = segment / "production-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    target_root = segment / "02制作工程/series-template" / entry["version"]
    if target_root.exists():
        raise FileExistsError("该片段已有同版母版；不覆盖，先核查现有版本")
    source_dir = registry_path.parent / entry["version"]
    target_root.mkdir(parents=True)
    for filename in ["template.html", "shell.html", "theme.css", "sample.png"]:
        shutil.copy2(source_dir / filename, target_root / filename)
    shutil.copytree(source_dir / "assets", target_root / "assets")
    rel = target_root.relative_to(segment).as_posix()
    state["series_template"] = {
        "version": entry["version"], "style_id": entry.get("style_id"), "status": "approved",
        "source_html_file": rel + "/template.html", "source_html_sha256": entry["source_html_sha256"],
        "shell_html_file": rel + "/shell.html", "shell_html_sha256": entry["shell_html_sha256"],
        "source_css_file": rel + "/theme.css", "source_css_sha256": entry["source_css_sha256"],
        "preview_file": rel + "/sample.png", "preview_sha256": entry["preview_png_sha256"],
        "user_approval_evidence": entry["user_approval_evidence"],
        "locked_regions": entry["locked_regions"]}
    background_asset = next((a for a in entry.get("assets", []) if a.get("role") == "background_image"), None)
    if background_asset:
        state["series_template"]["background_image_file"] = rel + "/assets/" + Path(background_asset["file"]).name
        state["series_template"]["background_image_sha256"] = background_asset["sha256"]
    visual = state.setdefault("visual", {})
    visual["style_id"] = entry.get("style_id")
    visual["style_status"] = "approved"
    visual["background_mode"] = {"soft_green": "light", "dark_practice": "dark",
                                 "mixed_gradient": "gradient"}.get(entry.get("style_id"))
    records = visual.setdefault("assets", [])
    brands = visual.setdefault("brand_asset_ids", [])
    for asset in entry.get("assets", []):
        if asset.get("role") != "brand_logo":
            continue
        filename = rel + "/assets/" + Path(asset["file"]).name
        if not any(item.get("id") == asset["id"] for item in records):
            records.append({"id": asset["id"], "status": "approved", "file": filename,
                            "sha256": asset["sha256"], "source": "approved_series_template"})
        if asset["id"] not in brands:
            brands.append(asset["id"])
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已复制并绑定母版 {entry['version']} 到片段 {segment}")
    return 0


def template_compose(args) -> int:
    """Fill a locked shell with episode-specific body markup and optional motion."""
    segment = Path(args.segment).resolve()
    preflight = io.StringIO()
    with contextlib.redirect_stdout(preflight):
        ready = check(argparse.Namespace(segment=str(segment), gate="storyboard"))
    if ready:
        failures = "；".join(line[5:] for line in preflight.getvalue().splitlines() if line.startswith("FAIL "))
        raise ValueError("正式音频、字幕或已审分镜关口未通过：" + failures)
    state_path = segment / "production-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    storyboard = state.get("storyboard", {})
    storyboard_file = inside(segment, storyboard.get("file"))
    if (storyboard.get("status") != "user_approved" or not storyboard.get("user_approval_evidence") or
            not storyboard_file or not storyboard_file.is_file() or digest(storyboard_file) != storyboard.get("sha256") or
            storyboard.get("approved_sha256") != storyboard.get("sha256")):
        raise ValueError("先完成正式音频对齐的分镜并取得用户确认")
    srt_state = state.get("srt", {})
    current_srt_hash = srt_state.get("calibrated_sha256") if srt_state.get("calibrated_file") else srt_state.get("sha256")
    if storyboard.get("audio_sha256") != state.get("audio", {}).get("sha256") or storyboard.get("srt_sha256") != current_srt_hash:
        raise ValueError("分镜绑定的音频或字幕已变化；先重新校时和确认分镜")
    master = state.get("series_template", {})
    if master.get("status") not in {"approved", "ready"} or not master.get("version"):
        raise ValueError("先按已批准分镜准备品牌外框与本段视觉源")
    audio_file = inside(segment, state.get("audio", {}).get("file"))
    srt_file = inside(segment, srt_state.get("calibrated_file") or srt_state.get("file"))
    script_file = inside(segment, state.get("script", {}).get("file"))
    if not all(path and path.is_file() for path in (audio_file, srt_file, script_file)):
        raise ValueError("正式音频、字幕或正文缺失；先完成时间轴")
    if digest(audio_file) != storyboard["audio_sha256"] or digest(srt_file) != storyboard["srt_sha256"]:
        raise ValueError("正式音频或字幕文件已变化；先重新校时和确认分镜")
    board = json.loads(storyboard_file.read_text(encoding="utf-8"))
    if not isinstance(board, dict):
        raise ValueError("分镜 JSON 顶层必须是对象")
    if (storyboard.get("granularity_instruction") != board.get("granularity_instruction") or
            not storyboard.get("granularity_user_evidence")):
        raise ValueError("先记录用户指定的拆镜细粒度及依据")
    issues = storyboard_issues(board, digest(audio_file), digest(srt_file),
                               script_file.read_text(encoding="utf-8-sig"), float(media_info(audio_file)["format"]["duration"]),
                               srt_cues(srt_file))
    if issues:
        raise ValueError("分镜未通过正式音频校验：" + "；".join(issues))
    shell = inside(segment, master.get("shell_html_file"))
    theme = inside(segment, master.get("source_css_file"))
    logo_record = next((a for a in state.get("visual", {}).get("assets", [])
                        if a.get("id") in state.get("visual", {}).get("brand_asset_ids", [])), None)
    logo = inside(segment, logo_record.get("file")) if logo_record else None
    scene = inside(segment, args.scene)
    output = inside(segment, args.output)
    if not all(p and p.is_file() for p in [shell, theme, logo, scene]) or not output:
        raise ValueError("母版、Logo、场景源或输出路径缺失/越界")
    if output.exists():
        raise FileExistsError("组合后的 HTML 已存在；请使用新版本文件名，不覆盖")
    if digest(shell) != master.get("shell_html_sha256") or digest(theme) != master.get("source_css_sha256"):
        raise ValueError("母版源文件指纹已变化；请使用已审核版本")
    body = scene.read_text(encoding="utf-8")
    if re.search(r"<\s*(html|head|body|header|footer|style|script|link)\b|series-header|series-caption|\bprogress\b", body, re.I):
        raise ValueError("场景片段只能提供主体 HTML，不可修改页眉/页脚或嵌入样式脚本")
    scene_css = inside(segment, args.scene_css) if args.scene_css else None
    if args.scene_css and (not scene_css or not scene_css.is_file()):
        raise ValueError("场景 CSS 缺失或越界")
    if scene_css and re.search(r"(^|[\s,{])(:root|html|body|header|footer|\.series-header|\.series-caption|\.series-logo|\.progress)\b",
                               scene_css.read_text(encoding="utf-8"), re.I):
        raise ValueError("场景 CSS 不能覆盖母版固定区域")
    motion = inside(segment, args.motion_js) if args.motion_js else None
    if args.motion_js and (not motion or not motion.is_file()):
        raise ValueError("动效 JS 缺失或越界")
    if state.get("course_name") != "淘课 · AI落地官赋能营":
        raise ValueError("课程名须与已确认页眉一致：淘课 · AI落地官赋能营")
    episode_header = state.get("episode_header")
    if not isinstance(episode_header, str) or not re.fullmatch(r"(?:上集|下集)\s+\S.+|\d{2}\S.+", episode_header):
        raise ValueError("填写本集固定页眉，例如：01懂方向、上集 软件系统的基础架构")
    if not state.get("episode_id") or not state.get("section_id") or not state.get("section_title"):
        raise ValueError("填写集 ID、小节 ID 与小节主标题")
    header = state["course_name"] + " · " + episode_header
    relative = lambda target: Path(os.path.relpath(target, output.parent)).as_posix()
    substitutions = {
        "{{HEADER_TEXT}}": html.escape(header),
        "{{SCENE_CSS_LINK}}": f'<link rel="stylesheet" href="{html.escape(relative(scene_css), quote=True)}">' if scene_css else "",
        "{{THEME_CSS}}": html.escape(relative(theme), quote=True),
        "{{LOGO_SRC}}": html.escape(relative(logo), quote=True),
        "{{BODY_HTML}}": body,
        "{{CAPTION_TEXT}}": html.escape(args.caption or ""),
        "{{MOTION_SCRIPT}}": f'<script src="{html.escape(relative(motion), quote=True)}"></script>' if motion else "",
    }
    document = shell.read_text(encoding="utf-8")
    for key, value in substitutions.items():
        document = document.replace(key, value)
    if "{{" in document:
        raise ValueError("母版仍有未填占位符")
    background_image = inside(segment, getattr(args, "background_image", None)) if getattr(args, "background_image", None) else None
    if getattr(args, "background_image", None):
        if not background_image or not background_image.is_file() or background_image.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise ValueError("背景图须是片段目录内的 PNG、JPEG 或 WebP 文件")
        style_id = master.get("style_id")
        if style_id not in {"soft_green", "dark_practice", "mixed_gradient"}:
            raise ValueError("此母版未配置背景图遮罩")
        overlays = {
            "soft_green": "rgba(244,248,245,.85)",
            "dark_practice": "rgba(41,63,54,.84)",
            "mixed_gradient": "linear-gradient(90deg,rgba(244,248,245,.88),rgba(223,237,226,.80) 28%,rgba(57,84,70,.84) 55%)",
        }
        tint = overlays[style_id]
        image_url = html.escape(relative(background_image), quote=True)
        layer = (f'<div class="series-background-image" aria-hidden="true" '
                 f'style="background-image:{tint},url(&quot;{image_url}&quot;)"></div>')
        layer_css = ("<style>.series-background-image{position:absolute;inset:0;z-index:0;"
                     "background-size:cover;background-position:center;pointer-events:none}"
                     ".series-header,.series-body,.series-caption{z-index:1}</style>")
        if "</head>" not in document or '<header class="series-header">' not in document:
            raise ValueError("母版缺少可插入背景层的 head/body 标签")
        document = document.replace("</head>", layer_css + "</head>", 1).replace('<header class="series-header">', layer + '<header class="series-header">', 1)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(document, encoding="utf-8")
    state["animation"] = {
        "html_file": output.relative_to(segment).as_posix(), "html_sha256": digest(output),
        "composed_from_template_version": master["version"],
        "storyboard_sha256": storyboard["sha256"],
        "scene_file": scene.relative_to(segment).as_posix(), "scene_sha256": digest(scene),
        "scene_css_file": scene_css.relative_to(segment).as_posix() if scene_css else None,
        "scene_css_sha256": digest(scene_css) if scene_css else None,
        "motion_js_file": motion.relative_to(segment).as_posix() if motion else None,
        "motion_js_sha256": digest(motion) if motion else None,
        "background_image_file": background_image.relative_to(segment).as_posix() if background_image else None,
        "background_image_sha256": digest(background_image) if background_image else None,
    }
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已按已批准母版组合：{output}")
    return 0


def check(args) -> int:
    root = Path(args.segment).resolve()
    state = json.loads((root / "production-state.json").read_text(encoding="utf-8"))
    errors, warnings, passed = [], [], []

    def require(ok: bool, message: str):
        (passed if ok else errors).append(message)

    def finish() -> int:
        for entry in passed:
            print("PASS", entry)
        for entry in warnings:
            print("WARN", entry)
        for entry in errors:
            print("FAIL", entry)
        print(f"结果：{len(passed)} 项通过，{len(warnings)} 项提醒，{len(errors)} 项未通过")
        return 2 if errors else 0

    def file_of(section: dict, field: str, label: str, hash_field: str | None = None) -> Path | None:
        path = inside(root, section.get(field))
        require(bool(path and path.is_file()), f"{label}存在且位于片段目录内")
        if not path or not path.is_file():
            return None
        if hash_field:
            expected = section.get(hash_field)
            require(bool(expected and digest(path).lower() == expected.lower()), f"{label} SHA-256 与状态一致")
        return path

    require(bool(state.get("segment_id") and state.get("title")), "片段 ID 与标题已填写")
    require(state.get("route") in {"html_motion", "ppt_native"}, "制作路线有效")
    if state.get("route") == "html_motion":
        require(state.get("animation_engine") == "html_seek", "代码动画使用 html_seek")

    script = state.get("script", {})
    manuscript = file_of(script, "file", "纯朗读正文", "sha256")
    spoken = file_of(script, "prompt_spoken_file", "提示词朗读正文") if script.get("prompt_spoken_file") else None
    if manuscript and spoken:
        require(manuscript.read_text(encoding="utf-8-sig").strip() == spoken.read_text(encoding="utf-8-sig").strip(),
                "即梦提示词正文与提交稿逐字一致")

    if args.gate in {"timing", "storyboard", "frames", "sample", "full", "release"}:
        teacher = state.get("teacher_narration", {})
        file_of(teacher, "analysis_file", "教学分析")
        file_of(teacher, "page_design_file", "逐页教学设计")
        file_of(teacher, "timed_script_file", "时间码教师口播稿")
        require(teacher.get("approval_status") == "approved" and bool(teacher.get("approval_evidence")),
                "教师口播已有用户审核依据")
        require(script.get("status") == "approved" and bool(script.get("approval_evidence")),
                "当前朗读正文已锁定且有审核依据")
        require(bool(spoken), "已保存与定稿逐字一致的即梦提示词朗读正文")

        audio = file_of(state.get("audio", {}), "file", "正式音频", "sha256")
        srt_state = state.get("srt", {})
        file_of(srt_state, "file", "原始 SRT", "sha256")
        if srt_state.get("calibrated_file"):
            srt = file_of(srt_state, "calibrated_file", "校准 SRT", "calibrated_sha256")
        else:
            srt = file_of(srt_state, "file", "当前时间轴 SRT", "sha256")
        screen_srt = file_of(srt_state, "screen_file", "屏显 SRT", "screen_sha256") if srt_state.get("screen_file") else srt
        if srt and screen_srt and srt_state.get("screen_file"):
            errors.extend(screen_srt_issues(srt, screen_srt))
        audio_length, cues = None, None
        if audio:
            try:
                audio_length = float(media_info(audio)["format"]["duration"])
                passed.append(f"音频可探测，时长 {audio_length:.3f} 秒")
            except Exception as exc:
                errors.append(f"音频探测失败：{exc}")
        if srt:
            try:
                cues = srt_cues(srt)
                passed.append(f"SRT 有 {len(cues)} 段，时间单调且无重叠")
                if audio_length is not None:
                    require(cues[-1][1] <= audio_length + 0.15, "末条字幕不超过音频尾部")
            except Exception as exc:
                errors.append(str(exc))
        if manuscript and cues:
            same = spoken_key(manuscript.read_text(encoding="utf-8-sig")) == spoken_key("".join(c[2] for c in cues))
            require(same or exception_recorded(state, "script_srt_diff"),
                    "正文与 SRT 一致，或已记录具体差异和接受依据")
            if not same:
                warnings.append("正文与 SRT 存在措辞差异；查看 accepted_exceptions 的具体记录")
        require(state.get("audio", {}).get("text_check") in {"pass", "accepted_exception"},
                "已核对音频错读、漏句与截断，或记录本版例外")
        alignment_file = file_of(srt_state, "alignment_report_file", "逐条音频对齐记录", "alignment_report_sha256")
        if alignment_file and audio and srt and cues is not None and audio_length is not None:
            try:
                report = json.loads(alignment_file.read_text(encoding="utf-8"))
                require(isinstance(report, dict), "音频对齐记录 JSON 顶层为对象")
                if isinstance(report, dict):
                    errors.extend(alignment_report_issues(report, digest(audio), digest(srt), audio_length, cues))
            except (OSError, json.JSONDecodeError) as exc:
                errors.append(f"音频对齐记录无法读取：{exc}")
        require(srt_state.get("alignment_review_status") == "reviewed" and
                bool(srt_state.get("alignment_review_evidence")) and bool(alignment_file) and
                srt_state.get("alignment_review_report_sha256") == digest(alignment_file),
                "逐条音频测时已听审并绑定当前对齐记录")
        require(srt_state.get("caption_review_status") == "reviewed" and
                bool(srt_state.get("caption_review_evidence")) and bool(audio and screen_srt) and
                srt_state.get("caption_review_audio_sha256") == digest(audio) and
                srt_state.get("caption_review_srt_sha256") == digest(screen_srt),
                "当前音频与 SRT 字幕轨已贴准并复核")

        if args.gate == "timing":
            return finish()

        board_state = state.get("storyboard", {})
        board_file = file_of(board_state, "file", "实测音频分镜 JSON", "sha256")
        board = None
        if board_file:
            try:
                board = json.loads(board_file.read_text(encoding="utf-8"))
                require(isinstance(board, dict), "分镜 JSON 顶层为对象")
                if isinstance(board, dict) and audio_length is not None and manuscript and srt and cues is not None:
                    for issue in storyboard_issues(board, digest(audio), digest(srt),
                                                   manuscript.read_text(encoding="utf-8-sig"), audio_length, cues):
                        errors.append(issue)
            except (OSError, json.JSONDecodeError) as exc:
                errors.append(f"分镜 JSON 无法读取：{exc}")
        require(board_state.get("status") == "user_approved" and bool(board_state.get("user_approval_evidence")) and
                bool(board_state.get("sha256")) and board_state.get("approved_sha256") == board_state.get("sha256"),
                "当前分镜内容与用户审核的版本一致")
        require(board_state.get("audio_sha256") == state.get("audio", {}).get("sha256") and
                board_state.get("srt_sha256") == (srt_state.get("calibrated_sha256") if srt_state.get("calibrated_file") else srt_state.get("sha256")),
                "分镜状态绑定当前音频与时间轴 SRT")
        require(bool(board_state.get("granularity_instruction") and board_state.get("granularity_user_evidence")) and
                isinstance(board, dict) and board.get("granularity_instruction") == board_state.get("granularity_instruction"),
                "分镜细粒度由用户指定，并与已审核分镜一致")
        if args.gate == "storyboard":
            return finish()

        visual = state.get("visual", {})
        master = state.get("series_template", {})
        require(master.get("status") in {"approved", "ready"} and bool(master.get("version")),
                "分镜通过后已选定可用的系列品牌外框")
        for field, hash_field, label in [("source_html_file", "source_html_sha256", "母版 HTML"),
                                          ("shell_html_file", "shell_html_sha256", "母版锁定外框"),
                                          ("source_css_file", "source_css_sha256", "母版 CSS"),
                                          ("preview_file", "preview_sha256", "母版样图 PNG")]:
            file_of(master, field, label, hash_field)
        if master.get("background_image_file"):
            file_of(master, "background_image_file", "母版背景图", "background_image_sha256")
        require(bool(visual.get("style_id")) and visual.get("style_status") in {"existing_scheme", "approved"} and
                visual.get("style_id") == master.get("style_id"), "片段风格与系列品牌外框一致")
        preview = inside(root, master.get("preview_file"))
        if preview and preview.is_file():
            try:
                require(png_dimensions(preview) == (1920, 1080), "母版样图尺寸为 1920×1080")
            except ValueError as exc:
                errors.append(str(exc))
        animation = state.get("animation", {})
        require(animation.get("composed_from_template_version") == master.get("version"),
                "本集 HTML 从当前品牌外框组合")
        require(animation.get("storyboard_sha256") == board_state.get("sha256"),
                "本集画面从当前已批准分镜组合")
        composed_html = file_of(animation, "html_file", "本小节组合 HTML", "html_sha256")
        if composed_html:
            html_text = composed_html.read_text(encoding="utf-8")
            expected_header = "淘课 · AI落地官赋能营 · " + str(state.get("episode_header") or "")
            require(html.escape(expected_header) in html_text, "组合 HTML 使用本集固定页眉")
            require(not re.search(r"(?:id|class)=[\"'][^\"']*\bprogress\b", html_text, re.I),
                    "独立小节 HTML 不含进度条")
        file_of(animation, "scene_file", "本集主体场景", "scene_sha256")
        if animation.get("scene_css_file"):
            file_of(animation, "scene_css_file", "本集场景 CSS", "scene_css_sha256")
        if animation.get("motion_js_file"):
            file_of(animation, "motion_js_file", "本集动效 JS", "motion_js_sha256")
        if animation.get("background_image_file"):
            file_of(animation, "background_image_file", "本集可替换背景图", "background_image_sha256")
        require(state.get("course_name") == "淘课 · AI落地官赋能营" and bool(state.get("episode_header")) and
                bool(state.get("episode_id")) and bool(state.get("section_id")) and bool(state.get("section_title")),
                "课程、集页眉及小节信息已填写")
        for sibling_state in root.parent.glob("*/production-state.json"):
            if sibling_state.resolve() == (root / "production-state.json").resolve():
                continue
            try:
                sibling = json.loads(sibling_state.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                errors.append(f"同级片段状态无法读取：{sibling_state}：{exc}")
                continue
            if sibling.get("episode_id") == state.get("episode_id"):
                require(sibling.get("episode_header") == state.get("episode_header"),
                        f"同一集页眉与其他小节一致：{sibling_state.parent.name}")
        require(bool(visual.get("brand_asset_ids")), "页眉 Logo 已绑定已审核资产 ID")
        approved_ids = set()
        for asset in visual.get("assets", []):
            if not isinstance(asset, dict):
                errors.append("资产记录格式无效")
                continue
            require(asset.get("status") == "approved" and bool(asset.get("id")) and bool(asset.get("sha256")),
                    f"资产 {asset.get('id', '?')} 已审核并绑定指纹")
            require(generated_asset_review_valid(asset),
                    f"新生成资产 {asset.get('id', '?')} 的角色、形象和标签已获用户确认，并绑定当前图像与标签指纹")
            file_of(asset, "file", f"资产 {asset.get('id', '?')}", "sha256")
            if asset.get("status") == "approved":
                approved_ids.add(asset.get("id"))
        require(all(asset_id in approved_ids for asset_id in visual.get("brand_asset_ids", [])),
                "页眉 Logo 的 ID 存在于本片段已审核资产清单")
        if isinstance(board, dict) and isinstance(board.get("scenes"), list):
            for scene in board["scenes"]:
                if isinstance(scene, dict) and isinstance(scene.get("asset_ids"), list):
                    require(all(asset_id in approved_ids for asset_id in scene["asset_ids"]),
                            f"第 {scene.get('id', '?')} 镜引用的资产均已审核并复制到片段")
        character_plan = visual.get("character_plan", {})
        role_assets = character_plan.get("role_asset_ids") or {}
        if role_assets:
            require(isinstance(role_assets, dict), "人物角色资产映射格式有效")
            scene_file = inside(root, animation.get("scene_file"))
            scene_text = scene_file.read_text(encoding="utf-8") if scene_file and scene_file.is_file() else ""
            for role_id, asset_id in role_assets.items() if isinstance(role_assets, dict) else []:
                require(bool(role_id and asset_id in approved_ids), f"角色 {role_id} 使用已审核人物资产")
                if state.get("route") == "html_motion":
                    require(character_master_shown(scene_text, asset_id, approved_ids),
                            f"角色 {role_id} 的形象或其已审核情境图实际进入 HTML 场景")
        if args.gate in {"frames", "sample", "full", "release"}:
            frame = state.get("keyframes", {})
            require(frame.get("status") in {"ready", "user_approved"}, "逐镜画面已完成内部检查")
            require(bool(frame.get("version")), "关键帧有明确版本号")
            require(bool(frame.get("files")), "已保存逐镜画面")
            require(frame.get("storyboard_sha256") == board_state.get("sha256") and
                    frame.get("template_version") == master.get("version"),
                    "逐镜画面绑定当前分镜和品牌外框")
            scene_frames = frame.get("scene_frames", [])
            board_scenes = board.get("scenes") if isinstance(board, dict) else None
            scene_lookup = {str(scene.get("id")): scene for scene in board_scenes if isinstance(scene, dict)} if isinstance(board_scenes, list) else {}
            scene_ids = set(scene_lookup)
            mapped_ids = set()
            if isinstance(scene_frames, list):
                for mapping in scene_frames:
                    if not isinstance(mapping, dict):
                        errors.append("逐镜关键帧映射格式无效")
                        continue
                    scene_id = str(mapping.get("scene_id"))
                    mapped_ids.add(scene_id)
                    frame_path = inside(root, mapping.get("file"))
                    require(bool(frame_path and frame_path.is_file()), f"第 {scene_id} 镜关键帧存在")
                    require(mapping.get("file") in frame.get("files", []), f"第 {scene_id} 镜关键帧列入当前版本")
                    scene = scene_lookup.get(scene_id)
                    moment = mapping.get("time")
                    start = scene.get("start") if scene else None
                    duration = scene.get("duration") if scene else None
                    require(bool(isinstance(moment, (int, float)) and not isinstance(moment, bool) and math.isfinite(moment) and
                                 isinstance(start, (int, float)) and isinstance(duration, (int, float)) and
                                 start <= moment < start + duration),
                            f"第 {scene_id} 镜关键帧时间位于本镜内")
            require(bool(scene_ids) and scene_ids <= mapped_ids, "每镜至少有一张画面")
            for filename in frame.get("files", []):
                path = inside(root, filename)
                require(bool(path and path.is_file()), f"关键帧文件存在：{filename}")
                if path and path.is_file() and preview and preview.is_file() and not (animation.get("background_image_file") or master.get("background_image_file")):
                    try:
                        scores = compare_locked_regions(preview, path)
                        require(all(score <= 6 for score in scores.values()),
                                f"关键帧固定区域与样图一致：{filename} {scores}")
                    except Exception as exc:
                        errors.append(f"关键帧样图对照失败 {filename}：{exc}")
            if animation.get("background_image_file") or master.get("background_image_file"):
                warnings.append("背景图已替换：固定区域像素对照不适用；逐帧目视核对 Logo、页眉、字幕和对比度")

    if args.gate == "sample":
        sample = state.get("motion_sample", {})
        require(sample.get("status") in {"ready", "user_approved"}, "短样片完成内部检查")
        require(sample.get("storyboard_sha256") == state.get("storyboard", {}).get("sha256") and
                sample.get("template_version") == state.get("series_template", {}).get("version"),
                "样片绑定当前分镜和母版")
        require(bool(sample.get("keyframes_version")) and
                sample.get("keyframes_version") == state.get("keyframes", {}).get("version"),
                "样片绑定当前逐镜画面版本")
        file_of(sample, "file", "短动画样片")
        file_of(sample, "qa_report_file", "短样片检查记录")
        sample_video = inside(root, sample.get("file"))
        if sample_video and sample_video.is_file():
            try:
                sample_streams = media_info(sample_video).get("streams", [])
                require(any(s.get("codec_type") == "video" for s in sample_streams) and
                        any(s.get("codec_type") == "audio" for s in sample_streams),
                        "短样片同时包含视频与音轨")
                ffmpeg = shutil.which("ffmpeg")
                if ffmpeg:
                    result = subprocess.run([ffmpeg, "-v", "error", "-i", str(sample_video), "-f", "null",
                                             "NUL" if sys.platform == "win32" else "/dev/null"],
                                            capture_output=True, timeout=120)
                    require(result.returncode == 0, "短样片可完整解码")
                else:
                    errors.append("ffmpeg 未安装，无法检查短样片解码")
            except Exception as exc:
                errors.append(f"短样片媒体检查失败：{exc}")

    if args.gate == "release":
        delivery = state.get("delivery", {})
        video = file_of(delivery, "video_file", "最终 MP4", "video_sha256")
        delivered_srt = file_of(delivery, "srt_file", "交付 SRT")
        require(bool(delivered_srt and screen_srt) and digest(delivered_srt) == digest(screen_srt),
                "交付 SRT 与已复核屏显字幕轨一致")
        file_of(delivery, "qa_report_file", "成片检查报告")
        require(delivery.get("caption_check_status") == "pass" and
                bool(delivery.get("caption_check_evidence")) and bool(video and delivered_srt) and
                delivery.get("caption_check_video_sha256") == digest(video) and
                delivery.get("caption_check_srt_sha256") == digest(delivered_srt),
                "实际成片字幕显示与声音同步已复核并绑定当前 MP4/SRT")
        if video:
            try:
                info = media_info(video)
                video_length = float(info["format"]["duration"])
                streams = info.get("streams", [])
                v = next((s for s in streams if s.get("codec_type") == "video"), {})
                a = next((s for s in streams if s.get("codec_type") == "audio"), {})
                require(v.get("codec_name") == "h264" and v.get("pix_fmt") == "yuv420p" and
                        v.get("width") == 1920 and v.get("height") == 1080, "视频为 1080p H.264/yuv420p")
                require(a.get("codec_name") == "aac" and a.get("sample_rate") == "48000" and a.get("channels") == 2,
                        "音轨为 AAC 48 kHz 双声道")
                if audio_length is not None:
                    require(audio_length - 0.08 <= video_length <= audio_length + 2,
                            "成片时长覆盖完整音频且无长尾")
                if cues:
                    require(cues[-1][1] <= video_length, "最后字幕不超过成片")
                ffmpeg = shutil.which("ffmpeg")
                if not ffmpeg:
                    errors.append("ffmpeg 未安装，无法完整解码检查")
                else:
                    result = subprocess.run([ffmpeg, "-v", "error", "-i", str(video), "-f", "null", "NUL" if sys.platform == "win32" else "/dev/null"],
                                            capture_output=True, timeout=max(60, int(video_length * 3)))
                    require(result.returncode == 0, "实际 MP4 完整解码")
            except Exception as exc:
                errors.append(f"视频探测或解码失败：{exc}")
        review = state.get("review", {})
        require(review.get("keyframes") == "pass" and review.get("encoded_video") == "pass",
                "关键帧和实际成片已有目视检查记录")
        if review.get("manual_audio") != "pass":
            warnings.append("人工试听未标记通过；须在检查报告中如实列为未检查或具体问题")

    return finish()


def episode_check(args) -> int:
    manifest_path = Path(args.manifest).resolve()
    root = manifest_path.parent
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    errors = []

    def need(condition, message):
        if not condition:
            errors.append(message)

    need(data.get("schema_version") == 2, "当前整集合并须使用 schema_version 2 的 1 秒转场清单")
    transition = data.get("transition", {})
    need(transition.get("semantic_pause_seconds") == 1.0 and
         isinstance(transition.get("fade_out_seconds"), (int, float)) and
         isinstance(transition.get("fade_in_seconds"), (int, float)) and
         0 < transition.get("fade_out_seconds", 0) <= 0.5 and
         0 < transition.get("fade_in_seconds", 0) <= 0.5 and
         transition.get("neutral_color") == "#F4F8F5",
         "转场须声明 1.0 秒字幕语义停歇、有效淡出淡入与品牌中性色 #F4F8F5")
    episode_header = data.get("episode_header")
    need(data.get("course_name") == "淘课 · AI落地官赋能营", "整集课程名不一致")
    need(bool(data.get("episode_id") and episode_header), "缺少集 ID 或固定页眉")
    sections = data.get("sections", [])
    need(bool(sections) and data.get("section_order_approved") is True and
         bool(data.get("section_order_approval_evidence")), "小节顺序尚未确认")
    need(len({item.get("section_id") for item in sections}) == len(sections), "小节 ID 重复")
    progress = data.get("progress", {})
    expected_labels = [item.get("section_title") for item in sections]
    need(progress.get("section_only") is True and progress.get("added_only_to_merged_episode") is True and
         progress.get("labels") == expected_labels, "进度条须仅列本集小节标题且不带编号")
    for item in sections:
        state_path = inside(root, item.get("segment_state_file"))
        if not state_path or not state_path.is_file():
            errors.append(f"小节状态文件缺失：{item.get('section_id')}")
            continue
        state = json.loads(state_path.read_text(encoding="utf-8"))
        segment = state_path.parent
        need(state.get("episode_id") == data.get("episode_id") and state.get("episode_header") == episode_header,
             f"小节集标识或页眉不一致：{item.get('section_id')}")
        need(state.get("section_id") == item.get("section_id") and
             state.get("section_title") == item.get("section_title"), f"小节编号或标题不一致：{item.get('section_id')}")
        need(item.get("closing_checked") is True and item.get("opening_checked") is True,
             f"小节首尾衔接尚未检查：{item.get('section_id')}")
        video = inside(segment, item.get("video_file"))
        srt = inside(segment, item.get("srt_file"))
        need(bool(video and video.is_file() and item.get("video_sha256") and
                  digest(video) == item.get("video_sha256")), f"小节视频/哈希无效：{item.get('section_id')}")
        need(bool(srt and srt.is_file() and item.get("srt_sha256") and
                  digest(srt) == item.get("srt_sha256") and
                  state.get("delivery", {}).get("srt_sha256") in (None, item.get("srt_sha256"))),
             f"小节已校准 SRT/哈希与交付状态不一致：{item.get('section_id')}")
        need(state.get("delivery", {}).get("video_sha256") == item.get("video_sha256"),
             f"小节视频与交付状态不一致：{item.get('section_id')}")
    if args.gate == "release":
        merged = data.get("merged_episode", {})
        video = inside(root, merged.get("video_file"))
        srt = inside(root, merged.get("srt_file"))
        report = inside(root, merged.get("qa_report_file"))
        need(bool(video and video.is_file() and merged.get("video_sha256") and
                  digest(video) == merged.get("video_sha256")), "整集视频/哈希无效")
        need(bool(srt and srt.is_file() and merged.get("srt_sha256") and
                  digest(srt) == merged.get("srt_sha256")), "整集字幕/哈希无效")
        need(bool(report and report.is_file() and merged.get("review_status") == "user_approved"),
             "整集检查报告或用户验收缺失")
        boundaries = merged.get("boundaries", [])
        timeline = merged.get("timeline", [])
        need(len(boundaries) == max(0, len(sections) - 1) and len(timeline) == len(sections),
             "整集逐节与转场时间轴缺失")
        if len(boundaries) == max(0, len(sections) - 1) and len(timeline) == len(sections):
            expected_frame = 0
            for index, section in enumerate(sections):
                row = timeline[index]
                need(row.get("section_id") == section.get("section_id") and
                     row.get("start_frame") == expected_frame and
                     isinstance(row.get("duration_frames"), int) and row["duration_frames"] > 0,
                     f"小节时间轴与顺序不一致：{section.get('section_id')}")
                expected_frame += row["duration_frames"] if isinstance(row.get("duration_frames"), int) else 0
                if index < len(boundaries):
                    edge = boundaries[index]
                    need(edge.get("after_section_id") == section.get("section_id") and
                         edge.get("before_section_id") == sections[index+1].get("section_id") and
                         edge.get("start_frame") == expected_frame and
                         isinstance(edge.get("bridge_frames"), int) and edge["bridge_frames"] >= 4 and
                         isinstance(edge.get("fade_out_frames"), int) and edge["fade_out_frames"] > 0 and
                         isinstance(edge.get("fade_in_frames"), int) and edge["fade_in_frames"] > 0 and
                         isinstance(edge.get("srt_semantic_pause_ms"), (int, float)) and
                         abs(edge["srt_semantic_pause_ms"] - 1000) <= 34,
                         f"转场不满足 1 秒停歇或淡入淡出：{section.get('section_id')}")
                    expected_frame += edge["bridge_frames"] if isinstance(edge.get("bridge_frames"), int) else 0
            if video and video.is_file():
                need(abs(float(media_info(video)["format"]["duration"]) - expected_frame / 30) <= 1/30 + 0.005,
                     "整集时长与逐帧转场计划不一致")
            if srt and srt.is_file():
                try:
                    merged_cues = srt_cues(srt)
                    cursor = 0
                    previous_end = None
                    for index, section in enumerate(sections):
                        state_path = inside(root, section.get("segment_state_file"))
                        source_srt = inside(state_path.parent, section.get("srt_file")) if state_path else None
                        if not source_srt or not source_srt.is_file():
                            raise ValueError(f"小节 SRT 缺失：{section.get('section_id')}")
                        original = srt_cues(source_srt)
                        current = merged_cues[cursor:cursor + len(original)]
                        need(len(current) == len(original), f"整集字幕缺少小节：{section.get('section_id')}")
                        offset = round(timeline[index]["start_frame"] * 1000 / 30) / 1000
                        for source_cue, merged_cue in zip(original, current):
                            need(abs(merged_cue[0] - source_cue[0] - offset) <= 0.002 and
                                 abs(merged_cue[1] - source_cue[1] - offset) <= 0.002 and
                                 merged_cue[2] == source_cue[2],
                                 f"整集字幕偏移或文字与小节不一致：{section.get('section_id')}")
                        if previous_end is not None and current:
                            need(abs((current[0][0] - previous_end) - 1.0) <= 1/30 + 0.001,
                                 f"实际整集 SRT 小节间停歇不是 1 秒：{section.get('section_id')}")
                        if current:
                            previous_end = current[-1][1]
                        cursor += len(original)
                    need(cursor == len(merged_cues), "整集 SRT 含额外字幕段")
                except (ValueError, KeyError, TypeError) as exc:
                    errors.append(f"整集字幕逐节核对失败：{exc}")
        if report and report.is_file():
            try:
                qa = json.loads(report.read_text(encoding="utf-8"))
                need(qa.get("video_sha256") == merged.get("video_sha256") and
                     qa.get("srt_sha256") == merged.get("srt_sha256") and
                     bool(data.get("workflow_release")) and
                     qa.get("workflow_release") == data.get("workflow_release"),
                     "整集 QA 记录须绑定当前视频、字幕与已发布工作流版本")
            except (ValueError, OSError) as exc:
                errors.append(f"整集 QA 记录无法读取：{exc}")
        if video and video.is_file():
            merged_info = media_info(video)
            streams = merged_info.get("streams", [])
            need(any(s.get("codec_type") == "video" for s in streams) and
                 any(s.get("codec_type") == "audio" for s in streams), "整集视频缺少画面或音轨")
            ffmpeg = shutil.which("ffmpeg")
            if ffmpeg:
                result = subprocess.run([ffmpeg, "-v", "error", "-i", str(video), "-f", "null",
                                         "NUL" if sys.platform == "win32" else "/dev/null"],
                                        capture_output=True, timeout=max(120, int(float(merged_info["format"]["duration"]) * 3)))
                need(result.returncode == 0, "整集 MP4 无法完整解码")
            else:
                need(False, "ffmpeg 未安装，无法完整解码检查")
    for message in errors:
        print("FAIL", message)
    print(f"整集 {args.gate}：{len(errors)} 项未通过")
    return 2 if errors else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="微课程片段建立与关口预检")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("init", help="建立独立片段目录，拒绝覆盖")
    create.add_argument("--root", required=True)
    create.add_argument("--id", required=True)
    create.add_argument("--title", required=True)
    create.add_argument("--date", default=date.today().isoformat())
    audit = sub.add_parser("check", help="按关口预检，不替代人工确认")
    audit.add_argument("--segment", required=True)
    audit.add_argument("--gate", choices=["script", "timing", "storyboard", "frames", "sample", "full", "release"], required=True)
    episode_audit = sub.add_parser("episode-check", help="整集合并前与交付前预检")
    episode_audit.add_argument("--manifest", required=True)
    episode_audit.add_argument("--gate", choices=["premerge", "release"], required=True)
    episode_build = sub.add_parser("episode-merge", help="按校准字幕把小节合成含 1 秒停歇与淡入淡出的整集")
    episode_build.add_argument("--manifest", required=True)
    episode_build.add_argument("--output", required=True, help="清单目录内的新 MP4 相对路径；拒绝覆盖")
    episode_build.add_argument("--srt-output", required=True, help="清单目录内的新 SRT 相对路径")
    episode_build.add_argument("--qa-output", required=True, help="清单目录内的新 QA JSON 相对路径")
    episode_build.add_argument("--width", type=int, default=1920)
    episode_build.add_argument("--height", type=int, default=1080)
    library = sub.add_parser("assets", help="只读查询正式资产库或历史 ZIP")
    library_source = library.add_mutually_exclusive_group(required=True)
    library_source.add_argument("--zip")
    library_source.add_argument("--library")
    library.add_argument("--role")
    reuse = sub.add_parser("asset-copy", help="从正式资产库或历史 ZIP 按 ID/指纹复制已批准资产")
    reuse_source = reuse.add_mutually_exclusive_group(required=True)
    reuse_source.add_argument("--zip")
    reuse_source.add_argument("--library")
    reuse.add_argument("--id", required=True)
    reuse.add_argument("--segment", required=True)
    reuse.add_argument("--brand", action="store_true", help="同时登记为本片段品牌资产")
    register = sub.add_parser("asset-register", help="用户确认图片、角色和标签后，将候选写入正式库")
    register.add_argument("--library", required=True)
    register.add_argument("--candidate", required=True)
    register.add_argument("--evidence", required=True)
    refresh = sub.add_parser("template-refresh", help="核对待审母版资产并刷新源文件/样图指纹")
    refresh.add_argument("--registry", required=True)
    refresh.add_argument("--version", required=True)
    build = sub.add_parser("template-build", help="由锁定外框与示例主体生成样图 HTML")
    build.add_argument("--registry", required=True)
    build.add_argument("--version", required=True)
    approve = sub.add_parser("template-approve", help="用户明确批准样图后记录证据并设为当前版")
    approve.add_argument("--registry", required=True)
    approve.add_argument("--version", required=True)
    approve.add_argument("--evidence", required=True)
    revise = sub.add_parser("template-revise", help="复制可编辑源建立下一待审版本")
    revise.add_argument("--registry", required=True)
    revise.add_argument("--from", dest="source_version", required=True)
    revise.add_argument("--to", dest="new_version", required=True)
    use = sub.add_parser("template-use", help="按哈希复制已批准母版到片段工程")
    use.add_argument("--registry", required=True)
    use.add_argument("--version")
    use.add_argument("--segment", required=True)
    compose = sub.add_parser("template-compose", help="用已批准母版锁定页眉/页脚并组合本集主体")
    compose.add_argument("--segment", required=True)
    compose.add_argument("--scene", required=True, help="片段目录内的主体 HTML 片段")
    compose.add_argument("--scene-css", help="片段目录内的主体 CSS，可选")
    compose.add_argument("--motion-js", help="片段目录内的时间轴 JS，可选")
    compose.add_argument("--background-image", help="片段目录内的背景图片，可选；组合时独立置于底层并记录指纹")
    compose.add_argument("--caption", default="", help="预览首帧字幕，正式字幕由动效 JS 更新")
    compose.add_argument("--output", required=True, help="片段目录内的新 HTML 文件名")
    compare = sub.add_parser("template-compare", help="对照样图检查关键帧的固定区域")
    compare.add_argument("--reference", required=True)
    compare.add_argument("--frame", required=True)
    hashing = sub.add_parser("hash", help="计算文件 SHA-256")
    hashing.add_argument("files", nargs="+")
    args = parser.parse_args()
    if args.command not in {"hash", "assets"}:
        version_check = subprocess.run(
            [sys.executable, str(BASE / "scripts/workflow_version.py"), "verify", "--scope", "microcourse"],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        if version_check.returncode != 0:
            print(version_check.stdout or version_check.stderr, file=sys.stderr)
            return 2
    try:
        if args.command == "init":
            return init(args)
        if args.command == "check":
            return check(args)
        if args.command == "episode-check":
            return episode_check(args)
        if args.command == "episode-merge":
            from episode_merge import episode_merge
            return episode_merge(args, episode_check)
        if args.command == "assets":
            return assets(args)
        if args.command == "asset-copy":
            return asset_copy(args)
        if args.command == "asset-register":
            return asset_register(args)
        if args.command == "template-refresh":
            return template_refresh(args)
        if args.command == "template-build":
            return template_build(args)
        if args.command == "template-approve":
            return template_approve(args)
        if args.command == "template-revise":
            return template_revise(args)
        if args.command == "template-use":
            return template_use(args)
        if args.command == "template-compose":
            return template_compose(args)
        if args.command == "template-compare":
            scores = compare_locked_regions(Path(args.reference).resolve(), Path(args.frame).resolve())
            print(json.dumps(scores, ensure_ascii=False, indent=2))
            return 0 if all(score <= 6 for score in scores.values()) else 2
        for filename in args.files:
            path = Path(filename).resolve()
            print(f"{digest(path)}  {path}")
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, json.JSONDecodeError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

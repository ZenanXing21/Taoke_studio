"""Merge reviewed microcourse sections with a measured one-second speech pause.

The source MP4/SRT files are read only. All timeline math is in 30 fps frames;
the SRT is shifted from the encoded timeline, never from an unrounded plan.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from PIL import Image, ImageDraw, ImageFont


FPS = 30
SAMPLE_RATE = 48000
GOLD = (193, 154, 100)
FOOTER = (244, 248, 245)


def _run(command: list[str], timeout: int = 3600) -> None:
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"FFmpeg 失败：{' '.join(command[:5])} …\n{result.stderr[-3000:]}")


def _verify_frames(video: Path, expected: int) -> None:
    probe = shutil.which("ffprobe")
    if not probe:
        raise RuntimeError("ffprobe 未安装或不在 PATH")
    result = subprocess.run([probe, "-v", "error", "-count_frames", "-select_streams", "v:0",
                             "-show_entries", "stream=nb_read_frames", "-of", "default=nw=1:nk=1",
                             str(video)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode or int(result.stdout.strip() or "-1") != expected:
        raise RuntimeError(f"编码帧数与时间轴不符：{video.name}，预期 {expected} 帧，实际 {result.stdout.strip()}")


def _stamp(milliseconds: int) -> str:
    hour, rest = divmod(milliseconds, 3_600_000)
    minute, rest = divmod(rest, 60_000)
    second, millisecond = divmod(rest, 1000)
    return f"{hour:02}:{minute:02}:{second:02},{millisecond:03}"


def _millis(value: str) -> int:
    match = re.fullmatch(r"(\d+):(\d{2}):(\d{2})[,\.](\d{3})", value.strip())
    if not match:
        raise ValueError(f"无效 SRT 时间码：{value}")
    hour, minute, second, millisecond = map(int, match.groups())
    return ((hour * 60 + minute) * 60 + second) * 1000 + millisecond


def _cues(path: Path) -> list[tuple[int, int, str]]:
    source = path.read_text(encoding="utf-8-sig").strip()
    cues = []
    for index, block in enumerate(re.split(r"\r?\n\s*\r?\n", source), 1):
        lines = block.splitlines()
        if lines and lines[0].strip().isdigit():
            lines = lines[1:]
        if len(lines) < 2 or " --> " not in lines[0]:
            raise ValueError(f"{path} 的第 {index} 条 SRT 格式无效")
        start, end = (_millis(part) for part in lines[0].split(" --> ", 1))
        caption = "\n".join(lines[1:]).strip()
        if not caption or end <= start or (cues and start < cues[-1][1]):
            raise ValueError(f"{path} 的第 {index} 条 SRT 内容或时间无效")
        cues.append((start, end, caption))
    if not cues:
        raise ValueError(f"{path} 没有字幕")
    return cues


def _font(size: int, bold: bool = False):
    candidates = (["C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/msyh.ttc"] if bold else
                  ["C:/Windows/Fonts/msyh.ttc"])
    candidates += ["C:/Windows/Fonts/arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    for candidate in candidates:
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, max(5, size))
    return ImageFont.load_default()


def _slots(width: int, count: int) -> list[tuple[int, int]]:
    scale = width / 1920
    margin = round(94 * scale)
    gap = round(28 * scale)
    available = width - 2 * margin - gap * (count - 1)
    return [(round(margin + j * available / count + j * gap),
             round(margin + (j + 1) * available / count + j * gap))
            for j in range(count)]


def _footer(width: int, height: int, labels: list[str], index: int,
            completed: bool = False) -> Image.Image:
    """Keep the established 72 px footer proportions at any output size."""
    footer_height = max(12, round(height * 72 / 1080))
    image = Image.new("RGB", (width, footer_height), FOOTER)
    draw = ImageDraw.Draw(image)
    scale = width / 1920
    for j, label in enumerate(labels):
        x0, x1 = _slots(width, len(labels))[j]
        size = max(5, round(27 * scale))
        font = _font(size, bold=(j == index))
        while size > 5 and draw.textbbox((0, 0), label, font=font)[2] > x1 - x0 - max(4, round(12 * scale)):
            size -= 1
            font = _font(size, bold=(j == index))
        if j == index:
            draw.rounded_rectangle((x0, round(6 * footer_height / 72), x1,
                                    round(42 * footer_height / 72)),
                                   radius=max(1, round(5 * scale)), fill=(239, 233, 219))
        draw.text(((x0 + x1) / 2, round(23 * footer_height / 72)), label,
                  font=font,
                  fill=(41, 63, 54) if j <= index else (132, 148, 138), anchor="mm")
        y0, y1 = round(55 * footer_height / 72), round(61 * footer_height / 72)
        draw.rounded_rectangle((x0, y0, x1, max(y0 + 1, y1)),
                               radius=max(1, round(3 * scale)), fill=(207, 222, 213))
        if j < index or (completed and j == index):
            draw.rounded_rectangle((x0, y0, x1, max(y0 + 1, y1)),
                                   radius=max(1, round(3 * scale)), fill=GOLD)
    return image


def _progress_geometry(width: int, height: int, count: int, index: int) -> tuple[int, int, int]:
    x0, x1 = _slots(width, count)[index]
    footer_height = max(12, round(height * 72 / 1080))
    bar_height = max(1, round(6 * footer_height / 72))
    y = height - footer_height + round(55 * footer_height / 72)
    return x0, x1 - x0, y if y + bar_height <= height else height - bar_height


def _encode_section(ffmpeg: str, source: Path, target: Path, footer: Path,
                    width: int, height: int, frames: int, count: int, index: int) -> None:
    duration = frames / FPS
    x0, slot, y = _progress_geometry(width, height, count, index)
    bar_height = max(1, round(height * 6 / 1080))
    # A transparent moving gold bar is evaluated per frame against real section time.
    bar = (f"color=c=0xC19A64:s={width}x{bar_height}:r={FPS}:d={duration + 0.1:.6f},"
           "format=rgba,geq=r='193':g='154':b='100':"
           f"a='if(between(X,{x0},{x0}+{slot}*min(1,T/{duration:.9f})),255,0)'")
    filter_graph = (
        f"[0:v]fps={FPS},scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=0xF4F8F5,"
        f"tpad=stop_mode=clone:stop_duration={duration + 0.1:.9f},trim=duration={duration:.9f},"
        "setpts=PTS-STARTPTS,format=yuv420p[v0];"
        f"[v0][1:v]overlay=0:{height - max(12, round(height * 72 / 1080))}:"
        "shortest=1:eof_action=pass[v1];"
        f"[v1][2:v]overlay=0:{y}:shortest=1:eof_action=pass[v];"
        f"[0:a]aresample={SAMPLE_RATE},apad,atrim=duration={duration:.9f},"
        "asetpts=PTS-STARTPTS[a]")
    _run([ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-i", str(source),
          "-loop", "1", "-framerate", str(FPS), "-i", str(footer),
          "-f", "lavfi", "-i", bar, "-filter_complex", filter_graph,
          "-map", "[v]", "-map", "[a]", "-frames:v", str(frames),
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
          "-pix_fmt", "yuv420p", "-r", str(FPS),
          "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE), "-ac", "2",
          "-t", f"{duration:.9f}", str(target)])


def _frame(ffmpeg: str, video: Path, output: Path, second: float = 0) -> None:
    command = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-i", str(video)]
    if second:
        command += ["-ss", f"{second:.9f}"]
    command += ["-an", "-frames:v", "1", str(output)]
    _run(command)
    if not output.is_file():
        raise RuntimeError(f"无法抽取转场帧：{video}")


def _encode_bridge(ffmpeg: str, previous: Path, following: Path, target: Path,
                   working: Path, width: int, height: int, frames: int,
                   fade_out: int, fade_in: int, neutral_color: str,
                   footer: Image.Image, previous_duration: float) -> None:
    frame_dir = working / f"frames_{target.stem}"
    frame_dir.mkdir()
    last_path, first_path = frame_dir / "last.png", frame_dir / "first.png"
    _frame(ffmpeg, previous, last_path, max(0, previous_duration - 1 / FPS))
    _frame(ffmpeg, following, first_path)
    with Image.open(last_path) as image:
        last = image.convert("RGB")
    with Image.open(first_path) as image:
        first = image.convert("RGB")
    neutral = Image.new("RGB", (width, height), neutral_color)
    footer_y = height - footer.height
    neutral.paste(footer, (0, footer_y))
    # Source MP4 may already burn subtitles. Never preview the next subtitle
    # before its own section and voice actually begin.
    caption_top = round(height * 874 / 1080)
    first.paste(neutral.crop((0, caption_top, width, footer_y)), (0, caption_top))
    hold_end = frames - fade_in
    for number in range(frames):
        if number < fade_out:
            image = Image.blend(last, neutral, (number + 1) / fade_out)
        elif number < hold_end:
            image = neutral
        else:
            image = Image.blend(neutral, first, (number - hold_end + 1) / fade_in)
        image.save(frame_dir / f"frame_{number:05d}.png")
    duration = frames / FPS
    _run([ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-framerate", str(FPS),
          "-i", str(frame_dir / "frame_%05d.png"),
          "-f", "lavfi", "-i", f"anullsrc=r={SAMPLE_RATE}:cl=stereo",
          "-map", "0:v", "-map", "1:a", "-frames:v", str(frames),
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
          "-pix_fmt", "yuv420p", "-r", str(FPS),
          "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE), "-ac", "2",
          "-t", f"{duration:.9f}", str(target)])


def _join(ffmpeg: str, clips: list[tuple[Path, int]], target: Path) -> None:
    command = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error"]
    filter_parts = []
    concat_inputs = []
    for index, (video, frames) in enumerate(clips):
        command += ["-i", str(video)]
        duration = frames / FPS
        filter_parts += [f"[{index}:v]trim=duration={duration:.9f},setpts=PTS-STARTPTS[v{index}]",
                         f"[{index}:a]aresample={SAMPLE_RATE},apad,"
                         f"atrim=duration={duration:.9f},asetpts=PTS-STARTPTS[a{index}]"]
        concat_inputs.append(f"[v{index}][a{index}]")
    filter_parts.append("".join(concat_inputs) + f"concat=n={len(clips)}:v=1:a=1[v][a]")
    command += ["-filter_complex", ";".join(filter_parts), "-map", "[v]", "-map", "[a]",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                "-pix_fmt", "yuv420p", "-r", str(FPS),
                "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE), "-ac", "2",
                "-movflags", "+faststart", str(target)]
    _run(command, timeout=7200)


def episode_merge(args, premerge) -> int:
    """Build a new episode; leave user review pending in the manifest."""
    from flow import BASE, digest, inside, media_info

    manifest_path = Path(args.manifest).resolve()
    if premerge(type("Gate", (), {"manifest": str(manifest_path), "gate": "premerge"})()):
        return 2
    root = manifest_path.parent
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    workflow_version = json.loads((BASE / "workflow-current.json").read_text(encoding="utf-8"))[
        "scopes"]["microcourse"]["version"]
    workflow_release = f"microcourse {workflow_version}"
    if data.get("schema_version", 1) < 2:
        raise ValueError("请先用 schema_version 2 的整集清单声明 1 秒转场规则")
    transition = data.get("transition", {})
    if transition.get("semantic_pause_seconds") != 1.0:
        raise ValueError("整集转场的字幕语义停歇必须为 1.0 秒")
    fade_out_s = float(transition.get("fade_out_seconds", 0.2))
    fade_in_s = float(transition.get("fade_in_seconds", 0.2))
    if not (0 < fade_out_s <= 0.5 and 0 < fade_in_s <= 0.5):
        raise ValueError("淡出与淡入时长须在 0 到 0.5 秒之间")
    neutral_color = transition.get("neutral_color", "#F4F8F5")
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", neutral_color):
        raise ValueError("neutral_color 必须为 #RRGGBB")
    output = inside(root, args.output)
    srt_output = inside(root, args.srt_output)
    qa_output = inside(root, args.qa_output)
    if not all((output, srt_output, qa_output)) or len({output, srt_output, qa_output}) != 3:
        raise ValueError("整集输出、字幕、检查记录必须是清单目录内不同的相对路径")
    if any(path.exists() for path in (output, srt_output, qa_output)):
        raise ValueError("输出文件已存在；请指定新文件名以保留旧版本")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg 未安装或不在 PATH")
    sections = data["sections"]
    labels = data["progress"]["labels"]
    width, height = args.width, args.height
    if width <= 0 or height <= 0 or width % 2 or height % 2:
        raise ValueError("输出分辨率须为正偶数")
    plans = []
    for item in sections:
        state_path = inside(root, item["segment_state_file"])
        video = inside(state_path.parent, item["video_file"])
        srt = inside(state_path.parent, item["srt_file"])
        info = media_info(video)
        streams = info.get("streams", [])
        video_stream = next((x for x in streams if x.get("codec_type") == "video"), None)
        audio_stream = next((x for x in streams if x.get("codec_type") == "audio"), None)
        if not video_stream or not audio_stream:
            raise ValueError(f"小节缺少画面或音轨：{item['section_id']}")
        video_duration = float(video_stream.get("duration") or info["format"]["duration"])
        audio_duration = float(audio_stream.get("duration") or info["format"]["duration"])
        if audio_duration - video_duration > 0.1:
            raise ValueError(f"小节音轨比画面晚结束超过 0.1 秒：{item['section_id']}；请先核对源片")
        frames = math.ceil(float(info["format"]["duration"]) * FPS - 1e-6)
        cues = _cues(srt)
        if round(frames * 1000 / FPS) < cues[-1][1]:
            raise ValueError(f"小节最后字幕超出视频：{item['section_id']}")
        if cues[0][0] < 0:
            raise ValueError(f"小节首字幕时间无效：{item['section_id']}")
        plans.append({"item": item, "video": video, "srt": srt,
                      "frames": frames, "cues": cues})
    boundaries = []
    for index, (previous, following) in enumerate(zip(plans, plans[1:])):
        tail_ms = round(previous["frames"] * 1000 / FPS) - previous["cues"][-1][1]
        head_ms = following["cues"][0][0]
        if tail_ms < 0:
            raise ValueError(f"{previous['item']['section_id']} 最后字幕进入了转场区")
        available_ms = 1000 - tail_ms - head_ms
        if available_ms <= 0:
            raise ValueError(f"{previous['item']['section_id']}→{following['item']['section_id']} 源片首尾已留 "
                             f"{tail_ms + head_ms} ms，无法合成统一 1 秒停歇；请重剪已确认的无声边缘或调整字幕并复核")
        frames = round(available_ms * FPS / 1000)
        if frames < 4:
            raise ValueError(f"{previous['item']['section_id']}→{following['item']['section_id']} 桥段不足 4 帧，"
                             "无法平滑淡出淡入；请修整小节无声边缘")
        actual_gap_ms = tail_ms + round(frames * 1000 / FPS) + head_ms
        if abs(actual_gap_ms - 1000) > round(1000 / FPS):
            raise ValueError("30 fps 量化后停歇偏差超过一帧")
        fade_out = min(max(1, round(fade_out_s * FPS)), (frames - 1) // 2)
        fade_in = min(max(1, round(fade_in_s * FPS)), frames - fade_out - 1)
        boundaries.append({"after_section_id": previous["item"]["section_id"],
                           "before_section_id": following["item"]["section_id"],
                           "source_tail_ms": tail_ms, "source_head_ms": head_ms,
                           "bridge_frames": frames, "fade_out_frames": fade_out,
                           "neutral_hold_frames": frames - fade_out - fade_in,
                           "fade_in_frames": fade_in,
                           "srt_semantic_pause_ms": actual_gap_ms})

    for path in (output, srt_output, qa_output):
        path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="episode-merge-", dir=root) as temp:
        work = Path(temp)
        clips = []
        parts = []
        for index, plan in enumerate(plans):
            footer = work / f"footer_{index:02}.png"
            _footer(width, height, labels, index).save(footer)
            part = work / f"part_{index:02}.mp4"
            _encode_section(ffmpeg, plan["video"], part, footer, width, height,
                            plan["frames"], len(labels), index)
            _verify_frames(part, plan["frames"])
            parts.append(part)
        for index, plan in enumerate(plans):
            part = parts[index]
            clips.append((part, plan["frames"]))
            if index < len(boundaries):
                next_part = parts[index+1]
                bridge = work / f"bridge_{index:02}.mp4"
                row = boundaries[index]
                _encode_bridge(ffmpeg, part, next_part, bridge, work, width, height,
                               row["bridge_frames"], row["fade_out_frames"], row["fade_in_frames"],
                               neutral_color, _footer(width, height, labels, index, completed=True),
                               plan["frames"] / FPS)
                _verify_frames(bridge, row["bridge_frames"])
                clips.append((bridge, row["bridge_frames"]))
        pending_video = work / "episode.mp4"
        _join(ffmpeg, clips, pending_video)
        _verify_frames(pending_video, sum(frames for _, frames in clips))
        actual_duration = float(media_info(pending_video)["format"]["duration"])
        expected_frames = sum(frames for _, frames in clips)
        if abs(actual_duration - expected_frames / FPS) > 1 / FPS + 0.005:
            raise RuntimeError("整集实际时长与逐帧计划相差超过一帧")
        merged_cues = []
        section_timeline = []
        offset_frames = 0
        for index, plan in enumerate(plans):
            offset_ms = round(offset_frames * 1000 / FPS)
            for start, end, caption in plan["cues"]:
                merged_cues.append((offset_ms + start, offset_ms + end, caption))
            section_timeline.append({"section_id": plan["item"]["section_id"],
                                     "start_frame": offset_frames,
                                     "duration_frames": plan["frames"],
                                     "start_seconds": round(offset_frames / FPS, 6),
                                     "duration_seconds": round(plan["frames"] / FPS, 6)})
            offset_frames += plan["frames"]
            if index < len(boundaries):
                boundaries[index]["start_frame"] = offset_frames
                boundaries[index]["start_seconds"] = round(offset_frames / FPS, 6)
                offset_frames += boundaries[index]["bridge_frames"]
        srt_text = "\n\n".join(
            f"{index}\n{_stamp(start)} --> {_stamp(end)}\n{caption}"
            for index, (start, end, caption) in enumerate(merged_cues, 1)) + "\n"
        pending_srt = work / "episode.srt"
        pending_srt.write_text(srt_text, encoding="utf-8")
        report = {"schema_version": 1, "status": "pending_manual_review",
                  "workflow_release": workflow_release,
                  "video_sha256": digest(pending_video), "srt_sha256": digest(pending_srt),
                  "expected_duration_seconds": round(expected_frames / FPS, 6),
                  "actual_duration_seconds": round(actual_duration, 6),
                  "sections": section_timeline, "boundaries": boundaries,
                  "manual_checks": ["逐边界抽帧检查淡出、中性底色、淡入；确认下一节烧录字幕未提前露出",
                                    "逐边界试听末字至首字约 1 秒，确认没有截字或音量突变",
                                    "检查进度条在各小节按真实帧数推进、桥段保持上一节完成状态"]}
        pending_report = work / "qa.json"
        pending_report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        shutil.move(str(pending_video), output)
        shutil.move(str(pending_srt), srt_output)
        shutil.move(str(pending_report), qa_output)
    merged = data.setdefault("merged_episode", {})
    data["workflow_release"] = workflow_release
    merged.update(video_file=output.relative_to(root).as_posix(), video_sha256=digest(output),
                  srt_file=srt_output.relative_to(root).as_posix(), srt_sha256=digest(srt_output),
                  qa_report_file=qa_output.relative_to(root).as_posix(), review_status="pending",
                  timeline=section_timeline, boundaries=boundaries)
    manifest_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"video": str(output), "srt": str(srt_output), "qa": str(qa_output),
                      "duration_seconds": round(actual_duration, 6),
                      "boundaries": len(boundaries)}, ensure_ascii=False))
    return 0

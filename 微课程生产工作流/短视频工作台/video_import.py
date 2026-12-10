"""Open a video as an editable project, restoring native layers when available."""
from copy import deepcopy
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from media_jobs import renderer_env
import model as m


def import_video(source):
    name = Path(source["title"]).stem
    if restored := restore_export(source["sha256"], name):
        project, assets = restored
        return project, assets, "snapshot"
    project, assets = video_timeline(source, name)
    return project, assets, "video"


def restore_export(digest, name):
    for report in (m.data_dir() / "exports").glob("*/report.json"):
        if not re.fullmatch(r"[a-f0-9]{16}", report.parent.name):
            continue
        try:
            result = m.read_json(report)
            if result.get("video_sha256") == digest and result.get("decode_ok"):
                return restore_snapshot(report.parent, name)
        except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
            # A historical export may have an incomplete snapshot.
            continue
    return None


def restore_snapshot(folder, name):
    snapshot = m.read_json(folder / "snapshot.json")
    index = m.asset_index()
    mapped = {}
    root = (folder / "media").resolve()
    for key, relative in snapshot["assets"].items():
        path = (folder / relative).resolve()
        expected = snapshot["asset_sha256"][key]
        if not path.is_relative_to(root) or not path.is_file() or m.file_sha256(path) != expected:
            raise ValueError("导出快照中的素材已缺失或变更")
        item = index.get(key)
        if item and item["path"].is_file() and (item["path"] == path or m.file_sha256(item["path"]) == expected):
            mapped[key] = key
        else:
            if path.stat().st_size > m.MAX_ASSET:
                raise ValueError("导出快照中的素材超出导入上限")
            asset = m.register_asset(path.name, path.read_bytes(), "恢复的导出素材")
            mapped[key] = asset["id"]

    project = deepcopy(snapshot["project"])
    project["name"] = name
    for holder in [project, *project["scenes"]]:
        if holder.get("background", {}).get("asset"):
            holder["background"]["asset"] = mapped[holder["background"]["asset"]]
    for shot in project["scenes"]:
        if shot.get("asset"):
            shot["asset"] = mapped[shot["asset"]]
        for change in shot.get("changes", []):
            background = change["fields"].get("background", {})
            if background.get("asset"):
                background["asset"] = mapped[background["asset"]]
        for layer in shot["layers"]:
            if layer["type"] == "image":
                layer["asset"] = mapped[layer["asset"]]
            for change in layer.get("changes", []):
                fields = change["fields"]
                if fields.get("asset"):
                    fields["asset"] = mapped[fields["asset"]]
    for clip in project["audio"]:
        clip["asset"] = mapped[clip["asset"]]
    return m.normalize_project(project, m.asset_index()), list(mapped.values())


def video_timeline(source, name):
    seconds = source["seconds"]
    if not .1 <= seconds <= m.MAX_SECONDS:
        raise ValueError(f"支持导入 0.1–{m.MAX_SECONDS} 秒的视频")
    env = renderer_env()
    path = str(source["path"])
    try:
        probe = subprocess.run([env["MICROCOURSE_FFPROBE"], "-v", "error", "-show_streams",
                                "-of", "json", path], capture_output=True, check=True, timeout=20, env=env)
        streams = json.loads(probe.stdout)["streams"]
        picture = next((stream for stream in streams if stream["codec_type"] == "video"), None)
        if not picture or not picture.get("width") or not picture.get("height"):
            raise ValueError("找不到可编辑的视频画面")
        angle = next((item["rotation"] for item in picture.get("side_data_list", []) if "rotation" in item),
                     picture.get("tags", {}).get("rotate", 0))
        wide = picture["width"] >= picture["height"]
        if picture["width"] != picture["height"] and round(float(angle)) % 180 == 90:
            wide = not wide
        assets = [source["id"]]
        audio = []
        sound_stream = next((stream for stream in streams if stream["codec_type"] == "audio"), None)
        if sound_stream:
            with TemporaryDirectory(dir=m.data_dir()) as scratch:
                sound = Path(scratch) / "original.m4a"
                codec = ["-c:a", "copy"] if sound_stream.get("codec_name") == "aac" else ["-c:a", "aac", "-b:a", "160k"]
                subprocess.run([env["MICROCOURSE_FFMPEG"], "-v", "error", "-y", "-i", path, "-map", "0:a:0",
                                "-vn", *codec, str(sound)],
                               capture_output=True, check=True, timeout=90, env=env)
                track = m.register_asset(name[:100] + " · 原声.m4a", sound.read_bytes(), "导入视频原声")
            assets.append(track["id"])
            audio.append({"asset": track["id"], "start": 0, "end": min(seconds, track["seconds"])})
    except (subprocess.SubprocessError, OSError, KeyError) as exc:
        raise ValueError("无法读取视频画面或提取原声，请检查视频格式和 FFmpeg") from exc
    return {"name": name, "ratio": "16:9" if wide else "9:16", "audio": audio,
            "scenes": [{"name": "原视频", "asset": source["id"], "duration": seconds,
                        "bg": "#000000", "fit": "contain"}]}, assets


def embedded_captions(source):
    try:
        command = [m.ff("ffmpeg"), "-v", "error", "-i", str(source["path"]),
                   "-map", "0:s:0", "-c:s", "srt", "-f", "srt", "pipe:1"]
        response = subprocess.run(command, capture_output=True, check=True, timeout=12)
        cues = m.parse_srt(response.stdout.decode("utf-8-sig"))
    except (KeyError, OSError, ValueError, subprocess.SubprocessError):
        return None
    timeline = []
    right = 0
    for cue in sorted(cues, key=lambda row: row["start"]):
        start, end = max(right, cue["start"]), min(source["seconds"], cue["end"])
        if start < end:
            timeline.append({**cue, "start": start, "end": end})
            right = end
    return timeline or None


def sample_frame(source, at, ratio, shot, *, full_resolution=False):
    env = renderer_env()
    w, h = (360, 640) if ratio == "9:16" else (640, 360)
    if full_resolution:
        # Square pixels and the final canvas projection without reducing source detail.
        filters = "scale='round(iw*sar)':ih,setsar=1,format=rgb24"
        if ratio:
            rw, rh = (9, 16) if ratio == "9:16" else (16, 9)
            if shot.get("fit") == "cover":
                units = f"floor(min(iw/{rw},ih/{rh}))"
                filters += f",crop='{rw}*{units}':'{rh}*{units}'"
            else:
                units = f"ceil(max(iw/{rw},ih/{rh}))"
                filters += f",pad='{rw}*{units}':'{rh}*{units}':(ow-iw)/2:(oh-ih)/2:color=0x{shot['bg'][1:]}"
        encode = ["-c:v", "png", "-threads", "1"]
    elif ratio is None:
        filters = "scale=640:640:force_original_aspect_ratio=decrease"
    elif shot.get("fit") == "cover":
        filters = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    else:
        filters = (f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                   f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=0x{shot['bg'][1:]}")
    if not full_resolution:
        encode = ["-c:v", "mjpeg"]
    second = min(at, max(0, source["seconds"] - .05))
    cmd = [env["MICROCOURSE_FFMPEG"], "-v", "error", "-ss", str(second), "-i", str(source["path"]),
           "-map", "0:v:0", "-vf", filters, "-frames:v", "1", *encode, "-f", "image2pipe", "pipe:1"]
    try:
        image = subprocess.run(cmd, capture_output=True, check=True, timeout=30, env=env).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("无法从该时间段读取原视频画面") from exc
    if not image:
        raise ValueError("该时间段没有可识别的原视频画面")
    return image

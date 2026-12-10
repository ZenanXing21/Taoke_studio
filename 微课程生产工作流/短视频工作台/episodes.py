"""Assemble saved Studio timelines and optional uploaded clips into an episode."""

from copy import deepcopy

import model as m
import production as flow
import timeline_ops
import video_import
from media_jobs import required_assets


def catalog(jobs):
    folders = flow.list_folders()
    ready = []
    for path in sorted((m.data_dir() / "projects").glob("*.json"), key=lambda file: file.stat().st_mtime, reverse=True):
        video = path.stem
        state = flow.read_state(video) or {}
        folder = folders.get(state.get("folder", flow.DEFAULT))
        if not folder or state.get("stage", "edit") != "edit":
            continue
        project = m.read_json(path)
        if not project.get("scenes"):
            continue
        item = dict(id=video, name=project["name"], folder=folder["id"], folder_name=folder["name"],
                    seconds=timeline_ops.duration(project), ratio=project["ratio"], status="draft",
                    kind="episode" if project.get("episode") else "video")
        if job := state.get("preview"):
            export = m.data_dir() / "exports" / job
            try:
                status = jobs.export_status(job)["status"]
                if status == "done" and m.read_json(export / "snapshot.json")["project"] == project:
                    if (export / "video.mp4").is_file():
                        item.update(status="done", cover=f"/preview/{job}.jpg")
                elif status in ("queued", "running", "failed"):
                    item["status"] = status
            except (OSError, KeyError, ValueError):
                pass
        ready.append(item)
    return ready


def remove_source_navigation(shot):
    def is_navigation(layer):
        return (layer.get("chapter") or layer.get("visual_role") == "chapter_navigation" or
                layer["y"] >= 920 and layer["name"].startswith(("章节进度", "底部导航", "底部进度", "底部标签",
                    "页脚卡片-", "页脚文字-", "进度线底", "进度填充", "进度标签")))

    shot.pop("chapter_timing", None)
    removed = {layer["id"] for layer in shot["layers"] if is_navigation(layer)}
    if not removed:
        return
    discarded_groups = {layer.get("group") for layer in shot["layers"] if layer["id"] in removed}
    shot["layers"] = [layer for layer in shot["layers"] if layer["id"] not in removed]
    used = {layer.get("group") for layer in shot["layers"]}
    groups = []
    for group in reversed(shot["groups"]):
        if group["id"] in discarded_groups and group["id"] not in used:
            discarded_groups.add(group["parent"])
        else:
            groups.append(group)
            used.add(group["parent"])
    shot["groups"] = list(reversed(groups))


def fit_shot(shot, source, target):
    if source == target:
        return
    factor = (9 / 16) ** 2
    sx, sy = (factor, 1) if source == "9:16" else (1, factor)
    left, top = 960 * (1-sx), 540 * (1-sy)

    def fit(fields):
        dimensions = {"x": (sx, left), "y": (sy, top), "w": (sx, 0), "h": (sy, 0),
                      "dx": (sx, 0), "dy": (sy, 0), "size": (sx, 0), "radius": (sx, 0),
                      "motion_distance": (sx, 0), "top": (sy, top)}
        for key in fields.keys() & dimensions.keys():
            scale, offset = dimensions[key]
            fields[key] = round(fields[key] * scale + offset, 3)

    frame = shot.get("media_frame", {"x": 0, "y": 0, "w": 1920, "h": 1080})
    fit(frame)
    shot["media_frame"] = frame
    fit(shot.get("caption_style", {}))
    for patch in shot.get("changes", []):
        fit(patch["fields"].get("caption_style", {}))
    for layer in shot["layers"]:
        fit(layer)
        for keyframe in layer["keys"]:
            fit(keyframe)
        for change in layer.get("changes", []):
            fit(change["fields"])


def shifted(item, seconds):
    return {**item, "start": round(item["start"] + seconds, 3), "end": round(item["end"] + seconds, 3)}


def assemble(name, chapters):
    ratio = chapters[0][1]["ratio"]
    episode = {"chapters": []}
    project = dict(name=name, ratio=ratio, episode=episode, scenes=[], audio=[], captions=[], captions_locked=False)
    positioned = any("canvas_duration" in source for _, source in chapters)
    offset = 0
    for label, source in chapters:
        chapter = m.uid()
        episode["chapters"].append({"id": chapter, "name": label})
        for source_shot, start, _ in m.shot_windows(source):
            shot = timeline_ops.new_shot(source_shot)
            remove_source_navigation(shot)
            if "background" in source:
                shot["background"] = deepcopy(source["background"])
            fit_shot(shot, source["ratio"], ratio)
            shot["episode_chapter"] = chapter
            if positioned:
                shot["start"] = round(offset + start, 3)
            project["scenes"].append(shot)
        project["audio"].extend({**shifted(clip, offset), "id": m.uid()} for clip in source["audio"])
        for cue in source["captions"]:
            moved = shifted(cue, offset)
            if cue.get("words"):
                moved["words"] = [{**word, "start": round(word["start"] + offset, 3)} for word in cue["words"]]
            project["captions"].append(moved)
        project["captions_locked"] |= bool(source["captions"] and source["captions_locked"])
        offset = round(offset + timeline_ops.duration(source), 3)
    if positioned:
        project["canvas_duration"] = offset
    return project


def create(folder, data, lock):
    name = m.string(data.get("name", ""), 100).strip()
    sections = m.entries(data.get("sections"), m.MAX_EPISODE_CHAPTERS)
    if not name or len(sections) < 2:
        raise ValueError("请填写整集名称，并添加至少两个小节")

    chapters, materials = [], {}
    with lock:
        index = m.asset_index()
        scoped = {folder: flow.scoped_index(folder, index)}
        for section in sections:
            key = flow.key(section.get("id"))
            label = m.string(section.get("name", ""), 100).strip()
            if section.get("kind") == "file":
                source = scoped[folder][m.require_asset(key, scoped[folder], "视频")]
                chapters.append((label or source["title"], source, "file"))
                continue
            if section.get("kind") != "project":
                raise ValueError("小节来源无效")
            if flow.deleted_timeline_path(key).is_file():
                raise ValueError("所选小节已删除，可以先在对应项目的「最近删除」恢复")
            state = flow.read_state(key) or {}
            if state.get("stage", "edit") != "edit" or not flow.timeline_path(key).is_file():
                raise ValueError("所选视频尚未生成可编辑的时间线")
            parent = flow.folder_of(key)
            if parent not in scoped:
                scoped[parent] = flow.scoped_index(parent, index)
            source = m.normalize_project(m.read_json(flow.timeline_path(key)), scoped[parent])
            chapters.append((label or source["name"], source, "project"))
            materials.update({key: scoped[parent][key] for key in required_assets(source)})

    prepared = []
    for label, source, kind in chapters:
        if kind == "file":
            clip, _, origin = video_import.import_video(source)
            if origin == "video":
                clip["captions"] = video_import.embedded_captions(source) or []
            index = m.asset_index()
            source = m.normalize_project(clip, index)
            for key in required_assets(source):
                materials.setdefault(key, index[key])
        prepared.append((label[:100], source))
    seed = m.normalize_project(assemble(name, prepared), materials)
    with lock:
        index = m.asset_index()
        available = flow.scoped_index(folder, index)
        extra = set(required_assets(seed)) - available.keys()
        visuals = {key: {field: materials[key][field] for field in ("title", "tags", "reusable")}
                   for key in extra if "reusable" in materials[key]}
        if extra and folder != flow.DEFAULT:
            # A previously implicit default-folder asset would disappear when linked to another folder.
            active = flow.folder_info(flow.DEFAULT)
            pinned = set(active["assets"]) | active.get("visual_assets", {}).keys()
            implicit = extra.intersection(flow.scoped_index(flow.DEFAULT, index)) - pinned
            if implicit:
                flow.add_assets(flow.DEFAULT, sorted(implicit))
        if extra - visuals.keys():
            flow.add_assets(folder, sorted(extra - visuals.keys()))
        if visuals:
            flow.add_visual_assets(folder, visuals)
        state, _ = flow.create_video(folder, name, seed["ratio"], seed,
                                     production=False, origin="episode", conversation=True)
    return {"id": state["id"]}

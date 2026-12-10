"""Structured timeline operations that change whole items or their order."""

from copy import deepcopy

import model as m
import motion_layout
import production as flow


def duration(project):
    return m.project_duration(project)


def start_of(project, shot):
    return next(start for item, start, _ in m.shot_windows(project) if item is shot)


def picture_window_at(project, time):
    windows = list(m.shot_windows(project))
    at_end = time == duration(project)
    return max((row for row in reversed(windows) if row[1] <= time and
                (time < row[2] or at_end and time == row[2])), key=lambda row: row[1], default=None)


def bounded(value, low, high, label):
    if high < low:
        raise ValueError(label + "可用范围不足")
    checked = m.number(value, low, high)
    if abs(checked - value) > .001:
        raise ValueError(label + "超出可用范围")
    return checked


def fields_for(fields, allowed):
    if not isinstance(fields, dict) or set(fields) - set(allowed.split()):
        raise ValueError("这项修改包含不适用的属性")
    return fields


def require_fits(project):
    total = duration(project)
    limit = m.MAX_EPISODE_SECONDS if project.get("episode") else m.MAX_SECONDS
    if total > limit:
        raise ValueError(f"视频总时长最多 {limit} 秒")
    if any(item["end"] > total + .0001 for item in [*project["audio"], *project["captions"]]):
        raise ValueError("新时长装不下现有音频或字幕，请先调整对应轨道")


def unlocked_shot(shot):
    if shot["locked"] or any(item["locked"] for item in [*shot["groups"], *shot["layers"]]):
        raise ValueError("这个镜头包含锁定内容")


def whole_item(span, left, right):
    if span[0] > left + .0001 or span[1] < right - .0001:
        raise ValueError("请选择完整的镜头、图层或音频再修改它的结构")


def new_shot(source=None):
    if not source:
        return {"id": m.uid(), "name": "新镜头", "duration": 5, "groups": [], "layers": [], "bg": "#101b17"}
    shot = deepcopy(source)
    shot["id"] = m.uid()
    group_ids = {group["id"]: m.uid() for group in shot["groups"]}
    for group in shot["groups"]:
        group.update(id=group_ids[group["id"]], parent=group_ids.get(group.get("parent"), ""))
    for layer in shot["layers"]:
        layer["id"] = m.uid()
        if layer.get("group"):
            layer["group"] = group_ids[layer["group"]]
    return shot


def reorder(items, item, where):
    if type(where) is not int or not 0 <= where < len(items):
        raise ValueError("移动的目标位置不存在")
    items.pop(items.index(item))
    items.insert(where, item)


def whole_project(project, index, templates, op, fields):
    shots = project["scenes"]
    if op == "set":
        fields_for(fields, "name ratio background progress_bar")
        if "name" in fields and not m.string(fields["name"]).strip():
            raise ValueError("请输入项目名称")
        if "ratio" in fields and fields["ratio"] not in ("16:9", "9:16"):
            raise ValueError("画幅请选择横版 16:9 或竖版 9:16")
        if "background" in fields and any(shot["locked"] for shot in shots):
            raise ValueError("全片背景会影响锁定的镜头")
        project.update(fields)
        if "background" in fields and fields["background"] is None:
            project.pop("background")
        if "progress_bar" in fields:
            if fields["progress_bar"] is False:
                project.pop("progress_bar", None)
                return "移除成片进度条"
            return "设置成片进度条"
        return "更新工程" + (" · " + project["name"] if "name" in fields else "")
    if op == "add-shot":
        fields_for(fields, "name duration index asset template")
        where = fields.get("index", len(shots))
        if type(where) is not int or not 0 <= where <= len(shots):
            raise ValueError("镜头的插入位置不存在")
        source = None
        if fields.get("template"):
            record = referenced_template(project, templates, fields["template"])
            source = record["scenes"][0]
        shot = new_shot(source)
        if fields.get("asset"):
            asset = m.require_asset(fields["asset"], index, "视频")
            shot.update(asset=asset, offset=0, name=index[asset]["title"], duration=index[asset]["seconds"])
        if "duration" in fields:
            resize_shot(shot, bounded(fields["duration"], .1, m.MAX_SECONDS, "镜头时长"))
        shot["name"] = m.string(fields.get("name", shot["name"])).strip() or "新镜头"
        if project.get("episode"):
            shot["episode_chapter"] = shots[max(0, where-1)]["episode_chapter"]
        if "canvas_duration" in project:
            shot["start"] = duration(project) if where == len(shots) else start_of(project, shots[where])
        shots.insert(where, shot)
        require_fits(project)
        return f"插入第 {where + 1} 镜 · {shot['name']}"
    if op == "add-audio":
        fields_for(fields, "asset start end offset role volume")
        asset = m.require_asset(fields.get("asset"), index, "音频")
        total = duration(project)
        start = bounded(fields.get("start", 0), 0, total - .02, "音频开始")
        offset = bounded(fields.get("offset", 0), 0, index[asset]["seconds"] - .02, "素材入点")
        limit = min(total, start + index[asset]["seconds"] - offset)
        end = bounded(fields.get("end", limit), start + .02, limit, "音频结束")
        if fields.get("role", "voice") not in ("voice", "music", "effect"):
            raise ValueError("音轨可用类型为旁白、音乐或音效")
        project["audio"].append({**fields, "asset": asset, "start": start, "end": end, "offset": offset, "id": m.uid()})
        return "添加音频 · " + index[asset]["title"]
    if op == "use-srt":
        fields_for(fields, "asset")
        source = m.require_asset(fields.get("asset"), index, "字幕")
        project["captions"] = m.read_srt(index[source]["path"])
        require_fits(project)
        return "替换全片字幕 · " + index[source]["title"]
    raise ValueError("工程不支持这项操作")


def referenced_template(project, templates, key):
    if key not in templates:
        raise ValueError("请 @ 引用要使用的模板")
    source = templates[key]["project"]
    if source["ratio"] != project["ratio"]:
        raise ValueError("所选模板的横竖版与当前视频不同")
    return source


def resize_shot(shot, seconds):
    previous = shot["duration"]
    shot["duration"] = seconds
    def trim_changes(item, until):
        if "changes" in item:
            item["changes"] = [{**change, "end": min(change["end"], until)}
                               for change in item["changes"] if change["start"] < until]
    trim_changes(shot, seconds)
    for layer in shot["layers"]:
        layer["start"] = min(layer["start"], round(seconds - .02, 3))
        layer["end"] = seconds if layer["end"] == previous else min(seconds, max(layer["start"] + .02, layer["end"]))
        layer["keys"] = [key for key in layer["keys"] if layer["start"] <= key["t"] < layer["end"]]
        trim_changes(layer, layer["end"])


def restyle_shot(project, shot, template):
    source = template["scenes"][0]
    title = motion_layout.main_title(shot["layers"])
    headline = title["text"] if title else shot["name"]
    chapter = flow.template_chapter(template["scenes"], headline)
    master = motion_layout.master_scene(source, headline, shot["duration"], chapter=chapter)
    backdrop = template.get("background") or master.get("background") or {"color": master["bg"]}
    colors = motion_layout.palette(source, backdrop["color"])
    observed_chapters = bool(shot.get("chapter_timing"))
    new_title = motion_layout.main_title(master["layers"])
    fixed = [item for item in master["layers"]
             if (not title or item is not new_title) and not (observed_chapters and item.get("chapter"))]
    fixed_fields = {item.get("template_field") for item in fixed} & {"header", "footer", "watermark", "sample_caption"}
    layers = []
    for item in shot["layers"]:
        timed_chapter = observed_chapters and item.get("chapter")
        replace = item.get("master_layer") or item.get("template_field") in fixed_fields
        if item is not title and not timed_chapter and replace:
            continue
        if role := item.get("theme_role"):
            item["color"] = colors[role]
            if item["type"] == "text" and role == "ink":
                item.pop("font", None)
                if colors["font"]:
                    item["font"] = colors["font"]
        elif title and item["id"] == title["id"] and new_title:
            item["color"] = new_title["color"]
        layers.append(item)
    if len(fixed) + len(layers) > 60:
        raise ValueError("套用模板后超出镜头图层数量上限")
    old_groups = motion_layout.groups_for_layers(shot["groups"], shot["layers"])
    used_groups = motion_layout.groups_for_layers(shot["groups"], layers)
    groups = [group for group in shot["groups"] if group["id"] not in old_groups or group["id"] in used_groups]
    added_groups = motion_layout.groups_for_layers(master["groups"], fixed)
    shot.update(bg=master["bg"], background=backdrop, layers=[*fixed, *layers],
                groups=[*groups, *(group for group in master["groups"] if group["id"] in added_groups)])
    if master.get("caption_style"):
        shot["caption_style"] = master["caption_style"]
    changes = []
    for item in shot.get("changes", []):
        remaining = {key: value for key, value in item["fields"].items() if key not in ("bg", "background")}
        if remaining:
            changes.append({**item, "fields": remaining})
    if project.get("background"):
        changes.append({"start": 0, "end": shot["duration"], "fields": {"background": backdrop}})
    if changes:
        shot["changes"] = changes
    else:
        shot.pop("changes", None)


def whole_shot(project, shot, index, templates, op, fields, ripple):
    shots = project["scenes"]
    if op in ("delete", "duplicate", "reorder") and not ripple:
        raise ValueError("删除、复制或移动镜头会影响后续时间位置，请在对话中指定完整镜头")
    if op == "delete":
        unlocked_shot(shot)
        if len(shots) == 1:
            raise ValueError("请保留至少一个镜头")
        shots.remove(shot)
    elif op == "duplicate":
        duplicate = new_shot(shot)
        if "canvas_duration" in project:
            duplicate["start"] = duration(project)
        shots.insert(shots.index(shot) + 1, duplicate)
    elif op == "reorder":
        unlocked_shot(shot)
        where = fields_for(fields, "index").get("index")
        if "canvas_duration" in project and type(where) is int and 0 <= where < len(shots):
            neighbor = shots[where]
            if neighbor is not shot:
                at = start_of(project, neighbor)
                shot["start"] = round(max(0, at - shot["duration"]) if where < shots.index(shot)
                                      else at + neighbor["duration"], 3)
        reorder(shots, shot, where)
    elif op == "apply-template":
        unlocked_shot(shot)
        source = referenced_template(project, templates, fields_for(fields, "template").get("template"))
        restyle_shot(project, shot, source)
    elif op == "set":
        fields_for(fields, "name duration asset fit offset")
        if "duration" in fields:
            if not ripple:
                raise ValueError("修改镜头时长会移动后续镜头，请指定完整镜头后再操作")
            unlocked_shot(shot)
            resize_shot(shot, bounded(fields["duration"], .1, m.MAX_SECONDS, "镜头时长"))
        if "fit" in fields and fields["fit"] not in ("contain", "cover"):
            raise ValueError("画面适配可选显示完整或铺满")
        if "offset" in fields or "asset" in fields:
            video = m.require_asset(fields.get("asset", shot.get("asset")), index, "视频")
            fields["offset"] = bounded(fields.get("offset", shot.get("offset", 0)), 0,
                                       max(0, index[video]["seconds"] - shot["duration"]), "视频素材入点")
        shot.update({key: value for key, value in fields.items() if key != "duration"})
    else:
        raise ValueError("这个镜头不支持这项操作")
    require_fits(project)
    return shot["name"]


def whole_layer(project, shot, layer, op, fields):
    if op == "delete":
        shot["layers"].remove(layer)
    elif op == "reorder":
        reorder(shot["layers"], layer, fields_for(fields, "index").get("index"))
    elif op == "set":
        fields_for(fields, "name start end group motion motion_duration motion_direction motion_ease text_source beat_basis cue_anchor beat_part")
        basis = fields.pop("beat_basis", "manual")
        cue = fields.pop("cue_anchor", None)
        part = fields.pop("beat_part", None)
        if basis not in ("cue","word","estimated","manual"):
            raise ValueError("入场时间来源无效")
        if "motion_duration" in fields:
            fields["motion_duration"] = bounded(fields["motion_duration"], .06, 3, "入场时长")
        start = bounded(fields.get("start", layer["start"]), 0, shot["duration"] - .02, "图层入点")
        end = bounded(fields.get("end", layer["end"]), start + .02, shot["duration"], "图层出点")
        if "group" in fields and fields["group"]:
            groups = {group["id"]: group for group in shot["groups"]}
            parent = fields["group"]
            if parent not in groups:
                raise ValueError("这个图层组不在当前镜头")
            while parent:
                if groups[parent]["locked"]:
                    raise ValueError("目标图层组已锁定")
                parent = groups[parent]["parent"]
        if "motion" in fields and fields["motion"] not in m.MOTIONS:
            raise ValueError("入场动效名称无效")
        if "motion_direction" in fields and fields["motion_direction"] not in ("left", "right", "up", "down"):
            raise ValueError("动效方向可选向左、向右、向上或向下")
        if "motion_ease" in fields and fields["motion_ease"] not in ("out", "smooth"):
            raise ValueError("速度曲线可选缓出或缓入缓出")
        if part is not None and (not layer.get("beat") or part not in ("", "label", "panel", "connector", "accent")
                                  or part == "label" and layer["type"] != "text"
                                  or part == "panel" and layer["type"] != "shape"):
            raise ValueError("先选择带口播时间的 MG 图层")
        if "text_source" in fields:
            if layer["type"] != "text" or not layer.get("watermark") or fields["text_source"] not in (
                    "custom", "shot_title", "title_initial"):
                raise ValueError("只有文字水印能更改文字来源")
        layer.update(fields, start=start, end=end)
        if "start" in fields and layer.get("beat"):
            layer["beat"] = {**layer["beat"], "basis":basis}
            if cue is not None:
                layer["beat"]["cue"] = m.string(cue,100)
        if part:
            layer["beat"]["part"] = part
        elif part == "":
            layer["beat"].pop("part", None)
        layer["keys"] = [key for key in layer["keys"] if start <= key["t"] < end]
    elif op in ("keyframe", "remove-keyframe"):
        fields_for(fields, "time x y opacity scale")
        at = m.number(fields.get("time"), 0, duration(project))
        time = bounded(at - start_of(project, shot), layer["start"], layer["end"], "关键帧时间")
        existing = next((key for key in layer["keys"] if abs(key["t"] - time) < .012), None)
        if existing:
            layer["keys"].remove(existing)
        if op == "keyframe":
            current = existing or {"x": layer["x"], "y": layer["y"]}
            layer["keys"].append({**current, **fields, "t": time})
        elif not existing:
            raise ValueError("这个时刻没有关键帧")
    else:
        raise ValueError("这个图层不支持这项操作")
    return layer["name"]


def whole_audio(project, index, clip, fields):
    fields_for(fields, "asset start end offset role")
    asset = m.require_asset(fields.get("asset", clip["asset"]), index, "音频")
    seconds = index[asset]["seconds"]
    offset = bounded(fields.get("offset", 0 if asset != clip["asset"] else clip["offset"]), 0, seconds - .02, "素材入点")
    start = bounded(fields.get("start", clip["start"]), 0, duration(project) - .02, "音频起点")
    end = bounded(fields.get("end", clip["end"]), start + .02, min(duration(project), start + seconds - offset), "音频终点")
    role = fields.get("role", clip["role"])
    if role not in ("voice", "music", "effect"):
        raise ValueError("音轨可用类型为旁白、音乐或音效")
    clip.update(asset=asset, offset=offset, start=start, end=end, role=role)
    return "更新音频 · " + index[asset]["title"]


def timing_target(project, clip, start, end):
    kind = clip["kind"]
    if kind == "captions":
        target, lower, upper = project["captions"], 0, duration(project)
        if not target:
            raise ValueError("这条时间线没有字幕")
    elif kind == "caption":
        target = next((cue for cue in project["captions"] if cue["start"] == start and cue["end"] == end), None)
        lower, upper = start, end
    else:
        items = project["audio"] if kind == "audio" else project["scenes"]
        target = next((item for item in items if item["id"] == clip.get("id")), None)
        if target is None:
            raise ValueError("所选片段已更新，请在时间线重新选择")
        if kind == "audio":
            if target["locked"] and target["role"] != "voice":
                raise ValueError("此音轨已锁定")
            lower, upper = target["start"], target["end"]
        else:
            lower = start_of(project, target)
            upper = round(lower + target["duration"], 3)
    if target is None or abs(start - lower) > .001 or abs(end - upper) > .001:
        raise ValueError("所选片段已更新，请在时间线重新选择")
    return target


def cue_timing(cue, start, end, shift=0):
    revised = {**cue, "start": round(start, 3), "end": round(end, 3)}
    words = [{**word, "start": round(word["start"] + shift, 3)}
             for word in cue.get("words", [])]
    revised.pop("words", None)
    if words := m.words_in_cue(words, revised["start"], revised["end"]):
        revised["words"] = words
    return revised


def retime_clip(project, index, scope, command):
    output = deepcopy(project)
    start, end = scope["start"], scope["end"]
    clip = scope["clip"]
    kind, total = clip["kind"], duration(output)
    target = timing_target(output, clip, start, end)
    mode, value = command
    shift = value if mode == "shift" else value - start if mode == "move" else None
    if kind == "audio":
        offset = target["offset"]
        if shift is not None:
            shift = min(max(shift, .02 - end), total - .02 - start)
            a, b = max(0, start + shift), min(total, end + shift)
            offset += max(0, -start - shift)
        else:
            a, b = value if mode == "range" else (value, end) if mode == "start" else (start, value)
            if mode == "start":
                offset += a - start
        whole_audio(output, index, target, {"start": round(a, 3), "end": round(b, 3), "offset": round(offset, 3)})
        label = "旁白" if target["role"] == "voice" else index[target["asset"]]["title"]
    elif kind == "shot":
        unlocked_shot(target)
        if shift is None and mode != "start":
            raise ValueError("镜头可以提前、延后或移动到指定时刻。时长可另行调整。")
        a = round(start + shift if shift is not None else value, 3)
        limit = m.MAX_EPISODE_SECONDS if output.get("episode") else m.MAX_SECONDS
        if not 0 <= a <= round(limit - target["duration"], 3):
            raise ValueError("镜头位置超出项目时长上限")
        b = round(a + target["duration"], 3)
        if a != start:
            for shot, original, _ in m.shot_windows(output):
                shot["start"] = original
            target["start"] = a
            output["canvas_duration"] = max(total, b)
        label = target["name"]
    elif kind == "captions":
        if shift is None:
            raise ValueError("整轨字幕请指定提前或延后多少秒")
        revised = []
        for cue in target:
            a, b = max(0, cue["start"] + shift), min(total, cue["end"] + shift)
            if round(a, 3) < round(b, 3):
                revised.append(cue_timing(cue, a, b, shift))
        if not revised:
            raise ValueError("移动后字幕会全部移出视频范围")
        output["captions"] = revised
        a, b = 0, total
        label = f"整轨字幕平移 {shift:+.3f} 秒"
        if len(revised) != len(target):
            label += f"，{len(target) - len(revised)} 条移出画面"
    else:
        if shift is not None:
            a, b = start + shift, end + shift
        else:
            a, b = value if mode == "range" else (value, end) if mode == "start" else (start, value)
        a, b = round(a, 3), round(b, 3)
        if not 0 <= a < b <= total:
            raise ValueError("字幕入出点须在视频范围内")
        if any(cue is not target and cue["start"] < b and cue["end"] > a for cue in output["captions"]):
            raise ValueError("目标位置已有字幕，可裁短这条字幕，或选中整条字幕轨平移")
        revised = cue_timing(target, a, b, shift or 0)
        target.clear()
        target.update(revised)
        output["captions"].sort(key=lambda cue: cue["start"])
        label = "字幕 · " + target["text"][:28]
    a, b = round(a, 3), round(b, 3)
    summary = [label] if kind == "captions" else [f"{label} · {a:.3f}–{b:.3f} 秒"]
    return {"project": m.normalize_project(output, index), "summary": summary, "start": a, "end": b,
            "selection": {**scope, "start": a, "end": b}, "provider": "local"}

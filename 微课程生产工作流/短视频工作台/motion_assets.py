"""Review, register and place reusable native MG layer groups."""

from copy import deepcopy
import json
import re

import model as m
import motion_layout
import motion_sync
import timeline_ops


KIND = "动效"
LAYOUT_ALIASES = {"循环图": ("闭环图", "循环动效", "闭环动效"),
                  "因果图": ("因果链", "因果动效"),
                  "时间里程碑": ("时间轴", "里程碑动效"), "比较图": ("对比图",)}


def supported_layer(item):
    return item["type"] in ("text", "shape") and not item.get("watermark")


def members(shot, group):
    return [item for item in shot["layers"] if item.get("group") == group["id"] and supported_layer(item)]


def normalized_preview(name, ratio, shot, group, *, layers=None):
    if layers is None:
        layers = members(shot, group)
        if not any(layer["type"] == "shape" for layer in layers):
            return None
    if not layers:
        return None
    items = [{**deepcopy(layer), "locked": False, "group": group["id"]} for layer in layers]
    return m.normalize_project({"name":name,"ratio":ratio,"scenes":[{
        "name":name,"bg":shot["bg"],"duration":shot["duration"],"groups":[{"id":group["id"],"name":group["name"]}],
        "layers":items}]},{})


def pick(project, shots):
    for shot in shots:
        ordered = sorted(shot["groups"],key=lambda group:group["name"] not in motion_layout.LAYOUT_NAMES.values())
        for group in ordered:
            title = f"{shot['name']} · {group['name']}" if shot["name"] != group["name"] else group["name"]
            if draft := normalized_preview(title, project["ratio"], shot, group):
                return draft
    return None


def timeline_choices(project, position=None, selection=None):
    tracks = set(selection["tracks"]) if selection else set()
    for i, (shot, offset, end) in enumerate(m.shot_windows(project)):
        if position is not None and i != position:
            continue
        if selection and not (selection["start"] < end and selection["end"] > offset):
            continue

        def selected(layer):
            return not selection or (selection["start"] < offset + layer["end"] and selection["end"] > offset + layer["start"]
                   and ("group:" + layer.get("group", "") in tracks or "layer:" + layer["id"] in tracks))

        for group in shot["groups"]:
            layers = members(shot, group)
            if (not selection or "group:" + group["id"] in tracks) and any(
                    layer["type"] == "shape" for layer in layers) and any(selected(layer) for layer in layers):
                yield i, shot, group, None
        for layer in shot["layers"]:
            if (supported_layer(layer) and (layer["motion"] != "none" or layer["keys"])) and selected(layer):
                group = {"id": "motion-" + layer["id"][:48], "name": layer["name"]}
                yield i, shot, group, layer


def choice_names(group):
    name = group["name"]
    layout = name.rsplit(" · ", 1)[-1]
    return tuple(dict.fromkeys((name, name.split(" · ", 1)[0], layout, *LAYOUT_ALIASES.get(layout, ()))))


def from_content(text, ratio, board=None):
    parts = re.split(r"([：\n]|(?<!\d):|:(?!\d))", text, maxsplit=1)
    brief, delimiter, body = parts if len(parts) == 3 else (text, "", "")
    layout = motion_layout.classify_layout(text)
    if delimiter and body.strip():
        points = [part.strip()[:55] for part in re.split(r"[、，,。；;\n]|→|->",body) if part.strip()][:3]
    elif board:
        points = board.get("points") or [board.get("screen") or board.get("title")]
        if layout == "focus":
            layout = board.get("layout","focus")
    else:
        points = [part.strip()[:55] for part in re.split(r"[、，,。；;]|→|->",text) if part.strip()][:3]
        if len(points) == 1:
            return None
    points = [point for point in points if point][:3]
    if not points:
        return None
    if layout == "focus" and len(points) > 1:
        layout = "list"
    heading = re.search(r'[「『“"]([^」』”"]+)[」』”"]',brief)
    name = heading[1] if heading else board["title"] if board else motion_layout.LAYOUT_NAMES[layout]
    seconds = max(2.5, 1.13*len(points)+1)
    cues = [{"start":.2+1.13*i,"end":.88+1.13*i,"text":point} for i,point in enumerate(points)]
    row = {"start":0,"end":seconds,"title":name,"layout":layout,"screen":points[0] if layout=="focus" else "",
           "root":board.get("root","") if board else "","points":points,"point_triggers":points,
           "spoken":board.get("spoken","") if board else body,"cues":cues}
    shot = m.normalize_project({"ratio":ratio,"scenes":[motion_layout.compose(row,None,None,ratio,seconds,.2)]},{})["scenes"][0]
    return pick({"ratio":ratio},[shot])


def save(project):
    document = {"kind":"studio-motion-asset","version":1,"project":m.normalize_project(project,{})}
    item = m.register_asset(project["name"] + ".json",json.dumps(document,ensure_ascii=False,sort_keys=True).encode(),
                            m.MOTION_ASSET_SOURCE)
    return m.find_asset(item["id"])


def load(asset, index):
    item = index.get(asset, {})
    if item.get("kind") != KIND:
        raise ValueError("找不到本项目已确认的动效")
    document = m.read_json(item["path"])
    if document.get("kind") != "studio-motion-asset" or document.get("version") != 1:
        raise ValueError("动效资产版本无效")
    return m.normalize_project(document["project"],{})


def approved_groups(index):
    choices={}
    for asset,item in index.items():
        if item["kind"]!=KIND or item.get("reusable") is False:
            continue
        try:
            preview=load(asset,index)
        except (OSError,KeyError,TypeError,ValueError):
            continue
        shot=preview["scenes"][0]
        layout=shot["groups"][0]["name"].rsplit(" · ", 1)[-1] if shot["groups"] else ""
        labels=[layer for layer in shot["layers"] if layer.get("beat",{}).get("part")=="label"]
        beats={layer["beat"]["id"] for layer in labels}
        if not labels or any(layer.get("changes") or layer["keys"] or layer["name"].startswith("数值")
                or layer.get("beat") and layer["beat"]["id"] not in beats
                or layer["type"]=="text" and not layer.get("beat") and layer["name"]!="层级主节点标题"
                for layer in shot["layers"]):
            continue
        choice={"project":preview,"count":len(labels),"layout":layout,"id":asset,
                "keywords":motion_sync.spoken_text(" ".join([item["title"],*(layer["text"] for layer in labels)]))}
        choices.setdefault((layout,len(labels)),[]).append(choice)
    return choices


def match(row, choices):
    layout=motion_layout.LAYOUT_NAMES.get(row.get("layout"))
    points=row.get("points",[])
    if not points or layout=="重点说明" or layout=="比较图" and motion_layout.comparison_values(points,row.get("spoken","")):
        return None
    available=choices.get((layout,len(points)),[])
    words=[motion_sync.spoken_text(point) for point in [row["title"],*points]]
    return max(available,key=lambda item:(sum(word in item["keywords"] for word in words if len(word)>1),item["id"]),
               default=None)


def place(project, preset, selection, index, *, group=None, existing=()):
    output = deepcopy(project)
    start,end = selection["start"],selection["end"]
    window = timeline_ops.picture_window_at(output, start)
    if window is None:
        raise ValueError("请把播放头移到镜头内")
    shot, cursor, stop = window
    if "mg" not in selection["tracks"] or end > stop + .001 or shot["locked"]:
        raise ValueError("请选择同一镜头内的时间范围和 MG 新增元素轨道")
    if end-start < .0195:
        raise ValueError("请选择至少能容纳一个图层的时间范围")
    if any(layer.get("group") in existing and start < cursor + layer["end"] and end > cursor + layer["start"]
           for layer in shot["layers"]):
        return output
    source = preset["scenes"][0]
    if len(shot["layers"])+len(source["layers"]) > 60 or len(shot["groups"]) >= 60:
        raise ValueError("本镜头的图层数已达上限")
    available = min(end-start,source["duration"])
    speed = available/source["duration"]
    group = group or m.uid()
    local = start-cursor
    beat_ids = {}
    def offset(time):
        return round(local + time*speed,3)
    added=[]
    for item in source["layers"]:
        layer = {**deepcopy(item),"id":m.uid(),"group":group,"start":offset(item["start"]),"end":offset(item["end"])}
        if layer["end"] - layer["start"] < .0195:
            continue
        if beat := layer.get("beat"):
            beat["id"] = beat_ids.setdefault(beat["id"],m.uid())
            beat["basis"] = "manual"
            if "offset" in beat:
                beat["offset"] *= speed
        if "motion_duration" in layer:
            layer["motion_duration"] *= speed
        layer["keys"] = [{**key,"t":offset(key["t"])} for key in item["keys"]]
        if changes := layer.get("changes"):
            layer["changes"] = [{**change,"start":offset(change["start"]),"end":offset(change["end"])}
                                for change in changes if offset(change["end"])>offset(change["start"])]
        added.append(layer)
    if not added:
        raise ValueError("该选区太短，放不下动效图层")
    if preset["ratio"]!=project["ratio"]:
        motion_layout.fit_layers(added,preset["ratio"],project["ratio"],(126,220,1794,900))
    shot["layers"].extend(added)
    shot["groups"].append({"id":group,"name":preset["name"]})
    return m.normalize_project(output,index)

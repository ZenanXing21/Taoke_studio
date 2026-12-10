"""Build editable motion graphics inside a template's visual style."""

from copy import deepcopy
import math
import re
import unicodedata

import model as m
import motion_sync


TITLE_NAMES = {"标题", "主标题", "页面主标题", "镜头主标题"}
BRAND = re.compile(r"logo|徽标|品牌标识|页眉|页脚|^header|^footer|^顶部标题$|^底部(?:导航|标签|选中|进度)", re.I)
BACKDROP = re.compile(r"^(?:底图|背景|画布背景|统一背景|全片背景|版式背景|文字区衬底|背景底板)$", re.I)
RULE = re.compile(r"标题.*线|^强调线$|^分隔线$")
LAYOUT_NAMES = {"flow": "流程图", "compare": "比较图", "hierarchy": "层级图", "list": "要点列表", "focus": "重点说明",
                "cause": "因果图", "cycle": "循环图", "timeline": "时间里程碑"}
SPECIAL_LAYOUTS = {"cause", "cycle", "timeline"}
MEASURE = re.compile(r"(?<![\d.±+-])(\d{1,9}(?:\.\d{1,5})?)\s*(%|小时|分钟|万元|秒|天|人|件|次|元)")
APPROXIMATE = re.compile(r"大约|约为|约\s*\d|至少|至多|不到|超过|低于|多于|[~～]|左右")
DATE = re.compile(r"(?:周|星期)[一二三四五六日天]|第[一二三四五六七八九十\d]+[天周月年]|\d{1,2}月|\d{4}年")


def classify_layout(text):
    if re.search(r"相比|对比|区别|前者.{1,70}后者",text):
        return "compare"
    if re.search(r"闭环|循环|回到起点|再回到|回到.{1,12}重新",text):
        return "cycle"
    if re.search(r"时间轴|时间线|里程碑",text) or len(DATE.findall(text)) >= 2:
        return "timeline"
    if re.search(r"因果|导致|因此|造成|因为.{1,80}所以",text):
        return "cause"
    if re.search(r"先.{1,45}(?:再|然后)|首先|随后|最后一步|流程",text):
        return "flow"
    if re.search(r"分为|下设|下辖|层级|由.{2,32}组成",text):
        return "hierarchy"
    if re.search(r"第一.{1,70}第二|三点|两点|分别是|清单",text):
        return "list"
    return "focus"


def main_title(layers):
    return next((item for item in layers if item.get("template_field") == "title"), None) or next(
        (item for item in layers if item["type"] == "text" and item["name"] in TITLE_NAMES), None)


def backdrop_layer(item):
    return (item["type"] in ("shape", "image")
            and (BACKDROP.search(item["name"]) or
                 item["x"] <= 32 and item["y"] <= 32 and item["w"] >= 1850 and item["h"] >= 990))


def fixed_layer(item):
    return (item.get("master_layer") or item.get("chapter") or item.get("watermark")
            or item.get("template_field") in ("header", "footer", "watermark", "sample_caption")
            or BRAND.search(item["name"]) or backdrop_layer(item)
            or item["type"] == "shape" and item["h"] <= 16 and RULE.search(item["name"]))


def groups_for_layers(groups, layers):
    used = {item["group"] for item in layers if item.get("group")}
    for group in reversed(groups):
        if group["id"] in used and group.get("parent"):
            used.add(group["parent"])
    return used


def line_count(text, width, size):
    columns = max(1, width / size)
    return sum(max(1, math.ceil(sum(1 if unicodedata.east_asian_width(c) in "FW" else .58
                                    for c in line) / columns))
               for line in text.split("\n"))


def master_scene(source, headline, seconds, *, chapter=None, summary="", use_summary=False):
    layers = source["layers"]
    title = main_title(layers) or max(
        (item for item in layers if item["type"] == "text" and not fixed_layer(item)
         and not item.get("template_field") and item["y"] < 650),
        key=lambda item: item["size"], default=None)
    subtitle = next((item for item in layers if item.get("template_field") == "subtitle"), None)
    if subtitle is None:
        subtitle = next((item for item in layers if item["type"] == "text" and item["name"] == "副标题"), None)
    locked_groups = set()
    for group in source.get("groups", []):
        if group["locked"] or group.get("parent") in locked_groups:
            locked_groups.add(group["id"])
    kept = [deepcopy(item) for item in layers if item is title or item is subtitle or item.get("locked")
            or item.get("group") in locked_groups or fixed_layer(item) and item.get("template_field") not in ("title", "subtitle")]
    used = groups_for_layers(source.get("groups", []), kept)
    group_ids = {gid: m.uid() for gid in used}
    groups = [{**group, "id": group_ids[group["id"]], "parent": group_ids.get(group.get("parent"), "")}
              for group in source.get("groups", []) if group["id"] in used]
    for item in kept:
        original = item["id"]
        item.update(id=m.uid(), start=0, end=seconds, master_layer=True)
        item.pop("changes", None)
        if item.get("group"):
            item["group"] = group_ids[item["group"]]
        if title and original == title["id"]:
            item["template_field"] = "title"
            if not item.get("locked") and title.get("group") not in locked_groups:
                item["text"] = headline
                # A template title box can include room for several lines of sample copy.
                lines = line_count(headline, item["w"], item["size"])
                item["h"] = min(item["h"], item["size"] * (lines * 1.24 + .14))
        if subtitle and original == subtitle["id"] and not item.get("locked") and subtitle.get("group") not in locked_groups:
            ordinal = r"第[一二三四五六七八九十0-9]+字"
            if re.search(ordinal, item["text"]):
                if chapter and 0 <= int(chapter["order"]) < 10:
                    numeral = "一二三四五六七八九十"[int(chapter["order"])]
                    item["text"] = re.sub(ordinal, f"第{numeral}字", item["text"])
            else:
                item["text"] = summary[:52] if use_summary else ""
        if chapter and item.get("text_source") == "title_initial":
            item["text"] = chapter["key"]
    return {**{key: deepcopy(source[key]) for key in ("background", "caption_style") if key in source},
            "bg": source["bg"], "groups": groups, "layers": kept}


def blend(base, tint, amount):
    return "#" + "".join(f"{round(a + (b - a) * amount):02x}"
                         for a, b in zip(bytes.fromhex(base[1:]), bytes.fromhex(tint[1:])))


def luminance(color):
    rgb = [channel / 255 for channel in bytes.fromhex(color[1:])]
    linear = [value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4 for value in rgb]
    return sum(value * weight for value, weight in zip(linear, (.2126, .7152, .0722)))


def contrast(ink, surface):
    dark, light = sorted((luminance(ink), luminance(surface)))
    return (light + .05) / (dark + .05)


def palette(source, background):
    layers = source["layers"]
    title = main_title(layers) or {}
    on_light = luminance(background) > .32
    neutral = "#14231c" if on_light else "#f7faf4"
    preferred = title.get("color", neutral)
    if contrast(preferred, background) < 4.5:
        preferred = neutral
    candidates = [item["color"] for item in layers if item.get("template_field") == "subtitle"]
    candidates.extend(item["color"] for item in layers if item["type"] == "shape" and RULE.search(item["name"]))
    candidates.extend(item["color"] for item in layers if item["type"] == "text" and not fixed_layer(item))

    def colorful(color):
        rgb = bytes.fromhex(color[1:])
        return max(rgb) - min(rgb) >= 26

    hues = list(dict.fromkeys(color for color in candidates if colorful(color)))
    tint = hues[0] if hues else preferred
    accent = next((color for amount in (0, .28, .52, .76, 1)
                   if contrast(color := blend(tint, preferred, amount), background) >= 2.8), preferred)
    detail = hues[1] if len(hues) > 1 and contrast(hues[1], background) >= 2.8 else accent
    panel = blend(background, accent, .115 if on_light else .17)
    ink = preferred if contrast(preferred, panel) >= 4.5 else neutral
    return {"accent": accent, "detail": detail, "panel": panel, "ink": ink,
            "font": title.get("font"), "weight": max(500, min(670, title.get("weight", 700) - 80))}


def subtract(box, blocker):
    x, y, r, b = box
    left, top, right, bottom = blocker
    left, top, right, bottom = max(x, left), max(y, top), min(r, right), min(b, bottom)
    if left >= right or top >= bottom:
        return [box]
    return [(x, y, left, b), (right, y, r, b), (x, y, r, top), (x, bottom, r, b)]


def content_area(scene, *, artwork=False):
    title = main_title(scene["layers"])
    if artwork and title and title["w"] >= 600:
        left, right = max(72, title["x"]), min(1848, title["x"] + title["w"])
    else:
        left = max(78, min(192, title["x"])) if title else 126
        right = 1920 - left
    caption_top = scene.get("caption_style", {}).get("top", 935)
    bottom = min(900, caption_top - 38) if caption_top >= 650 else 900
    for item in scene["layers"]:
        if item.get("hidden") or item.get("preview_only"):
            continue
        if item.get("chapter") or item.get("template_field") == "footer" and item.get("text"):
            if item["y"] >= 670:
                bottom = min(bottom, item["y"] - 28)
    box = (left, 138, right, bottom)
    options = subtract(box, (128, caption_top - 18, 1792, caption_top + 100)) if caption_top < 650 else [box]
    for item in scene["layers"]:
        if (item.get("hidden") or item.get("preview_only") or item.get("watermark") or item.get("chapter")
                or backdrop_layer(item) or item["type"] == "text" and not item.get("text")):
            continue
        margin = 22 if item is title else 15
        block = (item["x"] - margin, item["y"] - margin,
                 item["x"] + item["w"] + margin, item["y"] + item["h"] + margin)
        options = list(dict.fromkeys(part for option in options for part in subtract(option, block)
                                     if part[2] - part[0] >= 280 and part[3] - part[1] >= 90))
        options.sort(key=lambda box: (box[2] - box[0]) * (box[3] - box[1]), reverse=True)
        options = options[:20]
    if not options:
        raise ValueError("模板的固定图层占满了画面内容区")
    if title:
        below = title["y"] + title["h"] + 18
        options.sort(key=lambda box: (box[2] - box[0]) * (box[3] - box[1]) * (1.3 if box[1] >= below - 4 else 1),
                     reverse=True)
    return options[0]


def layer(kind, name, x, y, w, h, style, **fields):
    return {"type": kind, "name": name, "x": x, "y": y, "w": max(4, w), "h": max(4, h),
            "color": style, **fields}


def comparison_values(points, spoken):
    if any(APPROXIMATE.search(text) for text in (spoken, *points)):
        return []
    measured = {match.groups() for match in MEASURE.finditer(unicodedata.normalize("NFKC", spoken))}
    values, units = [], set()
    for point in points:
        text = unicodedata.normalize("NFKC", point)
        match = MEASURE.search(text)
        if not match or match.groups() not in measured or re.search(r"[\d±+-]", text[:match.start()] + text[match.end():]):
            return []
        values.append(float(match[1]))
        units.add(match[2])
    if not values or len(units) != 1 or max(values) == 0:
        return []
    scale = 100 if units == {"%"} else max(values)
    return [value / scale for value in values] if max(values) <= scale else []


def motion_part(timing, part, shot_seconds, length, offset=0):
    start = round(max(0, min(shot_seconds - .02, timing["start"] + offset)), 3)
    return {**timing, "start": start, "motion_duration": round(length, 3),
            "beat": {**timing["beat"], "part": part, "offset": round(start - timing["start"], 3)}}


def beat_style(cue):
    return {"start": cue["start"], "motion_duration": cue["motion_duration"], "motion_distance": .88,
            "motion_ease": "smooth", "beat": {"id": m.uid(), "cue": cue["cue"], "basis": cue["basis"]}}


def fit_layers(items, source_ratio, ratio, area):
    left,top,right,bottom=area
    x=min(item["x"] for item in items)
    y=min(item["y"] for item in items)
    width=max(item["x"]+item["w"] for item in items)-x
    height=max(item["y"]+item["h"] for item in items)-y
    aspect=1 if source_ratio==ratio else 256/81 if ratio=="9:16" else 81/256
    scale=min((right-left)/(width*aspect),(bottom-top)/height,1.15)
    sx,sy=aspect*scale,scale
    dx=(left+right-width*sx)/2-x*sx
    dy=(top+bottom-height*sy)/2-y*sy
    for item in items:
        fields=[item,*item["keys"],*(patch["fields"] for patch in item.get("changes",[]))]
        for field in fields:
            for key, factor, anchor in (("x",sx,dx),("y",sy,dy),("w",sx,0),("h",sy,0),
                                        ("dx",sx,0),("dy",sy,0),("size",sx,0),("radius",sx,0)):
                if key in field:
                    field[key]=field[key]*factor+anchor


def apply_motion_asset(choice, row, points, cues, area, theme, ratio, seconds, group):
    preview=choice["project"]
    source=preview["scenes"][0]
    layers=deepcopy(source["layers"])
    labels=sorted((item for item in layers if item.get("beat",{}).get("part")=="label"),key=lambda item:item["start"])
    beats={item["beat"]["id"]:(item["start"],point,cue,m.uid()) for item,point,cue in zip(labels,points,cues)}
    fit_layers(layers,preview["ratio"],ratio,area)
    speed=seconds/source["duration"]
    for item in layers:
        original_start=item["start"]
        beat=item.get("beat")
        if beat:
            origin,point,cue,beat_id=beats[beat["id"]]
            shift=max(-cue["lead"], min(.36, (original_start-origin)*min(1,speed)))
            item["start"]=max(0,min(seconds-.02,cue["start"]+shift))
            item["beat"]={**beat,"id":beat_id,"cue":cue["cue"],"basis":cue["basis"],
                          "offset":item["start"]-cue["start"]}
            if beat["part"]=="label":
                item["text"]=point
        else:
            item["start"]=min(seconds-.02,original_start*speed)
            if item["type"]=="text":
                item["text"]=row.get("root") or row["title"]
        item["end"]=seconds if item["end"]>=source["duration"]-.002 else min(
            seconds,max(item["start"]+.02,item["start"]+(item["end"]-original_start)*speed))
        if "motion_duration" in item:
            item["motion_duration"]=min(item["motion_duration"],item["motion_duration"]*speed)
        item.update(id=m.uid(),group=group,color=theme.get(item.get("theme_role"),item["color"]))
        if item["type"]=="text":
            item["font"]=theme["font"]
    return layers


def linear_diagram(layout, points, cues, area, theme, ratio, group, seconds):
    left, top, right, bottom = area
    wide = ratio == "16:9" and (right-left) / len(points) >= 286
    grid = (right-left if wide else bottom-top) / len(points)
    aspect = 1 if ratio == "16:9" else 256/81
    causal = layout == "cause"
    h = min(104 if causal else 46, (bottom-top) * .29, grid * .42 if not wide else 110)
    w = min(h * aspect, (right-left) * .23)
    base = {"group": group}
    output = []
    for i, (point, cue) in enumerate(zip(points,cues)):
        timing = beat_style(cue)
        focus = theme["detail"] if causal and i == len(points)-1 else theme["accent"]
        if wide:
            cx,cy=left+(i+.5)*grid,top+(bottom-top)*.48
            label_y=cy-h/2-83 if not causal and i%2==0 else cy+h/2+15
            label = (cx-grid*.46, label_y, grid*.92, 65)
            link = (cx-grid+w/2, cy-(21 if causal else 18)/2, grid-w, 21 if causal else 18)
        else:
            cx,cy=left+w/2+12,top+(i+.5)*grid
            label = (cx+w/2+22, cy-min(67,grid*.59)/2, right-cx-w/2-22, min(67,grid*.59))
            link = (cx-18,(cy-grid)+h/2,36,grid-h)
        if i:
            output.append(layer("shape", f"{'因果箭头' if causal else '里程碑连线'} {i}", *link, focus, **base,
                **motion_part(timing,"connector",seconds,.29,-cue["lead"]),
                shape="arrow" if causal else "line", stroke_width=15, motion="reveal" if causal else "trace",
                motion_direction="right" if wide else "down", theme_role="accent"))
        marker = "hexagon" if causal and i==len(points)-1 else "diamond" if causal else "ellipse"
        output.append(layer("shape", f"{'因果节点' if causal else '里程碑节点'} {i+1}",cx-w/2,cy-h/2,w,h,focus,**base,
            **motion_part(timing,"panel",seconds,min(.37,cue["motion_duration"]+.07)),
            shape=marker,motion="pop", theme_role="detail" if causal and i==len(points)-1 else "accent"))
        output.append(layer("text", f"要点 {i+1}", *label, theme["ink"], **base,
            **motion_part(timing,"label",seconds,.16), text=point,size=46,weight=theme["weight"],
            align="center" if wide else "left",font=theme["font"],motion="fade",theme_role="ink"))
    return output


def cycle_diagram(points, cues, area, theme, ratio, group, seconds):
    left,top,right,bottom=area
    width,height=right-left,bottom-top
    label_width=min(width*.34, 470)
    label_height=min(98,height*.18)
    aspect=1 if ratio=="16:9" else 256/81
    orbit_w=min(width-label_width-12,(height-label_height-12)*aspect)
    orbit_h=orbit_w/aspect
    if len(points) == 3:
        label_width=min(label_width,orbit_w*.68)
    cx,cy=(left+right)/2,(top+bottom)/2
    base={"group":group}
    orbit=(cx-orbit_w/2,cy-orbit_h/2,orbit_w,orbit_h)
    guide=(cx-orbit_w*.46,cy-orbit_h*.46,orbit_w*.92,orbit_h*.92)
    paths=[layer("shape","循环底轨",*guide,theme["accent"],**base,shape="ring",stroke_width=4,
                 opacity=.23,start=cues[0]["start"],motion="trace",motion_duration=.50,motion_ease="smooth",theme_role="accent")]
    nodes=[]
    interval=360/len(points)
    for i,(point,cue) in enumerate(zip(points,cues)):
        timing=beat_style(cue)
        angle=-90+i*interval
        if i:
            paths.append(layer("shape",f"循环弧箭 {i}",*orbit,theme["accent"],**base,
                **motion_part(timing,"connector",seconds,.38,-cue["lead"]),
                shape="arc",stroke_width=4,arc_start=angle-interval+11,arc_sweep=interval-22,motion="trace",
                theme_role="accent"))
        radians=math.radians(angle)
        x=cx+orbit_w*.48*math.cos(radians)-label_width/2
        y=cy+orbit_h*.48*math.sin(radians)-label_height/2
        nodes.append(layer("shape",f"循环节点 {i+1}",x,y,label_width,label_height,theme["panel"],**base,
            **motion_part(timing,"panel",seconds,.29),shape="pill",motion="zoom", theme_role="panel"))
        nodes.append(layer("text",f"要点 {i+1}",x+17,y+label_height*.18,label_width-34,label_height*.64,
            theme["ink"],**base,**motion_part(timing,"label",seconds,.16),text=point,size=43,
            align="center",weight=theme["weight"],font=theme["font"],motion="fade",theme_role="ink"))
    paths.append(layer("shape","闭环返回",*orbit,theme["detail"],**base,
        **motion_part(timing,"connector",seconds,.49,min(.21,cue["motion_duration"]*.67)),
        shape="arc",stroke_width=4,arc_start=angle+11,arc_sweep=interval-22,motion="trace",theme_role="detail"))
    return paths+nodes


def tree_links(x, center, left, top, height, gap, accent, base, timing, i, shot_seconds, lead):
    branch = top + height / 2
    join = (x + left) / 2
    previous = branch - (height + gap)
    trunk = max(previous, center) if branch >= center else center
    sections = []
    if i == 0:
        sections.append(("主干连线", x, center - 2, join - x, 4, "right"))
    if abs(branch - trunk) >= 4:
        sections.append((f"竖向连线 {i + 1}", join - 2, min(branch, trunk), 4, abs(branch - trunk),
                         "down" if branch > trunk else "up"))
    sections.append((f"分支连线 {i + 1}", join - 2, branch - 2, left - join + 2, 4, "right"))
    length = max(.06, min(.28, timing["motion_duration"] + lead) / len(sections))
    return [layer("shape", name, sx, sy, w, h, accent, **base,
                  **motion_part(timing, "connector", shot_seconds, length, index * length * .89 - lead),
                  motion="reveal", motion_direction=direction, theme_role="accent")
            for index, (name, sx, sy, w, h, direction) in enumerate(sections)]


def build_motion(row, area, theme, ratio, image, *, seconds, anchor, limit, approved=None):
    layout = row.get("layout")
    points = [point for point in row.get("points", []) if isinstance(point, str) and point.strip()][:3]
    if not isinstance(layout,str) or layout not in LAYOUT_NAMES or layout == "focus" or len(points) < 2:
        layout = "focus"
        headline = row.get("title", "")
        screen = next((text for text in (row.get("screen"), *points, row.get("spoken", "")[:90])
                       if text and text.strip() != headline.strip()), "")
        points = [screen] if screen else []
    x, y, right, bottom = area
    if not points and not image:
        return [], []
    group = m.uid()
    base = {"group": group}
    media = None
    if image:
        wide = ratio == "16:9" and right - x >= 890 and points
        if not points:
            ix, iy = x, y
        elif wide:
            ix, iy = x + .65 * (right - x), y
        else:
            ix, iy = x, y + .62 * (bottom - y)
        media = layer("image", image["name"], ix, iy, right - ix, bottom - iy, theme["ink"],
                      **base, asset=image["asset"], fit="contain", start=anchor, motion="fade")
        if image.get("scene_request"):
            media["scene_request"] = image["scene_request"]
        if points and wide:
            right = ix - 38
        elif points:
            bottom = iy - 18
    count = len(points)
    if (approved and approved["count"]==count and approved["layout"]==LAYOUT_NAMES[layout]
            and len(approved["project"]["scenes"][0]["layers"])+bool(media)<=limit
            and right-x>=400 and bottom-y>=160):
        cues=motion_sync.arrange(row,points,anchor,seconds,focus=layout=="focus")
        reused=apply_motion_asset(approved,row,points,cues,(x,y,right,bottom),theme,ratio,seconds,group)
        if media:
            reused.append(media)
        return reused,[{"id":group,"name":LAYOUT_NAMES[layout],"motion_asset":approved["id"]}]
    decorative = limit - count - bool(media)
    if decorative < 0:
        raise ValueError("模板图层过多，无法添加本镜的内容图层")
    if layout in SPECIAL_LAYOUTS:
        cycle = layout == "cycle"
        if right-x >= (630 if cycle else 440) and bottom-y >= (254 if cycle else 164) and decorative >= 2*count+1:
            cues = motion_sync.arrange(row, points, anchor, seconds)
            if cycle:
                special = cycle_diagram(points,cues,(x,y,right,bottom),theme,ratio,group,seconds)
            else:
                special = linear_diagram(layout,points,cues,(x,y,right,bottom),theme,ratio,group,seconds)
            if media:
                special.append(media)
            return special,[{"id":group,"name":LAYOUT_NAMES[layout]}]
        layout = "list" if cycle else "flow"
    tree = layout == "hierarchy" and decorative >= 3 + 3 * count and right - x >= 510 and bottom - y >= 160
    if layout == "hierarchy" and not tree:
        layout = "list"
    values = comparison_values(points, row.get("spoken", "")) if layout == "compare" and decorative >= count * 3 else []
    tall = bool(values) or layout in ("list", "hierarchy") or ratio == "9:16" or (count > 1 and (right - x) / count < 329)
    gap = 56 if layout == "flow" and not tall else 29
    gap = min(gap, (bottom - y) * .13) if tall else gap
    width = right - x if tall or count <= 1 else (right - x - (count - 1) * gap) / count
    height = (bottom - y - (count - 1) * gap) / count if tall and count else min(bottom - y, 268)
    height = min(height, 230) if layout == "focus" else height
    flows = motion_sync.arrange(row, points, anchor, seconds, focus=layout=="focus")
    layers = []
    if tree:
        root_width = min(width * .28, 418)
        branch_gap = min(width * .12, 124)
        center = (y + bottom) / 2
        root_height = min(height, 156)
        root = (row.get("root") or row.get("title") or "核心主题")[:26]
        root_size = min(46, root_height * .48)
        root_line = root_size * (1.27 if ratio == "16:9" else .42)
        root_text_height = min(root_height * .82, line_count(root, root_width - 24, root_size) * root_line + 5)
        root_timing = {"start": min(anchor, flows[0]["start"]), "motion": "fade", "motion_duration": .22,
                       "motion_ease": "smooth"}
        layers.extend([
            layer("shape", "层级主节点", x, center - root_height / 2, root_width, root_height, theme["panel"],
                  **base, **root_timing, radius=18, theme_role="panel"),
            layer("text", "层级主节点标题", x + 12, center - root_text_height / 2, root_width - 24, root_text_height,
                  theme["ink"], **base, **root_timing, text=root, size=root_size, weight=700, align="center", theme_role="ink"),
        ])
        root_right = x + root_width
        x = root_right + branch_gap
        width = right - x
        decorative -= 3 + 2 * count
    arrows = min(decorative, count - 1) if layout == "flow" else 0
    cards = decorative - arrows >= count
    bars = decorative - arrows >= 2 * count
    for i, (point, cue) in enumerate(zip(points, flows)):
        length = cue["motion_duration"]
        timing = beat_style(cue)
        left = x if tall else x + i * (width + gap)
        top = y + i * (height + gap) if tall else y + max(0, (bottom - y - height) * .14)
        accent = theme["detail"] if layout == "compare" and i % 2 else theme["accent"]
        entry = {"motion": "rise"}
        if layout == "compare" or tree:
            entry = {"motion": "slide", "motion_direction": "left" if layout == "compare" and i % 2 else "right"}
        if tree:
            lead = min(cue["lead"], max(0, cue["start"] - root_timing["start"] - .08))
            layers.extend(tree_links(root_right, center, left, top, height, gap, accent, base, timing, i, seconds, lead))
        if i and i <= arrows:
            box = (left + width / 2 - 11, top - gap + 3, 22, gap - 6) if tall else (
                left - gap + 5, top + height / 2 - 15, gap - 10, 30)
            layers.append(layer("shape", f"步骤连接 {i}", *box, accent, **base,
                                **motion_part(timing, "connector", seconds, min(.28, length + cue["lead"]), -cue["lead"]),
                                shape="arrow", motion="reveal", motion_direction="down" if tall else "right",
                                theme_role="accent"))
        if cards:
            layers.append(layer("shape", "重点底板" if count == 1 else f"卡片 {i + 1}", left, top, width, height,
                                theme["panel"], **base, **motion_part(timing, "panel", seconds, length), **entry,
                                radius=min(24, height * .11),
                                theme_role="panel"))
        if bars and not values:
            layers.append(layer("shape", f"强调色 {i + 1}", left + 13, top + height * .19, 5, height * .62,
                                accent, **base, **motion_part(timing, "accent", seconds, min(.21, length), length * .23),
                                radius=2, motion="reveal", motion_direction="down",
                                theme_role="detail" if layout == "compare" and i % 2 else "accent"))
        padding = min(36, width * .10)
        text_width = width - 2 * padding
        size = min(58 if count == 1 else 50, max(20, height * (.88 if ratio == "9:16" else .50)))
        line_height = size * (1.27 if ratio == "16:9" else .42)
        text_height = min(height * (.57 if values else .84), line_count(point, text_width, size) * line_height + 5)
        text_top = top + height * (.39 if values else .50) - text_height / 2
        if values:
            rail_height = max(5, min(12, height * .10))
            rail_y = top + height * .76
            layers.append(layer("shape", f"数值底线 {i + 1}", left + padding, rail_y, text_width, rail_height,
                                accent, **base, radius=rail_height / 2, start=cue["start"], opacity=.28, theme_role="accent"))
            if values[i]:
                layers.append(layer("shape", f"数值长度 {i + 1}", left + padding, rail_y, text_width * values[i],
                                    rail_height, accent, **base, radius=rail_height / 2,
                                    **motion_part(timing, "accent", seconds, length, length * .12),
                                    motion="reveal", motion_direction="right", theme_role="accent"))
        label_timing = motion_part(timing, "label", seconds, max(.06, min(.16, length * .61)))
        label_timing["motion_ease"] = "out"
        layers.append(layer("text", "屏显说明" if count == 1 else f"要点 {i + 1}", left + padding,
                            text_top, text_width, text_height, theme["ink"], **base, text=point,
                            size=size, weight=theme["weight"], font=theme["font"], motion="fade", theme_role="ink",
                            **label_timing))
    if media:
        layers.append(media)
    return layers, [{"id": group, "name": LAYOUT_NAMES[layout]}]


def compose(row, template, image, ratio, seconds, anchor, *, chapter=None, background=None, approved=None):
    summary = row.get("screen", "")
    headline = row.get("title", "")
    point_text = row.get("points", [])
    show_summary = (row.get("layout") in ("flow", "compare", "list", "hierarchy") and len(point_text) > 1
                    and 0 < len(summary) <= 48 and summary not in (headline, *point_text))
    if template:
        scene = master_scene(template, headline, seconds, chapter=chapter, summary=summary, use_summary=show_summary)
    else:
        scene = {"bg": "#11261f", "layers": [], "groups": []}
    surface = background or scene.get("background") or {"color": scene["bg"]}
    theme = palette(template or scene, surface["color"])
    if not template:
        theme.update(accent="#b9e68a", detail="#a4cabb", panel=blend(surface["color"], "#93c6ac", .16))
    if not main_title(scene["layers"]) and headline:
        scene["layers"].append(layer("text", "镜头主标题", 126, 150, 1668, 146, theme["ink"],
                                     text=headline, size=88, weight=780, start=0, motion="rise", theme_role="ink"))
    if image or summary or point_text or row.get("spoken"):
        artwork = bool(surface.get("asset"))
        area = content_area(scene, artwork=artwork)
        if show_summary and area[3] - area[1] < 265:
            for item in scene["layers"]:
                if item.get("template_field") == "subtitle" and not item.get("locked") and item["text"] == summary:
                    item["text"] = ""
            area = content_area(scene, artwork=artwork)
        elements, groups = build_motion(row, area, theme, ratio, image, seconds=seconds, anchor=anchor,
                                        limit=60 - len(scene["layers"]), approved=approved)
        scene["layers"].extend(elements)
        scene["groups"].extend(groups)
    return {**scene, "id": m.uid(), "name": headline or "镜头", "duration": seconds}

"""Rebuild a reference video as editable scenes and keep its original audio."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from collections import Counter
from difflib import SequenceMatcher
from io import BytesIO
import re
from statistics import median
import subprocess

from captions import compact_recognition
import chapter_navigation
import model as m
import providers
import video_import


FPS = 2
MAX_SCENES = 30
FRAME_SAMPLE = .88
RECREATION_VERSION = 4


def find_cuts(source, ratio):
    from PIL import Image, ImageChops

    width, height = (96, 54) if ratio == "16:9" else (54, 96)
    command = [m.ff("ffmpeg"), "-v", "error", "-i", str(source["path"]), "-map", "0:v:0",
               "-vf", f"fps={FPS},scale={width}:{height},format=gray", "-an", "-f", "rawvideo", "pipe:1"]
    try:
        data = subprocess.run(command, capture_output=True, check=True, timeout=90).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("无法分析原视频的镜头变化") from exc
    frame_size = width * height
    candidates = []
    previous = None
    for i in range(len(data) // frame_size):
        frame = Image.frombytes("L", (width, height), data[i * frame_size:(i + 1) * frame_size])
        frame = frame.crop((0, 0, width, round(height * .79)))
        second = i / FPS
        if previous is not None and 1.2 <= second <= source["seconds"] - 1.2:
            changes = ImageChops.difference(frame, previous).histogram()
            score = sum(changes[22:]) / (frame.width * frame.height)
            if score >= .036:
                candidates.append((score, second))
        previous = frame

    cuts = [0, source["seconds"]]
    for _, second in sorted(candidates, reverse=True):
        if all(abs(second - cut) >= 1.75 for cut in cuts):
            cuts.append(second)
            if len(cuts) >= MAX_SCENES + 1:
                break
    return sorted(cuts)


def frame_design(source, ratio, start, end):
    from PIL import Image

    canvas = {"bg": "#000000", "fit": "contain"}
    try:
        frame = video_import.sample_frame(source, start + (end - start) * FRAME_SAMPLE, ratio, canvas,
                                          full_resolution=True)
    except ValueError:
        frame = video_import.sample_frame(source, (start + end) / 2, ratio, canvas, full_resolution=True)
    # Both the vision request and the crops use exactly the same frame and projection.
    with Image.open(BytesIO(frame)) as preview:
        preview.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        output = BytesIO()
        preview.convert("RGB").save(output, format="JPEG", quality=91)
    design = providers.recreate_frame(output.getvalue(), ratio)
    earlier = None
    for layer in design.get("layers", []):
        if (isinstance(layer, dict) and layer.get("type") == "image" and
                isinstance(layer.get("w"), (int, float)) and isinstance(layer.get("h"), (int, float)) and
                layer["w"] >= 500 and layer["h"] >= 260):
            try:
                earlier = video_import.sample_frame(source, start + (end - start) * .07, ratio, canvas,
                                                   full_resolution=True)
            except ValueError:
                pass
            break
    return frame, design, earlier


def has_color(value):
    return isinstance(value, str) and re.fullmatch(r"#[\da-fA-F]{6}", value)


def sampled_background(frame, suggestion=None):
    width, height = frame.size
    points = ((.02,.03),(.5,.03),(.98,.03),(.02,.5),(.98,.5),(.02,.88),(.98,.88))
    samples = [frame.getpixel((min(width-1,round(x*width)),min(height-1,round(y*height))))[:3]
               for x, y in points]
    color, count = Counter(samples).most_common(1)[0]
    if count >= 4 or not has_color(suggestion):
        return "#{:02X}{:02X}{:02X}".format(*color)
    return suggestion


def caption_label(layer):
    label = layer.get("name", "")
    return layer.get("visual_role") in ("caption", "spoken_caption") or bool(re.search(
        r"口播字幕|底部字幕|旁白字幕|对白字幕|字幕行|^字幕$|(?:^|[^a-z])captions?(?:[^a-z]|$)", label, re.I))


def watermark_label(layer):
    name = layer.get("name", "")
    if re.search(r"logo|徽标|商标|角标", name, re.I):
        return False
    return (layer.get("visual_role") == "background_watermark" or layer.get("template_field") == "watermark"
            or bool(re.search(r"背景.{0,8}(?:大字|装饰字|水印)|(?:大字|装饰字).{0,8}水印|全片水印|"
                              r"background[_ -]+(?:large[_ -]+(?:char|text)|watermark)", name, re.I)))


def transparent_watermark(picture, bg):
    """Extract a monochrome watermark against a solid background."""
    color = tuple(int(bg[i:i+2],16) for i in (1,3,5))
    level = sum(color)/3
    pixels = list(picture.getdata())
    contrasts = [sum(pixel)/3-level for pixel in pixels if max(pixel)-min(pixel) <= 12]
    if not contrasts:
        return None
    lighter = sum(value for value in contrasts if 4 < value <= 54) >= sum(-value for value in contrasts if -54 <= value < -4)
    distance = max(1,255-level if lighter else level)
    ink = 255 if lighter else 0
    rgba = []
    for pixel in pixels:
        delta = (sum(pixel)/3-level) * (1 if lighter else -1)
        alpha = round(255*delta/distance) if 4 <= delta <= 54 and max(pixel)-min(pixel) <= 12 else 0
        rgba.append((ink,ink,ink,min(255,alpha)))
    if sum(pixel[3] > 0 for pixel in rgba) < max(8, len(rgba)*.005):
        return None
    from PIL import Image
    cutout = Image.new("RGBA",picture.size)
    cutout.putdata(rgba)
    return cutout


def rectangle_edges(frame, bounds, *, ink=None):
    """Adjust a guessed rectangle using the visible color boundary around it."""
    from PIL import Image, ImageChops

    x0, y0, x1, y1 = bounds
    width, height = x1 - x0, y1 - y0
    if width < frame.width * (.03 if ink else .14) or height < frame.height * (.02 if ink else .10):
        return bounds
    if ink:
        shade = tuple(int(ink[i:i + 2], 16) for i in (1, 3, 5))
    else:
        shade = frame.getpixel((frame.width // 80, frame.height // 80))
        opposite = frame.getpixel((frame.width - 1 - frame.width // 80, frame.height // 80))
        if max(abs(a - b) for a, b in zip(shade, opposite)) > 12:
            return bounds

    mx, my = round(width * (.20 if ink else .67)), round(height * .23)
    left, top = max(0, x0 - mx), max(0, y0 - my)
    right, bottom = min(frame.width, x1 + mx), min(frame.height, y1 + my)
    region = frame.crop((left, top, right, bottom))
    diff = ImageChops.difference(region, Image.new("RGB", region.size, shade))
    red, green, blue = diff.split()
    distance = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    mask = distance.point([255] * 13 + [0] * 243 if ink else [0] * 12 + [255] * 244)

    def span(center, low, high, supports):
        if not supports(center):
            return center, center
        start = stop = center
        while start > low and supports(start - 1):
            start -= 1
        while stop + 1 < high and supports(stop + 1):
            stop += 1
        return start, stop + 1

    xl, xr = x0 - left + width // 4, x1 - left - width // 4
    yt, yb = span((y0 + y1) // 2 - top, 0, mask.height,
                  lambda y: mask.crop((xl, y, xr, y + 1)).histogram()[255] >= .76 * (xr - xl))
    if yb - yt < height * .76:
        return bounds
    y_mid_start, y_mid_end = yt + (yb - yt) // 8, yb - (yb - yt) // 8
    xa, xb = span((x0 + x1) // 2 - left, 0, mask.width, lambda x:
                  mask.crop((x, y_mid_start, x + 1, y_mid_end)).histogram()[255] >= .65 * (y_mid_end - y_mid_start))
    if xb - xa < width * .78 or (xb - xa) * (yb - yt) > frame.width * frame.height * .83:
        return bounds
    # A contour cut off by the search area does not provide a measured edge.
    if (xa == 0 < left or xb == mask.width and right < frame.width or
            yt == 0 < top or yb == mask.height and bottom < frame.height):
        return bounds
    return left + xa, top + yt, left + xb, top + yb


def pixel_bounds(frame, position):
    x, y, width, height = position
    sx, sy = frame.width / 1920, frame.height / 1080
    return round(x * sx), round(y * sy), round((x + width) * sx), round((y + height) * sy)


def layer_position(frame, bounds):
    left, top, right, bottom = bounds
    sx, sy = 1920 / frame.width, 1080 / frame.height
    return left * sx, top * sy, (right - left) * sx, (bottom - top) * sy


def triangle_from_frame(frame, position, color):
    """Measure the edges of a solid upright triangle near the recognized shape."""
    x,y,w,h = position
    sx,sy = frame.width/1920,frame.height/1080
    if min(w*sx,h*sy)<38:
        return None
    ink = tuple(int(color[i:i+2],16) for i in (1,3,5))
    if max(ink)-min(ink)<60:
        return None
    left,top = max(0,round((x-w*.20)*sx)),max(0,round((y-h*.20)*sy))
    right,bottom = min(frame.width,round((x+w*1.20)*sx)),min(frame.height,round((y+h*1.20)*sy))
    if right-left<38 or bottom-top<38:
        return None
    swatch = frame.crop((left,top,right,bottom))
    rows, colors = {}, Counter()
    for j in range(swatch.height):
        line = [(i,rgb) for i,rgb in enumerate(swatch.crop((0,j,swatch.width,j+1)).getdata())
                if max(rgb)-min(rgb)>=52 and max(abs(a-b) for a,b in zip(rgb,ink))<=49]
        if len(line)>=3:
            rows[j] = line[0][0],line[-1][0]+1
            colors.update(rgb for _,rgb in line)
    if not rows:
        return None
    first,last = min(rows),max(rows)
    if last-first<38 or len(rows)<(last-first)*.78:
        return None
    low,high = rows[last]
    width = high-low
    if width<38:
        return None
    midpoint = (high+low)/2
    for portion in (.28,.53,.78):
        at = round(first+(last-first)*portion)
        nearby = [span for j,span in rows.items() if abs(j-at)<=3]
        if not nearby:
            return None
        left_edge,right_edge = map(median,zip(*nearby))
        if abs((right_edge-left_edge)/width-portion)>.16 or abs((left_edge+right_edge)/2-midpoint)>width*.10:
            return None
    return {"shape":"triangle","x":(left+low)/sx,"y":(top+first)/sy,
            "w":width/sx,"h":(last-first+1)/sy,"color":chapter_navigation.color_hex(colors.most_common(1)[0][0])}


def corner_logo_edges(frame, bounds):
    from PIL import Image, ImageChops

    x0,y0,x1,y1 = bounds
    w,h = x1-x0,y1-y0
    if y0>frame.height*.16 or x0<frame.width*.60 or w>frame.width*.16 or h>frame.height*.15:
        return bounds
    left,top = max(0,x0-w),max(0,y0-h)
    right,bottom = min(frame.width,x1+w),min(frame.height,y1+h)
    region = frame.crop((left,top,right,bottom))
    background = [region.getpixel(point) for point in (
        (0,0),(region.width-1,0),(0,region.height-1),(region.width-1,region.height-1))]
    shade = background[0]
    if any(max(abs(a-b) for a,b in zip(shade,rgb))>14 for rgb in background):
        return bounds
    diff = ImageChops.difference(region,Image.new("RGB",region.size,shade))
    red,green,blue = diff.split()
    mask = ImageChops.lighter(ImageChops.lighter(red,green),blue).point([0]*24+[255]*232)
    area = mask.getbbox()
    if not area or mask.histogram()[255]<20:
        return bounds
    x,y,r,b = area
    if x<1 or y<1 or r>=region.width or b>=region.height or r-x>w*2 or b-y>h*2:
        return bounds
    return left+x-1,top+y-1,left+r+1,top+b+1


def add_crop(frame, position, name, assets, earlier=None, *, watermark_bg=None):
    from PIL import ImageChops

    _, _, width, height = position
    if width * height > .89 * 1920 * 1080:
        return None
    bounds = pixel_bounds(frame, position)
    if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
        return None
    if watermark_bg:
        fitted = bounds
    elif re.search(r"logo|徽标|品牌标识|角标",name,re.I):
        fitted = corner_logo_edges(frame,bounds)
    else:
        fitted = rectangle_edges(frame,bounds)
    picture = frame.crop(fitted)
    if watermark_bg:
        picture = transparent_watermark(picture, watermark_bg)
        if picture is None:
            return None
    elif earlier is not None and earlier.size == frame.size and width >= 500 and height >= 260:
        candidate = earlier.crop(fitted)
        diff = ImageChops.difference(picture, candidate).convert("L").histogram()
        if sum(diff[:19]) >= picture.width * picture.height * .93:
            picture = candidate
    output = BytesIO()
    picture.save(output, format="PNG")
    item = m.register_asset(name + ".png", output.getvalue(), "视频复刻图形")
    assets.append(item["id"])
    if fitted != bounds:
        position = layer_position(frame, fitted)
    return item["id"], position


def scene_from_frame(data, seconds, assets):
    from PIL import Image

    raw, design, earlier = data
    with Image.open(BytesIO(raw)) as picture:
        frame = picture.convert("RGB")
    if earlier:
        with Image.open(BytesIO(earlier)) as picture:
            earlier = picture.convert("RGB")
    bg = sampled_background(frame, design.get("bg"))
    layout = frame
    if max(frame.size) > 1280:
        layout = frame.resize(tuple(round(value * 1280 / max(frame.size)) for value in frame.size),
                              Image.Resampling.LANCZOS)
    layers = []
    for item in m.entries(design.get("layers", []), 60):
        if not isinstance(item, dict) or item.get("type") not in {"text", "shape", "image"}:
            continue
        kind = item["type"]
        try:
            x = m.number(item["x"], 0, 1916)
            y = m.number(item["y"], 0, 1076)
            w = m.number(item["w"], 4, 1920 - x)
            h = m.number(item["h"], 4, 1080 - y)
            name = m.string(item.get("name", "复刻元素"), 90)
            layer = {"type": kind, "name": name, "x": x, "y": y, "w": w, "h": h,
                     "color": item["color"] if has_color(item.get("color")) else "#283a32", "motion": "none"}
            if caption_label(item):
                layer["visual_role"] = "caption"
                if kind == "image":
                    continue
            if item.get("visual_role") == "chapter_navigation":
                layer["visual_role"] = "chapter_navigation"
            watermark = watermark_label(item)
            if watermark:
                if kind == "shape":
                    continue
                layer.update(watermark=True, visual_role="background_watermark")
            if kind == "image":
                crop = add_crop(frame, (x, y, w, h), name, assets, earlier, watermark_bg=bg if watermark else None)
                if not crop:
                    continue
                asset, (left, top, width, height) = crop
                layer.update(asset=asset, x=left, y=top, w=width, h=height)
            elif kind == "text":
                text = m.string(item.get("text", ""), 1500).strip()
                if not text:
                    continue
                size = m.number(item.get("size", h * .7), 8, 900 if watermark else 170)
                layer.update(text=text, size=size, align=item.get("align"),
                             weight=m.number(item.get("weight", 600), 100, 900),
                             template_field=item.get("template_field"), h=min(1080 - y, max(h + 12, size * 1.3)))
                if watermark:
                    layer.update(template_field="watermark", font="serif", align="center",
                                 opacity=m.number(item.get("opacity", .06), 0, 1))
            else:
                layer["radius"] = m.number(item.get("radius", 0), 0, 1080)
                triangle = triangle_from_frame(layout, (x,y,w,h), layer["color"])
                if triangle or item.get("shape") == "triangle":
                    layer.update(triangle or {"shape":"triangle"})
                elif item.get("shape") in (None, "rect", "pill"):
                    bounds = pixel_bounds(layout, (x, y, w, h))
                    fitted = rectangle_edges(layout, bounds, ink=layer["color"])
                    if fitted != bounds:
                        layer.update(zip(("x", "y", "w", "h"), layer_position(layout, fitted)))
        except (KeyError, ValueError, TypeError):
            continue
        layers.append(layer)
    if not layers:
        raise ValueError("视觉模型没有识别出可编辑的画面元素")
    shot = {"name": m.string(design.get("name") or "复刻镜头"), "duration": round(seconds, 3), "bg": bg, "layers": layers}
    if isinstance(design.get("navigation"), list):
        shot["_navigation"] = design["navigation"]
    if isinstance(caption := design.get("caption"), dict) and str(caption.get("text", "")).strip():
        try:
            shot["_caption_style"] = m.normalize_caption_style({"top":caption["y"], "size":caption["size"],
                                                               "weight":600, "color":caption.get("color", "#FFFFFF")})
        except (KeyError, TypeError, ValueError):
            pass
    return shot


def time_triangles(shot, source, ratio, start):
    from PIL import Image

    if not source.get("path"):
        return
    for triangle in (layer for layer in shot["layers"] if layer.get("shape")=="triangle"):
        x,y,w,h = (triangle[key] for key in ("x","y","w","h"))
        ink = tuple(int(triangle["color"][i:i+2],16) for i in (1,3,5))

        def visible(local):
            raw = video_import.sample_frame(source,start+local,ratio,{"bg":"#000000","fit":"contain"})
            with Image.open(BytesIO(raw)) as frame:
                left,top,right,bottom = (round(value*fraction) for value,fraction in zip(
                    (x+w*.22,y+h*.74,x+w*.78,y+h*.94),(frame.width/1920,frame.height/1080)*2))
                sample = frame.convert("RGB").crop((left,top,right,bottom))
                matching = sum(max(abs(a-b) for a,b in zip(rgb,ink))<=43 for rgb in sample.getdata())
                return matching>sample.width*sample.height*.44

        lo,hi = 0,shot["duration"]*FRAME_SAMPLE
        try:
            if visible(lo) or not visible(hi):
                continue
            while hi-lo>.16:
                mid = (lo+hi)/2
                if visible(mid):
                    hi = mid
                else:
                    lo = mid
        except ValueError:
            continue
        appearance = max(0,round(hi-.11,3))
        for layer in shot["layers"]:
            is_detail = (layer["type"]=="text" or layer.get("h",999)<15) and not (
                watermark_label(layer) or chapter_navigation.navigation_layer(layer))
            if layer is triangle or is_detail and x-8<=layer["x"]<=x+w and y<=layer["y"]<y+h:
                if not layer.get("start"):
                    layer.update(start=appearance,motion="fade")


def timed_captions(audio, supplied, source=None):
    rows = supplied if supplied is not None else video_import.embedded_captions(source) if source else None
    note = ""
    if rows is None and audio:
        track = m.find_asset(audio[0]["asset"])
        if providers.capabilities()["asr"]:
            try:
                rows = compact_recognition(providers.transcribe(track["path"], seconds=track["seconds"]), track)
            except ValueError as exc:
                note = "已保留原声音轨，字幕识别需要复核。" + str(exc)
        else:
            note = "已保留原声音轨，可配置语音识别或导入 SRT 添加字幕。"
    return rows or [], note


def refine_numbered_list(layers, captions, window):
    texts = [layer for layer in layers if layer["type"]=="text" and 150<=layer["y"]<850]
    pairs = {}
    for marker in texts:
        matched = re.fullmatch(r"0([1-9])\s*[.．、]?", marker.get("text","").strip())
        if not matched or marker.get("w",0)>210:
            continue
        ordinal = int(matched[1])
        prefix = re.compile(rf"^\s*0{ordinal}(?!\d)\s*[.．、:：)）]?\s*")
        h = marker["h"]
        candidates = [body for body in texts if body is not marker and "x" in body and len(body.get("text",""))>=5
                      and abs(body["y"]-marker["y"])<=h*.45
                      and marker["x"]-20 <= body["x"] <= marker["x"]+max(180,marker["w"]+60)
                      and (prefix.match(body["text"]) or body["x"]>marker["x"])]
        if not candidates:
            continue
        body = min(candidates,key=lambda row:(not bool(prefix.match(row["text"])),abs(row["y"]-marker["y"]),row["x"]))
        clean = prefix.sub("",body["text"],count=1)
        if clean != body["text"]:
            edge = marker["x"] + min(marker["w"],1.75*marker.get("size",h*.7))
            delta = max(0,edge-body["x"])
            body.update(text=clean,x=body["x"]+delta,w=max(4,body["w"]-delta))
        pairs[ordinal] = marker,body
    if len(pairs)<2 or not window:
        return
    start,end = window
    for cue in captions:
        if not start <= cue["start"] < end:
            continue
        lead = re.match(r"^\s*第[\s]*([一二三四五六七八九1-9])(?:[点步条项]?)(?:\s|[，、。:：])",cue["text"])
        if not lead:
            continue
        ordinal = int(lead[1]) if lead[1].isdigit() else "一二三四五六七八九".index(lead[1])+1
        for layer in pairs.pop(ordinal,()):
            if not layer.get("start") and not layer.get("keys"):
                layer.update(start=round(cue["start"]-start,3),motion="fade")


def refine_reference_scene(shot, captions, sample, *, window=None):
    def plain(text):
        return re.sub(r"[^\w]+", "", text).casefold()

    a, b = window if window is not None else (sample-2, sample+2)
    spoken = [plain(cue["text"]) for cue in captions if cue["start"] < b+.4 and cue["end"] > a-.4]
    stitched = ["".join(spoken[i:i+count]) for count in (2,3,4) for i in range(len(spoken)-count+1)]
    layers = []
    for layer in shot["layers"]:
        if caption_label(layer) or layer["type"]=="shape" and watermark_label(layer):
            continue
        if (layer["type"] == "text" and layer["y"] >= 740 and not layer.get("template_field")
                and not re.search(r"页脚|导航|章节|footer|标签", layer["name"], re.I)):
            text = plain(layer["text"])
            if len(text) >= 10 and any(text in cue or SequenceMatcher(None, text, cue, autojunk=False).ratio() >= .77
                                       for cue in [*spoken, *stitched]):
                continue
        if layer["type"] == "shape" and "箭头" in layer["name"]:
            label = layer["name"]
            direction = next((symbol for wording, symbol in (("向左", "←"), ("向上", "↑"), ("向下", "↓"))
                              if wording in label), "→")
            layer = {**layer, "type": "text", "text": direction, "size": max(8, layer["h"] * .8),
                     "align": "center", "weight": 700}
        layers.append(dict(layer))
    refine_numbered_list(layers,captions,window)
    return {**shot, "layers": layers}


def consistent_watermark(scenes, suggested=None):
    candidates = [layer for shot in scenes for layer in shot["layers"] if watermark_label(layer)]
    words = [layer for layer in candidates if layer["type"]=="text" and layer.get("text","").strip()]
    if not candidates and not suggested:
        return scenes
    glyph = suggested
    if glyph is None and words:
        texts = Counter(layer["text"].strip() for layer in words)
        text, count = texts.most_common(1)[0]
        if len(texts) > 1 and count * 2 <= len(words):
            return scenes
        matching = [layer for layer in words if layer["text"].strip() == text]
        glyph = {key: round(median(layer[key] for layer in matching),3) for key in ("x","y","w","h","size")}
        is_large = len(text) <= 3 and glyph["h"] >= 260
        if is_large and glyph["size"] < glyph["h"] * .47:
            glyph["size"] = min(glyph["h"]*.88,glyph["w"]*.94/max(1,len(text)))
        declared = [layer["opacity"] for layer in matching if .005 <= layer.get("opacity",1) <= .4]
        red, green, blue = (int(scenes[0]["bg"][i:i+2],16) for i in (1,3,5))
        glyph.update(type="text", text=text, template_field="watermark", align="center", font="serif" if is_large else "sans",
                     color="#FFFFFF" if red+green+blue<384 else "#000000", weight=400,
                     opacity=median(declared) if declared else .06 if is_large else .25)
    if glyph is None:
        glyph = next((layer for layer in candidates if layer["type"]=="image" and layer.get("watermark")),None)
    if glyph is None:
        return scenes
    fields = {key:value for key,value in glyph.items() if key in
              {"asset","fit","type","text","x","y","w","h","size","opacity","weight","color","align","font","template_field"}}
    title = ("全片水印 · " + str(glyph.get("text","")).strip())[:100].rstrip(" ·")
    output = []
    for shot in scenes:
        if shot.get("recreation_pending"):
            output.append(shot)
            continue
        layers = [layer for layer in shot["layers"] if not watermark_label(layer)]
        backdrop = next((i for i,layer in enumerate(layers) if not (
            layer["type"]=="shape" and layer.get("x",0)<=0 and layer.get("y",0)<=0
            and layer.get("w",0)>=1920 and layer.get("h",0)>=1080)),len(layers))
        old = next((layer for layer in shot["layers"] if layer.get("watermark") and layer["name"]==title),{})
        layers.insert(backdrop,{**fields,"id":old.get("id") or m.uid(),"name":title,"start":0,
                                "end":shot["duration"],"motion":"none","watermark":True})
        output.append({**shot,"layers":layers})
    return output


def refine_recreated_project(project, *, colors=None, watermark=None, caption_style=None, chapter_track=None):
    scenes = []
    start = 0
    readings = []
    for i, shot in enumerate(project["scenes"]):
        end = round(start + shot["duration"],3)
        prepared = refine_reference_scene(shot,project["captions"],start+(end-start)*FRAME_SAMPLE,window=(start,end))
        if colors is not None:
            prepared["bg"] = colors[i]
        if observed := prepared.pop("_caption_style",None):
            readings.append(observed)
        scenes.append(prepared)
        start = end
    style = caption_style
    if readings and style is None:
        style = {key:median(value[key] for value in readings) for key in ("top","size","weight")}
        style["color"] = Counter(value["color"] for value in readings).most_common(1)[0][0]
    if style and project["captions"]:
        for scene in scenes:
            scene["caption_style"] = style
    prepared = {**project,"scenes":consistent_watermark(scenes,watermark)}
    return chapter_navigation.restore_chapter_strip(prepared,chapter_track)


def recreate(source, *, supplied_captions=None, on_progress=None):
    name = source["title"].rsplit(".", 1)[0]
    if restored := video_import.restore_export(source["sha256"], name):
        project, assets = restored
        return project, assets, "snapshot", []

    base, assets = video_import.video_timeline(source, name)
    ratio = base["ratio"]
    notes = []
    with ThreadPoolExecutor(max_workers=2) as analysis:
        speech = analysis.submit(copy_context().run, timed_captions, base["audio"], supplied_captions, source)
        chapters = analysis.submit(chapter_navigation.read_source_progress, source, ratio)
        cuts = find_cuts(source, ratio)
        windows = list(zip(cuts, cuts[1:]))
        scenes = [None] * len(windows)
        missed = {}
        with ThreadPoolExecutor(max_workers=min(3, len(windows))) as pictures:
            jobs = {pictures.submit(frame_design, source, ratio, a, b): i for i, (a, b) in enumerate(windows)}
            for done, job in enumerate(as_completed(jobs), 1):
                i = jobs.pop(job)
                start, end = windows[i]
                try:
                    scene = scene_from_frame(job.result(), end - start, assets)
                    time_triangles(scene, source, ratio, start)
                except ValueError as exc:
                    missed[i + 1] = str(exc)
                    scene = {**base["scenes"][0], "name": f"镜头 {i + 1} · 原画待识别", "offset": start,
                             "duration": end - start, "layers": [], "recreation_pending": True}
                scenes[i] = scene
                if on_progress:
                    on_progress(f"已处理 {done}/{len(windows)} 个镜头")
        captions, note = speech.result()
        if note:
            notes.append(note)
    if missed:
        numbers = "、".join(str(i) for i in sorted(missed))
        notes.append(f"第 {numbers} 镜暂未识别，已保留这些时段的原画和原声。{next(iter(missed.values()))}")
    base.update(name=(name + " · 可编辑副本")[:100], scenes=scenes, captions=captions, captions_locked=False)
    progress = chapters.result()
    prepared = refine_recreated_project(base, chapter_track=progress)
    if progress and not any(shot.get("chapter_timing") for shot in prepared["scenes"]):
        notes.append("已识别分段进度条，请核对复刻后的章节标签。")
    return m.normalize_project(prepared, m.asset_index()), list(dict.fromkeys(assets)), "recreated", notes

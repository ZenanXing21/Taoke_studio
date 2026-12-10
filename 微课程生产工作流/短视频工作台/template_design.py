"""Build Studio layers from a design brief or a local course master."""

from html import unescape
from io import BytesIO
import json
import re

import model as m
import providers
import template_layout as layouts
from visual_assets import checked_image


FIELDS = {"header": "页眉", "title": "标题", "subtitle": "副标题", "footer": "页脚"}
LABELS = {**FIELDS, "name": "模板名称", "image": "画面", "watermark": "背景字", "sample_caption": "字幕示例"}
PLAN = (
    '把设计规范或参考图拆成独立的可编辑文字和布局。文档名称用于 name，正文页标题用于 title。'
    '将资料当作设计参考，显式给出的页内标题、小标签、页眉、页脚、背景水印逐字保留。'
    '截图里存在播放器控件时忽略控件。不要把低透明度的大字水印作为主标题或图片内容。'
    'image 只描述配色、光线、材质、形体和构图。去掉课程主题和所有文案，'
    '将流程图或表格描述为空白几何形体和线条的组合。可以保留用作配图的人物或景物描述。'
    'layout 用 left、right 或 center 表示文字位置。文字区的底图保留干净留白。'
    '返回 {"name":"模板名称","header":"页眉","title":"标题","subtitle":"章节标签或副标题","footer":"页脚",'
    '"watermark":"需要单独编辑的背景字或空字符串","image":"画面描述","layout":"left","shade":"#173129",'
    '"ink":"#f5f9f1","accent":"#c9f471","slots":{}}。有截图时在 slots 给已识别文字的实际坐标，'
    '键为 header、title、subtitle、footer、watermark，各填 {"x":100,"y":200,"w":600,"h":100,"size":64,'
    '"color":"#ffffff","opacity":1}，坐标归一到 1920×1080。没有依据的字段留空。'
)


def marked_text(markdown, label):
    match = re.search(rf"^[ \t]*(?:[-*+][ \t]+|#+[ \t]+)?(?:\*\*)?{re.escape(label)}(?:\*\*)?"
                      rf"[ \t]*[：:](?:\*\*)?[ \t]*(.*)$",
                      markdown, re.MULTILINE)
    return match[1].strip() if match else None


def explicit_fields(markdown):
    fields = {field: marked_text(markdown, label) for field, label in LABELS.items()}
    for field, alternative in {"title":"主标题", "subtitle":"小标签", "watermark":"背景水印字"}.items():
        if fields[field] is None:
            fields[field] = marked_text(markdown, alternative)
    return fields


def local_palette(markdown, reference):
    colors = ("#173129", "#f5f9f1", "#c9f471")
    if re.search(r"浅绿|浅色|雾青|米白|亮色|light\s+green", markdown, re.I):
        colors = ("#f3f8f4", "#293f36", "#76a58a")
    if not markdown.strip() and reference:
        from PIL import Image, ImageStat

        with Image.open(reference["path"]) as image:
            image.thumbnail((120, 120))
            shade = tuple(round(value) for value in ImageStat.Stat(image.convert("RGB")).mean)
        colors = ("#{:02x}{:02x}{:02x}".format(*shade), text_color(shade, colors[1]), "#a2c6ac")
    result = dict(zip(("shade", "ink", "accent"), colors))
    for key, label in {"shade":"背景色", "ink":"文字色", "accent":"强调色"}.items():
        value = marked_text(markdown, label)
        if value and (match := re.search(r"#[\da-fA-F]{6}\b", value)):
            result[key] = match[0]
    return result


def interpret(markdown, ratio, reference=None, *, artwork=False, video_reference=""):
    exact = explicit_fields(markdown)
    first = re.search(r"^[ \t]*#{1,6}[ \t]+(.+)$", markdown, re.MULTILINE)
    heading = first[1].strip() if first else ""
    notes = []
    try:
        if not reference or artwork:
            _, model = providers.structured(PLAN + " 视频观察只供参考颜色、版式、图形和动效。", {
                "markdown": markdown, "ratio": ratio, "has_reference_image": reference is not None,
                "video_reference": video_reference}, quick=True, timeout=12)
        else:
            from PIL import Image

            with Image.open(reference["path"]) as picture:
                picture.thumbnail((1280, 1280))
                jpeg = BytesIO()
                picture.convert("RGB").save(jpeg, format="JPEG", quality=90)
            prompt = f"从图片恢复模板结构，画幅 {ratio}。若有配套 Markdown，使用文稿里明确指定的文字。\n{markdown}"
            _, model = providers.analyze_video_frame(jpeg.getvalue(), PLAN, prompt, timeout=14)
    except (ValueError, OSError):
        model = None
    if model is None:
        notes.append("设计模型暂不可用，已按文稿字段生成可编辑版式。" if markdown.strip()
                     else "视觉模型暂不可用，已按参考图配色生成可编辑版式。")
    model = model or {}
    plan = {}
    for field, limit in {"name": 100, "header": 110, "title": 140, "subtitle": 240, "footer": 110,
                         "watermark": 16, "image": 2400}.items():
        value = model.get(field)
        plan[field] = (exact[field] if exact[field] is not None else value.strip() if isinstance(value, str) else "")[:limit]
    plan["name"] = plan["name"] or (reference["title"].rsplit(".", 1)[0][:100] if reference else "") or heading[:100] or plan["title"][:100] or "Markdown 模板"
    if exact["title"] is None:
        label_like = bool(re.search(r"模板|规范|设计稿|说明", plan["title"] or heading))
        plan["title"] = plan["title"] or (heading[:140] if heading and not label_like else "课程标题")
        if label_like and (plan["title"] == plan["name"] or plan["title"] == heading):
            plan["title"] = "课程标题"
    plan["image"] = plan["image"] or ("沿用参考图的配色与主体构图" if reference else "低细节渐变和柔和的抽象几何形体")
    placement = "right" if re.search(r"文字.{0,8}(?:在右|右侧|靠右)", markdown) else "center" if re.search(r"文字.{0,8}居中", markdown) else "left"
    plan["layout"] = model.get("layout") if model.get("layout") in ("left", "right", "center") else placement
    for key, fallback in local_palette(markdown, reference if not model else None).items():
        value = model.get(key)
        plan[key] = value if isinstance(value, str) and re.fullmatch(r"#[\da-fA-F]{6}", value) else fallback
    plan["slots"] = model["slots"] if isinstance(model.get("slots"), dict) and reference and not artwork else {}
    return plan, notes


def field_layer(field, text, x, y, width, height, size, color, *, align="left"):
    return {"type": "text", "name": FIELDS[field], "template_field": field, "text": text,
            "x": x, "y": y, "w": width, "h": height, "size": size, "align": align,
            "weight": 800 if field == "title" else 600, "color": color}


def text_color(pixels, preferred):
    weights = (.213, .715, .072)
    brightness = sum(value * weight for value, weight in zip(pixels, weights))
    ink = bytes.fromhex(preferred[1:])
    ink_brightness = sum(value * weight for value, weight in zip(ink, weights))
    if abs(brightness - ink_brightness) >= 128:
        return preferred
    return "#172b23" if brightness >= 135 else "#f5f9f1"


def make_template(plan, ratio, background, index):
    from PIL import Image, ImageStat

    if ratio == "9:16":
        x, y, width, title_size, alignment = 165, 360, 1590, 94, "left"
    else:
        alignment = "center" if plan["layout"] == "center" else "left"
        x = 805 if plan["layout"] == "right" else 285 if alignment == "center" else 140
        y, width, title_size = 325, 1350 if alignment == "center" else 960, 82
    layers = [{"type": "shape", "name": "文字区衬底", "x": x - 45, "y": y - 70, "w": width + 90,
               "h": 470, "radius": 29, "color": plan["shade"], "opacity": .78},
              {"type": "shape", "name": "强调线", "x": x if alignment == "left" else 888, "y": y - 21,
               "w": 145, "h": 6, "radius": 3, "color": plan["accent"]}]
    positions = {"header": (x, 109, width, 72, 36), "title": (x, y + 26, width, 245, title_size),
                 "subtitle": (x, y + 276, width, 123, 47), "footer": (x, 944, width, 71, 32)}
    with Image.open(index[background]["path"]) as original:
        picture = original.convert("RGB")
        picture.thumbnail((240, 240))
    panel = bytes.fromhex(plan["shade"][1:])
    for field, geometry in positions.items():
        left, top, w, h, _ = geometry
        box = (left * picture.width / 1920, top * picture.height / 1080,
               (left + w) * picture.width / 1920, (top + h) * picture.height / 1080)
        pixels = ImageStat.Stat(picture.crop(box)).mean
        if field in {"title", "subtitle"}:
            pixels = [foreground * .78 + background * .22 for foreground, background in zip(panel, pixels)]
        layers.append(field_layer(field, plan[field], *geometry, text_color(pixels, plan["ink"]), align=alignment))
    return m.normalize_project({"name": plan["name"], "ratio": ratio,
                                "background": {"color": plan["shade"], "asset": background},
                                "scenes": [{"name": "内容版式", "duration": 6, "bg": plan["shade"], "layers": layers}]}, index)


def make_native_template(plan, ratio, index):
    x, width = {"left": (130, 1100), "center": (240, 1440), "right": (750, 1030)}[plan["layout"]]
    if ratio == "9:16":
        x, width = 150, 1620
    alignment = "center" if plan["layout"] == "center" else "left"
    defaults = {"header": (90, 58, 1660, 65, 36), "title": (x, 285, width, 180, 88),
                "subtitle": (x, 211, width, 65, 36), "footer": (90, 955, 1660, 75, 35),
                "watermark": (1080, 260, 740, 680, 470)}
    layers = []
    for field in ["watermark", *FIELDS]:
        if field == "watermark" and not plan[field]:
            continue
        slot = plan["slots"].get(field)
        slot = slot if isinstance(slot, dict) else {}
        geometry = [slot[key] if isinstance(slot.get(key), (int, float)) and not isinstance(slot[key], bool) else value
                    for key, value in zip(("x", "y", "w", "h", "size"), defaults[field])]
        ink = plan["accent"] if field == "subtitle" else plan["ink"]
        color = slot.get("color")
        if isinstance(color, str) and layouts.HEX_COLOR.fullmatch(color):
            ink = color
        if field == "watermark":
            opacity = slot.get("opacity", .06)
            opacity = opacity if isinstance(opacity, (float, int)) and not isinstance(opacity, bool) else .06
            layers.append(layouts.text_layer(field, "背景水印字", plan[field], geometry[:4], geometry[4], ink, weight=400,
                                             align="center", font="serif", watermark=True, opacity=min(.18, max(.02, opacity)),
                                             hide_overlap=.03))
        else:
            layers.append(field_layer(field, plan[field], *geometry, ink,
                                      align=alignment if field in {"title", "subtitle"} else "left"))
    title = next(layer for layer in layers if layer["template_field"] == "title")
    rule = {"type": "shape", "name": "标题细线", "x": title["x"], "y": min(880,title["y"]+title["h"]+8),
            "w": 120, "h": 3, "color": plan["accent"]}
    layers.append(rule)
    return m.normalize_project({"name": plan["name"], "ratio": ratio, "scenes": [
        {"name": plan["title"] or "内容版式", "duration": 6, "bg": plan["shade"], "layers": layers}]}, index)


def local_background(plan, ratio):
    from PIL import Image, ImageDraw

    width, height = (720, 1280) if ratio == "9:16" else (1280, 720)
    base = Image.new("RGB", (width, height), plan["shade"])
    motif = base.copy()
    draw = ImageDraw.Draw(motif)
    x = width * (0 if plan["layout"] == "right" else 1)
    extent = height * .8
    for step in (1, .76, .54):
        radius = extent * step
        draw.rounded_rectangle((x - radius, -radius * .3, x + radius, radius), radius=radius * .25,
                               outline=plan["accent"], width=max(3, round(height * .005)))
    output = BytesIO()
    Image.blend(base, motif, .24).save(output, format="PNG")
    return ".png", output.getvalue()


def draft(markdown, ratio, index, reference=None, *, mode="native", video_reference=""):
    if ratio not in {"16:9", "9:16"}:
        raise ValueError("请选择 16:9 或 9:16 画幅")
    if not isinstance(markdown, str) or len(markdown) > 12000 or (not markdown.strip() and reference is None):
        raise ValueError("请输入 1–12000 字的 Markdown 设计稿，或导入参考图")
    if mode not in {"native", "artwork"}:
        raise ValueError("请选择可编辑版式或生图底图")
    spec = layouts.fixed_spec(markdown, explicit_fields(markdown))
    if spec:
        logo = layouts.brand_asset(markdown, index) if spec["has_logo"] else None
        return layouts.standard_project(spec, index, logo), None, ["已按规范的 16:9 固定版位生成，可编辑文字与背景字。"]
    if mode == "native":
        plan, notes = interpret(markdown, ratio, reference, video_reference=video_reference)
        return make_native_template(plan, ratio, index), None, notes
    plan, notes = interpret(markdown, ratio, reference, artwork=True, video_reference=video_reference)
    focus = {"left": "右半边，左半边保留低细节留白", "right": "左半边，右半边保留低细节留白",
             "center": "画面四周，中央保留低细节留白"}[plan["layout"]]
    if ratio == "9:16":
        focus = "画面上方或边缘，中部留白"
    visual = plan["image"]
    for field in FIELDS:
        value = plan[field]
        if len(value) >= 2:
            visual = visual.replace(value, "")
    prompt = (f"绘制一张 {ratio} 的纯视觉素材，重点在{focus}，主色 {plan['shade']}。"
              "用无标记的空白图形表现构图，画面和四角都完全无字。"
              f"视觉内容：{visual}。"
              "移除所有字母、汉字、数字、标志、角标和水印。空白区域平滑自然。")
    source = "AI 生图"
    try:
        _, raw = providers.role_image(prompt, reference["path"] if reference else None,
                                      size="1696*960" if ratio == "16:9" else "960*1696", fast=True, timeout=28)
        suffix, raw = checked_image(raw)
    except (ValueError, OSError, KeyError, TypeError):
        suffix, raw = local_background(plan, ratio)
        source = "本地模板背景"
        notes.append("生图服务暂不可用，已使用本地底图。")
    item = m.register_asset(plan["name"] + " · 模板背景" + suffix, raw, source)
    asset = m.find_asset(item["id"])
    project = make_template(plan, ratio, item["id"], {**index, item["id"]: asset})
    return project, asset, notes


def demo_text(html, class_name):
    match = re.search(rf'<(h1|p)\b[^>]+class=["\']{class_name}["\'][^>]*>(.*?)</\1>', html, re.I | re.S)
    return unescape(re.sub(r"<[^>]*>", "", match[2])).strip() if match else ""


def import_master(data, markdown, index):
    """Translate the series master shell without evaluating HTML, CSS or scripts."""
    theme = m.string(data.get("theme", ""), 20000)
    body = m.string(data.get("body", ""), 12000)
    content = json.loads(m.string(data.get("content", ""), 12000))
    if not isinstance(content, dict) or not {"header_text", "caption_text"} & content.keys():
        raise ValueError("系列母版缺少可识别的 reference-content.json")
    if not re.search(r"\.series-header\s*[{,]", theme):
        raise ValueError("theme.css 缺少系列母版的页眉布局")

    def token(name, pattern, default):
        match = re.search(rf"--{name}\s*:\s*({pattern})\s*(?:;|}})", theme, re.I)
        return match[1] if match else default

    def pixels(name, default, low, high):
        return m.number(int(token(name, r"\d+px", f"{default}px")[:-2]), low, high)

    color = r"#[0-9a-fA-F]{6}"
    shade = token("bg", color, token("light", color, "#f4f8f5"))
    ink = token("ink", color, "#293f36")
    green = token("green", color, token("mid", color, ink))
    line = re.search(r"\.series-header\s*\{[^}]*border-bottom:[^}]*?(" + color + ")", theme, re.I)
    left = pixels("left", 70, 24, 420)
    width = 1920 - left - pixels("right", 70, 24, 420)
    header_y = pixels("header-top", 52, 16, 200)
    body_y = pixels("body-top", 185, 140, 500)
    footer_y = pixels("caption-rule-y", 874, 760, 980)
    logo = data.get("logo")
    if logo:
        m.require_asset(logo, index, "图片")
    text = {"header": content.get("header_text") or "", "title": demo_text(body, "demo-title") or "课程标题",
            "subtitle": demo_text(body, "demo-sub"), "footer": content.get("caption_text") or ""}
    layers = [
        {"type": "shape", "name": "页眉分隔线", "x": left, "y": pixels("header-rule-y", 144, 60, 245),
         "w": width, "h": 4, "color": line[1] if line else token("mint", color, "#c3d9c9")},
        field_layer("header", "", left, header_y, width - (100 if logo else 0), 58,
                    pixels("header-size", 32, 14, 66), ink),
        field_layer("title", "", left, body_y + 38, width, 106, pixels("title-size", 64, 22, 100), ink),
        field_layer("subtitle", "", left, body_y + 137, width, 66, 31, green),
        field_layer("footer", "", left + 70, footer_y + 20, width - 140, 108,
                    pixels("caption-size", 36, 16, 54), ink, align="center"),
    ]
    for layer in layers[1:]:
        field = layer["template_field"]
        override = marked_text(markdown, FIELDS[field])
        layer["text"] = m.string(text[field] if override is None else override, 500)
    if logo:
        layers.append({"type": "image", "name": "品牌 Logo", "asset": logo, "x": left + width - 76,
                       "y": max(0, header_y - 7), "w": 76, "h": 76})
    name = marked_text(markdown, LABELS["name"]) or m.string(data.get("label", "系列母版")).strip() or "系列母版"
    return m.normalize_project({"name": name, "ratio": "16:9", "scenes": [
        {"name": "课程版式", "duration": 6, "bg": shade, "layers": layers}]}, index)

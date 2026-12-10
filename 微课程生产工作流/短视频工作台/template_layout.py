"""Compile editable layout layers from a visual standard, without rasterizing the page."""

import re

import model as m


BRAND_LOGO = "VIS-5c78651666eb"
HEX_COLOR = re.compile(r"#[\da-fA-F]{6}\b")
QUOTED_TEXT = re.compile(r"`([^`\n]+)`")


def quoted(text):
    match = QUOTED_TEXT.search(text)
    return match[1] if match else ""


def hex_in(text, default):
    match = HEX_COLOR.search(text)
    return match[0] if match else default


def table_rows(markdown):
    rows = {}
    for line in markdown.splitlines():
        if line.lstrip().startswith("|"):
            key, _, value = line.strip().strip("|").partition("|")
            rows.setdefault(key.strip().replace("**", ""), value.strip())
    return rows


def series_from(markdown):
    scope = re.search(r"^适用范围[：:]([^\n]+)", markdown, re.M)
    group = re.search(r"[（(]\s*([^\W\d_](?:\s*/\s*[^\W\d_]){1,11})", scope[1]) if scope else None
    keys = [word.strip() for word in group[1].split("/")] if group else []
    if not 2 <= len(keys) <= 12 or len(set(keys)) != len(keys):
        return []
    titles = {}
    for title in QUOTED_TEXT.findall(markdown):
        item = re.fullmatch(r"([^\W\d_])[-－](.+?)\.pptx", title, re.I)
        if item:
            label = re.sub(r"-[A-Z]$", "", item[2]).strip()
            titles[item[1]] = re.split(r"与|暨", label, maxsplit=1)[0] if len(label) > 8 else label
    return [(key, (key + " " + titles[key]) if key in titles else key) for key in keys]


def fixed_spec(markdown, exact):
    rows = table_rows(markdown)
    title_row = rows.get("大标题页 小标签 / 主标题", "")
    header_row = rows.get("页眉", "")
    canvas = rows.get("画布", "")
    if not (title_row and header_row and re.search(r"1920\s*[×xX*]\s*1080", canvas)):
        return None

    def pair(text, default):
        match = re.search(r"(\d+)\s*/\s*(\d+)", text)
        return (int(match[1]), int(match[2])) if match else default

    def pixel(text, default):
        match = re.search(r"(\d+)\s*px", text)
        return int(match[1]) if match else default

    heading = re.search(r"^#\s+([^\n]+)", markdown, re.M)
    name = exact.get("name") or (heading[1].split("·", 1)[0].strip() if heading else "课程") + "模板"
    sample_title = re.search(r"(?:页内标题示例|主标题示例)[：:]\s*`([^`]+)`", markdown)
    title = exact.get("title") or (sample_title[1] if sample_title else "课程标题")
    title_pos = pair(title_row, (210, 300))
    title_weight = re.search(r"px\s*/\s*(\d+)", title_row)
    range_size = re.search(r"(\d+)\s*[–—~-]\s*(\d+)\s*px", title_row)
    font = round((int(range_size[1]) + int(range_size[2])) / 2) if range_size else 92
    hr = re.search(r"线\s*(\d+)", title_row)
    watermark_row = rows.get("背景字", "")
    origin = re.search(r"[(（]\s*(\d+)\s*[,，]\s*(\d+)\s*[)）]", watermark_row)
    opacity = re.search(r"(\d+(?:\.\d+)?)%", watermark_row)
    overlap = re.search(r"重叠\s*>\s*(\d+(?:\.\d+)?)%", watermark_row)
    gap = re.search(r"安全边距\s*(\d+)", canvas)
    footer = rows.get("字幕 / 进度条", "")
    caption_size = re.search(r"(\d+)\s*px\s*/\s*(\d+)", rows.get("字幕", ""))
    caption_y, progress_h = pair(footer, (922, 72))
    nav_gap = re.search(r"段间\s*(\d+)px", markdown)
    header_y, logo_y = pair(rows.get("页眉 / logo", ""), (44, 38))
    header_style = re.search(r"(\d+)px\s*/\s*(\d+)", header_row)
    line_thickness = re.search(r"(\d+)px\s*绿线", rows.get("页内标题", ""))
    chapters = series_from(markdown)
    current = next((key for key, _ in chapters if title.startswith(key + " ·") or title.startswith(key + "·")), None)
    if current is None and chapters:
        current = chapters[0][0]
    sequence = "一二三四五六七八九十"
    ordinal = next((i for i, (key, _) in enumerate(chapters) if key == current), None)
    label = exact.get("subtitle")
    if label is None:
        series = re.sub(r"(微课程)?模板$", "", name)
        label = f"{series} · 第{sequence[ordinal]}字" if ordinal is not None and ordinal < len(sequence) else ""
    example = exact.get("sample_caption")
    if example is None and ordinal is not None and ordinal < len(sequence):
        example = f"{re.sub(r'(微课程)?模板$', '', name)}，第{sequence[ordinal]}个字是“{current}”"
    palette = {row.split(" ", 1)[0]: hex_in(row, "") for row in rows if HEX_COLOR.search(row)}
    chosen = exact.get("watermark")
    custom_watermark = isinstance(chosen, str) and len(chosen) <= 1
    return {
        "name": name, "header": exact.get("header") or quoted(header_row), "title": title, "subtitle": label,
        "margin": int(gap[1]) if gap else 90, "bg": hex_in(rows.get("基底", ""), "#2E2E2E"),
        "ink": palette.get("白", "#FFFFFF"), "accent": palette.get("橙", "#EA661B"), "line_color": palette.get("亮绿", "#2FA37E"),
        "header_y": header_y, "logo_y": logo_y, "header_color":hex_in(header_row, "#D9D9D9"),
        "header_size": int(header_style[1]) if header_style else 32, "header_weight": int(header_style[2]) if header_style else 600,
        "kicker_y": title_pos[0], "title_y": title_pos[1], "title_size": font, "title_weight": int(title_weight[1]) if title_weight else 700,
        "line_y": int(hr[1]) if hr else 460, "line_size": int(line_thickness[1]) if line_thickness else 3,
        "watermark": chosen if custom_watermark else current or "",
        "watermark_position": (int(origin[1]), int(origin[2])) if origin else (1500, 620),
        "watermark_size": pixel(watermark_row, 620), "watermark_opacity": float(opacity[1]) / 100 if opacity else .06,
        "watermark_overlap": float(overlap[1]) / 100 if overlap else .03, "has_watermark": bool(watermark_row),
        "has_logo": any(key.casefold() == "logo" for key in rows),
        "caption": {"top": caption_y, "size": int(caption_size[1]) if caption_size else 36,
                    "weight": int(caption_size[2]) if caption_size else 600, "color":palette.get("白", "#FFFFFF")},
        "sample_caption": example or "", "chapters": chapters, "progress_height": progress_h,
        "progress_gap": int(nav_gap[1]) if nav_gap else 24, "follow_title": not custom_watermark,
    }


def brand_asset(markdown, index):
    if "淘课" not in markdown or not re.search(r"logo", markdown, re.I):
        return None
    item = index.get(BRAND_LOGO) or m.find_asset(BRAND_LOGO)
    return item if item and item["source"] == "正式资产库" else None


def text_layer(role, name, text, geometry, size, color, *, weight=600, align="left", **details):
    x, y, w, h = geometry
    return {"type": "text", "name": name, "template_field": role, "text": text,
            "x": x, "y": y, "w": w, "h": h, "size": size, "color": color, "weight": weight, "align": align, **details}


def chapter_layers(spec):
    chapters = spec["chapters"]
    if not chapters:
        return []
    margin, gap = spec["margin"], spec["progress_gap"]
    w = (1920 - 2 * margin - gap * (len(chapters) - 1)) / len(chapters)
    y = 1080 - spec["progress_height"]
    result = []
    for i, (letter, label) in enumerate(chapters):
        x = margin + (w + gap) * i
        def element(part, name, top, height, color, opacity=1, **rest):
            return {"type": "shape", "name": f"{letter} {name}", "x": x, "y": top, "w": w, "h": height,
                    "radius": 5 if height >= 20 else 3, "color": color, "opacity": opacity,
                    "chapter": {"key": letter, "order": i, "part": part}, **rest}

        result.extend([element("highlight", "标签底", y, 38, spec["line_color"], .18),
                       element("label", "进度标签", y + 3, 34, "#8a8a8a", type="text", text=label,
                               size=26, align="center"),
                       element("rail", "进度线底", y + 55, 6, "#ffffff", .14),
                       element("fill", "进度填充", y + 55, 6, spec["line_color"])])
    return result


def standard_project(spec, index, logo):
    margin = spec["margin"]
    x = margin + 46
    w = min(1000, 1920 - x - margin) if spec["has_watermark"] else 1920 - x - margin
    layers = []
    if spec["has_watermark"]:
        center_x, center_y = spec["watermark_position"]
        size = spec["watermark_size"]
        width, height = size * 1.18, size * 1.22
        left, top = center_x - width / 2, center_y - height / 2
        opacity = spec["watermark_opacity"]
        watermark = text_layer("watermark", "背景水印字", spec["watermark"], (left, top, width, height), size, spec["ink"],
                               weight=400, align="center", watermark=True, font="serif", opacity=opacity,
                               hide_overlap=spec["watermark_overlap"],
                               keys=[{"t": 0, "x": left, "y": top, "opacity": 0},
                                     {"t": .9, "x": left, "y": top, "opacity": opacity}])
        if spec["follow_title"]:
            watermark["text_source"] = "title_initial"
        layers.append(watermark)
    layers.extend([
        text_layer("header", "页眉", spec["header"], (margin, spec["header_y"], 1510, 60), spec["header_size"],
                   spec["header_color"], weight=spec["header_weight"]),
        text_layer("subtitle", "章节小标签", spec["subtitle"], (x, spec["kicker_y"], w, 66), 34, spec["accent"], weight=700),
        text_layer("title", "主标题", spec["title"], (x, spec["title_y"], w, 145), spec["title_size"], spec["ink"],
                   weight=spec["title_weight"]),
        {"type": "shape", "name": "标题绿线", "x": x, "y": spec["line_y"], "w": 120, "h": spec["line_size"],
         "color": spec["line_color"]},
    ])
    if logo:
        layers.append({"type": "image", "name": "品牌 Logo", "asset": logo["id"],
                       "x": 1920 - margin - 52, "y": spec["logo_y"], "w": 52, "h": 52})
        index = {**index, logo["id"]: logo}
    caption = spec["caption"]
    layers.append(text_layer("sample_caption", "字幕示例", spec["sample_caption"], (154, caption["top"], 1612, 70),
                             caption["size"], caption["color"], weight=caption["weight"], align="center", preview_only=True))
    layers.extend(chapter_layers(spec))
    return m.normalize_project({"name":spec["name"], "ratio":"16:9", "scenes":[
        {"name":spec["title"], "bg":spec["bg"], "duration":6, "caption_style":caption,"layers":layers}]}, index)

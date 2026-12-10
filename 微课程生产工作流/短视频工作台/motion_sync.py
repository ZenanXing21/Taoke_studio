"""Place editable animation beats on the spoken timeline."""

import re
import unicodedata


def bar_request(text):
    if "进度条" not in text or re.search(
            r"监视器|编辑器|时间线|拖动|拖拽|渲染进度|后台进度|生成进度|章节进度|小节进度|分段进度|怎么|为什么|有没有|能否", text):
        return None
    if re.search(r"关闭|去掉|删掉|隐藏|取消|移除|不要", text):
        return False
    if re.search(r"加|开启|打开|显示|带|保留|设置|改成|改为", text):
        color = re.search(r"#[\da-fA-F]{6}\b", text)
        return {"color": color[0]} if color else {}
    return None


def focus_request(text):
    if re.search(r"怎么|如何|为什么|什么是|是否|[？?]", text):
        return None
    if re.search(r"逐项(?:高亮|聚焦)|逐个高亮|跟着旁白高亮", text):
        return not bool(re.search(r"关掉|关闭|去掉|取消|不要", text))
    target = r"(?:(?:第\s*[一二两三四五六七八九十\d]+\s*镜|这[段镜])(?:的)?\s*)?MG\s*(?:动效|动画)?"
    if re.fullmatch(rf"(?:(?:请|帮我|把|将)\s*){{0,3}}(?:(?:优化|重排)\s*{target}|{target}\s*(?:优化|重排))"
                    r"(?:一下)?[。！!\s]*", text, re.I):
        return True
    return None


def spoken_text(value):
    return "".join(char for char in unicodedata.normalize("NFKC", value).casefold() if char.isalnum())


def occurrences(text, needle):
    offset = text.find(needle)
    while offset >= 0:
        yield offset
        offset = text.find(needle, offset + 1)


def find_anchor(cues, phrase, start, end, *, after=None):
    needle = spoken_text(phrase)
    if not needle:
        return None
    threshold = start if after is None else max(start, after)
    for cue in cues:
        cue_end = cue.get("end", cue["start"])
        if cue_end < threshold or cue["start"] >= end:
            continue
        if words := cue.get("words"):
            phrase_text = ""
            times = []
            for word in words:
                part = spoken_text(word["text"])
                phrase_text += part
                times.extend([word["start"]] * len(part))
            if needle in phrase_text:
                for offset in occurrences(phrase_text, needle):
                    if threshold <= times[offset] < end:
                        return round(times[offset], 3), "word"
                continue
        text = spoken_text(cue["text"])
        for offset in occurrences(text, needle):
            time = cue["start"] + (cue_end - cue["start"]) * offset / len(text)
            effective = max(time, start) if after is None else time
            if threshold <= effective < end:
                return round(effective, 3), "cue" if offset == 0 and effective == time else "estimated"
    return None


def arrange(row, points, anchor, duration, *, focus=False):
    if not points:
        return []
    start, end = row["start"], row["end"]
    cues = row.get("cues", [])
    triggers = [row.get("trigger", "")] if focus else row.get("point_triggers", [])
    marks = {}
    last = -.025
    for i, point in enumerate(points):
        hint = triggers[i] if i < len(triggers) else ""
        for phrase in (hint, point):
            if match := find_anchor(cues, phrase, start, end, after=start + last + .021 if marks else None):
                time, basis = match
                marks[i] = {"start": time-start, "cue": phrase, "basis": basis}
                last = time - start
                break
    if 0 not in marks:
        earliest = min((item["start"] for item in marks.values()), default=anchor)
        marks[0] = {"start": min(anchor,earliest), "cue": triggers[0] if triggers and triggers[0] else points[0], "basis": "estimated"}
    voiced_end = max((min(end, cue.get("end",end)) - start for cue in cues), default=duration)
    marks[len(points)] = {"start": max(voiced_end, marks[max(marks)]["start"])}
    boundaries = sorted(marks)
    for left, right in zip(boundaries, boundaries[1:]):
        for i in range(left + 1, right):
            time = marks[left]["start"] + (marks[right]["start"] - marks[left]["start"]) * (i - left) / (right - left)
            marks[i] = {"start": time, "cue": triggers[i] if i < len(triggers) and triggers[i] else points[i], "basis": "estimated"}
    rows = [marks[i] for i in range(len(points))]
    for item in rows:
        item["start"] = round(max(0, min(duration - .02, item["start"])), 3)
    for i, item in enumerate(rows):
        following = rows[i+1]["start"] if i + 1 < len(rows) else duration
        previous = rows[i-1]["start"] if i else 0
        gap = item["start"] - previous
        item["motion_duration"] = round(max(.08, min(.32, (following - item["start"]) * .51)), 3)
        item["lead"] = round(max(0, min(.14, (gap - .20) * .24)), 3)
    return rows


def reanchor(shot, cues, shot_start):
    beats = {}
    for layer in shot["layers"]:
        if beat := layer.get("beat"):
            key = (layer.get("group"), beat["id"])
            if key not in beats or beat.get("part") == "label":
                beats[key] = layer
    ordered = sorted(beats.items(), key=lambda row: row[1]["start"] - row[1]["beat"].get("offset", 0))
    results, last = {}, {}
    for key, layer in ordered:
        group, _ = key
        beat = layer["beat"]
        previous = last.get(group)
        match = find_anchor(cues, beat["cue"], shot_start, shot_start + shot["duration"], after=previous)
        if match:
            last[group] = match[0] + .021
            results[key] = (match[0] - shot_start, match[1])
    return results

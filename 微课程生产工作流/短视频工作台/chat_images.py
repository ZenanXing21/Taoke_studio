"""Generate and review chat images independently of the video production stages."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import re

import edits
import model as m
import providers
import visual_assets


CREATE = r"生成|绘制|生图|制作|创建|设计|做|画|出|来"
CHARACTER = r"人物(?:资产|素材|图|插画|立绘|形象|母版)|角色(?:资产|素材|图|形象|立绘|母版)|讲师(?:形象|插画|立绘)"
SCENE = r"场景(?:资产|素材|图|插画|画面)|情境图|场景|情景图|背景插画"
KIND = {"image-character": "人物", "image-scene": "场景"}
GENERATION = set(KIND) | {"image-clarify"}
DECISIONS = {"save-image", "keep-image"}
REFERENCE = re.compile(r"依据|根据|基于|沿用|参照|参考|用.{0,16}(?:人物|角色|这张|刚才|之前)|这个人|这位|刚才的|上一张|\bsame character\b", re.I)
COUNT = re.compile(r"(?<![第\d])(\d{1,2}|[一二两三四五六七八])\s*(?:张|位|个)")
POSITION = re.compile(r"第\s*(?:\d+|[一二两三四五六七八九十]+)\s*(?:个)?张")
NUMBERS = dict(zip("一二两三四五六七八", (1, 2, 2, 3, 4, 5, 6, 7, 8)))
FILLER = re.compile(
    rf"(?:{CHARACTER}|{SCENE}|{CREATE}|资产|素材|图片|我想要?|我想|我要|给我|帮我|请|你|一些|几个|几张|一组|一下|"
    r"用于|用来|视频|参考|根据|基于|刚才|这(?:些|张|个|位)|这些|的|一个|一份|一张|一位|可以吗|需要|适合|好[的]?|可以|继续|那个|做个)",
    re.I)


def requested_action(text, awaiting):
    if not text or re.match(r"^(?:先别|不要|暂不|别|怎么|如何|什么是|为什么|能不能支持|是否支持)", text):
        return None
    head = re.split(r"[。\n]", text, maxsplit=1)[0]
    for action, pattern in (("image-scene", SCENE), ("image-character", CHARACTER)):
        if (re.search(rf"(?:{CREATE})[^，,。；]{{0,24}}(?:{pattern})", head)
                or re.match(rf"\s*(?:{pattern})(?:[，,:：。\s]|$)", head)):
            return action
    if re.search(rf"(?:{CREATE})\s*(?:点|一些|几个|几张|一组|新的|一批)?\s*(?:图片)?资产", head):
        return "image-clarify"
    if awaiting not in GENERATION or re.search(r"口播|配音|字幕|分镜|模板|制作视频|渲染|导出|取消|不用了", head):
        return None
    if awaiting == "image-clarify":
        if re.search(r"人物|角色|讲师", head):
            return "image-character"
        if re.search(r"场景|地点|环境", head):
            return "image-scene"
    elif theme_words(head) or awaiting == "image-scene" and POSITION.search(head):
        return awaiting
    return None


def theme_words(text):
    remainder = FILLER.sub("", COUNT.sub("", POSITION.sub("", text)))
    return re.sub(r"[\W_]+", "", remainder)[:80]


def reply(text, artifact=None, pending=""):
    result = {"text": text}
    if artifact:
        result["artifact"] = artifact
    if pending:
        result["pending"] = pending
    return result


def reference_for(message, history, index, source):
    text = message["text"]
    if source and source.get("kind") == "image-draft" and source.get("asset") in index:
        return index[source["asset"]]
    attached = [index[key] for key in message["refs"] if key in index and index[key]["kind"] == "图片"]
    if attached:
        return attached[0]
    characters = [item for item in visual_assets.library_images(index).values() if visual_assets.is_character(item)]
    named = [item for item in characters if any(len(label) >= 2 and label.casefold() in text.casefold()
             for label in (item.get("role_name") or "", Path(item["title"]).stem))]
    if len(named) == 1:
        return named[0]
    if not REFERENCE.search(text) and len(named) == 0 and edits.ordinal(text, "张") is None:
        return None
    candidates = [line for line in history if line.get("artifact", {}).get("category") == "image-character"
                  and line["artifact"].get("asset") in index and line["artifact"]["kind"] == "image-draft"]
    if candidates:
        newest = candidates[-1].get("reply_to")
        options = [index[line["artifact"]["asset"]] for line in candidates if line.get("reply_to") == newest]
    else:
        options = named or characters
    ordinal = edits.ordinal(text, "张")
    if ordinal is not None and 0 <= ordinal < len(options):
        return options[ordinal]
    if len(options) == 1:
        return options[0]
    if options:
        raise ValueError("你想用哪个人物？可以点击候选图上的「用它做场景」，或说角色名、图片序号。")
    raise ValueError("请上传人物参考图，或告诉我想用资产库里的哪个人物。")


def generate(action, message, history, index, source, *, brief, report, on_visual, on_result):
    if action == "image-clarify":
        return reply("你想生成人物还是场景？告诉我用途或主题，例如 Python 课程讲师，或者讲师在机房演示代码。",
                     pending=action)
    category = KIND[action]
    text = message["text"]
    try:
        reference = reference_for(message, history, index, source) if action == "image-scene" else None
    except ValueError as exc:
        return reply(str(exc), pending=action)
    theme = theme_words(text)
    context = ""
    if not theme:
        context = next((line["text"] for line in reversed(history) if line["role"] == "user" and not line.get("action")
                        and len(theme_words(line["text"])) >= 3), brief or "")
        if not theme_words(context):
            question = "你想让这个人物在哪儿、做什么？" if reference else f"你希望{category}是什么主题，或用在哪类内容里？"
            return reply(question, pending=action)
    if count := COUNT.search(POSITION.sub("", text)):
        count = max(1, min(4, NUMBERS.get(count[1]) or int(count[1])))
    else:
        count = 2 if re.search(r"一些|几个|几张|一组|多张", text) else 1
    topic = (theme or theme_words(context))[:22]
    report(f"正在生成{category}候选")

    def render(position):
        guide = ("生成一张人物设定图。只画一名角色，造型容易辨认，主体完整，背景简洁。"
                 if action == "image-character" else "生成一张独立的场景图。用环境和人物动作表达主题，构图清楚。")
        if reference:
            guide += "保持参考人物的面容、发型、服装特征和整体画风。"
        if count > 1:
            guide += f"这是第 {position + 1} 张候选，请用有区别的造型细节或构图。"
        _, raw = providers.role_image(f"{guide}无字幕、标识或水印。\n请求：{text[:2200]}\n背景：{context[:600]}",
                                      reference["path"] if reference else None, fast=not reference)
        return visual_assets.checked_image(raw)

    done, failures = {}, []
    with ThreadPoolExecutor(max_workers=min(count, 2)) as workers:
        jobs = {workers.submit(render, position): position for position in range(count)}
        for job in as_completed(jobs):
            try:
                done[jobs[job]] = job.result()
            except (ValueError, OSError, ImportError) as exc:
                failures.append(str(exc))
    if not done:
        raise ValueError(f"{category}生成失败。" + (failures[0] or "请稍后重试。"))
    results = {}
    for position, (suffix, raw) in sorted(done.items()):
        name = f"{topic} · {category}" + (f" {position + 1}" if count > 1 else "")
        asset = m.register_asset(name + suffix, raw, visual_assets.CHAT_GENERATED)
        key = asset["id"]
        tags = [category, topic]
        info = {"title": name, "tags": list(dict.fromkeys(tags)), "reusable": False}
        if key not in index:
            index[key] = {**m.find_asset(key), **info}
            on_visual({key: info})
        artifact = {"kind": "image-draft", "asset": key, "title": name, "category": action, "tags": info["tags"]}
        if reference:
            artifact.update(reference=reference["id"], reference_title=reference.get("role_name") or reference["title"])
        results.setdefault(key, artifact)
    choices = list(results.values())
    for artifact in choices[:-1]:
        on_result(reply("", artifact))
    note = f"已生成 {len(choices)} 张{category}候选。你可以先预览，再决定是否加入资产库。"
    if failures:
        note += f" 有 {len(failures)} 张生成失败。"
    return reply(note, choices[-1])


def review(action, source, source_id, index, on_visual):
    if not source or source.get("kind") != "image-draft" or (key := source.get("asset")) not in index:
        return reply("请在对应的图片卡片上选择是否入库。")
    item = index[key]
    stored = item.get("reusable") is not False
    if action == "save-image" and not stored:
        info = {"title": source["title"], "tags": source["tags"], "reusable": True, "source": visual_assets.GENERATED}
        if source["category"] == "image-character":
            info.update(role_name=source["title"], role_id=item.get("role_id") or m.uid())
        index[key] = {**item, **info}
        on_visual({key: info})
        stored = True
    return reply("已加入当前工作区的项目资产库。" if stored else "已留在这条对话里。", {
        "kind": "image-decision", "asset": key, "source": source_id, "stored": stored,
    })

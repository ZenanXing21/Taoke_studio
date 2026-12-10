"""Classify the purpose of submitted material and resolve choices in the chat."""

import re


NARRATION_HEADER = re.compile(
    r"^(?:(?:以下是|这是|下面是|这里是)\s*)?(?:(?:我的|本次|已确认|这份)\s*)?"
    r"(?:口播稿|配音稿|讲稿|朗读正文|逐字稿|定稿)\s*[：:]\s*|^【(?:朗读正文|口播正文)】\s*", re.I)
REFERENCE_HEADER = re.compile(
    r"^(?:(?:以下是|这是|下面是|这里是)\s*)?(?:我的|本次|这一轮的)?\s*"
    r"(?:任务参考资料|参考资料|参考材料|参考内容|参考素材|项目资料|补充资料)\s*[：:]\s*|^【(?:参考资料|参考材料)】\s*")
TASK_HEADER = re.compile(r"^(?:任务要求|制作要求|我的要求|执行任务|任务|要求)\s*[：:]\s*|^【(?:任务|要求)】\s*")
REFERENCE_ONLY = re.compile(
    r"(?:(?:这(?:个|段|份|些)|这些文件|附件)\s*)?(?:先|只|仅)?(?:当作|用作|留作|作为|做|供)参考(?:资料|材料|素材)?"
    r"(?:[，,。\s]*(?:先|暂时)?(?:不改|不用做|不处理|不用处理|不剪辑))?[。！!\s]*$")
INFORMATION_QUESTION = re.compile(
    r"^(?:请问|我想知道|我想了解)?\s*(?:怎么|怎样|如何|为什么|什么是|是否支持|有哪些方法)|"
    r"(?:怎么用|怎么做|如何操作|是什么|什么意思|支持吗|有什么区别)[？?。！!\s]*$", re.I)
COMMAND_START = re.compile(
    r"^(?:(?:请|麻烦|帮我|给我|给|我想|我要|我需要|能否|能不能|可以|先|再|直接|继续|"
    r"用|拿|把|从|按|参考|沿用|根据|只|就|接着|这次|现在)\s*)*"
    r"(?:帮|写|改|生成|制作|做|出|配音|朗读|朗诵|念|转|合成|拟|起草|整理|调整|处理|分析|"
    r"切|裁|剪|删|告诉|看|新增|加|保存|预览|编辑|渲染|导出|复刻|打开|重新|换|移动|前移|后移|提前|延后)")
DIRECT_ADDRESS = re.compile(r"^(?:请(?!看[这下])|帮我|麻烦|给我|我要|我想|我需要|"
                            r"(?:把|用)[^。\n]{0,28}(?:改|换|剪|删|生成|朗读|配音|写成|做成)|"
                            r"(?:再|继续)(?:用|改|做|生成|写|调整))")
SPOKEN_OPENING = re.compile(
    r"^(?:[^\n]{1,80}\n\s*\n)?(?:大家好|各位(?:好|学员|同学)|欢迎(?:来到|收看)|"
    r"今天(?:我们|要讲)|这(?:一章|一节|节课)[，,、\s]*(?:我们|要讲|先来看))")

OPTIONS = {
    "input-narration": ("口播稿", "按原文收下，之后可以配音。"),
    "input-reference": ("任务参考资料", "留作本对话的素材，后续按要求使用。"),
    "input-request": ("执行要求", "根据这条消息和附件继续处理。"),
    "input-chat": ("普通对话", "按普通消息回复。"),
    "input-write-script": ("写口播稿", "用这段内容和附件写一版讲稿。"),
    "input-write-storyboard": ("写分镜", "用这段内容和附件设计镜头。"),
    "input-create-microcourse": ("制作微课", "先定模板，确认已有材料的用途，再补齐制作所需内容。"),
    "input-create-video": ("制作视频", "围绕这段内容开始制作。"),
    "input-make-voice": ("生成配音", "使用已经提供的口播稿。"),
    "input-make-captions": ("给音频生成字幕", "使用已添加或已有的配音。"),
    "input-open-video": ("复刻为可编辑视频", "打开所附视频，生成可以继续编辑的图层。"),
    "input-use-current-picture": ("按当前画面写", "参考已有镜头写口播稿，再继续做你刚才要的结果。"),
    "input-provide-script": ("我来提供口播稿", "把文稿粘贴到对话框，或上传文稿。"),
    "input-provide-audio": ("我来提供音频", "把音频拖进对话框，或从素材里选择一条。"),
}
PURPOSES = ("input-narration", "input-reference", "input-request", "input-chat")
TASKS = {"input-write-script": "script", "input-write-storyboard": "storyboard",
         "input-create-microcourse": "microcourse",
         "input-create-video": "video", "input-make-voice": "speech",
         "input-make-captions": "captions", "input-open-video": "open-source-video"}
REQUIREMENT_TASKS = {"microcourse": "制作微课", "video": "制作视频", "script": "写口播稿", "storyboard": "写分镜"}
REQUIREMENT_QUESTIONS = {
    "microcourse": "这节微课想讲什么？",
    "video": "这条视频想讲什么？",
    "script": "这份口播稿想讲什么？",
    "storyboard": "这份分镜想表现什么？",
}
PRODUCTION_LEAD = r"(?:(?:请|麻烦|你?帮我|给我|我想(?:要)?|我要|先|再|直接)\s*)*"
PRODUCTION_VERB = r"(?:生成|制作|做|写|起草|出|整理)\s*"
PRODUCTION_COUNT = r"(?:[一这那]?[个篇段条份版节]\s*)?"
PRODUCTION_TARGET = r"(?P<target>微课程?(?:视频|成片)?|视频|成片|文字分镜|分镜|口播稿|配音稿|讲稿|文案|脚本)"
PRODUCTION_END = r"(?:吧|一下)?[。！!\s]*"
PRODUCTION_REQUESTS = (
    re.compile(PRODUCTION_LEAD + PRODUCTION_VERB + PRODUCTION_COUNT + PRODUCTION_TARGET + PRODUCTION_END),
    re.compile(PRODUCTION_LEAD + r"(?:进行|完成)\s*" + PRODUCTION_COUNT
               + r"(?P<topic>[^，。！？：:\n]{0,80}?)" + PRODUCTION_TARGET
               + r"\s*的(?:制作|撰写|编写)" + PRODUCTION_END),
    re.compile(PRODUCTION_LEAD + PRODUCTION_VERB + PRODUCTION_COUNT
               + r"(?:关于|围绕|有关)\s*(?P<topic>[^，。！？：:\n]{1,80}?)\s*的?\s*"
               + PRODUCTION_TARGET + PRODUCTION_END),
)
COURSE_DELIVERABLE = re.compile(
    r"(?:生成|制作|做(?:成)?|产出|完成|我想要|我要)\s*[^，。！？；：:\n「」“”]{0,90}?"
    r"微课程?(?:视频|成片)?(?:\s*(?:吧|一下|吗))?(?=[\s，,。！？!?；;：:]|$)")
NO_COURSE_TEMPLATE = re.compile(
    r"(?:不需要|不指定|不用|不选|不套(?:用)?|不要(?:用)?|无需|无)(?:任何|指定的?|现成的?|预设的?)?\s*模板"
    r"|(?:自由|自定义|根据内容)设计(?:风格|画面|版式)?")
ADOPT_MATERIAL = re.compile(r"用|采用|沿用|原样|原文|原声|定稿|现成|已录好|已确认|已校准|已对齐")
REFERENCE_MATERIAL = re.compile(r"(?:仅|只|暂时|先)(?:当作|作为|用作|作|是|供|用来)?参考|(?:仅|只)参考")
REJECT_REUSE = re.compile(r"(?:无需|不用|不要|不想|不必|不再|不打算|不直接)\s*(?:用|采用|沿用|使用|作为)|"
                          r"(?:做|作|当作|作为|用作|供)参考|"
                          + REFERENCE_MATERIAL.pattern)


def explicit_production_request(text):
    """Recognize direct requests with an optional topic written beside the deliverable."""
    match = next((match for pattern in PRODUCTION_REQUESTS if (match := pattern.fullmatch(text))), None)
    if not match:
        return "", False
    name = match["target"]
    topic_given = bool((match.groupdict().get("topic") or "").strip())
    if name in {"视频", "成片"}:
        return "video", topic_given
    if name.startswith("微课"):
        return "microcourse", topic_given
    return ("storyboard" if name.endswith("分镜") else "script"), topic_given


def requests_microcourse(text):
    head = text.split("\n", 1)[0].strip()
    addressed = COMMAND_START.match(head) or DIRECT_ADDRESS.match(head) or re.match(
        r"^(?:按照?|根据|基于|参考|沿用|结合|围绕|用|把|完成)", head)
    if (not addressed or INFORMATION_QUESTION.search(head)
            or re.match(r"^(?:请|先|这次|暂时|我)?\s*(?:不想|不要|不用|别|不需要)", head)):
        return False
    match = COURSE_DELIVERABLE.search(head)
    return bool(match and not re.search(r"(?:不|别|不要|不用|不需要)\s*$", head[:match.start()])
                and not re.match(r"\s*(?:的)?(?:文稿|口播稿|讲稿|脚本|分镜|字幕|配音|旁白)", head[match.end():])
                and not re.search(r"(?:只|仅)(?:需要|要|写|做|生成|处理)[^，。！？]{0,12}"
                                  r"(?:文稿|口播稿|讲稿|脚本|分镜|字幕|配音|旁白)", head[match.end():]))


def course_template(text, refs, templates, applied=None, *, choice=None):
    """Use a choice already made in the composer or an unambiguous current request."""
    if INFORMATION_QUESTION.search(text):
        return None
    if NO_COURSE_TEMPLATE.search(text):
        return ""
    attached = [ref for ref in refs if ref in templates]
    if attached:
        return attached[0] if len(attached) == 1 and not REFERENCE_MATERIAL.search(text) else None
    compact = re.sub(r"[\s·・]+", "", text)
    matching = [key for key, option in templates.items() if option["title"] and
                re.sub(r"[\s·・]+", "", option["title"]) in compact]
    if len(matching) == 1 and not REFERENCE_MATERIAL.search(text):
        return matching[0]
    if isinstance(choice, dict) and isinstance(choice.get("template"), str) and choice["template"] in templates:
        evidence = choice.get("evidence")
        if (isinstance(evidence, str) and evidence and evidence in text
                and re.search(r"想|用|选|风格|风|版式|画面", evidence)
                and not re.search(r"附件|这(?:份|个|张)|刚上传", evidence) and not REJECT_REUSE.search(evidence)):
            return choice["template"]
    if applied == "" or applied in templates:
        return applied
    return None


def course_materials(text, refs, index, route, *, has_script=False):
    options, selected = {}, {}
    reference_only = REFERENCE_MATERIAL.search(text)
    if reference_only and not ADOPT_MATERIAL.search(text[reference_only.end():]):
        return selected, options
    for ref in refs:
        item = index.get(ref, {})
        field = {"文档": "script", "音频": "audio", "字幕": "captions"}.get(item.get("kind"))
        if field == "script" and (has_script or item.get("suffix") not in {".md", ".txt", ".docx"}):
            continue
        if field:
            options.setdefault(field, []).append(ref)
    decisions = route.get("course_reuse")
    if isinstance(decisions, dict):
        for field in list(options):
            decision = decisions.get(field)
            if not isinstance(decision, dict) or decision.get("asset") not in options[field]:
                continue
            evidence = decision.get("evidence")
            if (isinstance(evidence, str) and evidence and evidence in text
                    and ADOPT_MATERIAL.search(evidence) and not REJECT_REUSE.search(evidence)
                    and not (reference_only and text.find(evidence) <= reference_only.end())):
                selected[field] = decision["asset"]
                del options[field]
    return selected, options


def requirements_card(message, task=""):
    title = REQUIREMENT_QUESTIONS.get(task, "你想先做什么？")
    return {"text": title, "pending": "requirements", "artifact": {
        "kind": "requirements", "input": message["id"], "question": title, "task": task,
        "options": [{"value": value, "label": label} for value, label in REQUIREMENT_TASKS.items()],
    }}


def is_topic_reply(text):
    return (0 < len(text) <= 160 and not DIRECT_ADDRESS.match(text) and not COMMAND_START.match(text)
            and not INFORMATION_QUESTION.search(text)
            and not re.fullmatch(r"(?:嗯|好[的啊]?|行|可以|谢谢|收到|明白|取消|算了|"
                                 r"(?:先|暂时)?(?:不做|不写|别做|等等)(?:了|吧)?)[。！!\s]*", text))


def requirement_values(value):
    if not isinstance(value, dict) or not isinstance(value.get("task"), str) or value["task"] not in REQUIREMENT_TASKS:
        raise ValueError("请从需求卡选择要制作的内容。")
    result = {"task": value["task"]}
    for key, limit in (("topic", 4000), ("audience", 200), ("preferences", 1200)):
        field = value.get(key, "")
        if not isinstance(field, str) or len(field) > limit:
            raise ValueError("需求内容格式不正确或超出长度限制。")
        if field := field.strip():
            result[key] = field
    if "topic" not in result:
        raise ValueError("请填写主题或内容提纲。")
    return result


def requirement_brief(fields):
    brief = ["本次任务\n" + REQUIREMENT_TASKS[fields["task"]], "制作主题或提纲\n" + fields["topic"]]
    if fields.get("audience"):
        brief.append("受众\n" + fields["audience"])
    if fields.get("preferences"):
        brief.append("补充要求\n" + fields["preferences"])
    return "\n\n".join(brief)


def original_input(history, input_id):
    original = next((line for line in history if line["id"] == input_id and line["role"] == "user"), None)
    if not original:
        raise ValueError("原来的消息已不可用，请重新发送。")
    return original


def declaration(text, refs):
    if match := NARRATION_HEADER.match(text):
        return "narration", text[match.end():].strip()
    if match := REFERENCE_HEADER.match(text):
        return "reference", text[match.end():].strip()
    if REFERENCE_ONLY.fullmatch(text) or refs and (not text or text in {"参考资料", "参考素材", "任务参考资料"}):
        return "reference", ""
    if match := TASK_HEADER.match(text):
        return "request", text[match.end():].strip()
    return "", text


def reads_as_material(text):
    """Reserve unattributed prose for semantic routing before taking action."""
    head = text.lstrip()
    return bool(not DIRECT_ADDRESS.match(head) and (
        SPOKEN_OPENING.match(head)
        or len(re.findall(r"[。！？]\s*\S|\n\s*\S", head)) >= 2
    ))


def ask(message, index, *, task=False, history=(), route=None, resume="", has_picture=False):
    if resume in {"speech", "speech-captions"}:
        actions = ("input-use-current-picture", "input-provide-script") if has_picture else ("input-provide-script",)
        text = "这次配音用哪份稿？"
    elif resume == "captions":
        actions = ("input-provide-audio",)
        text = "这次要给哪条音频做字幕？"
    elif task:
        results = {line.get("artifact", {}).get("kind") for line in history}
        attachments = {index.get(key, {}).get("kind") for key in message["refs"]}
        actions = []
        if "视频" in attachments:
            actions.append("input-open-video")
        if "音频" in attachments or "speech" in results:
            actions.append("input-make-captions")
        if "script" in results or "文档" in attachments:
            actions.append("input-make-voice")
        actions.extend(("input-write-script", "input-write-storyboard", "input-create-microcourse", "input-create-video"))
        actions = actions[:4]
        text = "你想先完成哪一步？"
    else:
        actions = PURPOSES
        text = "你想让我怎么用这段内容？"
    if not resume and route:
        question, suggestions = route.get("question"), route.get("options")
        allowed = set(PURPOSES) | set(TASKS)
        if isinstance(suggestions, list):
            relevant = list(dict.fromkeys(item for item in suggestions if isinstance(item, str) and item in allowed))[:4]
            if len(relevant) >= 2:
                actions = relevant
        if isinstance(question, str) and 3 <= len(question.strip()) <= 100:
            text = question.strip()
    return {"text": text, **({"pending": resume} if resume else {}),
            "artifact": {"kind": "input-choice", "input": message["id"], "question": text, "resume": resume,
                         "options": [{"action": action, "label": OPTIONS[action][0], "detail": OPTIONS[action][1]}
                                     for action in actions]}}


def selected_input(message, history):
    action, source = message.get("action"), message.get("source")
    if action not in OPTIONS:
        return None
    card = next((line.get("artifact", {}) for line in history if line["id"] == source and line["role"] == "assistant"), {})
    if (card.get("kind") != "input-choice"
            or action not in {option["action"] for option in card.get("options", [])}):
        raise ValueError("这组选项已失效，请从当前对话中重新选择。")
    if any(line.get("source") == source and (line.get("action") in OPTIONS or line.get("action") == "cancel-choice")
           for line in history):
        raise ValueError("这组选项已经处理过。")
    return original_input(history, card.get("input")), card.get("resume", "")

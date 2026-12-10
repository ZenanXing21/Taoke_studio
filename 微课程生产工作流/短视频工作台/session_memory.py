"""Persistent preferences and bounded recall over Studio's original transcript."""

import json
import os
import re
import unicodedata

import model as m


KINDS = {
    "script": "口播稿", "speech": "配音", "captions": "字幕", "storyboard": "分镜",
    "video": "成片", "video-edit": "修改提案", "applied-edit": "已应用修改",
    "template-draft": "模板草稿", "template-selected": "已选模板", "template-saved": "已保存模板",
    "image-draft": "生图候选",
}
REFERENCE = re.compile(r"之前|此前|早先|上次|刚才|那份|那段|这份|这段|原来|最早|最初|原始版|沿用|第[一二三四五六七八九十\d]+[版份段]")
SECRET = re.compile(r"\b(?:sk-[\w.\-]{12,}|bearer\s+[\w.\-]{12,})|(?:密钥|密码|api[_ -]?key|secret)\s*[:=：]\s*\S", re.I)
PREFERENCE = re.compile(r"^(?:我(?:偏好|习惯)|(?:从)?(?:今后|以后|后续).{0,18}(?:都|始终|默认|一律|固定|统一))")
ACTION_WORDS = {"口播", "口播稿", "稿件", "稿子", "制作", "视频", "分镜", "配音", "字幕", "使用", "调整",
                "之前", "此前", "那份", "这份", "第一", "一版", "版本", "以前", "里面", "怎么", "一个"}
MAX_NOTES = 48
CONTEXT_TOKENS = 256_000
OUTPUT_RESERVE = 16_000
RECENT_MESSAGES = 16
SUMMARY_ITEMS = 96


def context_limit():
    try:
        configured = int(os.getenv("STUDIO_CHAT_CONTEXT_TOKENS", CONTEXT_TOKENS))
    except ValueError:
        configured = CONTEXT_TOKENS
    return max(24_000, min(CONTEXT_TOKENS, configured))


def context_cost(data):
    """Conservative bound across providers by counting serialized UTF-8 bytes."""
    return len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def compact_text(text, limit):
    value = " ".join(text.split())
    return value[:limit] + ("…" if len(value) > limit else "")


def normalized(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


def terms(text):
    value = normalized(text)
    words = set(re.findall(r"[a-z][a-z0-9_.-]+|\d+(?:\.\d+)?", value))
    for part in re.findall(r"[\u3400-\u9fff]+", value):
        for span in (2, 3):
            words.update(part[i:i+span] for i in range(len(part)-span+1))
    return words - ACTION_WORDS


def overlap(query, content):
    return sum(2 if len(word) > 2 else 1 for word in query & terms(content))


def memory_command(text):
    text = text.strip()
    if re.fullmatch(r"(?:请)?(?:查看|显示|列出)(?:会话|项目|团队|剪辑)?记忆[。！!]?", text) or text in ("你记住了什么", "你记住了什么？"):
        return "show", "session", ""
    scope = r"(这个项目|本项目|项目|这个会话|本会话|当前会话|这个对话|本对话|本团队|团队)"
    match = re.match(rf"^(?:请)?(?:帮我)?记住\s*{scope}?\s*(?:记忆)?\s*(?:[:：，,]\s*|(?=以后|今后|后续))(.+)$", text, re.S)
    if match:
        label = match[1] or ""
        return "save", "team" if "团队" in label else "project" if "项目" in label else "session", match[2].strip()
    match = re.fullmatch(rf"(?:请)?(?:忘掉|忘记|删除)\s*{scope}?\s*(?:的)?记忆\s*[:：]\s*(.+)", text, re.S)
    if match:
        label = match[1] or ""
        return "forget", "team" if "团队" in label else "project" if "项目" in label else "session", match[2].strip()
    return None


def project_path(folder, channel="main"):
    if not re.fullmatch(r"[a-z0-9-]{1,64}", folder):
        raise ValueError("项目编号无效")
    return m.data_dir() / ("editor-project-memory" if channel == "editor" else "project-memory") / (folder + ".json")


def read_notes(path):
    try:
        result = m.read_json(path)
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        return []
    return result if isinstance(result, list) else []


def project_notes(folder, channel="main"):
    return read_notes(project_path(folder, channel))


def team_notes():
    return read_notes(m.data_dir() / "team-memory.json") if m.is_team_workspace() else []


def show(state):
    local = state.get("memory", {})
    checkpoint = local.get("checkpoint", {})
    return {"session": local.get("notes", []), "project": project_notes(state["folder"], state.get("chat_channel", "main")),
            "team": team_notes(), "compacted": checkpoint.get("count", 0),
            "summary": [item["text"] for item in checkpoint.get("summary", [])[-8:]],
            "capacity": context_limit()}


def public_state(state):
    if state is None:
        return None
    return {**{key: value for key, value in state.items() if key != "memory"},
            "chat_id": state.get("chat_id", "main:" + state["id"]), "memory_view": show(state)}


def preference_key(text):
    label, sep, _ = re.split(r"([:：])", text, maxsplit=1) if re.search(r"[:：]", text) else ("", "", "")
    if sep and re.fullmatch(r"[\u3400-\u9fffA-Za-z _-]{2,18}", label.strip()) and not PREFERENCE.match(label):
        return normalized(label)
    categories = [key for key, query in (
        ("音色", r"音色|女声|男声"), ("语速", r"语速"), ("画幅", r"画幅|横版|竖版"),
        ("模板", r"模板|母版"), ("字幕字体", r"字幕.{0,6}(?:字体|字号)"),
        ("字幕位置", r"字幕.{0,6}(?:位置|底部|顶部)"), ("口播风格", r"口播.{0,6}(?:风格|语气|措辞)"),
    ) if re.search(query,text)]
    return categories[0] if len(categories) == 1 else ""


def save_note(rows, text, message, state):
    key = preference_key(text)
    matching = [item for item in rows if key and item.get("key") == key or normalized(item["text"]) == normalized(text)]
    note = {"id": matching[-1]["id"] if matching else m.uid(), "key": key, "text": text,
            "source": message["id"], "video": state["id"], "chat_channel": state.get("chat_channel", "main")}
    if message.get("author"):
        note["author"] = message["author"]
    if len(rows) - len(matching) >= MAX_NOTES:
        raise ValueError("记忆已满，请先忘掉一项")
    return [item for item in rows if item not in matching] + [note], matching


def suppress(memory, records, state):
    old = [item["source"] for item in records if item.get("video") == state["id"]
           and item.get("chat_channel", "main") == state.get("chat_channel", "main")]
    if old:
        memory["suppressed"] = list(dict.fromkeys([*memory.get("suppressed", []), *old]))


def apply_command(state, message, operation):
    action, scope, text = operation
    memory = state.setdefault("memory", {})
    if action == "show":
        items = show(state)
        lines = ["【" + label + "】" + item["text"] for kind, label in (
            ("session", "本对话"), ("project", "本项目"), ("team", "团队"))
                 for item in items[kind]]
        return "\n".join(lines) if lines else "当前没有已保存的偏好。可以说「记住：口播语气自然」。"
    path = None
    if scope == "team":
        if not m.is_team_workspace():
            raise ValueError("请进入团队工作区后管理团队记忆")
        path = m.data_dir() / "team-memory.json"
    elif scope == "project":
        path = project_path(state["folder"], state.get("chat_channel", "main"))
    rows = read_notes(path) if path else memory.get("notes", [])
    if action == "save":
        if not 1 <= len(text) <= 600:
            raise ValueError("每条记忆可填写 1–600 字")
        if SECRET.search(text):
            raise ValueError("凭据请保存在本地配置中")
        rows, removed = save_note(rows, text, message, state)
        response = "已保存到" + {"session": "本对话长期记忆", "project": "项目记忆", "team": "团队记忆"}[scope] + "。"
    else:
        norm = normalized(text)
        removed = [item for item in rows if item["id"] == norm or normalized(item["text"]) == norm]
        if not removed and len(norm) >= 3:
            removed = [item for item in rows if norm in normalized(item["text"])]
        if len(removed) != 1:
            return "这条记忆没有找到。" if not removed else "找到多条匹配记忆，请在记忆面板选定一条。"
        rows = [item for item in rows if item is not removed[0]]
        response = "已忘掉这条记忆。"
    if path:
        m.save_json(path, rows)
    else:
        memory["notes"] = rows
    suppress(memory, removed, state)
    return response


def tail_start(history):
    budget = min(context_limit() * 3 // 4, context_limit() - OUTPUT_RESERVE)
    start, cost = len(history), 0
    for line in reversed(history[-RECENT_MESSAGES:]):
        cost += context_cost({"role": line["role"], "text": line["text"]}) + 12
        if cost > budget:
            break
        start -= 1
    return start


def visible(line, suppressed):
    text = line.get("text", "")
    return line["id"] not in suppressed and not line.get("memory_entry") and not SECRET.search(text) and not (
        line.get("role") == "user" and memory_command(text))


def checkpoint(state, history):
    memory = state.setdefault("memory", {})
    if not memory.get("initialized"):
        for line in history:
            if line.get("role") == "user" and line.get("text"):
                observe(state,line)
        memory["initialized"] = True
    cut = tail_start(history)
    prior = memory.get("checkpoint", {})
    count = prior.get("count", 0)
    if prior.get("format") != 2 or not 0 < count <= cut or prior.get("through") != history[count-1]["id"]:
        prior, count = {}, 0
    latest = dict(prior.get("results", {}))
    suppressed = set(memory.get("suppressed", []))
    summary = [item for item in prior.get("summary", []) if item["id"] not in suppressed]
    for line in history[count:cut]:
        if not visible(line, suppressed):
            continue
        artifact = line.get("artifact", {})
        kind = artifact.get("kind")
        if kind in KINDS:
            latest[kind] = line["id"]
        detail = artifact.get("title") or artifact.get("script_text") or line["text"]
        label = KINDS.get(kind, "用户" if line["role"] == "user" else "Studio")
        if isinstance(detail, str) and detail.strip() and not SECRET.search(detail):
            text = label + " · " + compact_text(detail, 420)
            if not summary or text != summary[-1]["text"]:
                summary.append({"id": line["id"], "text": text})
    if cut:
        memory["checkpoint"] = {"format": 2, "count": cut, "through": history[cut-1]["id"],
                                "results": {kind: key for kind, key in latest.items() if key not in suppressed},
                                "summary": summary[-SUMMARY_ITEMS:]}
    else:
        memory.pop("checkpoint", None)


def observe(state, message):
    text = message["text"]
    if (not 5 <= len(text) <= 400 or "\n" in text or message.get("action")
            or not PREFERENCE.match(text) or SECRET.search(text)):
        return
    # Only the standing preference is retained when the message continues with a separate request.
    preference = re.split(r"[。；;]|[，,]\s*(?:帮我|请|然后|这次)", text, maxsplit=1)[0].strip()
    memory = state.setdefault("memory", {})
    try:
        rows, removed = save_note(memory.get("notes", []), preference, message, state)
    except ValueError:
        return
    memory["notes"] = rows
    suppress(memory, removed, state)


class Recall:
    def __init__(self, state, history, index, text):
        local = state.get("memory", {})
        self.query = terms(text[:1200])
        suppressed = set(local.get("suppressed", []))
        self.history = [line for line in history if visible(line,suppressed)]
        self.by_id = {row["id"]: row for row in self.history}
        self.results = [row for row in self.history if row.get("artifact")]
        self.index = index
        self.checkpoint = local.get("checkpoint", {})
        self.notes = []
        seen = set()
        for item in [*reversed(local.get("notes", [])),
                     *reversed(project_notes(state["folder"], state.get("chat_channel", "main"))),
                     *reversed(team_notes())]:
            key = item.get("key") or normalized(item["text"])
            if key not in seen:
                seen.add(key)
                self.notes.append(item["text"])
        self.notes.sort(key=lambda note:overlap(self.query,note),reverse=True)

    def label(self, line):
        a = line["artifact"]
        asset = self.index.get(a.get("asset"), {})
        script = a.get("script_text", "")
        prior = self.by_id.get(line.get("reply_to"), {})
        title = a.get("title") or asset.get("title") or (script.splitlines()[0][:75] if script else "")
        if not title and a.get("shots"):
            title = " / ".join(row.get("title", "") for row in a["shots"][:3])
        return " ".join(value for value in (title, compact_text(prior.get("text", ""), 100))
                        if value and not SECRET.search(value))

    def ranked(self, entries, content):
        matched = [(overlap(self.query,content(row)),i,row) for i,row in enumerate(entries)]
        return [row for score,_,row in sorted(matched, key=lambda item:(item[0],item[1]), reverse=True) if score >= 3]

    def context(self, budget=None):
        available = context_limit() - OUTPUT_RESERVE if budget is None else budget
        recent = self.history[tail_start(self.history):]
        related = self.ranked(self.history[:len(self.history)-len(recent)], lambda row: row.get("text", "")[:800])
        ranked_results = self.ranked(self.results, self.label)
        anchors = [self.by_id[ref] for ref in self.checkpoint.get("results", {}).values() if ref in self.by_id]
        latest = {row["artifact"]["kind"]:row for row in self.results}
        candidates = {row["id"]:row for row in [*ranked_results[:5],*reversed(list(latest.values())),*anchors]}
        summary = [row for row in self.checkpoint.get("summary", []) if row["id"] in self.by_id]
        relevant = self.ranked(summary, lambda row: row["text"])[:8]
        selected = {row["id"]: row["text"] for row in [*relevant, *summary[-8:]]}
        context = {
            "preferences": self.notes[:10],
            "checkpoint_messages": self.checkpoint.get("count", 0),
            "history": [{"role":row["role"],"text":compact_text(row["text"], 420) if available < 16_000 else row["text"]}
                        for row in recent],
            "memory_summary": [{"id": key, "text": text} for key, text in selected.items()],
            "recalled": [{"id":row["id"],"role":row["role"],"text":compact_text(row["text"], 300)} for row in related[:4]],
            "artifacts": [{"id":rid,"kind":row["artifact"]["kind"],"text":compact_text(self.label(row), 180)}
                          for rid,row in list(candidates.items())[:12]],
        }
        for key in ("history", "memory_summary", "recalled", "artifacts", "preferences"):
            while context[key] and context_cost(context) > available:
                context[key].pop(0 if key == "history" else -1)
        return context

    def material_refs(self, text):
        if not REFERENCE.search(text) or not re.search(r"资料|素材|文件|文档|规范|PPT|附件|参考图",text,re.I):
            return []
        rows = [row for row in self.history if any(ref in self.index for ref in row.get("refs", []))]
        relevant = self.ranked(rows, lambda row: row["text"][:500] + " " + " ".join(
            self.index[ref]["title"] for ref in row["refs"] if ref in self.index))
        documents = re.search(r"PPT|文稿|文档|资料|规范",text,re.I)
        for row in [*relevant,*reversed(rows)]:
            valid = [ref for ref in row["refs"] if ref in self.index and
                     (not documents or self.index[ref]["kind"] == "文档")]
            if valid:
                return valid[:6]
        return []

    def named_result(self, text, action):
        choices = {"script": ("script",), "speech": ("script","speech"), "speech-captions": ("script","speech"),
                   "captions": ("speech","captions"), "edit-captions": ("captions",),
                   "storyboard": ("storyboard","captions","script"), "video": ("storyboard","captions","speech","script"),
                   "edit-video": ("video-edit","speech"), "apply-edit": ("video-edit",)}
        if not (REFERENCE.search(text) or re.search(r"[「『“]",text)):
            return None
        kinds = choices.get(action, ())
        for kind in ("script","speech","captions","storyboard","video-edit"):
            if kind in kinds and KINDS[kind] in text:
                kinds = (kind,)
                break
        candidates = [row for row in self.results if row["artifact"]["kind"] in kinds]
        version = re.search(r"第\s*([一二三四五六七八九十]|[1-9][0-9]?)\s*(?:版|份)", text)
        if version or re.search(r"最早|最初|原始版",text):
            n = 1 if not version else int(version[1]) if version[1].isdigit() else "一二三四五六七八九十".index(version[1])+1
            return candidates[n-1] if n <= len(candidates) else None
        ranked = self.ranked(candidates,self.label)
        return ranked[0] if ranked else None

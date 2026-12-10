"""Independent snapshots of a video's timeline and production content."""
from contextlib import closing
from copy import deepcopy
import json
import sqlite3

import model as m
import production as flow


EPHEMERAL = {"messages", "preview", "version", "last_edit", "memory_view"}


def snapshot(project, state):
    production = {key: value for key, value in (state or {}).items() if key not in EPHEMERAL}
    if "memory" in production:
        production["memory"] = {key: value for key, value in production["memory"].items() if key != "checkpoint"}
    return {"project": project, "state": production}


def summary(before, after):
    changed = []
    for key, label in (("scenes", "画面与图层"), ("audio", "音轨"), ("captions", "字幕"),
                       ("background", "背景"), ("name", "标题"), ("ratio", "画幅")):
        if before["project"].get(key) != after["project"].get(key):
            changed.append(label)
    if changed:
        return "修改了" + "、".join(changed)
    old, new = before["state"].get("drafts", {}), after["state"].get("drafts", {})
    labels = {"script": "口播稿", "audio": "配音", "timing": "校时", "storyboard": "分镜", "roles": "角色素材"}
    fields = [label for key, label in labels.items() if old.get(key) != new.get(key)]
    return ("更新了" + "、".join(fields)) if fields else "保存了制作进度"


class History:
    def __init__(self):
        self.path = m.data_dir() / "history.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS revisions (
                    video TEXT NOT NULL, number INTEGER NOT NULL, saved TEXT NOT NULL,
                    actor TEXT NOT NULL, actor_id TEXT NOT NULL, title TEXT NOT NULL,
                    message TEXT NOT NULL, count INTEGER NOT NULL, content TEXT NOT NULL,
                    PRIMARY KEY(video, number)
                )
            """)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=8)
        db.row_factory = sqlite3.Row
        return db

    def record(self, video, project, state, actor=None, *, title="", message="", force=False):
        content = snapshot(project, state)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            last = db.execute("SELECT number, content FROM revisions WHERE video=? ORDER BY number DESC LIMIT 1",
                              (video,)).fetchone()
            if last:
                previous = json.loads(last["content"])
                if content == previous and not force:
                    return last["number"]
                title = title or summary(previous, content)
            else:
                title = title or "开始记录这份视频"
            number = last["number"] + 1 if last else 1
            name = actor["name"] if actor else "本机工作区"
            user = actor["user_id"] if actor else ""
            db.execute("INSERT INTO revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (video, number, flow.now(), name, user, title, message,
                        len((state or {}).get("messages", [])),
                        json.dumps(content, ensure_ascii=False, separators=(",", ":"))))
            return number

    def ensure(self, video, project, state):
        with closing(self.connect()) as db:
            row = db.execute("SELECT number FROM revisions WHERE video=? ORDER BY number DESC LIMIT 1",
                             (video,)).fetchone()
        return row["number"] if row else self.record(video, project, state)

    def entries(self, video, query="", limit=100, before=None):
        with closing(self.connect()) as db:
            rows = db.execute("""
                SELECT number,saved,actor,title,message FROM revisions
                WHERE video=? AND (? IS NULL OR number < ?)
                  AND (instr(lower(title),lower(?))>0 OR instr(lower(actor),lower(?))>0 OR instr(saved,?)>0)
                ORDER BY number DESC LIMIT ?
            """, (video, before, before, query, query, query, limit))
            return [dict(row) for row in rows]

    def point(self, video, number):
        if type(number) is not int or number < 1:
            raise ValueError("请选择要查看的历史版本")
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM revisions WHERE video=? AND number=?", (video, number)).fetchone()
        if not row:
            raise ValueError("找不到这一版")
        return {**{key: row[key] for key in ("number", "actor", "title", "saved", "message", "count")},
                **json.loads(row["content"])}

    def change(self, video, project, state, actor, number, title, message="", *, editor_state=None):
        entry = m.data_dir() / "history-pending" / (flow.key(video) + ".json")
        payload = {"project": project, "state": state, "number": number, "title": title, "message": message,
                   "actor": {"user_id": actor["user_id"], "name": actor["name"]} if actor else None}
        if editor_state is not None:
            payload["editor_state"] = editor_state
        m.save_json(entry, payload)
        self.finish(entry, payload)

    def finish(self, entry, payload):
        video = flow.key(entry.stem)
        head = last_changes(video)
        if head and head["number"] > payload["number"]:
            raise ValueError("历史操作已过期，无法继续保存")
        m.save_json(flow.timeline_path(video), payload["project"])
        m.save_json(flow.meta_path(video), payload["state"])
        if "editor_state" in payload:
            m.save_json(flow.chat_path(video, "editor"), payload["editor_state"])
        if not head or head["number"] < payload["number"]:
            self.record(video, payload["project"], payload["state"], payload["actor"],
                        title=payload["title"], message=payload["message"], force=True)
        entry.unlink()


def copy_messages(state, point, message_id=""):
    history = state.get("messages", [])
    count = point["count"]
    if message_id:
        for index, message in enumerate(history):
            if message["id"] != message_id:
                continue
            if point["number"] not in {message.get("before_version"), message.get("after_version")}:
                raise ValueError("这条消息和选中的版本不匹配")
            count = index + (0 if point["number"] == message.get("before_version")
                             and message.get("before_version") != message.get("after_version") else 1)
            break
        else:
            raise ValueError("找不到对应的对话消息")
    copied = deepcopy(history[:count])
    for line in copied:
        line.setdefault("history_video", state["id"])
    return copied


def context_messages(state, lines):
    excluded = state.get("history_excluded", [])
    if not excluded:
        return lines
    return [line for index, line in enumerate(lines)
            if not any(start <= index < end for start, end in excluded)]


def recover():
    for entry in (m.data_dir() / "history-pending").glob("*.json"):
        History().finish(entry, m.read_json(entry))


def last_changes(video=None):
    path = m.data_dir() / "history.sqlite3"
    if not path.is_file():
        return {} if video is None else None
    with closing(sqlite3.connect(path, timeout=8)) as db:
        db.row_factory = sqlite3.Row
        if video is not None:
            row = db.execute("""
                SELECT number, actor, saved, title FROM revisions
                WHERE video=? ORDER BY number DESC LIMIT 1
            """, (video,)).fetchone()
            return dict(row) if row else None
        return {row["video"]: dict(row) for row in db.execute("""
            SELECT r.video,r.number,r.actor,r.saved,r.title FROM revisions r
            JOIN (SELECT video,max(number) AS number FROM revisions GROUP BY video) head USING(video,number)
        """)}

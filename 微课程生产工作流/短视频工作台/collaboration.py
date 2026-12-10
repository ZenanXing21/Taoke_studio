"""Workspace actions that reuse Studio's project and media storage."""
from copy import deepcopy

import model as m
from media_jobs import required_assets
from pxb_identity import workspace
import production as flow
import team_assets
import version_history as versions
from workspaces import Forbidden


READ = {"/api/teams", "/api/team-members", "/api/space-assets", "/api/asset-requests",
        "/api/history", "/api/history-point", "/api/edit-control", "/api/project-copy"}
WRITE = {"/api/team-new", "/api/team-invite", "/api/team-answer", "/api/team-revoke", "/api/team-member",
         "/api/asset-submit", "/api/asset-review", "/api/asset-copy", "/api/history-copy",
         "/api/history-restore", "/api/edit-control", "/api/chat-note", "/api/project-copy"}


def project_and_state(video):
    file = flow.timeline_path(video)
    if not file.is_file():
        raise FileNotFoundError
    state = flow.read_state(video) or {"id": video, "folder": flow.DEFAULT, "stage": "edit",
                                     "version": 0, "events": [], "drafts": {}, "approvals": {}, "refs": [], "brief": ""}
    return m.read_json(file), state


def who(account):
    return {"author": account["name"] if account else "本机工作区",
            "author_id": account["user_id"] if account else "", "sent_at": flow.now()}


class Collaboration:
    def __init__(self, teams, lock, active):
        self.teams = teams
        self.lock = lock
        self.active = active

    def require_account(self, account):
        if not account or not self.teams:
            raise Forbidden("请先使用培训宝账号登录")

    def reviews(self, account, team):
        self.require_account(account)
        access = self.teams.access(team, account)
        return team_assets.Reviews(self.teams.path(account, team), account, access["can_review_assets"])

    def editor(self, account, space, video):
        if space:
            return self.teams.editor(space["id"], video, account)
        return None

    def claim(self, account, space, video):
        if space:
            if not flow.timeline_path(video).is_file() and not flow.deleted_timeline_path(video).is_file():
                raise FileNotFoundError
            return self.teams.claim(space["id"], video, account)
        return None

    def read(self, path, query, account, space):
        def value(key, default=""):
            return query.get(key, [default])[0]

        if path == "/api/teams":
            self.require_account(account)
            return {"teams": self.teams.teams(account), "invitations": self.teams.invitations(account)}
        if path == "/api/team-members":
            self.require_account(account)
            return self.teams.members(value("team"), account, search=value("q", None))
        if path == "/api/asset-requests":
            return {"requests": self.reviews(account, value("team")).list(value("mine") == "1")}
        if path == "/api/project-copy":
            return self.project_copy(account, value("id"))
        if path == "/api/space-assets":
            index = m.asset_index()
            if space:
                items = [{**index[key], **meta} for key, meta in m.team_library().items() if key in index]
            else:
                directories = {}
                for project in flow.list_folders().values():
                    for key, paths in project.get("asset_directories", {}).items():
                        directories.setdefault(key, set()).update(paths)
                items = [{**asset, "directories": sorted(directories[key])} if key in directories else asset
                         for key, asset in team_assets.personal_library(index).items() if key != "standard"]
            return {"assets": [m.public_asset(item) for item in items]}
        video = flow.key(value("id"))
        project, state = project_and_state(video)
        if path == "/api/edit-control":
            return {"editor": self.editor(account, space, video)}
        history = versions.History()
        latest = history.ensure(video, project, state)
        if path == "/api/history":
            return {"latest": latest, "origin": state.get("history_origin"),
                    "entries": history.entries(video, value("q")[:100], before=int(value("before")) if value("before") else None)}
        point = history.point(video, int(value("number")))
        saved = point.pop("state")
        point.pop("count")
        if flow.chat_channel(value("chat_channel", "main")) == "editor":
            return {**point, "stage": "edit"}
        return {**point, "stage": saved.get("stage"), "narration": saved.get("drafts", {}).get("audio"),
                "script": saved.get("drafts", {}).get("script")}

    def write(self, path, data, account, space):
        if path.startswith("/api/team-"):
            self.require_account(account)
            team = data.get("team")
            if path == "/api/team-new":
                return self.teams.create(account, data["name"])
            if path == "/api/team-invite":
                return self.teams.invite(team, account, data["user"], data["role"])
            if path == "/api/team-answer":
                return self.teams.answer(account, data["id"], data["accept"] is True)
            if path == "/api/team-revoke":
                self.teams.revoke_invite(team, account, data["id"])
            else:
                self.teams.change_member(team, account, data["user"], data["role"], data.get("librarian") is True)
            return {"ok": True}
        if path.startswith("/api/asset-"):
            return self.assets(path, data, account)
        if path == "/api/project-copy":
            return self.project_copy(account, data["id"], data)
        video = flow.key(data["id"])
        project, state = project_and_state(video)
        if path == "/api/edit-control":
            return {"editor": self.teams.claim(space["id"], video, account, data.get("target"),
                                              release=data.get("release") is True) if space else None}
        history = versions.History()
        latest = history.ensure(video, project, state)
        if path == "/api/chat-note":
            channel = flow.chat_channel(data.get("chat_channel", "main"))
            if channel == "editor":
                state = flow.read_chat(video, channel)
            text = m.string(data["text"], 4000).strip()
            if not text:
                raise ValueError("请填写留言")
            key = flow.key(data["request_id"])
            lines = state.setdefault("messages", [])
            if not any(line["id"] == key for line in lines):
                message = {**who(account), "role": "user", "id": key, "text": text, "note": True,
                           "before_version": latest, "after_version": latest}
                if "at" in data:
                    message["frame"] = {"time": m.number(data["at"], 0, m.MAX_EPISODE_SECONDS)}
                if "start" in data and "end" in data:
                    start = m.number(data["start"], 0, m.MAX_EPISODE_SECONDS)
                    end = m.number(data["end"], start, m.MAX_EPISODE_SECONDS)
                    if start < end:
                        message["scope"] = {"start": start, "end": end}
                lines.append(message)
                m.save_json(flow.chat_path(video, channel), state)
            return {"ok": True}
        if space and not self.teams.access(space["id"], account)["can_edit"]:
            raise Forbidden("请让团队编辑者操作")
        point = history.point(video, data["number"])
        if flow.chat_channel(data.get("chat_channel", "main")) == "editor":
            return self.change_editor_history(path, data, account, space, video, state, history, latest, point)
        return self.change_history(path, data, account, space, video, state, history, latest, point)

    def assets(self, path, data, account):
        team = data["team"]
        review = self.reviews(account, team)
        if path == "/api/asset-review":
            return review.decide(data["id"], data["choice"], data.get("note", ""))
        # Always resolve the source in the signed-in person's storage.
        with m.use_account_data(workspace(self.teams.identity.root, account["tenant_id"], account["user_id"])):
            source, metadata = team_assets.owned_asset(data["asset"], data.get("source_folder"))
        if path == "/api/asset-submit":
            return review.submit(source, metadata, data.get("note", ""))
        if not self.teams.access(team, account)["can_edit"]:
            raise Forbidden("请让团队编辑者把素材加入项目")
        with m.use_account_data(self.teams.path(account, team)):
            folder = flow.key(data["folder"])
            flow.folder_info(folder)
            item = team_assets.copy_to_workspace(source, metadata)
            flow.add_assets(folder, [item["id"]])
            return m.public_asset(item)

    def project_copy(self, account, video, target=None):
        self.require_account(account)
        root = workspace(self.teams.identity.root, account["tenant_id"], account["user_id"])
        with m.use_account_data(root):
            project, state = project_and_state(video)
            if state["stage"] != "edit":
                raise ValueError("可编辑的视频工程才能复制到团队")
            history = versions.History()
            revision = history.ensure(video, project, state)
            materials = [team_assets.owned_asset(key, state["folder"]) for key in required_assets(project)]
        if target is None:
            return {"name": project["name"], "revision": revision,
                    "assets": [record["title"] for _, record in materials]}
        if target.get("revision") != revision:
            raise ValueError("源视频有新修改，请重新确认复制内容")
        membership = self.teams.access(target["team"], account)
        if not membership["can_edit"]:
            raise Forbidden("请让团队编辑者复制工程")
        with m.use_account_data(self.teams.path(account, membership["id"])):
            folder = flow.key(target["folder"])
            flow.folder_info(folder)
            for file, row in materials:
                team_assets.copy_to_workspace(file, row)
            flow.add_assets(folder, [row["id"] for _, row in materials])
            copied, timeline = flow.create_video(folder, project["name"], project["ratio"], project,
                                                production=False, conversation=True)
            versions.History().record(copied["id"], timeline, copied, account, title="从个人工作区复制了工程")
            return {"id": copied["id"], "team": membership["id"]}

    def change_editor_history(self, path, data, account, space, video, main, history, latest, point):
        state = flow.read_chat(video, "editor")
        project = deepcopy(point["project"])
        messages = state["messages"]
        count = next((i for i, line in enumerate(messages) if line.get("history_video", video) == video
                      and line.get("after_version", 0) > point["number"]), len(messages))
        if path == "/api/history-copy":
            name = m.string(data.get("name") or (project["name"][:90] + " · 另做一版"), 110).strip()
            if not name:
                raise ValueError("请给新视频起名")
            target = m.uid()
            project["name"] = name
            origin = {"video": video, "number": point["number"], "title": point["project"]["name"], **who(account)}
            copied = versions.copy_messages(state, {**point, "count": count}, data.get("message", ""))
            editor = {key: value for key, value in state.items()
                      if key not in {"messages", "last_edit", "preview", "memory", "history_excluded"}}
            editor.update(id=target, chat_id="editor:" + target, version=0, messages=copied)
            base = {key: value for key, value in point["state"].items() if key not in {"memory", "history_excluded"}}
            base.update(id=target, folder=main["folder"], version=0, stage="edit", messages=[], history_origin=origin)
            history.change(target, project, base, account, 1, "另做一版", editor_state=editor)
            return {"id": target, "folder": main["folder"]}
        if (m.data_dir(), video) in self.active:
            raise ValueError("这份视频正在处理，请等结果出来后再恢复")
        if data.get("latest") != latest:
            raise ValueError("刚刚又保存了修改，请重新打开历史版本确认")
        self.claim(account, space, video)
        event = {**who(account), "id": m.uid(), "role": "assistant", "text": "已恢复成选中的那一版。",
                 "memory_entry": True, "before_version": latest, "after_version": latest + 1}
        state.update(version=state["version"] + 1, messages=[*messages, event],
                     history_excluded=[*state.get("history_excluded", []), [count, len(messages)]])
        state.pop("last_edit", None)
        state.pop("preview", None)
        history.change(video, project, main, account, latest + 1, "恢复成之前保存的内容", event["id"], editor_state=state)
        return {"id": video, "folder": main["folder"]}

    def change_history(self, path, data, account, space, video, state, history, latest, point):
        content = deepcopy(point["state"])
        restored_project = deepcopy(point["project"])
        if path == "/api/history-copy":
            label = m.string(data.get("name") or (restored_project["name"][:90] + " · 另做一版"), 110).strip()
            if not label:
                raise ValueError("请给新视频起名")
            target = m.uid()
            restored_project["name"] = label
            origin = {"video": video, "number": point["number"], "title": point["project"]["name"], **who(account)}
            messages = versions.copy_messages(state, point, data.get("message", ""))
            content.update(id=target, folder=state["folder"], version=0, messages=messages, history_origin=origin)
            history.change(target, restored_project, content, account, 1, "另做一版")
        else:
            if (m.data_dir(), video) in self.active:
                raise ValueError("这份视频正在处理，请等结果出来后再恢复")
            if data.get("latest") != latest:
                raise ValueError("刚刚又保存了修改，请重新打开历史版本确认")
            self.claim(account, space, video)
            target = video
            events = list(state.get("messages", []))
            start = min(point["count"], len(events))
            excluded = [*content.get("history_excluded", []), [start, len(events)]]
            event = {**who(account), "id": m.uid(), "role": "assistant", "text": "已恢复成选中的那一版。",
                     "memory_entry": True, "before_version": latest}
            content.update(id=video, folder=state["folder"], version=state["version"] + 1,
                           messages=[*events, event], history_excluded=excluded)
            if state.get("history_origin"):
                content["history_origin"] = state["history_origin"]
            event["after_version"] = latest + 1
            history.change(video, restored_project, content, account, latest + 1,
                           "恢复成之前保存的内容", event["id"])
        return {"id": target, "folder": content["folder"]}

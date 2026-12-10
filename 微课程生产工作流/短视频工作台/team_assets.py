"""Reviewed copies of personal assets, stored outside the team's index until approved."""
import re
import shutil

import model as m
import production as flow
import visual_assets
from workspaces import Forbidden


def copy_file(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.{m.uid()}.tmp")
    try:
        shutil.copyfile(source, temp)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def copy_to_workspace(source, metadata):
    destination = m.data_dir() / "assets"
    key = metadata["id"]
    file = m.asset_file(destination, key, metadata["suffix"])
    record = destination / (key + ".json")
    if record.is_file():
        item = m.read_json(record)
        if item["sha256"] != metadata["sha256"] or item["suffix"] != metadata["suffix"]:
            raise ValueError("已有素材的格式与这份文件不同")
    else:
        item = metadata
    if not file.is_file():
        copy_file(source, file)
    if not record.is_file():
        m.save_json(record, item)
    return {**item, "path": file}


def personal_library(index):
    approved = {}
    for folder in flow.list_folders().values():
        for asset, meta in folder.get("visual_assets", {}).items():
            if meta.get("reusable") is True:
                approved[asset] = meta
    return {key: {**item, **approved[key]} if item.get("source") == visual_assets.CHAT_GENERATED else item
            for key, item in index.items()
            if item.get("source") != visual_assets.CHAT_GENERATED or key in approved}


def owned_asset(key, folder=None):
    index = m.asset_index()
    index = flow.scoped_index(folder, index) if folder else personal_library(index)
    item = index.get(key)
    if (not item or not re.fullmatch(r"upload-[a-f0-9]{18}", key)
            or item.get("source") == visual_assets.CHAT_GENERATED and item.get("reusable") is not True):
        raise ValueError("请选择个人库中的素材")
    return item["path"], {name: value for name, value in item.items()
                          if name not in {"path", "reusable", "source_folder", "asset"}}


class Reviews:
    def __init__(self, team_root, account, can_review):
        self.team_root = team_root
        self.directory = team_root / "asset-review"
        self.account = account
        self.can_review = can_review

    def public(self, row):
        return {key: value for key, value in row.items() if key != "asset"} | {
            "title": row["asset"]["title"], "kind": row["asset"]["kind"],
            "can_withdraw": row["applicant_id"] == self.account["user_id"] and row["status"] == "pending",
        }

    def list(self, mine=False):
        items = []
        for path in self.directory.glob("*.json"):
            row = m.read_json(path)
            own = row["applicant_id"] == self.account["user_id"]
            if own or (self.can_review and not mine):
                items.append(self.public(row))
        return sorted(items, key=lambda row: row["submitted"], reverse=True)[:200]

    def get(self, request_id):
        if not isinstance(request_id, str) or not re.fullmatch(r"[a-f0-9]{16}", request_id):
            raise ValueError("找不到这份入库申请")
        path = self.directory / (request_id + ".json")
        if not path.is_file():
            raise ValueError("找不到这份入库申请")
        row = m.read_json(path)
        if not self.can_review and row["applicant_id"] != self.account["user_id"]:
            raise Forbidden("只有申请人和本队资产库管理员可以查看")
        return path, row

    def media(self, request_id):
        _, row = self.get(request_id)
        suffix = row["asset"]["suffix"]
        return m.asset_file(self.directory, request_id, suffix), (m.IMAGE | m.AUDIO | m.VIDEO).get(suffix)

    def submit(self, source, metadata, note):
        key = m.uid()
        row = {"id": key, "asset": metadata, "status": "pending", "note": m.string(note, 500).strip(),
               "applicant": self.account["name"], "applicant_id": self.account["user_id"], "submitted": flow.now()}
        body = m.asset_file(self.directory, key, metadata["suffix"])
        copy_file(source, body)
        try:
            m.save_json(self.directory / (key + ".json"), row)
        except OSError:
            body.unlink(missing_ok=True)
            raise
        return self.public(row)

    def decide(self, request_id, choice, note=""):
        path, row = self.get(request_id)
        if choice not in ("approved", "returned", "withdrawn"):
            raise ValueError("请选择通过、退回或撤回")
        if choice == "withdrawn":
            if row["applicant_id"] != self.account["user_id"]:
                raise Forbidden("只有申请人可以撤回")
        elif not self.can_review:
            raise Forbidden("只有本队资产库管理员可以审核")
        if row["status"] == choice:
            return self.public(row)
        if row["status"] != "pending":
            raise ValueError("这份申请已处理")
        row.update(status=choice, reviewer=self.account["name"], reviewed=flow.now(),
                   result_note=m.string(note, 500).strip())
        if choice == "approved":
            metadata = row["asset"]
            source = m.asset_file(self.directory, request_id, metadata["suffix"])
            with m.use_account_data(self.team_root):
                item = copy_to_workspace(source, metadata)
                row["team_asset"] = item["id"]
        m.save_json(path, row)
        return self.public(row)

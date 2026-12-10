"""Select storyboard images and prepare requests for new character scenes."""

from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re

import model as m
import providers


GENERATED = "AI 生图"
CHAT_GENERATED = "对话生图"
PLAN = (
    '给已确认分镜挑选视觉素材。只有人物、具体情境、道具或示意图能帮助理解时才选图。'
    '流程、对比、结构、标题等由可编辑的 MG 图层表达，纯 MG 镜头不列出。'
    '分镜有 role 时须保留该角色身份。已有合适母版优先沿用；不可用别的角色冒充。'
    '优先选项目里用途匹配的图片，asset 必须是 library 中的 ID。refs 是用户本片主动引用的素材。'
    '如果需要展示具体的情境或角色动作，且库里找不到合适画面，scene_reference 填该角色的已确认人物参考图 ID，'
    'asset 留空，reason 解释为什么单个人物或 MG 不足以讲清这段。只有 character_reference 为 true 的图片能作场景参考。'
    '场景申请的 name 和 prompt 要描述新情境，明确主体、地点、动作与构图。现有人物已足够时不要申请。'
    '无合适素材且确实需要时填 name 和 prompt，prompt 具体描述主体、构图和用途，不生成品牌 Logo 或大段文字。'
    '适合下次视频调用的通用人物、场景和道具才填 reusable:true，镜头专属画面填 false。'
    'tags 用简短的主体、角色和用途关键词。每镜最多一张。同一素材跨镜时名称一致。'
    '返回 {"images":[{"shot":1,"asset":"已有图片 ID 或空字符串","name":"准确的素材名",'
    '"prompt":"缺图时的生图描述","scene_reference":"人物参考 ID 或空字符串","reason":"申请理由",'
    '"reusable":false,"tags":["标签"]}]}，shot 从 1 开始。'
)


def clean(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ""


def asset_labels(item):
    return [clean(value, 60) for value in (item.get("tags") or []) if clean(value, 60)]


def name_key(name):
    return re.sub(r"[\W_]+", "", name.casefold())


def is_character(item):
    return bool(item.get("role_id") and item.get("role_name")
                or item.get("source") == "正式资产库" and "人物母版" in item["title"])


def character_matches(role, item):
    names = [item.get("role_name") or "", Path(item["title"]).stem, *asset_labels(item)]
    return is_character(item) and (not role or any(name_key(role) == name_key(name) for name in names))


def match_image(name, images, *, role=False):
    label = name_key(name)
    if not label:
        return None
    for asset, item in images.items():
        if label in {name_key(item.get("role_name") or ""), name_key(Path(item["title"]).stem)}:
            return asset
    return next((asset for asset, item in images.items() if (not role or is_character(item))
                 and any(name_key(tag) == label for tag in asset_labels(item))), None)


def local_image(shot, images):
    text = " ".join(shot.get(field, "") for field in ("visual", "spoken", "screen"))
    for asset, item in images.items():
        title = Path(item["title"]).stem
        if len(title) >= 3 and re.search(r"(?<![a-zA-Z0-9])" + re.escape(title) + r"(?![a-zA-Z0-9])", text, re.I):
            return {"asset": asset, "name": title, "prompt": "", "reusable": False, "tags": []}
    return None


def library_images(index):
    return {asset: item for asset, item in index.items() if item["kind"] == "图片"
            and item.get("reusable") is not False and item.get("source") != "待审人物"}


def catalog(images):
    return [{"id": asset, "title": item["title"], "role": item.get("role_name"),
             "character_reference": is_character(item),
             "tags": asset_labels(item)[:12]} for asset, item in images.items()]


def plan_key(state, rows):
    content = [[{field: clean(row.get(field), 1200) for field in ("title", "spoken", "screen", "visual", "layout", "role", "root")}
                for row in rows], state.get("refs", [])]
    return hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def validate_items(result, count):
    planned = {}
    for item in m.entries(result["images"], count):
        if not isinstance(item, dict):
            raise ValueError("素材规划须按镜头返回对象")
        shot = item.get("shot")
        if type(shot) is not int or not 1 <= shot <= count or shot in planned:
            raise ValueError("素材规划的镜头编号无效")
        planned[shot] = item
    return planned


def plan_images(state, rows, images, enabled, *, planned=None):

    proposal, issue = {}, ""
    if planned is not None:
        proposal = planned
    elif images or enabled:
        try:
            _, proposal = providers.structured(PLAN, {
                "brief": clean(state.get("brief"), 1000),
                "refs": [asset for asset in state.get("refs", []) if asset in images],
                "shots": [{"shot": i, **{field: clean(row.get(field), 420) for field in
                           ("title", "spoken", "screen", "visual", "layout", "role")}}
                          for i, row in enumerate(rows, 1)],
                "library": catalog(images),
            }, lambda result: validate_items(result, len(rows)))
        except ValueError:
            issue = "素材规划模型暂不可用，已用角色和素材名称继续匹配"
    needs = []
    for i, row in enumerate(rows, 1):
        item = (proposal or {}).get(i, {})
        role = row.get("role", "")
        name = clean(item.get("name"), 100)
        asset = clean(item.get("asset"), 100)
        prompt = clean(item.get("prompt"), 1300)
        tags = item.get("tags")
        tags = [clean(tag, 40) for tag in tags[:10] if clean(tag, 40)] if isinstance(tags, list) else []
        reference = clean(item.get("scene_reference"), 100)
        if reference and (asset not in images or is_character(images[asset])):
            original = images.get(reference)
            if not original or not character_matches(role, original):
                reference = match_image(role, {asset: value for asset, value in images.items() if is_character(value)}, role=True)
            if reference and prompt:
                needs.append({"scene_reference": reference, "role": role, "name": name or row["title"] or "分镜场景",
                              "prompt": prompt, "reason": clean(item.get("reason"), 280)})
            else:
                needs.append({"asset": reference, "name": role, "role": role, "prompt": "",
                              "tags": [], "reusable": False} if reference else local_image(row, images))
            continue
        name = role or name
        if role:
            prompt = prompt or f"可复用的角色素材：{role}。与分镜风格一致，单人，主体完整，简洁纯色背景。"
        if asset in images or name and (role or prompt or match_image(name, images)):
            needs.append({"asset": asset, "name": name or images[asset]["title"][:100],
                          "role": role, "prompt": prompt, "tags": tags,
                          "reusable": item.get("reusable") is True or bool(role and "reusable" not in item)})
        else:
            needs.append(local_image(row, images))
    return needs, issue


def choose_image(need, images):
    role = need.get("role")
    same = match_image(need["name"], images, role=bool(role))
    selected = images.get(need["asset"])
    if role and selected and selected.get("role_name") and need["asset"] != same:
        selected = None
    if role and same:
        return same
    return need["asset"] if selected else same


def checked_image(raw):
    from PIL import Image
    try:
        with Image.open(BytesIO(raw)) as picture:
            suffix = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}.get(picture.format)
            if not suffix:
                raise ValueError("生图结果的图片格式无效")
            picture.load()
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("生图服务返回的图片无法完整解码") from exc
    return suffix, raw


def render_image(need):
    prompt = ("为短视频生成一张独立视觉素材。主体清晰，画面留白，无大段文字、字幕、水印。\n"
              f"素材：{need['name']}\n画面：{need['prompt']}")
    _, raw = providers.role_image(prompt, fast=not need.get("role"))
    return checked_image(raw)


def scene_application(shot, title, reference, original, need):
    return {"shot": shot, "shot_title": title, "reference": reference, "reference_title": original["title"],
            "reference_sha256": original["sha256"], "name": need["name"], "prompt": need["prompt"],
            "reason": need.get("reason") or "本镜需要展示角色在具体情境中的动作。"}


def generate_scene(request, index):
    original = library_images(index).get(request["reference"])
    if not original or not is_character(original):
        raise ValueError("这张人物参考已不可用，请重新选择已确认的人物资产。")
    if original["sha256"] != request["reference_sha256"] or m.file_sha256(original["path"]) != request["reference_sha256"]:
        raise ValueError("人物参考已更新，请用当前人物图重新发起申请。")
    prompt = ("用这张参考图生成一张用于微课分镜的独立场景图。保持同一角色的面容、发型和主要服装特征。"
              "用环境和动作表达讲解内容，主体清晰，无文字、Logo、字幕或水印。\n" + request["prompt"])
    _, raw = providers.role_image(prompt, original["path"])
    suffix, raw = checked_image(raw)
    item = m.register_asset(request["name"] + suffix, raw, GENERATED)
    return item["id"]


def prepare(state, index, report, *, overrides=None):
    images = library_images(index)
    storyboard = state["drafts"]["storyboard"]
    rows = storyboard["shots"]
    key = plan_key(state, rows)
    previous = state["drafts"].get("roles", {}).get("media") or {}
    if previous and (previous.get("key", key) != key or len(previous.get("needs", [])) != len(rows)):
        previous = {}
    enabled = providers.capabilities().get("image")
    if previous and not previous["planning_error"]:
        needs, issue = previous["needs"], ""
    else:
        planned = storyboard.get("image_plan") or {}
        items = None
        if planned.get("key") == key:
            try:
                items = validate_items(planned, len(rows))
            except (ValueError, TypeError, KeyError):
                pass
        needs, issue = plan_images(state, rows, images, enabled, planned=items)

    selections, grouped, generated, errors = {}, {}, {}, {}
    placements, requests = [None] * len(rows), []
    prior_requests = {item["shot"]: item for item in previous.get("scene_requests", [])}
    for i, need in enumerate(needs):
        if not need:
            continue
        if (reference := need.get("scene_reference")) is not None:
            role = need["role"]
            reference = (overrides or {}).get(role, reference)
            original = images.get(reference)
            if not original or not character_matches(role, original):
                continue
            application = scene_application(i + 1, rows[i]["title"], reference, original, need)
            prior = prior_requests.get(i + 1, {})
            if all(prior.get(key) == value for key, value in application.items()):
                application = prior
            else:
                application.update(id=m.uid(), status="pending")
            requests.append(application)
            last = previous["placements"][i] if prior else None
            adopted = (application.get("candidate") if last and last.get("status") == "adopted"
                       and last.get("scene_request") == application["id"] else None)
            adopted = adopted if adopted in index else None
            placements[i] = {"asset": adopted or reference, "name": need["name"] if adopted else original["title"],
                             "reference": reference, "status": "adopted" if adopted else "reuse",
                             "scene_request": application["id"]}
            continue
        group = ("role", name_key(need["role"])) if need.get("role") else (
            "image", name_key(need["name"]), "" if need["reusable"] else need["prompt"])
        grouped.setdefault(group, []).append(i)
    pending = {}
    for group, slots in grouped.items():
        role = needs[slots[0]].get("role")
        if role and overrides and role in overrides:
            selections[group] = {"asset": overrides[role], "status": "reuse"}
            continue
        matches = [choose_image(needs[i], images) for i in slots]
        if asset := next((asset for asset in matches if asset), None):
            selections[group] = {"asset": asset, "status": "reuse"}
        else:
            prior = next((item for i in slots if i < len(previous.get("placements", []))
                          and needs[i] == previous["needs"][i]
                          and (item := previous["placements"][i]) and item["asset"] in index), None)
            if prior:
                selections[group] = prior
            elif need := next((needs[i] for i in slots if needs[i]["prompt"]), None):
                pending[group] = need
            else:
                errors[group] = "项目中没有找到此素材"

    if pending and not enabled:
        errors.update(dict.fromkeys(pending, "生图未配置，当前镜头使用 MG 图解"))
    elif pending:
        count = len(pending)
        report(1, f"正在生成缺少的 {count} 张图片 · 0 / {count}")
        with ThreadPoolExecutor(max_workers=min(3, count)) as pool:
            jobs = {pool.submit(render_image, need): group for group, need in pending.items()}
            for finished, job in enumerate(as_completed(jobs), 1):
                group = jobs[job]
                need = pending[group]
                try:
                    suffix, raw = job.result()
                    item = m.register_asset(need["name"] + suffix, raw, GENERATED)
                    asset = item["id"]
                    existing = index.get(asset)
                    if existing and existing.get("reusable") is not False:
                        selections[group] = {"asset": asset, "status": "reuse"}
                    else:
                        info = {"title": need["name"], "reusable": need["reusable"],
                                "tags": list(dict.fromkeys([need["name"], *need["tags"]]))}
                        if need.get("role") and need["reusable"]:
                            info.update(role_name=need["role"], role_id=m.uid())
                        info = generated.setdefault(asset, info)
                        index[asset] = {**m.find_asset(asset), **info}
                        selections[group] = {"asset": asset, "status": "stored" if info["reusable"] else "video"}
                except (ValueError, OSError, KeyError, TypeError, IndexError, ImportError) as exc:
                    errors[group] = ("生图依赖 Pillow 未安装" if isinstance(exc, ImportError) else
                                     str(exc) if isinstance(exc, ValueError) else "图片生成或保存失败")
                report(1, f"正在准备缺少的图片 · {finished} / {count}")

    failures = []
    for group, slots in grouped.items():
        if group in selections:
            for i in slots:
                placements[i] = {"name": needs[i]["name"], **selections[group]}
        if group in errors:
            failures.append({"name": needs[slots[0]]["name"], "detail": errors[group]})
    return {"key": key, "needs": needs, "placements": placements, "failures": failures, "planning_error": issue,
            "scene_requests": requests}, generated

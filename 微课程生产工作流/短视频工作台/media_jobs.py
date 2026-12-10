"""Submit and execute the workbench's media and export jobs."""
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import threading
from itertools import chain

import jobs
import model as m
import production as flow
import providers


WAN_LIMIT = 40
WAN_INTERVAL = 15
OS_ENV = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "TEMP", "TMP",
          "TMPDIR", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES",
          "PROGRAMFILES(X86)", "PROGRAMDATA", "LANG", "DISPLAY", "WAYLAND_DISPLAY",
          "XDG_RUNTIME_DIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
          "STUDIO_CHROMIUM", "STUDIO_RENDER_THREADS", "PLAYWRIGHT_BROWSERS_PATH"}


def renderer_env():
    env = {key: value for key, value in os.environ.items() if key.upper() in OS_ENV or key.startswith("LC_")}
    return {**env, "MICROCOURSE_FFMPEG": m.ff("ffmpeg"), "MICROCOURSE_FFPROBE": m.ff("ffprobe")}


class MediaJobs:
    def __init__(self, root, project_lock, announce=None):
        self.root = root
        self.project_lock = project_lock
        self.announce = announce
        self.queue = jobs.Queue(root / "jobs")

    def start(self, stop):
        self.import_wan_jobs()
        workers = []
        for kind, handle in (("export", self.render), ("wan", self.generate_wan)):
            worker = threading.Thread(target=self.queue.run, args=(kind, handle, stop),
                                      name=f"studio-{kind}", daemon=True)
            worker.start()
            workers.append(worker)
        return workers

    def import_wan_jobs(self):
        for path in (self.root / "wan-jobs").glob("*.json"):
            if not re.fullmatch(r"[a-z0-9-]{1,64}", path.stem):
                continue
            try:
                state = m.read_json(path)
                if state["status"] in {"submitting", "running", "paused"} and not state.get("task_id"):
                    state.update(status="failed", error="旧万相任务未留下任务编号，请先到百炼控制台核对")
                elif state["status"] == "submitting":
                    state["status"] = "running"
                task = hashlib.sha256(f"legacy-wan:{path.stem}".encode()).hexdigest()[:16]
                self.queue.enqueue(task, "wan", path.stem, {"folder": flow.folder_of(path.stem)}, state,
                                   importing=True)
            except (OSError, KeyError, TypeError, ValueError):
                logging.warning("Could not read a legacy Wan job")

    def wan(self, project, folder, *, spec=None, request_id="", resume=False):
        if (not (self.root / "projects" / (project + ".json")).is_file()
                or flow.folder_of(project) != folder):
            raise ValueError("视频项目不存在或不属于当前文件夹")
        previous = self.queue.latest("wan", project)
        if resume:
            task = self.queue.resume("wan", project)
        elif spec is not None:
            task_id = hashlib.sha256(f"wan:{project}:{request_id}".encode()).hexdigest()[:16] if request_id else m.uid()
            accepted = self.queue.get(task_id, "wan")
            if accepted:
                if accepted.payload.get("spec") != list(spec):
                    raise ValueError("此请求编号已对应其他生成内容")
                task = accepted
            elif previous and previous.state["status"] in (*jobs.ACTIVE, "paused"):
                task = previous
            else:
                if not providers.capabilities()["wan_video"]:
                    raise ValueError("请先配置百炼万相服务")
                payload = {"folder": folder, "spec": list(spec), "host": providers.bailian_host(),
                           "model": os.getenv("BAILIAN_VIDEO_MODEL", "")}
                task = self.queue.enqueue(task_id, "wan", project, payload, {"status": "queued"},
                                          reuse=(*jobs.ACTIVE, "paused"))
        else:
            task = previous
        if not task:
            return {"status": "idle"}
        if self.announce and task.state["status"] in jobs.ACTIVE:
            self.announce("wan", self)
        state = {name: task.state[name] for name in ("status", "task_id", "asset", "error") if name in task.state}
        if state["status"] == "running" and task.state.get("submitting"):
            state["status"] = "submitting"
        return {"id": task.id, **state}

    def generate_wan(self, job):
        state = {**job.state, "status": "running", "error": ""}
        try:
            task_id = state.get("task_id")
            if job.payload.get("host", providers.bailian_host()) != providers.bailian_host():
                raise ValueError("请切回提交任务时的百炼业务空间")
            if not task_id:
                if state.get("submitting"):
                    raise ValueError("上次提交中断，未能保存远端任务编号")
                state["submitting"] = True
                self.queue.update(job.id, state)
                task_id = providers.wan_submit(*job.payload["spec"], model=job.payload["model"])
                state.update(task_id=task_id, submitting=False)
                self.queue.update(job.id, state)
            result = providers.wan_check(task_id)
            status = result["task_status"]
            if status == "SUCCEEDED":
                raw = providers.wan_download(result)
                item = m.register_asset("万相镜头.mp4", raw, "百炼万相")
                with self.project_lock:
                    flow.add_assets(job.payload["folder"], [item["id"]])
                state.update(status="done", asset=m.public_asset(item))
            elif status in {"PENDING", "RUNNING"}:
                state["polls"] = state.get("polls", 0) + 1
                if state["polls"] < WAN_LIMIT:
                    self.queue.update(job.id, state, delay=WAN_INTERVAL)
                    return
                state.update(status="paused", error="万相仍在生成，可继续查询原任务")
            else:
                code = result.get("code", status)
                state.update(status="failed", error=f"万相任务未完成（{code}），请检查模型权限和提示词")
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
            hint = str(exc) if isinstance(exc, ValueError) else "请检查模型返回格式或 FFprobe 安装"
            if state.get("task_id"):
                state.update(status="paused", error=f"查询或保存中断，可继续原任务。{hint}")
            else:
                state.update(status="failed", error=f"生成请求未确认，请到百炼控制台核对后再提交。{hint}")
        self.queue.update(job.id, state)

    def export(self, project, index, release, *, scope=""):
        required = required_assets(project)
        asset_versions = {key: [index[key]["path"].suffix.lower(), index[key].get("sha256")] for key in required}
        key = json.dumps([project,release,asset_versions],sort_keys=True,ensure_ascii=False).encode()
        payload = {"fingerprint": hashlib.sha256(key).hexdigest()}
        existing = self.queue.finished("export",scope,payload)
        if existing and self.export_matches(existing.id, project, release, required, index):
            return {"id": existing.id, **self.export_status(existing.id)}
        task_id = m.uid()
        folder = self.root / "exports" / task_id
        folder.mkdir(parents=True)
        try:
            save_snapshot(folder, project, index, release)
            state = {"status": "queued", "frames": 0}
            task = self.queue.enqueue(task_id, "export", scope, payload, state, reuse=jobs.ACTIVE if scope else ())
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        if task.id != task_id:
            shutil.rmtree(folder, ignore_errors=True)
        if self.announce:
            self.announce("export", self)
        return {"id": task.id, **task.state}

    def export_matches(self, task_id, project, release, required, index):
        folder = self.root / "exports" / task_id
        try:
            snapshot = m.read_json(folder / "snapshot.json")
            report = m.read_json(folder / "report.json")
            if snapshot["project"] != project or snapshot["workflow_release"] != release:
                return False
            if not report.get("decode_ok") or report["asset_sha256"] != snapshot["asset_sha256"]:
                return False
            if project["captions"] and not (folder / "subtitles.srt").is_file():
                return False
            if not (folder / "frame-0.jpg").is_file():
                return False
            if m.file_sha256(folder / "font.ttf") != m.file_sha256(m.FONT):
                return False
            if not all(m.file_sha256(index[key]["path"]) == snapshot["asset_sha256"][key] for key in required):
                return False
            return m.file_sha256(folder / "video.mp4") == report["video_sha256"]
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def export_status(self, task_id):
        if not re.fullmatch(r"[a-f0-9]{16}", task_id):
            raise FileNotFoundError
        folder = self.root / "exports" / task_id
        task = self.queue.get(task_id, "export")
        state = dict(task.state) if task else m.read_json(folder / "job.json")
        if not task and state["status"] == "running":
            state.update(status="failed", error="旧版渲染未完成，请重新发起导出")
        state["log"] = f"/export/{task_id}/render.log"
        if state["status"] == "done":
            state.update(video=f"/export/{task_id}/video.mp4", report=f"/export/{task_id}/report.json",
                         captions=f"/export/{task_id}/subtitles.srt" if (folder / "subtitles.srt").exists() else None)
        return state

    def render(self, job):
        folder = self.root / "exports" / job.id
        # Only this attempt can publish to the export root. An interrupted Node
        # process may still finish writing inside its own attempt directory.
        attempt = folder / (".attempt-" + m.uid())
        state = {"status": "running", "frames": 0}
        try:
            attempt.mkdir()
            self.queue.update(job.id, state)
            with (folder / "render.log").open("w", encoding="utf-8") as log:
                command = ["node", str(m.HERE / "render.mjs"), str(folder), str(attempt)]
                with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True, encoding="utf-8", errors="replace", env=renderer_env(),
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
                    for line in process.stdout:
                        log.write(line)
                        log.flush()
                        if match := re.fullmatch(r"PROGRESS (\d+) (\d+)\s*", line):
                            state.update(frames=int(match[1]), total=int(match[2]))
                            self.queue.update(job.id, state)
                    if process.wait():
                        if (ffmpeg_log := attempt / "ffmpeg.log").is_file():
                            log.write("\nFFmpeg:\n" + ffmpeg_log.read_text(encoding="utf-8", errors="replace")[-5000:])
                        raise ValueError("渲染失败，详情请查看导出日志")
            report = m.read_json(attempt / "report.json")
            if not report.get("decode_ok") or not (attempt / "video.mp4").stat().st_size:
                raise ValueError("渲染产物未通过检查")
            for file in attempt.iterdir():
                if file.name in {"video.mp4", "subtitles.srt", "report.json", "ffmpeg.log"} or re.fullmatch(
                        r"frame-\d+\.jpg", file.name):
                    file.replace(folder / file.name)
            state.update(status="done", frames=report["frames"], total=report["frames"])
        except (OSError, KeyError, ValueError, subprocess.SubprocessError) as exc:
            state.update(status="failed", error=str(exc) if isinstance(exc, ValueError) else "渲染未完成，请检查运行依赖和导出日志")
        self.queue.update(job.id, state)
        shutil.rmtree(attempt, ignore_errors=True)


class AccountMediaJobs:
    """Run two workers across private and team queues in round-robin order."""
    def __init__(self, root, project_lock):
        self.root = root
        self.project_lock = project_lock
        self.lock = threading.Lock()
        self.accounts = {}
        self.pending = {"export": {}, "wan": {}}

    def for_account(self, root):
        with self.lock:
            if root not in self.accounts:
                self.accounts[root] = MediaJobs(root, self.project_lock, self.schedule)
            return self.accounts[root]

    def schedule(self, kind, media):
        with self.lock:
            self.pending[kind].setdefault(media.root, media)

    def start(self, stop):
        paths = chain.from_iterable((self.root / kind).glob("*/*/jobs/jobs.sqlite3")
                                    for kind in ("accounts", "teams"))
        for path in paths:
            root = path.parents[1]
            if not all(re.fullmatch(r"[a-f0-9]{32}", name) for name in (root.name, root.parent.name)):
                continue
            try:
                media = self.for_account(root)
                for kind in self.pending:
                    if media.queue.pending(kind):
                        self.schedule(kind, media)
            except (OSError, sqlite3.Error):
                logging.error("An account media queue could not be restored")
        workers = [threading.Thread(target=self.consume, args=(kind, stop), name=f"studio-{kind}", daemon=True)
                   for kind in self.pending]
        for worker in workers:
            worker.start()
        return workers

    def consume(self, kind, stop):
        outstanding = self.pending[kind]
        while not stop.is_set():
            with self.lock:
                media_list = tuple(outstanding.values())
            for media in media_list:
                if stop.is_set():
                    return
                try:
                    handle = media.render if kind == "export" else media.generate_wan
                    with m.use_account_data(media.root):
                        worked = media.queue.run_one(kind, handle)
                    with self.lock:
                        outstanding.pop(media.root, None)
                        if media.queue.pending(kind):
                            outstanding[media.root] = media
                    if worked:
                        break
                except (OSError, sqlite3.Error):
                    logging.error("An account media queue is unavailable for %s", kind)
            else:
                stop.wait(.45)


def required_assets(project):
    required = {layer["asset"] for shot in project["scenes"] for layer in shot["layers"] if layer["type"] == "image"}
    required.update(shot["asset"] for shot in project["scenes"] if shot.get("asset"))
    required.update(clip["asset"] for clip in project["audio"])
    required.update(holder["background"]["asset"] for holder in [project, *project["scenes"]]
                    if holder.get("background", {}).get("asset"))
    for shot in project["scenes"]:
        required.update(patch["fields"]["background"]["asset"] for patch in shot.get("changes", [])
                        if patch["fields"].get("background", {}).get("asset"))
        required.update(patch["fields"]["asset"] for layer in shot["layers"] for patch in layer.get("changes", [])
                        if patch["fields"].get("asset"))
    return sorted(required)


def save_snapshot(folder, project, index, release):
    (folder / "media").mkdir()
    filenames, hashes = {}, {}
    for key in required_assets(project):
        item = index[key]
        source = item["path"]
        relative = f"media/{key}{source.suffix.lower()}"
        copied = folder / relative
        shutil.copyfile(source, copied)
        digest = m.file_sha256(copied)
        if item.get("sha256") and item["sha256"] != digest:
            raise ValueError("素材指纹变化：" + item["title"])
        filenames[key], hashes[key] = relative, digest
    for name in ("scene.js", "scene.css", "render.html"):
        shutil.copyfile(m.HERE / name, folder / name)
    shutil.copyfile(m.FONT, folder / "font.ttf")
    m.save_json(folder / "snapshot.json", {"project": project, "assets": filenames,
                "asset_sha256": hashes, "workflow_release": release})

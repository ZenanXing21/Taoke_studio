"""Behavior that must survive a server restart and a flat video import."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

import edits
import jobs
from media_jobs import MediaJobs, renderer_env
import model as m
import production as flow
import providers
import server
import video_import


class MediaJobTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for setting, value in (("DATA", self.root), ("LIBRARY", self.root / "inactive-library")):
            override = patch.object(m, setting, value)
            override.start()
            self.addCleanup(override.stop)
        self.media = MediaJobs(self.root, server.LOCK)

    def test_exports_keep_frozen_inputs_and_order_after_restart(self):
        project = m.normalize_project({"name": "固定快照", "scenes": [{"duration": 1}]}, {})
        first = self.media.export(project, {}, "test")
        original = self.media.queue.claim("export")
        self.assertEqual(original.id, first["id"])
        project["name"] = "新名称"
        second = self.media.export(project, {}, "test")
        reopened = MediaJobs(self.root, server.LOCK)
        self.assertEqual(reopened.export_status(second["id"])["status"], "queued")
        recovered = reopened.queue.claim("export")
        self.assertEqual(recovered.id, first["id"])
        self.assertEqual(recovered.state["status"], "running")
        snapshot = m.read_json(self.root / "exports" / recovered.id / "snapshot.json")
        self.assertEqual(snapshot["project"]["name"], "固定快照")
        reopened.queue.update(recovered.id, {"status": "done"})
        self.assertEqual(reopened.queue.claim("export").id, second["id"])

    def test_repeated_export_reuses_verified_output_and_rechecks_inputs(self):
        path = self.root / "reference.png"
        path.write_bytes(b"first")
        index = {"ref": {"path": path, "kind": "图片", "title": "图"}}
        project = m.normalize_project({"scenes": [{"duration": 1, "layers": [
            {"type": "image", "asset": "ref"}]}]}, index)
        first = self.media.export(project, index, "test")
        destination = self.root / "exports" / first["id"]
        video = destination / "video.mp4"
        video.write_bytes(b"completed output")
        (destination / "frame-0.jpg").write_bytes(b"thumbnail")
        m.save_json(destination / "report.json", {"decode_ok": True,
            "asset_sha256": {"ref": m.file_sha256(path)}, "video_sha256": m.file_sha256(video)})
        self.media.queue.update(first["id"], {"status": "done", "frames": 30, "total": 30})
        with patch("media_jobs.save_snapshot") as copy_snapshot:
            again = self.media.export(project, index, "test")
            copy_snapshot.assert_not_called()
        self.assertEqual((again["id"], again["status"]), (first["id"], "done"))
        self.assertIn("video", again)
        path.write_bytes(b"edited")
        changed = self.media.export(project, index, "test")
        self.assertNotEqual(changed["id"], first["id"])
        self.assertEqual(changed["status"], "queued")

    def test_two_local_workers_cannot_own_the_same_lane(self):
        lock = self.media.queue.folder / "wan.lock"
        with lock.open("a+b") as first, lock.open("a+b") as second:
            self.assertTrue(jobs.claim_worker(first))
            try:
                self.assertFalse(jobs.claim_worker(second))
            finally:
                jobs.release_worker(first)
            self.assertTrue(jobs.claim_worker(second))
            jobs.release_worker(second)

    def test_wan_resumes_known_id_and_reuses_the_client_request(self):
        state, _ = flow.create_video(flow.DEFAULT, "短片", "16:9", production=False)
        project = state["id"]
        env = {"BAILIAN_API_KEY": "test", "BAILIAN_WORKSPACE_ID": "test-workspace",
               "BAILIAN_VIDEO_MODEL": "wan-test"}
        spec = ("生成镜头", "16:9", 6, "")
        with patch.dict(os.environ, env), patch("media_jobs.WAN_INTERVAL", 0), patch.object(
                providers, "wan_submit", return_value="remote-id") as submit, patch.object(
                providers, "wan_check", side_effect=[{"task_status": "RUNNING"}, {"task_status": "SUCCEEDED"}]
                ) as check, patch.object(providers, "wan_download", return_value=b"video"), patch.object(
                    m, "register_asset", return_value={"id": "fixture", "kind": "视频"}):
            initial = self.media.wan(project, flow.DEFAULT, spec=spec, request_id="a" * 32)
            self.media.generate_wan(self.media.queue.claim("wan"))
            reopened = MediaJobs(self.root, server.LOCK)
            running = reopened.wan(project, flow.DEFAULT)
            self.assertEqual(running["task_id"], "remote-id")
            reopened.generate_wan(reopened.queue.claim("wan"))
            done = reopened.wan(project, flow.DEFAULT, spec=spec, request_id="a" * 32)
            self.assertEqual((done["id"], done["status"]), (initial["id"], "done"))
            self.assertIn("fixture", flow.folder_info(flow.DEFAULT)["assets"])
            submit.assert_called_once_with(*spec, model="wan-test")
            self.assertEqual([call.args for call in check.call_args_list], [("remote-id",), ("remote-id",)])

    def test_interrupted_wan_submit_is_not_repeated(self):
        self.media.queue.enqueue("orphan", "wan", "project", {},
                                 {"status": "running", "submitting": True})
        with patch.object(providers, "wan_submit") as submit:
            self.media.generate_wan(self.media.queue.claim("wan"))
        submit.assert_not_called()
        self.assertEqual(self.media.queue.get("orphan", "wan").state["status"], "failed")

    def test_renderer_subprocess_gets_runtime_settings_without_provider_keys(self):
        env = {"BAILIAN_API_KEY": "secret", "DEEPSEEK_API_KEY": "secret", "ARK_API_KEY": "secret",
               "STUDIO_CHROMIUM": "chrome", "PATH": "os-path"}
        with patch.dict(os.environ, env, clear=True), patch.object(m, "ff", side_effect=lambda name: name):
            self.assertEqual(renderer_env(), {"STUDIO_CHROMIUM": "chrome", "PATH": "os-path",
                                             "MICROCOURSE_FFMPEG": "ffmpeg", "MICROCOURSE_FFPROBE": "ffprobe"})

    def test_video_upload_restores_layers_from_matching_export_only(self):
        path = self.root / "exports" / ("a" * 16)
        m.save_json(path / "report.json", {"decode_ok": True, "video_sha256": "hash"})
        original = m.normalize_project({"scenes": [{"layers": [
            {"type": "text", "id": "headline", "text": "可编辑标题", "motion": "rise"}]}]}, {})
        m.save_json(path / "snapshot.json", {"project": original, "assets": {}, "asset_sha256": {}})
        restored, _ = video_import.restore_export("hash", "恢复工程")
        self.assertEqual(restored["scenes"], original["scenes"])
        self.assertEqual(restored["name"], "恢复工程")
        self.assertIsNone(video_import.restore_export("other", "同名文件"))

    def test_visual_edit_is_applied_as_layers_only_inside_the_selection(self):
        index = {"video": {"kind": "视频", "seconds": 5}}
        project = m.normalize_project({"scenes": [{"duration": 4, "asset": "video", "offset": .5}]}, index)
        data = {"project": project, "start": 1, "end": 2, "tracks": ["main", "mg"],
                "prompt": "替换视频中的标题", "source_frame": True}
        rows = [{"type": "shape", "name": "遮盖", "color": "#121212"},
                {"type": "text", "text": "新标题", "color": "#ffffff"}]
        with patch.object(edits, "sample_frame", return_value=b"jpeg") as sample, patch.object(
                providers, "frame_layers", return_value=("bailian", rows)):
            result = edits.propose(data, index)["project"]
            sample.assert_called_once()
            self.assertEqual(sample.call_args.args[:3], (index["video"], 2, "16:9"))
        original, output = project["scenes"][0], result["scenes"][0]
        self.assertFalse(original["layers"])
        self.assertEqual(output["asset"], original["asset"])
        self.assertEqual([(item["type"], item["start"], item["end"]) for item in output["layers"]],
                         [("shape", 1, 2), ("text", 1, 2)])
        with self.assertRaisesRegex(ValueError, "主画面"):
            edits.propose({**data, "tracks": ["mg"]}, index)

    def test_slow_model_step_does_not_block_other_projects(self):
        first, _ = flow.create_video(flow.DEFAULT, "慢项目", "16:9")
        second, _ = flow.create_video(flow.DEFAULT, "第二个项目", "16:9")
        ready, release = threading.Event(), threading.Event()

        def draft(state, index, *, on_write=None):
            on_write()
            ready.set()
            if not release.wait(3):
                raise RuntimeError("test timeout")
            return {"text": "草稿"}

        with patch.object(flow, "script_draft", side_effect=draft), ThreadPoolExecutor() as threads:
            waiting = threads.submit(server.production_step, {"id": first["id"], "version": 0, "action": "draft"},
                                     flow.DEFAULT, {})
            try:
                self.assertTrue(ready.wait(2))
                with server.LOCK:
                    step = dict(server.ACTIVE_STEPS[m.data_dir(), first["id"]])
                self.assertEqual((step["step"], step["total"], step["detail"]), (1, 3, "正在撰写口播稿"))
                change = {"id": second["id"], "version": 0, "action": "approve", "text": "确认"}
                commit = threads.submit(server.production_step, change, flow.DEFAULT, {})
                self.assertEqual(commit.result(timeout=2)["state"]["stage"], "audio")
            finally:
                release.set()
            self.assertEqual(waiting.result(timeout=2)["state"]["drafts"]["script"]["text"], "草稿")
            self.assertNotIn((m.data_dir(), first["id"]), server.ACTIVE_STEPS)


if __name__ == "__main__":
    unittest.main()

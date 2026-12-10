from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import model as m
import production as flow
import server
import video_chat


class VideoChatTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for name, path in (("DATA", Path(temp.name)), ("LIBRARY", Path(temp.name) / "library")):
            override = patch.object(m, name, path)
            override.start()
            self.addCleanup(override.stop)
        self.chat, self.original = flow.create_video(flow.DEFAULT, "上传视频的对话", "16:9", conversation=True)
        self.first, self.second = ("upload-" + number * 18 for number in ("1", "2"))
        for key, title in ((self.first, "开场示例.mp4"), (self.second, "产品介绍.mp4")):
            m.save_json(m.DATA / "assets" / (key + ".json"), {
                "id": key, "title": title, "kind": "视频", "suffix": ".mp4", "seconds": 40})

    def send(self, text, identity, refs=()):
        latest = flow.read_state(self.chat["id"])
        return server.chat_turn({"id": latest["id"], "request_id": identity, "text": text,
                                 "refs": list(refs), "version": latest["version"]}, flow.DEFAULT, None)

    def test_attachment_and_reference_only_do_not_import_or_call_models(self):
        with patch("server.open_editable_video") as upload, patch("providers.structured") as language:
            for i, command in enumerate(("", "这个只做参考，先不改")):
                response = self.send(command, f"hold-{i}", [self.first])
                self.assertEqual(response["state"]["messages"][-1]["artifact"]["kind"], "source-material")
                self.assertEqual(response["state"]["stage"], "script")
                self.assertEqual(response["project"], self.original)
            upload.assert_not_called()
            language.assert_not_called()

    def test_natural_follow_up_opens_the_right_attached_video(self):
        self.send("", "attach", [self.first, self.second])
        with patch("server.open_editable_video", return_value={"id": "new", "mode": "snapshot"}) as upload:
            uncertain = self.send("帮我剪一下", "uncertain")
            self.assertIn("请指定", uncertain["state"]["messages"][-1]["text"])
            upload.assert_not_called()
            opened = self.send("第二个帮我剪一下", "selected")
        self.assertEqual(upload.call_args.args[1]["id"], self.second)
        self.assertEqual(opened["state"]["messages"][-1]["artifact"],
                         {"kind": "editable-video", "project": "new", "mode": "snapshot", "copilot": False})

    def test_intent_model_can_select_a_source_from_two_attachments(self):
        def route(_instruction, data, validate, **_options):
            self.assertEqual([item["id"] for item in data["candidate_videos"]], [self.first, self.second])
            return "fixture", validate({"intent": "request", "action": "open-source-video", "video_ids": [self.second]})

        with patch("providers.capabilities", return_value={"bailian": True}), \
                patch("providers.structured", side_effect=route) as model, \
                patch("server.open_editable_video", return_value={"id": "new", "mode": "recreated"}) as upload:
            self.send("第二份我要把里面的字和卡片都拆出来自己调", "semantic-open", [self.first, self.second])
        model.assert_called_once()
        self.assertEqual(upload.call_args.args[1]["id"], self.second)

    def test_concrete_edit_arrives_as_a_proposal_in_copilot(self):
        timeline = m.normalize_project({"scenes": [{"name": "开场", "duration": 4}]}, {})
        request = "帮我给这个视频加一个全片进度条，其他镜头不用改"
        with patch("video_recreate.recreate", return_value=(timeline, [], "snapshot", [])):
            result = self.send(request, "progress-edit", [self.first])
        self.assertEqual(result["project"], self.original)
        target = result["state"]["messages"][-1]["artifact"]
        self.assertTrue(target["copilot"])
        self.assertEqual(flow.read_state(target["project"])["messages"], [])
        opened = flow.read_chat(target["project"], "editor")
        self.assertEqual(opened["messages"][0]["text"], request)
        edit = opened["messages"][-1]["artifact"]
        self.assertEqual(edit["kind"], "video-edit")
        self.assertIn("progress_bar", edit["project"])
        self.assertEqual(edit["project"]["scenes"], timeline["scenes"])
        self.assertNotIn("progress_bar", m.read_json(flow.timeline_path(opened["id"])))

    def test_reference_reads_images_and_feeds_observations_into_new_storyboard(self):
        def interpret(frames, instruction, data, **options):
            self.assertEqual(len(frames), 4)
            self.assertTrue(all(0 <= at <= 12 for at in data["videos"][0]["frames_at"]))
            return "bailian", {"reply": "开场先显示标题", "design": "橙字标题，深灰底；先定格再逐项进入"}

        def storyboard(instruction, data, validate, **options):
            self.assertIn("深灰底", data["video_reference"])
            return "bailian", validate({"shots": [{"title": "项目启动", "screen": "先明确目标", "visual": "橙色标题出现"}]})

        with patch("providers.vision_settings", return_value=[("test",)]), \
             patch("video_import.sample_frame", return_value=b"frame"), patch("video_import.embedded_captions", return_value=None), \
             patch("providers.analyze_images", side_effect=interpret), patch("providers.structured", side_effect=storyboard), \
             patch("server.open_editable_video") as edit:
            result = self.send("参考这个片头的节奏，帮我写一版新分镜", "reference-board", [self.first])
            edit.assert_not_called()
        self.assertEqual(result["project"], self.original)
        artifact = result["state"]["messages"][-1]["artifact"]
        self.assertEqual(artifact["kind"], "storyboard")
        self.assertIn(self.first, artifact["material_refs"])

    def test_analysis_can_use_subtitles_when_visual_model_is_unavailable(self):
        srt = m.register_asset("开场示例.srt", b"1\n00:00:00,000 --> 00:00:02,000\nHello Studio\n")
        with patch("providers.vision_settings", return_value=[]), patch("providers.structured", return_value=("local", None)), \
             patch("server.open_editable_video") as edit:
            self.send("", "with-subtitles", [self.first, srt["id"]])
            result = self.send("分析一下刚才的视频讲了什么", "review-clip")
            edit.assert_not_called()
        text = result["state"]["messages"][-1]["text"]
        self.assertIn("Hello Studio", text)
        self.assertIn("已有字幕", text)

    def test_semantic_fallback_can_distinguish_an_edit_from_a_description(self):
        index = {self.first: m.find_asset(self.first)}
        with patch("providers.structured", side_effect=[("bailian", {"intent": "edit", "ids": [self.first]}),
                                                       ("bailian", {"intent": "analyze", "ids": [self.first]})]):
            self.assertEqual(video_chat.resolve("这一版有点拖，节奏能紧凑一点吗", [self.first], [], index),
                             ("edit", [self.first]))
            self.assertEqual(video_chat.resolve("这节的表达最值得学什么", [self.first], [], index),
                             ("analyze", [self.first]))
        with patch("providers.structured") as language:
            self.assertEqual(video_chat.resolve("视频怎么裁剪？", [self.first], [], index), ("normal", []))
            language.assert_not_called()

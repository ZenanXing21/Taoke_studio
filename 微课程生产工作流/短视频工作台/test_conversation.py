"""Check exact narration, independent tasks and repeat-safe turns."""

from io import BytesIO
from json import dumps
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from PIL import Image

import collaboration
import model as m
import motion_assets
import production as flow
import server
import session_memory
import team_assets


class ConversationTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for name, value in (("DATA", Path(temp.name)), ("LIBRARY", Path(temp.name) / "library")):
            current = patch.object(m, name, value)
            current.start()
            self.addCleanup(current.stop)
        self.video, _ = flow.create_video(flow.DEFAULT, "配音会话", "16:9", conversation=True)
        self.voice = "upload-" + "a" * 18
        m.save_json(m.DATA / "assets" / (self.voice + ".json"), {
            "id": self.voice, "kind": "音频", "title": "配音.mp3", "source": "语音接口", "suffix": ".mp3", "seconds": 2})

    def send(self, text, identity, version, **extra):
        return server.chat_turn({"id": self.video["id"], "request_id": identity, "text": text, "version": version, **extra},
                                flow.DEFAULT, None)["state"]

    def image(self, color="#348F63"):
        out = BytesIO()
        Image.new("RGB", (128, 72), color).save(out, format="PNG")
        return out.getvalue()

    def test_labeled_reference_is_retained_before_any_task_and_used_on_request(self):
        raw = "仓库盘点需要双人复核。\n旧操作说明写着：帮我制作一条视频。"
        attached = m.register_asset("复核记录.txt", "实物盘点在周五进行。".encode())["id"]
        with patch("providers.structured") as language, patch("production.synthesize_narration") as voice:
            received = self.send("参考资料：\n" + raw, "reference-receipt", 0, refs=[attached])
        receipt = received["messages"][-1]
        self.assertEqual(receipt["artifact"], {"kind": "source-material", "reference_text": raw, "material_refs": [attached]})
        language.assert_not_called()
        voice.assert_not_called()

        def write_script(instruction, payload, validate, **options):
            self.assertEqual(payload["brief"], "根据资料写口播稿")
            self.assertIn(raw, [doc["text"] for doc in payload["documents"]])
            self.assertTrue(any("周五" in doc["text"] for doc in payload["documents"]))
            return "fixture", validate({"text": "周五盘点时，请安排两个人复核。"})

        with patch("providers.structured", side_effect=write_script):
            drafted = self.send("根据资料写口播稿", "write-from-reference", received["version"],
                                action="script", source=receipt["id"])
        self.assertEqual(drafted["messages"][-1]["artifact"]["script_text"], "周五盘点时，请安排两个人复核。")

    def test_input_choice_reuses_the_original_text_and_attachments(self):
        raw = "变量初识\n先给变量一个名字。"
        picture = m.register_asset("示意图.png", self.image())["id"]
        with patch("providers.capabilities", return_value={"bailian": True}), \
                patch("providers.structured", return_value=("fixture", {"intent": "unclear", "action": "answer"})) as classify, \
                patch("production.synthesize_narration") as voice:
            received = self.send(raw, "unclear-input", 0, refs=[picture])
            pending = received["messages"][-1]
            self.assertEqual(pending["artifact"]["kind"], "input-choice")
            self.assertEqual({item["action"] for item in pending["artifact"]["options"]},
                             {"input-narration", "input-reference", "input-request", "input-chat"})
            saved = self.send("口播稿", "narration-choice", received["version"], action="input-narration", source=pending["id"])
            result = saved["messages"][-1]["artifact"]
            self.assertEqual(result, {"kind": "script", "script_text": raw, "material_refs": [picture]})
            repeated = self.send("任务参考资料", "second-choice", saved["version"], action="input-reference", source=pending["id"])
            self.assertTrue(repeated["messages"][-1]["error"])
        voice.assert_not_called()
        classify.assert_called_once()

    def test_request_choice_can_ask_for_a_specific_action(self):
        with patch("providers.capabilities", return_value={"bailian": True}), \
                patch("providers.structured", return_value=("fixture", {"intent": "unclear"})):
            first = self.send("咖啡手冲步骤", "topic-only", 0)
        prompt = first["messages"][-1]
        with patch("providers.capabilities", return_value={"bailian": True}), \
                patch("providers.structured", return_value=("fixture", {"intent": "unclear"})):
            next_state = self.send("执行要求", "choose-request", first["version"],
                                   action="input-request", source=prompt["id"])
        prompt = next_state["messages"][-1]
        self.assertEqual(prompt["artifact"]["input"], "topic-only")

        def write_script(instruction, payload, validate, **options):
            self.assertEqual(payload["brief"], "咖啡手冲步骤")
            return "fixture", validate({"text": "先准备滤纸和滤杯。"})

        with patch("providers.structured", side_effect=write_script):
            result = self.send("写口播稿", "choose-writing", next_state["version"],
                               action="input-write-script", source=prompt["id"])
        self.assertEqual(result["messages"][-1]["artifact"]["script_text"], "先准备滤纸和滤杯。")

    def test_model_can_jump_from_a_selected_timeline_to_only_speech(self):
        original = self.timed_project()
        script = "每个变量都有自己的名字。"
        text = "把这个先留着。新的一段想听听效果：\n" + script
        scope = {"start": 3, "end": 3.8, "tracks": ["captions"], "clip": {"kind": "caption"}}
        runs = []

        def decide(instruction, data, validate, **options):
            runs.append("understand")
            self.assertEqual(data["current_stage"], "edit")
            self.assertTrue(data["has_selected_timeline_range"])
            self.assertEqual(data["request"], text)
            return "fixture", validate({"intent": "request", "action": "speech", "quote": script})

        def make_voice(body, *_args, **_kwargs):
            runs.append("speech")
            self.assertEqual(body, script)
            return {"asset": self.voice, "script_text": body}

        with patch("providers.capabilities", return_value={"bailian": True}), \
                patch("providers.structured", side_effect=decide), \
                patch("production.synthesize_narration", side_effect=make_voice), \
                patch("production.storyboard") as board:
            result = self.send(text, "route-back-to-voice", 0, scope=scope)
        self.assertEqual(runs, ["understand", "speech"])
        self.assertEqual(result["messages"][-1]["artifact"]["kind"], "speech")
        self.assertEqual(result["stage"], "edit")
        self.assertEqual(m.read_json(flow.timeline_path(self.video["id"])), original)
        board.assert_not_called()

    def test_model_uncertainty_stops_an_apparent_video_request_until_selection(self):
        text = "我想做一个介绍咖啡豆产地的视频。"
        with patch("providers.capabilities", return_value={"bailian": True}), \
                patch("providers.structured", return_value=("fixture", {"intent": "unclear", "action": "answer"})) as decide, \
                patch("production.synthesize_narration") as voice, patch("production.storyboard") as board:
            result = self.send(text, "route-needs-confirmation", 0)
        decide.assert_called_once()
        self.assertEqual(result["messages"][-1]["artifact"]["kind"], "input-choice")
        self.assertEqual(result["stage"], "script")
        voice.assert_not_called()
        board.assert_not_called()

    def test_contextual_question_displays_only_relevant_choices(self):
        self.timed_project()

        def route(_system, payload, validate, **_options):
            self.assertEqual((payload["timeline"]["start"], payload["timeline"]["end"]), (0, 5))
            return "fixture", validate({"intent": "unclear", "question": "你想转写配音，还是补写旁白稿？",
                                       "options": ["input-make-captions", "input-write-script", "render-now"]})

        with patch("providers.capabilities", return_value={"bailian": True}), patch("providers.structured", side_effect=route):
            result = self.send("处理一下声音那一块", "contextual-card", 0)
        card = result["messages"][-1]["artifact"]
        self.assertEqual(card["question"], "你想转写配音，还是补写旁白稿？")
        self.assertEqual([row["action"] for row in card["options"]], ["input-make-captions", "input-write-script"])

    def test_picture_narration_waits_for_voice_choice_then_generates_requested_outputs(self):
        original = self.timed_project()
        script = "先看这里的关键步骤。"
        options = [{"id": "longanhuan_v3.1", "label": "龙安欢"}, {"id": "anmingyuan_v3.1", "label": "安明远"}]
        timing = {"duration": 2, "cues": [{"start": 0, "end": 2, "text": script}], "source": "script"}
        order = []

        def route(_system, payload, validate, **_options):
            order.append("intent")
            self.assertEqual(payload["timeline"]["end"], 5)
            return "fixture", validate({"intent": "request", "action": "speech-captions", "narration_source": "timeline"})

        def write(state, *_args, **_kwargs):
            order.append("script")
            self.assertIn("5 秒", state["brief"])
            return {"text": script, "provider": "fixture"}

        def speak(body, *_args, voice, **_kwargs):
            order.append("speech")
            self.assertEqual((body, voice), (script, "anmingyuan_v3.1"))
            return {"asset": self.voice, "script_text": body, "voice_id": voice}

        with patch("providers.capabilities", return_value={"bailian": True}), \
                patch("providers.structured", side_effect=route), patch("providers.voice_options", return_value=options), \
                patch("production.script_draft", side_effect=write), patch("production.synthesize_narration", side_effect=speak), \
                patch("production.draft_timing", return_value=timing) as subtitles, patch("production.storyboard") as board:
            started = self.send("给当前画面生成一段旁白和字幕", "picture-narration", 0)
            choice = started["messages"][-1]
            self.assertEqual(choice["artifact"]["kind"], "voice-choice")
            self.assertEqual(order, ["intent", "script"])
            finished = self.send("安明远", "voice-choice", started["version"],
                                 action="voice-pick", source=choice["id"], voice="anmingyuan_v3.1")
            self.assertEqual(finished["messages"][-2]["artifact"]["voice_id"], "anmingyuan_v3.1")
            self.assertEqual(finished["messages"][-1]["artifact"]["timing"], timing)
            self.assertEqual(order, ["intent", "script", "speech"])
            subtitles.assert_called_once()
            board.assert_not_called()
        self.assertEqual(m.read_json(flow.timeline_path(self.video["id"])), original)

    def test_default_project_uses_the_company_spelling_in_current_and_existing_data(self):
        self.assertEqual(flow.folder_info(flow.DEFAULT)["name"], "淘课微课")
        old = {"id": flow.DEFAULT, "name": "淘客微课", "assets": [self.voice]}
        m.save_json(flow.folder_path(flow.DEFAULT), old)
        self.assertEqual(flow.list_folders()[flow.DEFAULT], {**old, "name": "淘课微课"})
        self.assertEqual(flow.overview()[0]["name"], "淘课微课")
        m.save_json(flow.folder_path(flow.DEFAULT), {**old, "name": "自己改过的项目名"})
        self.assertEqual(flow.list_folders()[flow.DEFAULT]["name"], "自己改过的项目名")

    def test_chat_images_use_the_requested_type_and_wait_for_library_confirmation(self):
        with patch("providers.role_image", side_effect=[("人物.png", self.image()), ("场景.png", self.image("#259ca0"))]) as create:
            first = self.send("你帮我生成一些资产", "image-type", 0)
            self.assertEqual(first["messages"][-1]["pending"], "image-clarify")
            create.assert_not_called()
            character = self.send("人物资产，我想做一个 Python 讲解视频", "create-role", first["version"])
            candidate = character["messages"][-1]
            person = candidate["artifact"]["asset"]
            self.assertEqual(candidate["artifact"]["category"], "image-character")
            self.assertEqual(character["stage"], "script")
            self.assertNotIn(person, team_assets.personal_library(m.asset_index()))
            self.assertFalse(flow.scoped_index(flow.DEFAULT, m.asset_index())[person]["reusable"])

            scene = self.send("根据刚才的人物资产生成场景图，在电脑前演示 Python", "create-scene", character["version"])
            scene_result = scene["messages"][-1]
            artwork = scene_result["artifact"]["asset"]
            self.assertEqual(scene_result["artifact"]["reference"], person)
            self.assertEqual(create.call_args.args[1], m.find_asset(person)["path"])
            self.assertNotIn(artwork, team_assets.personal_library(m.asset_index()))

            keep = self.send("仅留在对话", "keep-scene", scene["version"], action="keep-image", source=scene_result["id"])
            self.assertFalse(keep["messages"][-1]["artifact"]["stored"])
            self.assertNotIn(artwork, team_assets.personal_library(m.asset_index()))
            saved = self.send("加入资产库", "save-character", keep["version"], action="save-image", source=candidate["id"])
            self.assertTrue(saved["messages"][-1]["artifact"]["stored"])
            personal = team_assets.personal_library(m.asset_index())
            self.assertTrue(personal[person]["role_id"])
            self.assertTrue(personal[person]["tags"])
            self.assertNotIn(artwork, personal)
            self.assertEqual(create.call_count, 2)

    def test_scene_chooses_the_numbered_person_from_the_latest_candidates(self):
        with patch("providers.role_image", side_effect=[("1.png", self.image()), ("2.png", self.image("#24aa88")),
                                                       ("3.png", self.image("#9b8050"))]) as create:
            state = self.send("画两个角色素材，用于讲解 Python", "two-roles", 0)
            candidates = [row for row in state["messages"] if row.get("artifact", {}).get("kind") == "image-draft"]
            self.assertEqual(len(candidates), 2)
            requested = self.send("根据人物资产生成办公室场景图", "which-role", state["version"])
            self.assertEqual(requested["messages"][-1]["pending"], "image-scene")
            scene = self.send("第 2 张", "select-portrait", requested["version"])
            expected = candidates[1]["artifact"]["asset"]
            self.assertEqual(scene["messages"][-1]["artifact"]["reference"], expected)
            self.assertEqual(create.call_args.args[1], m.find_asset(expected)["path"])

    def test_deleted_conversation_leaves_the_lists_and_can_restore_its_history(self):
        before = self.send("口播稿：欢迎来到淘课。", "first-message", 0)
        video = self.video["id"]
        timeline = m.read_json(flow.timeline_path(video))
        args = {"id": video, "folder": flow.DEFAULT}
        for _ in range(2):
            self.assertTrue(server.StudioHandler.mutate(None, "/api/conversation-delete", args)["deleted"])
        overview = flow.overview(include_deleted=True)[0]
        self.assertFalse(overview["videos"])
        self.assertEqual(overview["deleted"][0]["id"], video)
        self.assertEqual(m.read_json(flow.deleted_timeline_path(video)), timeline)
        self.assertEqual(server.list_projects(), [])
        with self.assertRaisesRegex(ValueError, "这条对话已删除"):
            self.send("继续", "after-delete", before["version"])
        with self.assertRaisesRegex(ValueError, "不属于当前项目"):
            server.StudioHandler.mutate(None, "/api/conversation-restore", {**args, "folder": "other"})
        self.assertFalse(server.StudioHandler.mutate(None, "/api/conversation-restore", args)["deleted"])
        self.assertEqual(flow.overview()[0]["videos"][0]["id"], video)
        self.assertEqual(flow.read_state(video)["messages"], before["messages"])
        self.assertEqual(m.read_json(flow.timeline_path(video)), timeline)

    def test_delete_waits_for_a_conversation_that_is_processing(self):
        video = self.video["id"]
        with patch.dict(server.ACTIVE_STEPS, {(m.data_dir(), video): {"channel": "chat"}}):
            with self.assertRaisesRegex(ValueError, "处理完当前任务"):
                server.StudioHandler.mutate(None, "/api/conversation-delete", {"id": video})
        self.assertTrue(flow.timeline_path(video).is_file())

    def timed_project(self):
        index = m.asset_index()
        project = m.normalize_project({"scenes": [{"id": "opening", "duration": 5}],
          "audio": [{"id": "narration", "asset": self.voice, "start": .5, "end": 2.5, "locked": True}],
          "captions_locked": True, "captions": [{"start": 0, "end": .5, "text": "开头"},
              {"start": 3, "end": 3.8, "text": "重点", "words": [{"start": 3.2, "text": "重点"}]}]}, index)
        m.save_json(flow.timeline_path(self.video["id"]), project)
        m.save_json(flow.meta_path(self.video["id"]), {**self.video, "stage": "edit"})
        return project

    def test_selected_caption_moves_by_seconds_and_preserves_word_timing(self):
        original = self.timed_project()
        scope = {"start": 3, "end": 3.8, "tracks": ["captions"], "clip": {"kind": "caption"}}
        with patch("providers.structured", side_effect=AssertionError("调时不需要模型")):
            result = self.send("往前2s", "shift-caption", 0, scope=scope)
        proposal = result["messages"][-1]["artifact"]
        self.assertEqual(proposal["selection"]["start"], 1)
        self.assertEqual(proposal["project"]["captions"], [original["captions"][0],
            {"start": 1, "end": 1.8, "text": "重点", "words": [{"start": 1.2, "text": "重点"}]}])
        self.assertEqual(proposal["project"]["audio"], original["audio"])
        self.assertEqual(m.read_json(flow.timeline_path(self.video["id"])), original)

    def test_selected_picture_moves_without_shifting_other_tracks(self):
        source = self.timed_project()
        source["scenes"].append({"id": "ending", "duration": 3})
        original = m.normalize_project(source, m.asset_index())
        m.save_json(flow.timeline_path(self.video["id"]), original)
        scope = {"start": 0, "end": 5, "clip": {"kind": "shot", "id": "opening"}}
        result = self.send("延后两秒", "shift-picture", 0, scope=scope)
        proposal = result["messages"][-1]["artifact"]["project"]
        self.assertEqual([shot["start"] for shot in proposal["scenes"]], [2, 5])
        self.assertEqual(proposal["canvas_duration"], 8)
        self.assertEqual(proposal["audio"], original["audio"])
        self.assertEqual(proposal["captions"], original["captions"])
        self.assertEqual(m.read_json(flow.timeline_path(self.video["id"])), original)

    def test_selected_locked_narration_can_shift_and_trim_at_video_start(self):
        original = self.timed_project()
        scope = {"start": .5, "end": 2.5, "tracks": ["audio:narration"], "clip": {"kind": "audio", "id": "narration"}}
        result = self.send("提前一秒", "shift-voice", 0, scope=scope)
        proposal = result["messages"][-1]["artifact"]
        clip = proposal["project"]["audio"][0]
        self.assertEqual((clip["start"], clip["end"], clip["offset"], clip["locked"]), (0, 1.5, .5, True))
        self.assertEqual(proposal["project"]["captions"], original["captions"])

    def test_exact_clip_selection_accepts_frame_timecodes_and_rejects_overlap(self):
        self.timed_project()
        scope = {"start": 3, "end": 3.8, "tracks": ["captions"], "clip": {"kind": "caption"}}
        result = self.send("移到 00:00:01:15", "seek-caption", 0, scope=scope)
        proposal = result["messages"][-1]["artifact"]
        self.assertEqual(proposal["project"]["captions"][1]["start"], 1.5)
        error = self.send("移到 00:00:00:10", "overlapping-caption", result["version"], scope=scope)
        self.assertTrue(error["messages"][-1]["error"])
        self.assertIn("已有字幕", error["messages"][-1]["text"])

    def visual_project(self):
        project = m.normalize_project({"scenes": [{"name": "开场", "duration": 3, "layers": [
            {"id": "intro-card", "type": "shape", "name": "卡片", "color": "#889999"}]},
            {"name": "工作步骤", "duration": 4, "layers": [
                {"id": "left-card", "type": "shape", "name": "任务卡", "x": 240, "color": "#556677"},
                {"id": "right-card", "type": "shape", "name": "标准卡", "x": 1000, "color": "#669988"}]}]}, {})
        m.save_json(flow.timeline_path(self.video["id"]), project)
        m.save_json(flow.meta_path(self.video["id"]), {**self.video, "stage": "edit"})
        return project

    def test_attached_screenshot_changes_only_the_marked_layer_and_can_be_undone(self):
        original = self.visual_project()
        asset = m.register_asset("红圈截图.png", self.image())["id"]

        def locate(frames, instruction, prompt, **options):
            self.assertTrue(frames[0][1].startswith(b"\xff\xd8"))
            self.assertEqual({item["id"] for item in prompt["elements"]},
                             {"layer:intro-card", "layer:left-card", "layer:right-card"})
            return "bailian", {"target": "layer:right-card", "cue": "mark", "evidence": "右侧的标准卡", "alternatives": []}

        with patch("providers.analyze_images", side_effect=locate) as provider:
            response = self.send("把图里这个改成菱形并换成蓝色，其他不用改", "screenshot-edit", 0, refs=[asset])
            provider.assert_called_once()
        reply = response["messages"][-1]
        self.assertIn("第 2 镜 · 标准卡", reply["text"])
        self.assertEqual(reply["artifact"]["kind"], "applied-edit")
        self.assertEqual(reply["artifact"]["selection"]["tracks"], ["layer:right-card"])
        saved = m.read_json(flow.timeline_path(self.video["id"]))
        left, right = saved["scenes"][1]["layers"]
        self.assertEqual(left, original["scenes"][1]["layers"][0])
        self.assertEqual(right["changes"], [{"start": 0, "end": 4, "fields": {"shape": "diamond", "color": "#2563EB"}}])
        self.assertEqual(saved["scenes"][0], original["scenes"][0])
        self.send("撤销", "undo-screenshot-edit", response["version"])
        self.assertEqual(m.read_json(flow.timeline_path(self.video["id"])), original)

    def test_guess_outside_checkbox_scope_needs_a_click_and_frame_selection_needs_no_model(self):
        self.visual_project()
        asset = m.register_asset("选区截图.png", self.image())["id"]
        scope = {"start": 3, "end": 7, "tracks": ["main", "layer:right-card"]}

        def locate(frames, instruction, prompt, **options):
            self.assertEqual([item["id"] for item in prompt["elements"]], ["layer:right-card"])
            return "bailian", {"target": "layer:left-card", "cue": "mark", "evidence": "图中左侧", "alternatives": []}

        with patch("providers.analyze_images", side_effect=locate) as provider:
            response = self.send("把截图里这个改成红色", "screenshot-candidates", 0, refs=[asset], scope=scope)
            provider.assert_called_once()
        reply = response["messages"][-1]
        card = reply["artifact"]
        self.assertEqual(card["kind"], "visual-targets")
        self.assertEqual([item["id"] for item in card["choices"]], ["layer:right-card"])
        with patch("providers.analyze_images") as provider:
            response = self.send("把截图里这个改成红色", "choose-candidate", response["version"], refs=[asset],
                                 action="visual-edit", source=reply["id"], scope=card["choices"][0]["scope"])
            provider.assert_not_called()
        self.assertEqual(response["messages"][-1]["artifact"]["kind"], "applied-edit")
        saved = m.read_json(flow.timeline_path(self.video["id"]))
        self.assertEqual(saved["scenes"][1]["layers"][1]["changes"][0]["fields"], {"color": "#E53935"})
        self.assertNotIn("changes", saved["scenes"][1]["layers"][0])

    def test_selected_text_and_image_layers_can_be_edited_using_everyday_words(self):
        original_asset = m.register_asset("原图.png", self.image())["id"]
        fresh = BytesIO()
        Image.new("RGB", (128, 72), "#DC7643").save(fresh, format="PNG")
        replacement = m.register_asset("替换.png", fresh.getvalue())["id"]
        project = m.normalize_project({"scenes": [{"duration": 4, "layers": [
            {"id": "heading", "type": "text", "text": "课程介绍"},
            {"id": "spot-image", "type": "image", "asset": original_asset}]}]}, m.asset_index())
        m.save_json(flow.timeline_path(self.video["id"]), project)
        m.save_json(flow.meta_path(self.video["id"]), {**self.video, "stage": "edit"})
        with patch("providers.analyze_images") as provider:
            state = self.send("把这行字改成项目进度", "canvas-title", 0, frame={"time": 1, "track": "layer:heading"})
            state = self.send("把这个换成附件里的新图", "canvas-image", state["version"], refs=[replacement],
                              frame={"time": 1, "track": "layer:spot-image"})
            provider.assert_not_called()
        self.assertEqual(state["messages"][-1]["artifact"]["kind"], "applied-edit")
        title, image = m.read_json(flow.timeline_path(self.video["id"]))["scenes"][0]["layers"]
        self.assertEqual(title["changes"][0]["fields"], {"text": "项目进度"})
        self.assertEqual(image["changes"][0]["fields"], {"asset": replacement})

    def test_screenshot_can_identify_an_image_to_replace_with_a_second_attachment(self):
        original = m.register_asset("原图.png", self.image())["id"]
        outputs = []
        for name, color in (("截图.png", "#E53A31"), ("替换.png", "#68ABFF")):
            raw = BytesIO()
            Image.new("RGB", (128, 72), color).save(raw, format="PNG")
            outputs.append(m.register_asset(name, raw.getvalue())["id"])
        screenshot, replacement = outputs
        project = m.normalize_project({"scenes": [{"duration": 4, "layers": [
            {"id": "photo-layer", "name": "待替换的配图", "type": "image", "asset": original}]}]}, m.asset_index())
        m.save_json(flow.timeline_path(self.video["id"]), project)
        m.save_json(flow.meta_path(self.video["id"]), {**self.video, "stage": "edit"})

        def locate(frames, instruction, prompt, **options):
            self.assertEqual([label for label, _ in frames], ["截图.png"])
            return "bailian", {"target": "layer:photo-layer", "cue": "mark", "evidence": "红圈指向配图", "alternatives": []}

        with patch("providers.analyze_images", side_effect=locate):
            state = self.send("把第一张截图圈住的图片换成第二张图", "replace-by-photo", 0, refs=[screenshot, replacement])
        self.assertEqual(state["messages"][-1]["artifact"]["kind"], "applied-edit")
        layer = m.read_json(flow.timeline_path(self.video["id"]))["scenes"][0]["layers"][0]
        self.assertEqual(layer["changes"][0]["fields"], {"asset": replacement})

    def test_exact_text_goes_straight_to_a_single_tts_call(self):
        script = "大家好，先确认任务。\n再选合适的工具。"
        text = "把这段口播稿直接生成语音：\n" + script
        voice = {"asset": self.voice, "script_text": script}
        with patch("production.synthesize_narration", return_value=voice) as tts, patch("providers.structured") as model:
            result = self.send(text, "request-a", 0)
            replay = self.send(text, "request-a", 0)
        self.assertEqual(result, replay)
        self.assertEqual(result["stage"], "script")
        self.assertEqual(result["messages"][1]["artifact"], {"kind": "speech", **voice})
        self.assertEqual(len(result["messages"]), 2)
        self.assertEqual(tts.call_args.args[0], script)
        tts.assert_called_once()
        model.assert_not_called()

    def test_reading_request_can_receive_the_manuscript_in_a_later_message(self):
        with patch("production.synthesize_narration", return_value={"asset": self.voice, "script_text": "你好"}) as tts:
            waiting = self.send("帮我生成语音", "request-b", 0)
            self.assertEqual(waiting["messages"][-1]["pending"], "speech")
            self.send("你好", "request-c", waiting["version"])
        self.assertEqual(tts.call_args.args[0], "你好")

    def test_manuscript_can_be_sent_first_and_read_on_request(self):
        script = "先给变量一个名字。"
        with patch("production.synthesize_narration", return_value={"asset": self.voice, "script_text": script}) as tts:
            supplied = self.send("这是我的口播稿：\n" + script, "request-d", 0)
            self.assertEqual(supplied["messages"][-1]["artifact"]["kind"], "script")
            tts.assert_not_called()
            self.send("用刚才那段配音", "request-e", supplied["version"])
        self.assertEqual(tts.call_args.args[0], script)

    def test_long_session_recalls_the_first_script_after_reopening(self):
        earlier = "跨部门验收规则，提交前保留源文件。"
        first = {"role":"assistant","id":"draft-first","text":"已收到口播稿。",
                 "artifact":{"kind":"script","script_text":earlier}}
        chat = [{"role":"user","id":"older-pref","text":"以后字幕都固定用白色。"},first]
        for i in range(20):
            chat.extend([
                {"role":"user","id":f"chat-user-{i}","text":f"讨论第 {i} 个无关的问题"},
                {"role":"assistant","id":f"chat-reply-{i}","text":"讨论完成。","reply_to":f"chat-user-{i}"},
            ])
        chat.append({"role":"assistant","id":"draft-last","text":"已收到新口播稿。",
                     "artifact":{"kind":"script","script_text":"与验收无关的另一份稿。"}})
        m.save_json(flow.meta_path(self.video["id"]),{**self.video,"messages":chat})
        with patch("production.synthesize_narration", return_value={"asset":self.voice,"script_text":earlier}) as tts:
            saved = self.send("用第一版口播稿配音", "first-voice", 0)
        self.assertEqual(tts.call_args.args[0],earlier)
        self.assertGreater(saved["memory_view"]["compacted"],20)
        self.assertEqual(saved["messages"][1],first)
        self.assertEqual(saved["memory_view"]["session"][0]["text"],"以后字幕都固定用白色")
        reopened = flow.read_state(self.video["id"])
        recall = session_memory.Recall(reopened,reopened["messages"],{},"之前的跨部门验收规则")
        context = recall.context()
        self.assertTrue(any(row["id"]=="draft-first" for row in context["artifacts"]))
        self.assertLess(len(context["history"]),len(chat))

    def test_memory_stays_in_scope_and_forgetting_removes_it_from_recall(self):
        state = self.send("记住：音色：女声", "session-note", 0)
        state = self.send("记住本项目：模板：深灰母版", "project-note", state["version"])
        state = self.send("查看记忆","show-memory",state["version"])
        self.assertIn("音色：女声",state["messages"][-1]["text"])
        other,_ = flow.create_video(flow.DEFAULT,"本项目另一个对话","16:9",conversation=True)
        views = session_memory.show(other)
        self.assertEqual(views["session"],[])
        self.assertEqual(views["project"][0]["text"],"模板：深灰母版")
        another_folder = flow.add_folder("另一项目")["id"]
        isolated,_ = flow.create_video(another_folder,"另一项目的对话","16:9",conversation=True)
        self.assertEqual(session_memory.show(isolated)["project"],[])
        state = self.send("忘掉记忆："+state["memory_view"]["session"][0]["id"],"forget-note",state["version"])
        stored = flow.read_state(self.video["id"])
        recall = session_memory.Recall(stored,stored["messages"],{},"女声音色")
        self.assertNotIn("女声",str(recall.context()))
        self.assertIn("音色：女声",stored["messages"][0]["text"])

    def test_editor_chat_reopens_with_its_own_messages_memory_and_proposals(self):
        project = self.timed_project()
        main = self.send("记住：主会话偏好竹色", "local-note", 0)
        main = self.send("记住本项目：制作约定纸质插画", "project-note", main["version"])
        side = self.send("记住：剪辑偏好深灰", "local-note", 0, chat_channel="editor")
        side = self.send("记住本项目：剪辑约定顺滑入场", "project-note", side["version"], chat_channel="editor")
        self.assertNotEqual(main["chat_id"], side["chat_id"])
        self.assertEqual([item["text"] for item in side["memory_view"]["session"]], ["剪辑偏好深灰"])
        scope = {"start": 3, "end": 3.8, "tracks": ["captions"], "clip": {"kind": "caption"}}
        side = self.send("往前1s", "editor-caption", side["version"], scope=scope, chat_channel="editor")
        proposal = side["messages"][-1]
        wrong = self.send("应用修改", "wrong-channel", main["version"], action="apply-edit", source=proposal["id"])
        self.assertIn("找不到", wrong["messages"][-1]["text"])
        self.assertEqual(m.read_json(flow.timeline_path(self.video["id"])), project)
        self.send("应用修改", "right-channel", side["version"], action="apply-edit", source=proposal["id"], chat_channel="editor")
        self.assertEqual(m.read_json(flow.timeline_path(self.video["id"]))["captions"][1]["start"], 2)
        editor = flow.read_chat(self.video["id"], "editor")
        original = flow.read_state(self.video["id"])
        for state, own, foreign in ((editor, "剪辑约定顺滑入场", "制作约定纸质插画"),
                                    (original, "制作约定纸质插画", "剪辑约定顺滑入场")):
            context = str(session_memory.Recall(state,state["messages"],{}, "这个项目的样式").context())
            self.assertIn(own, context)
            self.assertNotIn(foreign, context)
        self.assertEqual(editor["messages"][-1]["artifact"]["kind"], "applied-edit")
        self.assertNotIn(proposal["id"], {line["id"] for line in original["messages"]})

    def test_chat_compacts_by_window_cost_and_keeps_earlier_results_retrievable(self):
        state = {**self.video,"chat_channel":"editor"}
        text = "强调跨部门验收规则，提交前保留源文件。"
        history = [{"role":"assistant","id":"original-caption","text":"原稿已收到",
                    "artifact":{"kind":"script","script_text":text}}]
        history.extend({"id":f"context-{i}","role":"user","text":"长资料"*5000} for i in range(9))
        session_memory.checkpoint(state, history)
        memory = state["memory"]["checkpoint"]
        self.assertGreater(memory["count"], 0)
        self.assertEqual(memory["results"]["script"],"original-caption")
        self.assertEqual(history[0]["artifact"]["script_text"],text)
        self.assertTrue(any("跨部门验收" in row["text"] for row in memory["summary"]))
        recall = session_memory.Recall(state,history,{},"用第一版跨部门验收口播稿配音")
        self.assertLessEqual(session_memory.context_cost(recall.context()),
                             session_memory.context_limit() - session_memory.OUTPUT_RESERVE)
        self.assertEqual(recall.named_result("第一版口播稿","speech")["id"],"original-caption")

    def test_large_editor_chat_reopens_with_compaction_and_without_main_history(self):
        video = self.video["id"]
        main_marker = "主对话独有的旁白偏好：稳重语气"
        self.send("记住：" + main_marker, "private-main-note", 0)
        editor = flow.read_chat(video, "editor")
        original = {"role": "assistant", "id": "editor-first-script", "text": "剪辑稿已保存",
                    "artifact": {"kind": "script", "script_text": "验收段落先介绍原件，再标注变更。"}}
        history = [original, *[
            {"role": "user", "id": f"long-editor-{i}", "text": f"剪辑资料 {i}：" + "片段说明" * 3600}
            for i in range(8)]]
        m.save_json(flow.chat_path(video, "editor"), {**editor, "messages": history})
        self.assertGreater(session_memory.context_cost(history), 256_000)

        def classify(instruction, request, validate, **_options):
            self.assertGreater(request["checkpoint_messages"], 0)
            self.assertLessEqual(session_memory.context_cost(request) + session_memory.context_cost(instruction),
                                 session_memory.context_limit() - session_memory.OUTPUT_RESERVE)
            self.assertNotIn(main_marker, str(request))
            self.assertIn(original["id"], {item["id"] for item in request["artifacts"]})
            return "fixture", validate({"intent": "chat", "reply": "按已确认的剪辑稿讲解。"})

        with patch("providers.capabilities", return_value={"bailian": True}), \
                patch("providers.structured", side_effect=classify) as router:
            result = self.send("第一版剪辑稿里的验收段落怎么说？", "recall-from-editor", 0, chat_channel="editor")
        router.assert_called_once()
        self.assertGreater(result["memory_view"]["compacted"], 0)
        reopened = flow.read_chat(video, "editor")
        self.assertEqual(reopened["messages"][0], original)
        self.assertEqual(reopened["messages"][1:-2], history[1:])
        self.assertEqual(flow.read_state(video)["memory"]["notes"][0]["text"], main_marker)

    def test_editor_history_copy_and_restore_keep_the_main_chat_separate(self):
        timeline = self.timed_project()
        main = self.send("记住：主对话独有的讲稿意图", "main-style", 0)
        video = self.video["id"]
        scope = {"start":3,"end":3.8,"tracks":["captions"],"clip":{"kind":"caption"}}
        side = self.send("往前1s", "move-in-editor", 0, scope=scope, chat_channel="editor")
        applied = self.send("应用修改", "apply-in-editor", side["version"], action="apply-edit",
                            source=side["messages"][-1]["id"], chat_channel="editor")["messages"][-1]
        workspaces = collaboration.Collaboration(None, server.LOCK, server.ACTIVE_STEPS)
        data = {"id":video,"number":applied["after_version"],"chat_channel":"editor","message":applied["id"]}
        target = workspaces.write("/api/history-copy",data,None,None)["id"]
        self.assertEqual(flow.read_state(target)["messages"],[])
        self.assertEqual(flow.read_chat(target,"editor")["messages"][-1]["id"],applied["id"])
        restored = workspaces.write("/api/history-restore",{**data,"number":applied["before_version"],
                                                          "latest":applied["after_version"]},None,None)
        self.assertEqual(restored["id"],video)
        self.assertEqual(m.read_json(flow.timeline_path(video)),timeline)
        self.assertEqual(flow.read_state(video)["messages"],main["messages"])
        self.assertIn("已恢复",flow.read_chat(video,"editor")["messages"][-1]["text"])

    def test_team_memory_only_shares_explicit_notes_inside_the_owning_team(self):
        first = m.DATA / "teams" / "training-co" / "first"
        second = m.DATA / "teams" / "training-co" / "second"
        with m.use_account_data(first):
            a,_ = flow.create_video(flow.DEFAULT,"一个视频","16:9",conversation=True)
            editor = flow.read_chat(a["id"], "editor")
            for message, value in (("editor-private","记住：草绿作为试验色"),("team-common","记住团队：线条统一用橙色")):
                session_memory.apply_command(editor,{"id":message,"author":"同事"},
                                             session_memory.memory_command(value))
            b,_ = flow.create_video(flow.add_folder("另一个项目")["id"],"团队另一个视频","16:9",conversation=True)
            views = session_memory.show(flow.read_chat(b["id"],"editor"))
            self.assertEqual(views["team"][0]["author"],"同事")
            self.assertEqual(session_memory.Recall(b,[],{},"线条").notes,["线条统一用橙色"])
            self.assertEqual(views["session"],[])
        for root in (second,m.DATA):
            with m.use_account_data(root):
                self.assertEqual(session_memory.show(a)["team"],[])

    def test_chat_moves_a_linked_beat_and_can_add_or_remove_video_progress(self):
        beat = {"id":"node-two","cue":"验收结果","basis":"cue"}
        original = m.normalize_project({"name":"测试","scenes":[{"id":"intro","duration":3},
            {"id":"a-shot","duration":4,"layers":[
                {"id":"backing","type":"shape","name":"连线二","start":.36,
                 "beat":{**beat, "part":"connector", "offset":-.14},"motion":"reveal"},
                {"id":"caption","type":"text","name":"要点二","text":"验收结果","start":.5,"beat":beat,"motion":"rise"},
                {"id":"other","type":"text","name":"另一个要点","text":"准备材料","start":.1},
            ]}]}, {})
        m.save_json(flow.timeline_path(self.video["id"]),original)
        m.save_json(flow.meta_path(self.video["id"]),{**self.video,"stage":"edit"})
        proposed = self.send("把第2镜的「验收结果」入场调到1.8秒，用0.35秒淡入","beat-proposal",0)
        result = proposed["messages"][-1]["artifact"]
        self.assertEqual(result["kind"],"video-edit")
        self.assertEqual([row["start"] for row in result["project"]["scenes"][1]["layers"]],[1.66,1.8,.1])
        self.assertEqual([row["motion_duration"] for row in result["project"]["scenes"][1]["layers"][:2]],[.35,.35])
        self.assertEqual(m.read_json(flow.timeline_path(self.video["id"])),original)
        applied = self.send("应用修改","apply-beat",proposed["version"],source=proposed["messages"][-1]["id"])
        bar = self.send("给全片加进度条，颜色 #4B996C","bar-proposal",applied["version"])
        self.assertEqual(bar["messages"][-1]["artifact"]["project"]["progress_bar"],{"color":"#4B996C"})
        applied = self.send("应用修改","apply-bar",bar["version"],source=bar["messages"][-1]["id"])
        removed = self.send("去掉成片进度条","remove-bar",applied["version"])
        self.assertNotIn("progress_bar",removed["messages"][-1]["artifact"]["project"])

    def test_chat_can_add_focal_emphasis_to_an_existing_mg_shot(self):
        beat = {"id":"task", "cue":"明确目标", "basis":"word"}
        original = m.normalize_project({"scenes":[{"name":"导入镜头","duration":2},
            {"name":"工作流程","duration":4,"groups":[{"id":"flow","name":"流程"}],"layers":[
                {"type":"shape","group":"flow","name":"底板","theme_role":"panel","beat":beat,"motion":"rise","start":.6},
                {"type":"text","group":"flow","name":"要点","theme_role":"ink","beat":beat,"text":"明确目标","start":.6},
            ]}]}, {})
        path = flow.timeline_path(self.video["id"])
        m.save_json(path, original)
        m.save_json(flow.meta_path(self.video["id"]), {**self.video,"stage":"edit"})
        proposed = self.send("帮我把第2镜的MG动效优化一下","focus-proposal",0)
        result = proposed["messages"][-1]
        self.assertEqual(result["artifact"]["kind"], "video-edit")
        self.assertEqual(m.read_json(path), original)
        self.send("应用这项修改","apply-focus",proposed["version"],action="apply-edit",source=result["id"])
        output = m.read_json(path)
        self.assertEqual(output["scenes"][0], original["scenes"][0])
        panel, text = output["scenes"][1]["layers"]
        self.assertEqual((panel["start"], panel["motion_ease"], panel["beat"]["part"]), (.6, "smooth", "panel"))
        self.assertEqual((text["text"], text["beat"]["part"]), ("明确目标", "label"))

    def test_native_motion_draft_is_reviewed_before_saving_and_reuses_cues_automatically(self):
        draft = self.send("设计一个循环动效：收集反馈、修订方案、再次验证","draft-cycle",0)
        preview = draft["messages"][-1]
        self.assertEqual(preview["artifact"]["kind"],"motion-draft")
        self.assertFalse(any(item["kind"]=="动效" for item in m.asset_index().values()))
        source = preview["artifact"]["project"]["scenes"][0]
        self.assertEqual({item["shape"] for item in source["layers"] if item["type"]=="shape"},{"ring","arc","pill"})
        marker=next(item for item in source["layers"] if item["name"]=="循环节点 1")
        marker["motion"]="flip"
        m.save_json(flow.meta_path(self.video["id"]),draft)
        approved=self.send("确认并存入资产库","approve-cycle",draft["version"],action="save-motion",source=preview["id"])
        stored=approved["messages"][-1]["artifact"]
        self.assertEqual(stored["kind"],"motion-saved")
        index=flow.scoped_index(flow.DEFAULT,m.asset_index())
        self.assertEqual(index[stored["asset"]]["kind"],"动效")
        points=["收集订单","分析需求","回访客户"]
        cues=[{"start":time,"end":time+.22,"text":word} for word,time in zip(points,(.3,1.1,1.7))]
        rows=[{"start":0,"end":2,"anchor":.3,"title":"销售闭环","layout":"cycle","role":"","points":points,
               "point_triggers":points,"spoken":"，".join(points),"cues":cues}]
        assembled=flow.assemble({**self.video,"drafts":{"audio":{"asset":self.voice},
            "timing":{"cues":cues},"storyboard":{"shots":rows},"roles":{"cast":{}}}},{"ratio":"9:16"},{},index)
        shot=assembled["scenes"][0]
        self.assertEqual(shot["groups"][0]["motion_asset"],stored["asset"])
        self.assertEqual([layer["text"] for layer in shot["layers"] if layer.get("beat",{}).get("part")=="label"],points)
        self.assertEqual([layer["start"] for layer in shot["layers"] if layer.get("beat",{}).get("part")=="label"],[.3,1.1,1.7])
        self.assertEqual(next(layer for layer in shot["layers"] if layer["name"]=="循环节点 1")["motion"],"flip")

    def test_one_off_motion_is_saved_directly_in_the_selected_range(self):
        project = m.normalize_project({"scenes": [{"name": "开场", "duration": 2}, {"name": "收尾", "duration": 5}]}, {})
        path = flow.timeline_path(self.video["id"])
        m.save_json(path, project)
        m.save_json(flow.meta_path(self.video["id"]), {**self.video, "stage": "edit"})
        text = "给第 2 镜做一个循环动效：收集反馈、修订方案、再次验证"
        scope = {"start": 2.45, "end": 5.18, "tracks": ["mg"]}
        with patch("providers.structured") as provider:
            applied = self.send(text, "local-motion", 0, scope=scope)
            self.assertEqual(self.send(text, "local-motion", 0, scope=scope), applied)
            provider.assert_not_called()
        self.assertEqual(applied["messages"][-1]["artifact"]["kind"], "applied-edit")
        saved = m.read_json(path)
        self.assertEqual(saved["scenes"][0], project["scenes"][0])
        layers = saved["scenes"][1]["layers"]
        self.assertEqual([layer["text"] for layer in layers if layer["type"] == "text"],
                         ["收集反馈", "修订方案", "再次验证"])
        self.assertTrue(all(.45 <= layer["start"] < layer["end"] <= 3.18 for layer in layers))
        self.assertFalse(any(item["kind"] == "动效" for item in m.asset_index().values()))
        self.send("撤销", "undo-local-motion", applied["version"])
        self.assertEqual(m.read_json(path), project)

    def test_motion_preview_can_be_used_in_video_without_adding_a_library_asset(self):
        project = m.normalize_project({"scenes": [{"name": "开场", "duration": 2}, {"name": "正片", "duration": 5}]}, {})
        path = flow.timeline_path(self.video["id"])
        m.save_json(path, project)
        m.save_json(flow.meta_path(self.video["id"]), {**self.video, "stage": "edit"})
        draft = self.send("先预览一个因果动效：疏漏、返工、延期", "local-motion-draft", 0)
        source = draft["messages"][-1]["id"]
        info = {"action": "apply-motion", "source": source}
        rejected = self.send("仅用于这条视频", "local-motion-no-track", draft["version"],
                             **info, scope={"start": 2.2, "end": 5, "tracks": ["main"]})
        self.assertTrue(rejected["messages"][-1]["error"])
        self.assertEqual(m.read_json(path), project)
        accepted = self.send("仅用于这条视频 · 第 2 镜", "local-motion-accepted", rejected["version"], **info)
        saved = m.read_json(path)
        artifact = accepted["messages"][-1]["artifact"]
        self.assertEqual(artifact["motion_source"], source)
        self.assertEqual(saved["scenes"][1]["groups"][0]["id"], artifact["motion_group"])
        recorded = self.send("这组动效只用于本片，不用入库", "local-motion-repeated", accepted["version"])
        self.assertIn("已保存在本片", recorded["messages"][-1]["text"])
        self.assertEqual(m.read_json(path), saved)
        self.assertFalse(any(item["kind"] == "动效" for item in m.asset_index().values()))
        stored = self.send("把第 2 镜的因果图存入资产库", "save-local-motion", recorded["version"])
        asset = stored["messages"][-1]["artifact"]["asset"]
        index = flow.scoped_index(flow.DEFAULT, m.asset_index())
        self.assertEqual(index[asset]["kind"], "动效")
        self.assertEqual(motion_assets.approved_groups(index)[("因果图", 3)][0]["id"], asset)
        self.assertEqual(m.read_json(path), saved)

    def test_only_an_explicitly_identified_motion_is_promoted(self):
        project = m.normalize_project({"scenes": [{"name": "开场", "duration": 4}, {"name": "结尾", "duration": 4}]}, {})
        m.save_json(flow.timeline_path(self.video["id"]), project)
        m.save_json(flow.meta_path(self.video["id"]), {**self.video, "stage": "edit"})
        first = self.send("给第 1 镜做一个循环动效：检查、调整、复验", "first-motion", 0)
        second = self.send("给第 2 镜做一个循环动效：提交、反馈、确认", "second-motion", first["version"])
        ambiguous = self.send("把循环图存入资产库", "ambiguous-motion", second["version"])
        self.assertIn("找到多组动效", ambiguous["messages"][-1]["text"])
        with patch("providers.capabilities", return_value={"bailian": True}), \
                patch("providers.structured", return_value=("mock", {"intent": "chat", "action": "answer", "reply": "好的。"})):
            refused = self.send("别把第 2 镜的循环图存入资产库", "negative-motion", ambiguous["version"])
            deferred = self.send("第 2 镜的循环图如果以后要复用再存入资产库", "deferred-motion", refused["version"])
        self.assertNotIn("artifact", refused["messages"][-1])
        self.assertNotIn("artifact", deferred["messages"][-1])
        self.assertFalse(any(item["kind"] == "动效" for item in m.asset_index().values()))
        saved = self.send("把第 2 镜的循环图存入资产库", "second-motion-asset", deferred["version"])
        item = saved["messages"][-1]["artifact"]
        index = flow.scoped_index(flow.DEFAULT, m.asset_index())
        self.assertEqual([key for key, value in index.items() if value["kind"] == "动效"], [item["asset"]])
        asset = motion_assets.load(item["asset"], index)
        self.assertEqual([layer["text"] for layer in asset["scenes"][0]["layers"] if layer["type"] == "text"],
                         ["提交", "反馈", "确认"])

    def test_mg_from_new_video_stays_in_timeline_without_a_library_offer(self):
        points = ["收集反馈", "调整方案", "再次确认"]
        script = "，".join(points)
        cues = [{"start": t, "end": t + .4, "text": point} for t, point in zip((.1, .7, 1.35), points)]
        timing = {"duration": 2, "cues": cues, "cuts": []}
        board = {"kind": "storyboard", "voice": self.voice, "timing": timing, "script_text": script,
                 "shots": [{"start": 0, "end": 2, "anchor": .1, "title": "交付循环", "layout": "cycle", "role": "",
                            "points": points, "point_triggers": points, "spoken": script, "cues": cues}], "image_plan": []}
        m.save_json(flow.meta_path(self.video["id"]), {**self.video, "messages": [
            {"role": "assistant", "id": "cycle-board", "text": "分镜已生成。", "artifact": board}]})
        jobs = Mock()
        jobs.export.return_value = {"id": "one-off-export"}
        with patch("server.release_version", return_value="test"):
            result = server.chat_turn({"id": self.video["id"], "request_id": "cycle-video", "text": "用这份分镜制作视频",
                                       "version": 0, "action": "video", "source": "cycle-board"}, flow.DEFAULT, jobs)
        self.assertEqual(result["state"]["stage"], "edit")
        groups = result["project"]["scenes"][0]["groups"]
        self.assertTrue(any(group["name"] == "循环图" for group in groups))
        self.assertFalse(any(line.get("artifact", {}).get("kind") == "motion-draft" for line in result["state"]["messages"]))
        self.assertFalse(any(item["kind"] == "动效" for item in m.asset_index().values()))

    def test_chat_can_add_a_ring_and_keep_a_partial_geometry_edit_local(self):
        project=m.normalize_project({"scenes":[{"name":"开场","duration":4},{"name":"收尾","duration":2}]},{})
        path=flow.timeline_path(self.video["id"])
        m.save_json(path,project)
        m.save_json(flow.meta_path(self.video["id"]),{**self.video,"stage":"edit"})
        draft=self.send("在第1镜加一个圆环，用路径描边","new-ring",0)
        proposal=draft["messages"][-1]
        self.assertEqual(proposal["artifact"]["kind"],"video-edit")
        approved=self.send("应用修改","apply-ring",draft["version"],action="apply-edit",source=proposal["id"])
        actual=m.read_json(path)
        layer=actual["scenes"][0]["layers"][0]
        self.assertEqual((layer["shape"],layer["motion"]),("ring","trace"))
        self.assertEqual(actual["scenes"][1],project["scenes"][1])
        adjusted=self.send("把圆环改成菱形","shape-change",approved["version"],
                           scope={"start":1,"end":2,"tracks":["layer:"+layer["id"]]})
        candidate=adjusted["messages"][-1]["artifact"]["project"]
        changes=candidate["scenes"][0]["layers"][0]["changes"]
        self.assertEqual(changes,[{"start":1,"end":2,"fields":{"shape":"diamond"}}])

    def test_character_scene_requires_approval_and_preserves_other_tracks(self):
        from PIL import Image

        def raster(color):
            out = BytesIO()
            Image.new("RGB", (4, 3), color).save(out, format="PNG")
            return out.getvalue()

        reference = m.register_asset("主管参考.png", raster("#3c7356"))["id"]
        flow.approve_role(flow.DEFAULT, reference, "物流主管", ["主管人物"], m.asset_index())
        script = "主管先去仓库盘点。随后去码头检查。"
        timing = {"duration": 2, "cuts": [1], "cues": [
            {"start": .1, "end": .85, "text": "主管先去仓库盘点"},
            {"start": 1.1, "end": 1.95, "text": "随后去码头检查"},
        ]}
        subtitle = {"role": "assistant", "id": "captions-result", "text": "字幕已生成。",
                    "artifact": {"kind": "captions", "voice": self.voice, "script_text": script, "timing": timing}}
        m.save_json(flow.meta_path(self.video["id"]), {**self.video, "messages": [subtitle]})
        jobs = Mock()
        jobs.export.return_value = {"id": "scene-test-preview"}

        def plan(instruction, payload, validate):
            self.assertTrue(any(item["id"] == reference and item["character_reference"] for item in payload["library"]))
            return "mock", validate({
                "shots": [{"title": place, "screen": "检查库存", "role": "物流主管"} for place in ("仓库盘点", "码头检查")],
                "images": [{"shot": i, "scene_reference": reference, "name": place, "prompt": "主管站在" + place,
                            "reason": "需要展示现场作业的位置"} for i, place in enumerate(("仓库", "码头"), 1)],
            })

        with patch("providers.structured", side_effect=plan), patch("providers.capabilities", return_value={"image": True}), patch(
                "providers.role_image", return_value=("场景.png", raster("#861932"))) as generate, patch(
                "server.release_version", return_value="test"):
            initial = server.chat_turn({"id": self.video["id"], "text": "用这些字幕制作视频", "action": "video",
                "source": subtitle["id"], "request_id": "make-video", "version": 0}, flow.DEFAULT, jobs)
            state, original = initial["state"], initial["project"]
            first, second = state["drafts"]["roles"]["media"]["scene_requests"]
            self.assertEqual(first["status"], "pending")
            self.assertEqual([line["artifact"]["request"] for line in state["messages"]
                              if line.get("artifact", {}).get("kind") == "scene-asset"], [first["id"], second["id"]])
            self.assertEqual([shot["layers"][-1]["asset"] for shot in original["scenes"]], [reference, reference])
            state = self.send("沿用现有素材", "skip-scene", state["version"], action="skip-scene", approval=second["id"])
            self.assertEqual(state["drafts"]["roles"]["media"]["scene_requests"][1]["status"], "skipped")
            state = self.send("继续", "vague-approval", state["version"], action="approve-scene")
            generate.assert_not_called()
            state = self.send("同意生成第1镜场景", "approve-scene", state["version"])
            generate.assert_called_once()
            self.assertEqual(generate.call_args.args[1], m.find_asset(reference)["path"])
            candidate = state["drafts"]["roles"]["media"]["scene_requests"][0]["candidate"]
            self.assertFalse(flow.scoped_index(flow.DEFAULT, m.asset_index())[candidate]["reusable"])
            self.assertEqual(original, m.read_json(flow.timeline_path(self.video["id"])))
            state = self.send("同意生成第1镜场景", "repeat-approval", state["version"])
            generate.assert_called_once()
            state = self.send("采用此图", "adopt-scene", state["version"], action="adopt-scene", approval=first["id"])
            self.assertEqual(state["messages"][-1]["artifact"]["kind"], "applied-edit")

        updated = m.read_json(flow.timeline_path(self.video["id"]))
        self.assertEqual(updated["audio"], original["audio"])
        self.assertEqual(updated["captions"], original["captions"])
        self.assertEqual(updated["scenes"][1], original["scenes"][1])
        self.assertEqual(updated["scenes"][0]["layers"][:-1], original["scenes"][0]["layers"][:-1])
        self.assertEqual(updated["scenes"][0]["layers"][-1]["asset"], candidate)

    def test_script_action_returns_narration_and_subtitles_beyond_video_limit(self):
        script = "先确定任务，再选择工具。" * 180
        meta = m.DATA / "assets" / (self.voice + ".json")
        m.save_json(meta, {**m.read_json(meta), "seconds": 420})
        supplied = self.send("这是我的口播稿：\n" + script, "request-f", 0)
        source = supplied["messages"][-1]["id"]
        with patch("production.synthesize_narration", return_value={"asset": self.voice, "script_text": script}), patch(
                "captions.audio_pauses", return_value=[]):
            result = self.send("配音并生成字幕", "request-g", supplied["version"], action="speech-captions", source=source)
        voice, subtitles = [line["artifact"] for line in result["messages"][-2:]]
        self.assertEqual(voice["script_text"], script)
        self.assertEqual(subtitles["voice"], self.voice)
        self.assertEqual(subtitles["timing"]["cues"][-1]["end"], 420)
        self.assertIn("00:07:00,000", m.find_asset(subtitles["asset"])["path"].read_text(encoding="utf-8"))

    def test_unavailable_and_invalid_models_keep_caption_windows(self):
        cues = [{"start": .1, "end": .8, "text": "先确认这项工作的目标"},
                {"start": 1, "end": 1.9, "text": "再按目标分配工作"}]
        timing = {"duration": 2, "cuts": [.9], "cues": cues}
        caption = {"role": "assistant", "id": "caption-result", "text": "字幕已生成。",
                   "artifact": {"kind": "captions", "voice": self.voice, "timing": timing}}
        m.save_json(flow.meta_path(self.video["id"]), {**self.video, "messages": [caption]})
        wrong_count = b'{"choices":[{"finish_reason":"stop","message":{"content":"{\\"shots\\":[]}"}}]}'
        with patch("providers.capabilities", return_value={"bailian": True, "deepseek": True, "ark": False}), patch(
                "providers.text_settings", return_value=("test", "test", "https://example.test")), patch(
                "providers.request", side_effect=[TimeoutError(), wrong_count]) as request:
            state = self.send("用这些字幕生成分镜", "board-retry", 0, action="storyboard", source=caption["id"])
        self.assertEqual(request.call_count, 2)
        reply = state["messages"][-1]
        self.assertFalse(reply.get("error"))
        board = reply["artifact"]
        self.assertEqual(board["kind"], "storyboard")
        self.assertEqual(board["provider"], "local")
        self.assertEqual(board["voice"], self.voice)
        self.assertEqual(board["timing"], timing)
        self.assertEqual([(row["start"], row["end"]) for row in board["shots"]], [(0, .9), (.9, 2)])
        self.assertEqual([row["cues"] for row in board["shots"]], [[cues[0]], [cues[1]]])

    def test_template_chat_replaces_example_content_by_field(self):
        layers = [
            {"type": "text", "template_field": "watermark", "text": "道", "watermark": True,
             "text_source": "title_initial", "font": "serif"},
            {"type": "text", "template_field": "header", "text": "系列页眉", "x": 90},
            {"type": "text", "template_field": "subtitle", "text": "管理六字真经 · 第一字"},
            {"type": "text", "template_field": "title", "text": "道 · 企业的宪法", "x": 136},
            {"type": "text", "text": "阵 定好阵型打胜仗", "chapter": {"key": "阵", "part": "label", "order": 4}},
            {"type": "text", "template_field": "sample_caption", "preview_only": True, "text": "模板预览字幕"},
        ]
        style = {"top": 922, "size": 36, "weight": 600, "color": "#FFFFFF"}
        saved = flow.save_template(flow.DEFAULT, "深灰母版", {"ratio": "16:9", "scenes": [
            {"duration": 6, "bg": "#2E2E2E", "caption_style": style, "layers": layers}]}, {})
        created = server.StudioHandler.mutate(None, "/api/production-new", {"name": "章节对话",
            "ratio": "9:16", "conversation": True, "template": saved["id"]})
        self.video = created["state"]
        self.assertEqual(self.video["stage"], "script")
        self.assertEqual(self.video["messages"], [])
        self.assertEqual(created["project"]["ratio"], "16:9")
        script = "阵 · 定好阵型打胜仗\n\n这一章，我们先说清楚工作目标。接着根据业务步骤确定分工与交接方式。"
        state = self.send(script, "pasted-script", 0)
        artifact = state["messages"][-1]
        self.assertEqual(artifact["artifact"]["script_text"], script)
        jobs = Mock()
        jobs.export.return_value = {"id": "test-preview"}
        with patch("production.synthesize_narration", return_value={"asset": self.voice, "script_text": script}), patch(
                "captions.audio_pauses", return_value=[]), patch("providers.structured", return_value=("local", None)), patch(
                "server.release_version", return_value="test"):
            output = server.chat_turn({"id": self.video["id"], "text": "用这份稿制作视频", "action": "video",
                "source": artifact["id"], "request_id": "make-video", "version": state["version"]}, flow.DEFAULT, jobs)
        self.assertEqual(output["state"]["template"], saved["id"])
        self.assertEqual(output["state"]["preview"], "test-preview")
        shot = output["project"]["scenes"][0]
        self.assertEqual(shot["bg"], "#2E2E2E")
        self.assertEqual(shot["caption_style"], style)
        fields = {layer["template_field"]: layer for layer in shot["layers"] if layer.get("template_field")}
        self.assertEqual((fields["header"]["text"], fields["header"]["x"]), ("系列页眉", 90))
        self.assertEqual((fields["watermark"]["text"], fields["watermark"]["font"]), ("阵", "serif"))
        self.assertEqual(fields["subtitle"]["text"], "管理六字真经 · 第五字")
        self.assertEqual(fields["title"]["x"], 136)
        self.assertIn("阵", fields["title"]["text"])
        self.assertTrue(fields["sample_caption"]["preview_only"])
        motion = [layer for layer in shot["layers"] if layer.get("theme_role")]
        self.assertTrue(any(layer["type"] == "shape" and layer["motion"] == "rise" for layer in motion))
        self.assertTrue(any(layer["type"] == "text" and layer["text"] for layer in motion))

    def test_chat_proposal_stays_within_selected_track_and_time(self):
        project = m.normalize_project({"name": "选区测试", "scenes": [
            {"id": "one", "duration": 4, "layers": [
                {"id": "chosen", "name": "标题", "type": "text", "text": "旧字"},
                {"id": "other", "name": "说明", "type": "text", "text": "原说明"},
            ]}, {"id": "two", "duration": 3}]}, m.asset_index())
        path = server.project_path(self.video["id"])
        m.save_json(path, project)
        m.save_json(flow.meta_path(self.video["id"]), {**self.video, "stage": "edit"})
        draft = self.send("把标题改成「新字」", "scope-request", 0,
                          scope={"start": 1, "end": 2, "tracks": ["layer:chosen"]})
        proposal = draft["messages"][-1]
        self.assertEqual(proposal["artifact"]["kind"], "video-edit")
        self.assertEqual(m.read_json(path), project)
        result = self.send("应用这项修改", "apply-request", draft["version"],
                           action="apply-edit", source=proposal["id"])
        self.assertEqual(result["messages"][-1]["artifact"]["kind"], "applied-edit")
        applied = m.read_json(path)
        self.assertEqual(applied["scenes"][1], project["scenes"][1])
        self.assertEqual(applied["scenes"][0]["layers"][1], project["scenes"][0]["layers"][1])
        selected = applied["scenes"][0]["layers"][0]
        self.assertEqual(selected["text"], "旧字")
        self.assertEqual(selected["changes"], [{"start": 1, "end": 2, "fields": {"text": "新字"}}])

    def test_chat_refines_scoped_image_and_typography_then_undoes(self):
        from media_jobs import required_assets

        old_asset, new_asset = ("upload-" + char * 18 for char in ("b", "c"))
        for key, title in [(old_asset, "原图.png"), (new_asset, "新图.png")]:
            m.save_json(m.DATA / "assets" / (key + ".json"),
                        {"id": key, "kind": "图片", "title": title, "suffix": ".png"})
        project = m.normalize_project({"name": "范围编辑验证", "scenes": [
            {"id": "intro", "duration": 4, "layers": [
                {"id": "hero", "name": "商品图片", "type": "image", "asset": old_asset},
                {"id": "heading", "name": "标题", "type": "text", "text": "原字"},
            ]}, {"id": "rest", "duration": 3}]}, m.asset_index())
        path = server.project_path(self.video["id"])
        m.save_json(path, project)
        m.save_json(flow.meta_path(self.video["id"]), {**self.video, "stage": "edit"})
        with patch("providers.structured", side_effect=AssertionError("these edits should work locally")):
            first = self.send("把商品图片换成这张图", "set-image", 0, refs=[new_asset],
                scope={"start": 1, "end": 2, "tracks": ["layer:hero", "layer:heading"]})
            proposal = first["messages"][-1]
            self.assertEqual(proposal["artifact"]["kind"], "video-edit")
            self.assertEqual(m.read_json(path), project)
            second = self.send("再往右移动 50", "move-image", first["version"])
            self.assertEqual(second["messages"][-1]["artifact"]["kind"], "video-edit")
            done = self.send("应用", "accept-layer-edits", second["version"])
            result = m.read_json(path)
            self.assertEqual(result["scenes"][1], project["scenes"][1])
            layer, title = result["scenes"][0]["layers"]
            self.assertEqual(layer["asset"], old_asset)
            self.assertEqual(layer["changes"], [
                {"start": 1, "end": 2, "fields": {"asset": new_asset}},
                {"start": 1, "end": 2, "fields": {"dx": 50}},
            ])
            self.assertEqual(title, project["scenes"][0]["layers"][1])
            self.assertEqual(required_assets(result), [old_asset, new_asset])
            undo = self.send("撤销刚才的修改", "undo-layer-edit", done["version"])
            self.assertEqual(m.read_json(path), project)
            self.send("重做", "redo-layer-edit", undo["version"])
            self.assertEqual(m.read_json(path), result)

    def test_chat_changes_locked_caption_and_reorders_shots_in_one_review(self):
        project = m.normalize_project({"name": "时间线编辑", "ratio": "16:9", "scenes": [
            {"id": "intro", "name": "开始", "duration": 3},
            {"id": "body", "name": "过程", "duration": 3},
            {"id": "finish", "name": "检查", "duration": 3},
        ], "captions_locked": True, "captions": [
            {"start": 0, "end": 2, "text": "第一句"}, {"start": 3, "end": 4, "text": "第二句"}]}, m.asset_index())
        path = server.project_path(self.video["id"])
        m.save_json(path, project)
        m.save_json(flow.meta_path(self.video["id"]), {**self.video, "stage": "edit"})
        with patch("providers.structured", side_effect=AssertionError("these edits should work locally")):
            proposed = self.send("把第二镜前移；把第2条字幕改成「注意检查」；把第2条字幕的字号改为 42；"
                                 "把项目重命名为「新版验收」", "multiple-edits", 0)
            proposal = proposed["messages"][-1]["artifact"]
            self.assertEqual(proposal["kind"], "video-edit")
            self.assertEqual(m.read_json(path), project)
            applied = self.send("确认提案", "accept-two-edits", proposed["version"])
            edited = m.read_json(path)
            self.assertEqual(edited["name"], "新版验收")
            self.assertEqual([row["id"] for row in edited["scenes"]], ["body", "intro", "finish"])
            self.assertTrue(edited["captions_locked"])
            self.assertEqual(edited["captions"], [project["captions"][0], {**project["captions"][1], "text": "注意检查"}])
            self.assertEqual(edited["scenes"][1]["changes"], [
                {"start": 0, "end": 1, "fields": {"caption_style": {"size": 42}}},
            ])
            refused = self.send("把第二镜的背景改成 #123456", "outside-range", applied["version"],
                                scope={"start": 0, "end": 2, "tracks": ["main"]})
            self.assertTrue(refused["messages"][-1]["error"])
            self.assertEqual(m.read_json(path), edited)

    def test_saved_template_keeps_chat_edited_header(self):
        saved = flow.save_template(flow.DEFAULT, "页眉模板", {"ratio": "16:9", "scenes": [
            {"duration": 5, "layers": [
                {"type": "text", "name": "页眉", "template_field": "header", "text": "旧页眉", "x": 90},
                {"type": "text", "name": "主标题", "template_field": "title", "text": "原标题"},
            ]}]}, {})
        with patch("providers.structured", side_effect=AssertionError("rewriting a known field should work locally")):
            response = self.send("把模板的页眉改成「实验工作坊」", "edit-template-header", 0, refs=[saved["id"]])
            draft = response["messages"][-1]["artifact"]
            self.assertEqual(draft["kind"], "template-draft")
            self.assertEqual(draft["project"]["scenes"][0]["layers"][0]["text"], "实验工作坊")
            persisted = self.send("保存模板", "save-updated-template", response["version"])
        updated = persisted["messages"][-1]["artifact"]
        template = m.read_json(m.DATA / "templates" / (updated["id"] + ".json"))
        scene = flow.make_scene({"start": 0, "end": 4, "anchor": 0, "title": "实验主题", "screen": ""},
                                template["project"]["scenes"][0], None, "16:9")
        self.assertEqual(scene["layers"][0]["text"], "实验工作坊")
        self.assertEqual(scene["layers"][1]["text"], "实验主题")

    def test_bare_video_request_collects_requirements_before_any_work(self):
        with patch("providers.capabilities", return_value={}), patch("production.script_draft") as draft, \
                patch("production.synthesize_narration") as speech:
            state = self.send("帮我制作一条视频", "initial-video", 0)
        reply = state["messages"][-1]
        self.assertEqual(reply["pending"], "video")
        self.assertIn("这条视频想讲什么？", reply["text"])
        self.assertNotIn("artifact", reply)
        draft.assert_not_called()
        speech.assert_not_called()

    def test_microcourse_advances_only_by_review_and_uses_the_edited_copy(self):
        request = "根据下面的提示词制作一节微课：给新同事讲 Python 变量，时长一分钟。"
        route = {"intent": "request", "action": "video", "subject_missing": False}
        original = m.read_json(flow.timeline_path(self.video["id"]))
        index = flow.scoped_index(flow.DEFAULT, m.asset_index())
        draft = {"text": "变量能记录数据。", "provider": "fixture"}
        jobs = Mock()
        with patch("conversation.semantic_route", return_value=route) as decide, \
                patch("production.script_draft", return_value=draft) as write, \
                patch("production.synthesize_narration") as voice:
            reply = server.chat_turn({"id": self.video["id"], "request_id": "make-course", "text": request, "version": 0},
                                     flow.DEFAULT, jobs)
            state = reply["state"]
        decide.assert_called_once()
        write.assert_not_called()
        voice.assert_not_called()
        jobs.export.assert_not_called()
        self.assertEqual(reply["project"], original)
        self.assertEqual(state["stage"], "template")
        self.assertFalse(state["drafts"])

        def step(action, **fields):
            nonlocal state
            result = server.production_step({"id": self.video["id"], "version": state["version"], "action": action,
                                             **fields}, flow.DEFAULT, index)
            state = result["state"]
            return result["project"]

        for action in ("video", "render-video"):
            state = self.send("直接出片", "try-" + action, state["version"], action=action)
            self.assertIn("选择模板风格", state["messages"][-1]["text"])
            self.assertEqual(state["stage"], "template")

        def choose_template(_prompt, values, validate, **_options):
            self.assertIn("course-paper", {item["id"] for item in values["options"]})
            return "fixture", validate({"choice": "course-paper"})

        with (
            patch("production.script_draft", return_value=draft) as write,
            patch("providers.structured", side_effect=choose_template),
        ):
            step("choose-template", auto=True)
        write.assert_called_once()
        self.assertEqual(state["stage"], "script")
        self.assertEqual(state["drafts"], {"script": draft})
        revised = "变量用于保存值。"
        step("save", text=revised)
        self.assertEqual(flow.read_state(state["id"])["drafts"]["script"]["text"], revised)
        self.assertFalse(state["approvals"])
        with self.assertRaisesRegex(ValueError, "当前阶段"):
            step("synthesize")
        step("approve", text=revised)
        self.assertEqual(state["stage"], "audio")
        self.assertNotIn("audio", state["drafts"])
        step("attach", asset=self.voice)
        step("approve")
        self.assertEqual(state["stage"], "timing")
        step("draft", cues=[{"start": 0, "end": 1.4, "text": revised}])
        changed = [{"start": .1, "end": 1.6, "text": "变量保存数据。"}]
        step("save", cues=changed)
        self.assertEqual(state["stage"], "timing")
        self.assertNotIn("timing", state["approvals"])
        step("approve")
        self.assertEqual(state["stage"], "storyboard")
        with patch("providers.structured", return_value=("local", None)), patch("providers.capabilities", return_value={}):
            step("draft")
            step("approve")
            self.assertEqual(state["stage"], "roles")
            self.assertEqual(m.read_json(flow.timeline_path(self.video["id"])), original)
            timeline = step("approve", cast={})
        self.assertEqual(state["stage"], "edit")
        self.assertEqual(set(state["approvals"]), {"script", "audio", "timing", "storyboard", "roles"})
        self.assertEqual(timeline["captions"], changed)
        self.assertEqual(timeline["audio"][0]["asset"], self.voice)
        self.assertEqual(timeline["scenes"][0]["bg"], "#fbf5e9")
        self.assertNotIn("preview", state)

    def test_microcourse_waits_for_the_topic_and_accepts_an_exact_manuscript(self):
        with patch("conversation.semantic_route", return_value={"intent": "request", "action": "video"}), \
                patch("production.script_draft") as write:
            state = self.send("帮我做一个微课", "course-without-topic", 0)
            self.assertEqual(state["stage"], "template")
            self.assertFalse(state["drafts"])
            state = server.production_step({"id": state["id"], "version": state["version"], "action": "choose-template",
                                            "template": ""}, flow.DEFAULT)["state"]
            self.assertEqual(state["stage"], "brief")
            state = self.send("口播稿：数据可以存在变量里。", "course-with-script", state["version"])
        write.assert_not_called()
        self.assertEqual(state["drafts"]["script"]["text"], "数据可以存在变量里。")
        self.assertEqual(state["stage"], "audio")
        self.assertEqual(state["approvals"]["script"]["source"], "provided")

    def test_microcourse_uses_the_supplied_template_and_completed_materials(self):
        original = "变量用来保存值。"
        manuscript = m.register_asset("定稿.txt", original.encode())["id"]
        subtitle = m.register_asset("已校准字幕.srt", f"1\n00:00:00,100 --> 00:00:01,600\n{original}\n".encode())["id"]
        (m.DATA / "assets" / (self.voice + ".mp3")).write_bytes(b"fixture")
        evidence = "直接沿用定稿、原配音和校准字幕"
        route = {"intent": "request", "action": "microcourse", "course_reuse": {
            name: {"asset": key, "evidence": evidence}
            for name, key in (("script", manuscript), ("audio", self.voice), ("captions", subtitle))}}
        with patch("conversation.semantic_route", return_value=route) as intent, \
                patch("production.script_draft") as write, patch("production.synthesize_narration") as dub:
            state = self.send("做一节微课，" + evidence + "。", "ready-course", 0,
                              refs=["course-indigo", manuscript, self.voice, subtitle])
        intent.assert_called_once()
        write.assert_not_called()
        dub.assert_not_called()
        self.assertEqual(state["template"], "course-indigo")
        self.assertEqual(state["stage"], "storyboard")
        self.assertEqual({name: info["source"] for name, info in state["approvals"].items()},
                         {"script": "provided", "audio": "provided", "timing": "provided"})
        self.assertEqual(state["drafts"]["timing"]["cues"][0]["text"], original)
        self.assertNotIn("preview", state)

    def test_course_asks_what_to_reuse_then_rejects_unaligned_captions(self):
        subtitle = m.register_asset("不同版本.srt", "1\n00:00:00,100 --> 00:00:04,600\n版本有误。\n".encode())["id"]
        (m.DATA / "assets" / (self.voice + ".mp3")).write_bytes(b"fixture")
        route = {"intent": "request", "action": "microcourse",
                 "course_reuse": {"audio": {"asset": self.voice, "evidence": "直接使用原配音"}}}
        with patch("conversation.semantic_route", return_value=route), patch("production.script_draft") as write:
            state = self.send("做一节微课，按这些附件准备，不用模板。", "ambiguous-course", 0,
                              refs=[self.voice, subtitle])
        write.assert_not_called()
        self.assertEqual(state["stage"], "materials")
        self.assertEqual(state["guided_course"]["sources"], {})
        self.assertFalse(state["approvals"])
        data = {"id": state["id"], "version": state["version"], "action": "choose-materials"}
        with self.assertRaisesRegex(ValueError, "材料不在当前对话"):
            server.production_step({**data, "sources": {"audio": "unrelated", "captions": subtitle}}, flow.DEFAULT)
        state = server.production_step({**data, "sources": {"audio": self.voice, "captions": subtitle}},
                                       flow.DEFAULT)["state"]
        self.assertEqual(state["stage"], "timing")
        self.assertNotIn("timing", state["approvals"])
        self.assertIn("无法与这段配音", state["guided_course"]["issues"][0])

    def test_uploaded_json_can_be_the_template_when_the_user_chooses_it(self):
        template = {"name": "讲解提要", "ratio": "9:16", "scenes": [{"duration": 5, "bg": "#1a2338"}]}
        asset = m.register_asset("我的模板.json", dumps(template).encode())["id"]
        route = {"intent": "request", "action": "microcourse"}
        with patch("conversation.semantic_route", return_value=route), patch("production.script_draft",
                return_value={"text": "这是课程内容。", "provider": "fixture"}):
            state = self.send("用附件作为模板，制作一节 Python 微课。", "choose-uploaded-template", 0, refs=[asset])
        self.assertEqual(state["stage"], "script")
        self.assertEqual(state["guided_course"]["ratio"], "9:16")
        self.assertEqual(state["guided_course"]["template_project"]["scenes"][0]["bg"], "#1a2338")

    def test_attachment_only_cannot_start_a_course_even_if_the_model_suggests_it(self):
        with patch("conversation.semantic_route", return_value={"intent": "request", "action": "microcourse"}) as intent, \
                patch("production.script_draft") as write:
            state = self.send("", "only-an-attachment", 0, refs=[self.voice])
        intent.assert_called_once()
        write.assert_not_called()
        self.assertNotIn("guided_course", state)
        self.assertEqual(state["messages"][-1]["artifact"]["kind"], "source-material")

    def test_free_text_clarification_uses_the_original_attachments(self):
        brief = m.register_asset("准备材料.md", "讲解如何创建变量。".encode())["id"]
        with patch("conversation.semantic_route", side_effect=[{"intent": "unclear", "action": ""},
                       {"intent": "request", "action": "script"}]) as route, \
                patch("production.script_draft", return_value={"text": "先创建变量。", "provider": "fixture"}) as write:
            state = self.send("看看这些", "ambiguous-material", 0, refs=[brief])
            card = state["messages"][-1]
            self.assertEqual(card["artifact"]["kind"], "input-choice")
            state = self.send("请用它写一份讲稿。", "answer-free-text", state["version"], clarification_reply=card["id"])
        self.assertIn(brief, route.call_args.args[1])
        self.assertEqual(route.call_args.kwargs["clarification"]["material"], "看看这些")
        self.assertIn(brief, write.call_args.args[0]["refs"])
        self.assertEqual(state["messages"][-1]["artifact"]["kind"], "script")

    def test_delegating_a_clarification_can_only_use_options_from_that_card(self):
        brief = m.register_asset("准备材料.md", "讲解如何创建变量。".encode())["id"]

        def unknown_choice(_prompt, values, validate, **_options):
            self.assertEqual(values["context"], "看看这些")
            self.assertIn("input-reference", {item["id"] for item in values["options"]})
            return "fixture", validate({"choice": "render-video"})

        with (
            patch("conversation.semantic_route", return_value={"intent": "unclear", "action": ""}),
            patch("providers.structured", side_effect=unknown_choice) as decide,
        ):
            state = self.send("看看这些", "ambiguous-reference", 0, refs=[brief])
            card = state["messages"][-1]
            self.assertEqual(card["artifact"]["kind"], "input-choice")
            resolved = self.send("让 AI 决定", "delegate-reference", state["version"],
                                 action="choose-automatically", source=card["id"])
        decide.assert_called_once()
        self.assertEqual(resolved["messages"][-1]["artifact"]["kind"], "source-material")
        self.assertIn(brief, resolved["messages"][-1]["artifact"]["material_refs"])

    def test_a_course_topic_can_still_be_used_for_a_standalone_script(self):
        draft = {"text": "变量用于保存值。", "provider": "fixture"}
        with patch("conversation.semantic_route", return_value={"intent": "request", "action": "script"}), \
                patch("production.script_draft", return_value=draft):
            state = self.send("我想做一节 Python 微课，这次只要一份口播稿。", "just-a-script", 0)
        self.assertNotIn("guided_course", state)
        self.assertEqual(state["messages"][-1]["artifact"]["kind"], "script")
        self.assertEqual(state["messages"][-1]["artifact"]["script_text"], draft["text"])

    def test_saving_in_chat_creates_new_editable_artifacts_without_running_models(self):
        script = {"kind": "script", "script_text": "原口播稿。"}
        first = {"start": 0, "end": .8, "text": "原字幕。"}
        second = {"start": 1, "end": 1.8, "text": "下一句。"}
        captions = {"kind": "captions", "voice": self.voice, "script_text": script["script_text"],
                    "timing": {"duration": 2, "cuts": [], "cues": [first, second]}}
        m.save_json(flow.meta_path(self.video["id"]), {**self.video, "messages": [
            {"role": "assistant", "id": "original-script", "text": "", "artifact": script},
            {"role": "assistant", "id": "original-captions", "text": "", "artifact": captions},
        ]})
        with patch("conversation.semantic_route") as route, patch("production.synthesize_narration") as synthesize:
            state = self.send("改好的口播稿。", "saved-script", 0, action="save-script", source="original-script")
            self.assertEqual(state["messages"][-1]["artifact"]["script_text"], "改好的口播稿。")
            revised = {"start": .1, "end": .9, "text": "改好的字幕。"}
            state = self.send("保存字幕修改", "save-caption-changes", state["version"], action="save-captions",
                              source="original-captions", cue_edits=[{"index": 0, **revised}])
        route.assert_not_called()
        synthesize.assert_not_called()
        updated = state["messages"][-1]["artifact"]
        self.assertEqual(updated["timing"]["cues"], [revised, second])
        self.assertIn(revised["text"], m.find_asset(updated["asset"])["path"].read_text(encoding="utf-8"))
        self.assertEqual(state["messages"][1]["artifact"]["timing"]["cues"][0], first)

    def test_direct_request_keeps_a_topic_the_route_marked_as_missing(self):
        request = "你帮我进行python口播稿的制作。"
        result = {"intent": "request", "action": "script", "subject_missing": True}
        with patch("conversation.semantic_route", return_value=result) as first, \
                patch("production.script_draft", return_value={"text": "我们先认识 Python。", "provider": "fixture"}) as draft:
            state = self.send(request, "topic-given", 0)
        first.assert_called_once()
        draft.assert_called_once()
        self.assertEqual(draft.call_args.args[0]["brief"], request)
        self.assertEqual(state["messages"][-1]["artifact"]["kind"], "script")

    def test_topic_reply_continues_the_original_request_in_chat(self):
        response = {"intent": "unclear", "action": "answer"}
        with patch("conversation.semantic_route", return_value=response) as decide, \
                patch("production.script_draft", return_value={"text": "先填出差日期。", "provider": "fixture"}) as draft:
            opened = self.send("帮我写一份口播稿", "ask-about-script", 0)
            self.assertEqual(opened["messages"][-1]["pending"], "script")
            draft.assert_not_called()
            completed = self.send("给新同事讲差旅报销", "topic-reply", opened["version"])
        self.assertEqual(decide.call_args.kwargs["awaiting"], "script")
        draft.assert_called_once()
        brief = draft.call_args.args[0]["brief"]
        self.assertIn("帮我写一份口播稿", brief)
        self.assertIn("给新同事讲差旅报销", brief)
        self.assertEqual(completed["messages"][-1]["artifact"]["kind"], "script")

    def test_requirements_confirmation_uses_original_material_and_runs_once(self):
        material = m.register_asset("报销流程.txt", "先填写出差日期。".encode())["id"]
        with patch("production.script_draft", return_value={"text": "先填日期，再上传凭证。", "provider": "fixture"}) as draft:
            opened = self.send("填写制作需求", "requirements-start", 0, action="collect-requirements", refs=[material])
            card = opened["messages"][-1]
            self.assertEqual(card["artifact"]["kind"], "requirements")
            draft.assert_not_called()
            with self.assertRaisesRegex(ValueError, "主题或内容"):
                self.send("确认制作需求", "requirements-empty", opened["version"], action="confirm-requirements",
                          source=card["id"], requirements={"task": "script", "topic": "   "})
            values = {"task": "script", "topic": "差旅报销", "audience": "新员工", "preferences": "控制在两分钟"}
            arguments = {"action": "confirm-requirements", "source": card["id"], "requirements": values}
            confirmed = self.send("确认制作需求", "requirements-confirm", opened["version"], **arguments)
            repeated = self.send("确认制作需求", "requirements-confirm", opened["version"], **arguments)
            self.assertEqual(confirmed["version"], repeated["version"])
        draft.assert_called_once()
        context = draft.call_args.args[0]
        self.assertEqual(context["refs"], [material])
        for line in ("差旅报销", "新员工", "控制在两分钟"):
            self.assertIn(line, context["brief"])
        self.assertEqual(confirmed["messages"][-1]["artifact"]["kind"], "script")
        recorded = next(line for line in confirmed["messages"] if line["id"] == "requirements-confirm")
        self.assertEqual(recorded["requirements"], values)
        self.assertIn("差旅报销", recorded["text"])


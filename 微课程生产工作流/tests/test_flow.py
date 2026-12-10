import contextlib
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
import wave
import zipfile
import subprocess
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import flow  # noqa: E402
from episode_merge import _footer, _slots, episode_merge  # noqa: E402


class WorkflowGateTests(unittest.TestCase):
    def test_screen_srt_preserves_cues_and_only_sanitizes_trailing_punctuation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spoken = root / "spoken.srt"
            screen = root / "screen.srt"
            spoken.write_text("1\n00:00:00,000 --> 00:00:00,800\n你好，世界。\n", encoding="utf-8")
            screen.write_text("1\n00:00:00,000 --> 00:00:00,800\n你好，世界\n", encoding="utf-8")
            self.assertEqual(flow.screen_srt_issues(spoken, screen), [])
            screen.write_text("1\n00:00:00,050 --> 00:00:00,800\n你好，世界\n", encoding="utf-8")
            self.assertIn("第 1 条屏显字幕编号或时间与校准字幕不一致",
                          flow.screen_srt_issues(spoken, screen))
            screen.write_text("1\n00:00:00,000 --> 00:00:00,800\n你好，地球\n", encoding="utf-8")
            self.assertIn("第 1 条屏显字幕文字须只去除允许的句末标点",
                          flow.screen_srt_issues(spoken, screen))

    def test_audio_alignment_report_checks_every_caption_against_heard_audio(self):
        cues = [(0.1, 0.8, "你好"), (1.1, 1.8, "世界")]
        report = {"schema_version": 1, "audio_sha256": "audio-v1", "srt_sha256": "srt-v1",
                  "method": "manual_listening", "source_evidence": "逐段听音并查看波形",
                  "cues": [{"number": 1, "audio_start": 0.1, "audio_end": 0.8, "heard_text": "你好"},
                           {"number": 2, "audio_start": 1.1, "audio_end": 1.8, "heard_text": "世界"}]}
        self.assertEqual(flow.alignment_report_issues(report, "audio-v1", "srt-v1", 2.0, cues), [])
        report["cues"][1]["audio_start"] = 0.8
        self.assertIn("第 2 条字幕与音频实测起止相差超过 0.15 秒",
                      flow.alignment_report_issues(report, "audio-v1", "srt-v1", 2.0, cues))
        report["cues"][1]["audio_start"] = 1.1
        report["cues"][1]["heard_text"] = "再见"
        self.assertIn("第 2 条字幕与听到的语音文字不一致",
                      flow.alignment_report_issues(report, "audio-v1", "srt-v1", 2.0, cues))
        self.assertIn("对齐记录未绑定当前正式音频与字幕",
                      flow.alignment_report_issues(report, "audio-v2", "srt-v1", 2.0, cues))

    def test_storyboard_requires_current_audio_and_continuous_narration(self):
        board = {"schema_version": 1, "audio_sha256": "audio-v1", "srt_sha256": "srt-v1",
                 "granularity_instruction": "每个逻辑转折一镜，由用户指定",
                 "template_policy": {"mode": "varied", "reason": "对比和结论需要不同主体版式"},
                 "scenes": [
                     {"id": "01", "start": 0.0, "duration": 1.0, "cue_numbers": [1], "narration": "你好",
                      "screen_text": "你好", "visual": "人物出场", "transition": "移动", "asset_ids": [],
                      "logic_role": "提出问题", "logic_link": "开场", "layout_id": "person", "effect": "push-in",
                      "effect_reason": "引出人物",
                      "visual_beats": [{"time": 0.2, "cue_number": 1, "spoken_trigger": "你好",
                                        "element": "人物", "action": "appear"}]},
                     {"id": "02", "start": 1.0, "duration": 1.0, "cue_numbers": [2], "narration": "世界",
                      "screen_text": "世界", "visual": "人物回应", "transition": "收束", "asset_ids": [],
                      "logic_role": "回答问题", "logic_link": "承接上一镜", "layout_id": "answer", "effect": "reveal",
                      "effect_reason": "呈现结论",
                      "visual_beats": [{"time": 1.2, "cue_number": 2, "spoken_trigger": "世界",
                                        "element": "结论", "action": "highlight"}]}]}
        cues = [(0.0, 0.8, "你好"), (1.0, 1.8, "世界")]
        self.assertEqual(flow.storyboard_issues(board, "audio-v1", "srt-v1", "你好世界", 2.0, cues), [])
        board["scenes"][0]["screen_text"] = ""
        self.assertEqual(flow.storyboard_issues(board, "audio-v1", "srt-v1", "你好世界", 2.0, cues), [])
        board["scenes"][0]["screen_text"] = "你好"
        board["scenes"][1]["visual_beats"][0]["time"] = 1.98
        self.assertIn("第 2 镜第 1 个画面动作时间与触发词所在字幕段不相交",
                      flow.storyboard_issues(board, "audio-v1", "srt-v1", "你好世界", 2.0, cues))
        board["scenes"][1]["visual_beats"][0]["time"] = 1.2
        board["scenes"][1]["visual_beats"][0]["spoken_trigger"] = "你好"
        self.assertIn("第 2 镜第 1 个画面动作触发词须来自本镜旁白或所关联字幕",
                      flow.storyboard_issues(board, "audio-v1", "srt-v1", "你好世界", 2.0, cues))
        board["scenes"][1]["visual_beats"][0]["spoken_trigger"] = "世界"
        saved_beats = board["scenes"][1]["visual_beats"]
        board["scenes"][1]["visual_beats"] = []
        self.assertIn("第 2 镜至少需要一个随声音触发的画面动作",
                      flow.storyboard_issues(board, "audio-v1", "srt-v1", "你好世界", 2.0, cues))
        board["scenes"][1]["visual_beats"] = saved_beats
        board["template_policy"] = {"mode": "unified", "reason": "一致"}
        self.assertIn("选择统一主体版式时，各镜 layout_id 应一致",
                      flow.storyboard_issues(board, "audio-v1", "srt-v1", "你好世界", 2.0, cues))
        board["template_policy"] = {"mode": "varied", "reason": "内容逻辑需要不同版式"}
        board["scenes"][1]["effect_reason"] = ""
        self.assertIn("第 2 镜缺少动效服务内容的理由",
                      flow.storyboard_issues(board, "audio-v1", "srt-v1", "你好世界", 2.0, cues))
        board["scenes"][1]["effect_reason"] = "呈现结论"
        board["scenes"][0]["narration"] = "你好世"
        board["scenes"][1]["narration"] = "界"
        self.assertIn("第 1 镜旁白与所关联 SRT 字幕段不一致",
                      flow.storyboard_issues(board, "audio-v1", "srt-v1", "你好世界", 2.0, cues))
        board["scenes"][0]["narration"] = "你好"
        board["scenes"][1]["narration"] = "世界"
        self.assertIn("分镜版本未绑定当前正式音频与校准字幕",
                      flow.storyboard_issues(board, "audio-v2", "srt-v1", "你好世界", 2.0, cues))
        board["scenes"][1]["start"] = 1.3
        issues = flow.storyboard_issues(board, "audio-v1", "srt-v1", "你好世界", 2.0, cues)
        self.assertIn("第 2 镜与上一镜时间不连续", issues)
        board["scenes"][1]["start"] = 1.0
        board["scenes"][1]["cue_numbers"] = [1]
        self.assertIn("分镜未覆盖所有 SRT 字幕段",
                      flow.storyboard_issues(board, "audio-v1", "srt-v1", "你好世界", 2.0, cues))
        board["scenes"][1]["cue_numbers"] = [2]
        board["scenes"][1]["narration"] = ""
        self.assertIn("分镜各镜旁白未完整覆盖已确认正文",
                      flow.storyboard_issues(board, "audio-v1", "srt-v1", "你好世界", 2.0, cues))

    def test_character_master_must_be_in_approved_image_or_scene(self):
        scene = ('<img data-asset-id="VIS-scene" data-character-masters="VIS-worker VIS-graduate" src="scene.png">'
                 '<img data-asset-id="VIS-unapproved" data-character-masters="VIS-boss" src="other.png">')
        self.assertTrue(flow.character_master_shown(scene, "VIS-worker", {"VIS-scene"}))
        self.assertTrue(flow.character_master_shown(scene, "VIS-graduate", {"VIS-scene"}))
        self.assertFalse(flow.character_master_shown(scene, "VIS-boss", {"VIS-scene"}))
        self.assertFalse(flow.character_master_shown(scene, "VIS-worker", {"VIS-other"}))

    def test_generated_asset_requires_role_tags_and_matching_user_review(self):
        asset = {"origin": "new_generated", "approval_schema_version": 2,
                 "role_id": "boss", "role_name": "老板",
                 "identity_description": "已选定的老板人物母版",
                 "tags": ["老板", "企业负责人", "浅色认知课"], "sha256": "image-hash"}
        self.assertFalse(flow.generated_asset_review_valid(asset))
        asset["tag_review"] = {"status": "approved", "evidence": "用户确认候选A及标签",
                               "image_sha256": asset["sha256"],
                               "tags_sha256": flow.tags_digest(asset["tags"])}
        self.assertTrue(flow.generated_asset_review_valid(asset))
        asset["tags"].append("未经确认的新标签")
        self.assertFalse(flow.generated_asset_review_valid(asset))
        asset["tags"].pop()
        asset["sha256"] = "different-image"
        self.assertFalse(flow.generated_asset_review_valid(asset))

    def test_audio_storyboard_visual_gates_without_extra_user_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            segment = Path(tmp).resolve()
            (segment / "production-state.json").write_text("{}", encoding="utf-8")
            state = json.loads((ROOT / "templates/production-state.template.json").read_text(encoding="utf-8"))
            state["segment_id"] = "TEST"
            state["title"] = "审核关口测试"
            state["teacher_narration"].update(approval_status="approved", approval_evidence="user-reviewed-v1")
            state["script"].update(file="script.txt", status="approved", approval_evidence="user-reviewed-v1")
            (segment / "script.txt").write_text("你好 AI。", encoding="utf-8")
            state["script"]["sha256"] = flow.digest(segment / "script.txt")
            state["script"]["prompt_spoken_file"] = "script.txt"
            for key, filename in [("analysis_file", "analysis.md"), ("page_design_file", "pages.md"),
                                  ("timed_script_file", "timed.md")]:
                (segment / filename).write_text("已核对", encoding="utf-8")
                state["teacher_narration"][key] = filename
            (segment / "subtitles.srt").write_text("1\n00:00:00,000 --> 00:00:00,800\n你好 AI。\n", encoding="utf-8")
            state["srt"].update(file="subtitles.srt", sha256=flow.digest(segment / "subtitles.srt"))
            with wave.open(str(segment / "audio.wav"), "wb") as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(24000)
                out.writeframes(b"\0" * 24000 * 2)
            state["audio"].update(file="audio.wav", sha256=flow.digest(segment / "audio.wav"), text_check="pass")
            (segment / "screen.srt").write_text("1\n00:00:00,000 --> 00:00:00,800\n你好 AI\n", encoding="utf-8")
            state["srt"].update(screen_file="screen.srt", screen_sha256=flow.digest(segment / "screen.srt"))
            alignment = {"schema_version": 1, "audio_sha256": state["audio"]["sha256"],
                         "srt_sha256": state["srt"]["sha256"], "method": "manual_listening",
                         "source_evidence": "测试时逐段听音并校准波形",
                         "cues": [{"number": 1, "audio_start": 0.0, "audio_end": 0.8,
                                   "heard_text": "你好 AI。"}]}
            (segment / "alignment.json").write_text(json.dumps(alignment, ensure_ascii=False), encoding="utf-8")
            state["srt"].update(alignment_report_file="alignment.json",
                                alignment_report_sha256=flow.digest(segment / "alignment.json"),
                                alignment_review_status="reviewed", alignment_review_evidence="逐条听审记录",
                                alignment_review_report_sha256=flow.digest(segment / "alignment.json"),
                                caption_review_status="reviewed", caption_review_evidence="逐条字幕试听复核",
                                caption_review_audio_sha256=state["audio"]["sha256"],
                                caption_review_srt_sha256=state["srt"]["screen_sha256"])
            board = {"schema_version": 1, "audio_sha256": state["audio"]["sha256"],
                     "srt_sha256": state["srt"]["sha256"],
                     "granularity_instruction": "用户指定：这一句一镜",
                     "template_policy": {"mode": "unified", "reason": "只有一个逻辑点，保持同一主体版式"},
                     "scenes": [{"id": "01", "start": 0.0, "duration": 1.0, "cue_numbers": [1],
                                 "screen_text": "你好 AI", "narration": "你好 AI。",
                                 "visual": "人物向 AI 提问", "asset_ids": [], "transition": "定格收束",
                                 "logic_role": "提出问题", "logic_link": "开场", "layout_id": "question",
                                 "effect": "none", "effect_reason": "短句保留稳定画面",
                                 "visual_beats": [{"time": 0.2, "cue_number": 1, "spoken_trigger": "你好",
                                                   "element": "提问人物", "action": "appear"}]}]}
            (segment / "storyboard.json").write_text(json.dumps(board, ensure_ascii=False), encoding="utf-8")
            state["storyboard"].update(file="storyboard.json", sha256=flow.digest(segment / "storyboard.json"),
                                       audio_sha256=state["audio"]["sha256"], srt_sha256=state["srt"]["sha256"],
                                       granularity_instruction=board["granularity_instruction"],
                                       granularity_user_evidence="用户确认一镜一句",
                                       status="user_approved", user_approval_evidence="user-reviewed-storyboard-v1",
                                       approved_sha256=flow.digest(segment / "storyboard.json"))
            (segment / "logo.png").write_bytes(b"logo")
            state["visual"]["brand_asset_ids"] = ["VIS-test-logo"]
            state["visual"]["character_plan"].update(mode="diagram_only", reason="此镜图解更清楚")
            state["visual"]["assets"] = [{"id": "VIS-test-logo", "status": "approved", "file": "logo.png",
                                           "sha256": flow.digest(segment / "logo.png")}]
            (segment / "master.html").write_text("<html></html>", encoding="utf-8")
            (segment / "shell.html").write_text("<html><head>{{SCENE_CSS_LINK}}{{THEME_CSS}}</head><body><header class=\"series-header\">{{HEADER_TEXT}}{{LOGO_SRC}}</header>{{BODY_HTML}}{{CAPTION_TEXT}}{{MOTION_SCRIPT}}</body></html>", encoding="utf-8")
            (segment / "theme.css").write_text(":root{}", encoding="utf-8")
            Image.new("RGB", (1920, 1080), "white").save(segment / "master.png")
            state["series_template"].update(
                version="v1", style_id="soft_green", status="ready",
                source_html_file="master.html", source_html_sha256=flow.digest(segment / "master.html"),
                shell_html_file="shell.html", shell_html_sha256=flow.digest(segment / "shell.html"),
                source_css_file="theme.css", source_css_sha256=flow.digest(segment / "theme.css"),
                preview_file="master.png", preview_sha256=flow.digest(segment / "master.png"))
            (segment / "scene.html").write_text("<p>主体</p>", encoding="utf-8")
            Image.new("RGB", (64, 64), "green").save(segment / "background.png")
            state.update(course_name="淘课 · AI落地官赋能营", episode_id="02", episode_header="02能力目标",
                         section_id="01", section_title="审核关口测试")
            (segment / "production-state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                flow.template_compose(type("Args", (), {"segment": str(segment), "scene": "scene.html",
                                                       "scene_css": None, "motion_js": None,
                                                       "background_image": "background.png",
                                                       "caption": "", "output": "episode.html"})())
            state = json.loads((segment / "production-state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["animation"]["background_image_sha256"], flow.digest(segment / "background.png"))
            self.assertIn('class="series-background-image"', (segment / "episode.html").read_text(encoding="utf-8"))

            def gate(name):
                (segment / "production-state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
                with contextlib.redirect_stdout(io.StringIO()):
                    return flow.check(type("Args", (), {"segment": str(segment), "gate": name})())

            self.assertEqual(gate("timing"), 0)
            state["srt"]["caption_review_status"] = "pending"
            self.assertEqual(gate("timing"), 2)
            state["srt"]["caption_review_status"] = "reviewed"
            state["srt"]["caption_review_srt_sha256"] = "old-subtitle-hash"
            self.assertEqual(gate("timing"), 2)
            state["srt"]["caption_review_srt_sha256"] = state["srt"]["screen_sha256"]
            self.assertEqual(gate("storyboard"), 0)
            state["series_template"]["status"] = "pending"
            self.assertEqual(gate("storyboard"), 0)
            self.assertEqual(gate("frames"), 2)
            state["series_template"]["status"] = "ready"
            state["storyboard"]["granularity_user_evidence"] = None
            self.assertEqual(gate("storyboard"), 2)
            state["storyboard"]["granularity_user_evidence"] = "用户确认一镜一句"
            board["granularity_instruction"] = "代理擅自改成逐词一镜"
            (segment / "storyboard.json").write_text(json.dumps(board, ensure_ascii=False), encoding="utf-8")
            state["storyboard"]["sha256"] = flow.digest(segment / "storyboard.json")
            self.assertEqual(gate("storyboard"), 2)
            board["granularity_instruction"] = state["storyboard"]["granularity_instruction"]
            (segment / "storyboard.json").write_text(json.dumps(board, ensure_ascii=False), encoding="utf-8")
            state["storyboard"]["sha256"] = flow.digest(segment / "storyboard.json")
            state["storyboard"]["approved_sha256"] = state["storyboard"]["sha256"]
            board["scenes"][0]["screen_text"] = "未经审核的新屏显词"
            (segment / "storyboard.json").write_text(json.dumps(board, ensure_ascii=False), encoding="utf-8")
            state["storyboard"]["sha256"] = flow.digest(segment / "storyboard.json")
            self.assertEqual(gate("storyboard"), 2)
            board["scenes"][0]["screen_text"] = "你好 AI"
            (segment / "storyboard.json").write_text(json.dumps(board, ensure_ascii=False), encoding="utf-8")
            state["storyboard"]["sha256"] = flow.digest(segment / "storyboard.json")
            state["animation"]["storyboard_sha256"] = state["storyboard"]["sha256"]
            self.assertEqual(gate("frames"), 2)
            state["visual"]["character_plan"].update(mode="character_led", role_asset_ids={"worker": "VIS-missing"}, beats=[12])
            self.assertEqual(gate("frames"), 2)
            state["visual"]["character_plan"].update(mode="diagram_only", role_asset_ids={}, beats=[])
            new_asset = state["visual"]["assets"][0]
            new_asset.update(origin="new_generated", approval_schema_version=2,
                             role_id="boss", role_name="老板",
                             identity_description="已确认的老板形象", tags=["老板", "企业负责人"])
            self.assertEqual(gate("frames"), 2)
            new_asset["tag_review"] = {"status": "approved", "evidence": "用户确认图片和标签",
                                       "image_sha256": new_asset["sha256"],
                                       "tags_sha256": flow.tags_digest(new_asset["tags"])}
            self.assertEqual(gate("frames"), 2)
            frames = ["keyframe-0.png"]
            for filename in frames:
                Image.new("RGB", (1920, 1080), "white").save(segment / filename)
            state["keyframes"].update(version="frames-v1", status="ready", files=frames,
                                      scene_frames=[{"scene_id": "01", "time": 0.5, "file": frames[0]}],
                                      storyboard_sha256=state["storyboard"]["sha256"], template_version="v1")
            self.assertEqual(gate("frames"), 0)
            state["keyframes"]["scene_frames"] = []
            self.assertEqual(gate("frames"), 2)
            state["keyframes"]["scene_frames"] = [{"scene_id": "01", "time": 0.5, "file": frames[0]}]
            state["keyframes"]["storyboard_sha256"] = "outdated-storyboard"
            self.assertEqual(gate("frames"), 2)
            state["keyframes"]["storyboard_sha256"] = state["storyboard"]["sha256"]
            self.assertEqual(gate("full"), 0)
            self.assertEqual(gate("sample"), 2)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=green:s=320x180:d=1",
                            "-i", str(segment / "audio.wav"), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", "-shortest", str(segment / "sample.mp4")], check=True, capture_output=True)
            (segment / "sample-qa.md").write_text("已审核", encoding="utf-8")
            state["motion_sample"].update(status="ready",
                                          file="sample.mp4", qa_report_file="sample-qa.md",
                                          storyboard_sha256=state["storyboard"]["sha256"], template_version="v1",
                                          keyframes_version="frames-v1")
            self.assertEqual(gate("sample"), 0)
            state["motion_sample"]["keyframes_version"] = "outdated-frames"
            self.assertEqual(gate("sample"), 2)
            self.assertEqual(gate("full"), 0)

    def test_old_asset_hash_is_checked_before_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            segment = Path(tmp).resolve()
            state = json.loads((ROOT / "templates/production-state.template.json").read_text(encoding="utf-8"))
            (segment / "production-state.json").write_text(json.dumps(state), encoding="utf-8")
            asset = b"approved-logo"
            archive = segment / "assets.zip"
            index = {"assets": [{"id": "VIS-test", "file": "03图形与品牌/Logo/logo.png", "status": "已使用",
                                 "sha256": hashlib.sha256(asset).hexdigest()}]}
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("资产库/资产索引.json", json.dumps(index, ensure_ascii=False))
                z.writestr("资产库/03图形与品牌/Logo/logo.png", asset)
            args = type("Args", (), {"zip": str(archive), "id": "VIS-test", "segment": str(segment), "brand": True})()
            with contextlib.redirect_stdout(io.StringIO()):
                flow.asset_copy(args)
            saved = json.loads((segment / "production-state.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["visual"]["brand_asset_ids"], ["VIS-test"])
            self.assertEqual(flow.digest(segment / saved["visual"]["assets"][0]["file"]), hashlib.sha256(asset).hexdigest())

    def test_live_library_reuses_only_approved_tagged_asset(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            library, segment = root / "library", root / "segment"
            library.mkdir()
            segment.mkdir()
            state = json.loads((ROOT / "templates/production-state.template.json").read_text(encoding="utf-8"))
            (segment / "production-state.json").write_text(json.dumps(state), encoding="utf-8")
            image = library / "boss.png"
            image.write_bytes(b"approved-boss")
            asset = {"id": "VIS-boss", "file": "boss.png", "sha256": flow.digest(image),
                     "status": "用户已批准", "origin": "new_generated", "approval_schema_version": 2,
                     "role_id": "boss", "role_name": "老板", "identity_description": "亲切的企业负责人",
                     "tags": ["老板", "企业负责人"]}
            (library / "资产索引.json").write_text(json.dumps({"assets": [asset]}, ensure_ascii=False), encoding="utf-8")
            args = type("Args", (), {"library": str(library), "zip": None, "id": "VIS-boss",
                                    "segment": str(segment), "brand": False})()
            with self.assertRaisesRegex(ValueError, "标签审核"):
                flow.asset_copy(args)
            asset["tag_review"] = {"status": "approved", "evidence": "用户确认老板候选及标签",
                                   "image_sha256": asset["sha256"],
                                   "tags_sha256": flow.tags_digest(asset["tags"])}
            (library / "资产索引.json").write_text(json.dumps({"assets": [asset]}, ensure_ascii=False), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                flow.asset_copy(args)
            saved = json.loads((segment / "production-state.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["visual"]["assets"][0]["tags"], asset["tags"])
            self.assertEqual(flow.digest(segment / saved["visual"]["assets"][0]["file"]), asset["sha256"])

    def test_asset_register_preserves_index_and_binds_approved_tags(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            library, pending = root / "library", root / "pending"
            library.mkdir()
            pending.mkdir()
            (library / "资产索引.json").write_text(json.dumps({"schema_version": 1, "assets": [], "roles": []}), encoding="utf-8")
            (pending / "boss.png").write_bytes(b"new-boss-image")
            candidate = {"image": "boss.png", "role_id": "boss", "role_name": "老板",
                         "prompt": "生成亲切的企业负责人候选图",
                         "identity_description": "亲切的企业负责人", "tags": ["老板", "企业负责人"]}
            record = pending / "candidate.json"
            record.write_text(json.dumps(candidate, ensure_ascii=False), encoding="utf-8")
            args = type("Args", (), {"library": str(library), "candidate": str(record), "evidence": ""})()
            with self.assertRaisesRegex(ValueError, "审核依据"):
                flow.asset_register(args)
            args.evidence = "用户确认候选图片、身份和两个标签"
            with contextlib.redirect_stdout(io.StringIO()):
                flow.asset_register(args)
            index = json.loads((library / "资产索引.json").read_text(encoding="utf-8"))
            asset = index["assets"][0]
            self.assertTrue(flow.generated_asset_review_valid(asset))
            self.assertEqual(flow.digest(library / asset["file"]), asset["sha256"])
            self.assertEqual(index["roles"][0]["asset_ids"], [asset["id"]])
            self.assertEqual(len(list((library / "索引历史").glob("*.json"))), 1)
            with self.assertRaisesRegex(ValueError, "已在正式索引"):
                flow.asset_register(args)

    def test_scene_asset_uses_category_without_character_role(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            library, pending = root / "library", root / "pending"
            library.mkdir()
            pending.mkdir()
            (library / "资产索引.json").write_text('{"assets":[],"roles":[]}', encoding="utf-8")
            (pending / "scene.png").write_bytes(b"office-scene")
            candidate = {"image": "scene.png", "kind": "场景", "category_id": "office",
                         "prompt": "生成团队协作办公室场景",
                         "title": "办公室协作", "identity_description": "团队协作的办公室场景",
                         "tags": ["办公室", "团队协作", "浅色课程"]}
            record = pending / "candidate.json"
            record.write_text(json.dumps(candidate, ensure_ascii=False), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                flow.asset_register(type("Args", (), {"library": str(library), "candidate": str(record),
                                                     "evidence": "用户确认场景和标签"})())
            index = json.loads((library / "资产索引.json").read_text(encoding="utf-8"))
            self.assertTrue(flow.generated_asset_review_valid(index["assets"][0]))
            self.assertEqual(index["roles"], [])

    def test_episode_premerge_checks_header_order_and_progress_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            segment = root / "section-01"
            segment.mkdir()
            state = {"episode_id": "UP", "episode_header": "上集 软件系统的基础架构",
                     "section_id": "01", "section_title": "软件系统是什么",
                     "delivery": {"video_sha256": None}}
            (segment / "section.mp4").write_bytes(b"video")
            (segment / "section.srt").write_text("字幕", encoding="utf-8")
            state["delivery"]["video_sha256"] = flow.digest(segment / "section.mp4")
            state["delivery"]["srt_sha256"] = flow.digest(segment / "section.srt")
            (segment / "production-state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            manifest = json.loads((ROOT / "templates/episode-manifest.template.json").read_text(encoding="utf-8"))
            manifest.update(episode_id="UP", episode_header=state["episode_header"],
                            section_order_approved=True, section_order_approval_evidence="user-confirmed")
            manifest["sections"] = [{"section_id": "01", "section_title": "软件系统是什么",
                                     "segment_state_file": "section-01/production-state.json",
                                     "video_file": "section.mp4", "video_sha256": state["delivery"]["video_sha256"],
                                     "srt_file": "section.srt", "srt_sha256": state["delivery"]["srt_sha256"],
                                     "closing_checked": True, "opening_checked": True}]
            manifest["progress"]["labels"] = ["软件系统是什么"]
            manifest_path = root / "episode.json"
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(flow.episode_check(type("Args", (), {"manifest": str(manifest_path), "gate": "premerge"})()), 0)
                manifest["progress"]["labels"] = ["01 软件系统是什么"]
                manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
                self.assertEqual(flow.episode_check(type("Args", (), {"manifest": str(manifest_path), "gate": "premerge"})()), 2)

    def test_episode_merge_preserves_voice_and_builds_one_second_semantic_pause(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = json.loads((ROOT / "templates/episode-manifest.template.json").read_text(encoding="utf-8"))
            manifest.update(episode_id="QA", episode_header="QA 合集",
                            section_order_approved=True, section_order_approval_evidence="测试确认")
            manifest["sections"] = []
            titles = ["提出问题", "给出答案"]
            for index, color in enumerate(("red", "blue"), 1):
                segment = root / f"section-{index}"
                segment.mkdir()
                video = segment / "section.mp4"
                command = ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                           f"color=c={color}:s=320x180:r=30:d=1", "-f", "lavfi", "-i",
                           "sine=frequency=440:sample_rate=48000:duration=0.7", "-filter_complex",
                           "[1:a]adelay=100,apad,atrim=duration=1[a]", "-map", "0:v", "-map", "[a]",
                           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30", "-c:a", "aac",
                           "-ar", "48000", "-ac", "2", str(video)]
                subprocess.run(command, check=True, capture_output=True)
                (segment / "section.srt").write_text(
                    "1\n00:00:00,100 --> 00:00:00,800\n测试口播\n", encoding="utf-8")
                state = {"episode_id": "QA", "episode_header": "QA 合集",
                         "section_id": f"0{index}", "section_title": titles[index-1],
                         "delivery": {"video_sha256": flow.digest(video),
                                      "srt_sha256": flow.digest(segment / "section.srt")}}
                (segment / "production-state.json").write_text(
                    json.dumps(state, ensure_ascii=False), encoding="utf-8")
                manifest["sections"].append({"section_id": f"0{index}", "section_title": titles[index-1],
                                             "segment_state_file": f"section-{index}/production-state.json",
                                             "video_file": "section.mp4", "video_sha256": flow.digest(video),
                                             "srt_file": "section.srt",
                                             "srt_sha256": flow.digest(segment / "section.srt"),
                                             "closing_checked": True,
                                             "opening_checked": True})
            manifest["progress"]["labels"] = titles
            manifest_path = root / "episode.json"
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            args = type("Args", (), {"manifest": str(manifest_path), "output": "merged/episode.mp4",
                                    "srt_output": "merged/episode.srt", "qa_output": "merged/qa.json",
                                    "width": 320, "height": 180})()
            source_hashes = [flow.digest(root / f"section-{i}/section.mp4") for i in (1, 2)]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(episode_merge(args, flow.episode_check), 0)
            self.assertEqual(source_hashes, [flow.digest(root / f"section-{i}/section.mp4") for i in (1, 2)])
            merged = root / "merged/episode.mp4"
            merged_srt = root / "merged/episode.srt"
            report = json.loads((root / "merged/qa.json").read_text(encoding="utf-8"))
            self.assertAlmostEqual(float(flow.media_info(merged)["format"]["duration"]), 2.7, delta=1/30 + .005)
            cues = flow.srt_cues(merged_srt)
            self.assertAlmostEqual(cues[1][0] - cues[0][1], 1.0, delta=1/30)
            self.assertEqual(report["boundaries"][0]["bridge_frames"], 21)
            self.assertEqual(report["boundaries"][0]["fade_out_frames"], 6)
            self.assertEqual(report["boundaries"][0]["fade_in_frames"], 6)
            self.assertEqual(report["boundaries"][0]["srt_semantic_pause_ms"], 1000)
            self.assertEqual(json.loads(manifest_path.read_text(encoding="utf-8"))["merged_episode"]["review_status"],
                             "pending")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(flow.episode_check(type("Args", (), {"manifest": str(manifest_path),
                                                                    "gate": "release"})()), 2)
            approved_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            approved_manifest["merged_episode"]["review_status"] = "user_approved"
            manifest_path.write_text(json.dumps(approved_manifest, ensure_ascii=False), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(flow.episode_check(type("Args", (), {"manifest": str(manifest_path),
                                                                    "gate": "release"})()), 0)

            def sample(second):
                result = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-v", "error",
                                         "-ss", str(second), "-i", str(merged), "-frames:v", "1",
                                         "-f", "image2pipe", "-vcodec", "png", "-"],
                                        check=True, capture_output=True)
                return Image.open(io.BytesIO(result.stdout)).convert("RGB").getpixel((160, 50))

            red = sample(.9)
            fade_out = sample(1.03)
            neutral = sample(1.32)
            fade_in = sample(1.57)
            blue = sample(1.76)
            self.assertGreater(red[0], fade_out[0])
            self.assertGreater(fade_out[0], neutral[0])
            self.assertGreater(blue[2], fade_in[2])
            self.assertGreater(fade_in[2], neutral[2])

            silent = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-v", "error",
                                     "-ss", "1.1", "-t", "0.35", "-i", str(merged), "-vn",
                                     "-ac", "1", "-ar", "48000", "-f", "s16le", "-"],
                                    check=True, capture_output=True).stdout
            samples = memoryview(silent).cast("h")
            rms = math.sqrt(sum(int(value) ** 2 for value in samples) / len(samples))
            self.assertLess(rms, 100)
            with self.assertRaisesRegex(ValueError, "输出文件已存在"):
                episode_merge(args, flow.episode_check)

            second_srt = root / "section-2/section.srt"
            second_srt.write_text("1\n00:00:00,950 --> 00:00:00,990\n测试口播\n", encoding="utf-8")
            changed_hash = flow.digest(second_srt)
            state_path = root / "section-2/production-state.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state["delivery"]["srt_sha256"] = changed_hash
            state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            approved_manifest["sections"][1]["srt_sha256"] = changed_hash
            manifest_path.write_text(json.dumps(approved_manifest, ensure_ascii=False), encoding="utf-8")
            args.output, args.srt_output, args.qa_output = "new.mp4", "new.srt", "new-qa.json"
            with self.assertRaisesRegex(ValueError, "源片首尾已留"):
                episode_merge(args, flow.episode_check)
            self.assertFalse((root / "new.mp4").exists())

    def test_progress_footer_distributes_four_sections_without_overlap(self):
        slots = _slots(1920, 4)
        self.assertEqual(len(slots), 4)
        self.assertTrue(all(left < right for left, right in slots))
        self.assertTrue(all(slots[i][1] < slots[i+1][0] for i in range(3)))
        image = _footer(1920, 1080, ["为什么萃取", "SIPOC与COPIS：从客户倒推业务",
                                    "销售流程拆解与资料流转", "赢得商机：活动与模板"], 2)
        self.assertEqual(image.size, (1920, 72))
        self.assertEqual(image.getpixel((slots[0][0] + 10, 57)), (193, 154, 100))
        self.assertEqual(image.getpixel((slots[2][0] + 10, 57)), (207, 222, 213))

    def test_master_version_is_immutable_after_approval_and_new_revision_starts_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            test_root = Path(tmp).resolve()
            master = test_root / "master"
            version = master / "v1"
            (version / "assets").mkdir(parents=True)
            (version / "shell.html").write_text("<html>{{HEADER_TEXT}}{{BODY_HTML}}{{THEME_CSS}}{{LOGO_SRC}}{{CAPTION_TEXT}}{{SCENE_CSS_LINK}}{{MOTION_SCRIPT}}</html>", encoding="utf-8")
            (version / "demo-body.html").write_text("<p>主体</p>", encoding="utf-8")
            (version / "reference-content.json").write_text(json.dumps({"header_text": "淘课 · AI落地官赋能营 · 01懂方向",
                                                                         "caption_text": "测试字幕", "body_file": "v1/demo-body.html"}, ensure_ascii=False), encoding="utf-8")
            (version / "theme.css").write_text(":root{}", encoding="utf-8")
            (version / "assets/logo.png").write_bytes(b"logo")
            Image.new("RGB", (1920, 1080), "white").save(version / "sample.png")
            registry = {"active_version": None, "versions": [{
                "version": "v1", "status": "pending_review", "style_id": "soft_green", "source_html": "v1/template.html",
                "shell_html": "v1/shell.html", "shell_html_sha256": None,
                "reference_content": "v1/reference-content.json", "reference_content_sha256": None,
                "demo_body_sha256": None,
                "source_css": "v1/theme.css", "preview_png": "v1/sample.png", "source_html_sha256": None,
                "source_css_sha256": None, "preview_png_sha256": None, "user_approval_evidence": None,
                "locked_regions": ["header", "logo"],
                "assets": [{"id": "VIS-test-logo", "file": "v1/assets/logo.png", "role": "brand_logo",
                            "sha256": flow.digest(version / "assets/logo.png")}]}
            ]}
            registry_path = master / "registry.json"
            registry_path.write_text(json.dumps(registry), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                flow.template_build(type("Args", (), {"registry": str(registry_path), "version": "v1"})())
                flow.template_refresh(type("Args", (), {"registry": str(registry_path), "version": "v1"})())
                flow.template_approve(type("Args", (), {"registry": str(registry_path), "version": "v1",
                                                       "evidence": "user-approved-v1"})())
            self.assertEqual(json.loads(registry_path.read_text(encoding="utf-8"))["active_version"], "v1")
            with self.assertRaises(ValueError):
                flow.template_refresh(type("Args", (), {"registry": str(registry_path), "version": "v1"})())
            segment = test_root / "segment"
            segment.mkdir()
            state = json.loads((ROOT / "templates/production-state.template.json").read_text(encoding="utf-8"))
            (segment / "production-state.json").write_text(json.dumps(state), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                flow.template_use(type("Args", (), {"registry": str(registry_path), "version": None,
                                                  "segment": str(segment)})())
                flow.template_revise(type("Args", (), {"registry": str(registry_path), "source_version": "v1",
                                                     "new_version": "v2"})())
            saved = json.loads((segment / "production-state.json").read_text(encoding="utf-8"))
            updated = json.loads(registry_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["series_template"]["version"], "v1")
            self.assertEqual(saved["visual"]["brand_asset_ids"], ["VIS-test-logo"])
            self.assertEqual(updated["active_version"], "v1")
            self.assertEqual(updated["versions"][1]["status"], "pending_review")
            self.assertFalse((master / "v2/sample.png").exists())


if __name__ == "__main__":
    unittest.main()

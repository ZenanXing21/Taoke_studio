"""Regression checks for the staged flow, scoped assets and bounded timeline edits."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from base64 import b64decode

import edits
import model as m
import motion_sync
import production as p
import captions
import server


class ProductionTests(unittest.TestCase):
    def test_beats_use_word_data_and_estimate_distinct_starts_in_long_cues(self):
        cue = {"start":1,"end":5,"text":"先提出建议，然后确认交付",
               "words":[{"start":1.45,"text":"提出建议"},{"start":4.06,"text":"确认交付"}]}
        row = {"start":0,"end":6,"anchor":1,"title":"流程","layout":"flow",
               "points":["提出方案","验收结果"],"point_triggers":["提出建议","确认交付"],"cues":[cue]}
        shot = p.make_scene(row,None,None,"16:9")
        labels = [item for item in shot["layers"] if item["name"].startswith("要点")]
        self.assertEqual([item["start"] for item in labels],[1.45,4.06])
        self.assertEqual([item["beat"]["basis"] for item in labels],["word","word"])
        self.assertTrue(all(item["motion_duration"]<=.32 for item in labels))
        sentence = {key:value for key,value in cue.items() if key!="words"}
        time,basis = motion_sync.find_anchor([sentence],"确认交付",0,6)
        self.assertGreater(time,3)
        self.assertLess(time,5)
        self.assertEqual(basis,"estimated")

    def test_repeated_spoken_cues_keep_their_order_and_supporting_motion(self):
        cue = {"start": .2, "end": 4.2, "text": "先验收设备，再验收文档",
               "words": [{"text": text, "start": time} for text, time in [
                   ("先", .2), ("验收", .65), ("设备", 1.05), ("再", 2.1), ("验收", 2.5), ("文档", 3.2)]]}
        row = {"start":0,"end":5,"anchor":.2,"title":"验收方式","layout":"flow",
               "points":["设备交付","资料核对"],"point_triggers":["验收","验收"],"cues":[cue]}
        shot = p.make_scene(row,None,None,"16:9")
        project = m.normalize_project({"scenes": [shot]}, {})
        layers = {item["name"]: item for item in project["scenes"][0]["layers"]}
        first, second = layers["要点 1"], layers["要点 2"]
        self.assertEqual([(item["start"], item["beat"]["basis"]) for item in (first, second)],
                         [(.65, "word"), (2.5, "word")])
        link, accent = layers["步骤连接 1"], layers["强调色 2"]
        self.assertLess(link["start"], second["start"])
        self.assertGreater(accent["start"], second["start"])
        self.assertEqual({item["beat"]["id"] for item in (second, link, accent)}, {second["beat"]["id"]})
        self.assertEqual([second["beat"]["part"], link["beat"]["part"], accent["beat"]["part"]],
                         ["label", "connector", "accent"])
        self.assertEqual(layers["卡片 2"]["motion_ease"], "smooth")
        matched = motion_sync.reanchor(project["scenes"][0], [cue], 0)
        self.assertEqual([matched[(item["group"], item["beat"]["id"])] for item in (first,second)],
                         [(.65,"word"), (2.5,"word")])

    def test_image_references_run_concurrently_in_original_order(self):
        index = {key: {"kind": "图片", "title": key, "path": Path(key)} for key in ("a", "b", "c")}
        barrier = threading.Barrier(3, timeout=3)

        def inspect(path, brief):
            barrier.wait()
            return path.name + brief

        with patch("providers.inspect_ref", side_effect=inspect):
            sources = p.narration_sources({"refs": ["c", "a", "b"], "brief": "说明"}, index)
        self.assertEqual([(item["title"], item["text"]) for item in sources],
                         [("c", "c说明"), ("a", "a说明"), ("b", "b说明")])

    def test_automatic_tts_reuses_only_the_same_script_and_voice(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(m, "DATA", Path(tmp)):
            state, _ = p.create_video(p.DEFAULT, "配音复用", "16:9")
            state, _ = p.transition(state, {"action": "approve", "text": "确认口播"}, {}, {})
            path = Path(tmp) / "narration.mp3"
            path.write_bytes(b"archived asset")
            audio = {"asset": "voice", "script_text": "确认口播", "tts_profile": "same"}
            state["prior_approvals"] = [{"audio": {"value": audio}}]
            index = {"voice": {"id": "voice", "kind": "音频", "path": path}}
            with patch("providers.tts_profile", return_value="same"), patch("providers.tts") as tts:
                restored, _ = p.transition(state, {"action": "synthesize", "reuse": True}, index, {})
            self.assertEqual(restored["drafts"]["audio"], audio)
            tts.assert_not_called()
            restored.pop("prior_approvals")
            m.save_json(p.meta_path(restored["id"]), restored)
            with (
                patch.object(m, "asset_index", return_value=index),
                patch("providers.tts_profile", return_value="same"),
                patch("providers.tts") as tts,
            ):
                repeated = server.production_step({"id": restored["id"], "version": restored["version"],
                                                   "action": "synthesize", "reuse": True}, p.DEFAULT)["state"]
            self.assertEqual(repeated["drafts"]["audio"], audio)
            tts.assert_not_called()
            with patch("providers.tts_profile", return_value="new-voice"), patch("providers.tts") as tts, patch.object(
                    m, "register_asset", return_value={"id": "replacement"}):
                updated, _ = p.transition(repeated, {"action": "synthesize", "reuse": True}, index, {})
            self.assertEqual(updated["drafts"]["audio"]["asset"], "replacement")
            tts.assert_called_once()
            with patch("providers.tts_profile", return_value="same"), patch("providers.tts") as tts, patch.object(
                    m, "register_asset", return_value={"id": "fresh"}):
                fresh, _ = p.transition(repeated, {"action": "synthesize"}, index, {})
            self.assertEqual(fresh["drafts"]["audio"]["asset"], "fresh")
            tts.assert_called_once()

    def test_script_and_existing_audio_generate_reviewable_subtitles_without_asr(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(m, "DATA", Path(tmp)), patch(
                "providers.capabilities", return_value={"asr": False}), patch.object(
                    captions, "audio_pauses", return_value=[(0, 120), (920, 1320), (2140, 2500)]
                ) as detect, patch("providers.transcribe") as transcribe:
            state, project = p.create_video(p.DEFAULT, "字幕", "16:9")
            state, project = p.transition(state, {"action": "approve", "text": "学会变量。理解函数。"}, {}, {})
            # The voice was attached before script snapshots existed.
            state["stage"] = "timing"
            state["drafts"]["audio"] = {"asset": "voice"}
            audio = {"kind": "音频", "seconds": 2.5, "path": Path(tmp) / "voice.mp3"}
            updated, _ = p.transition(state, {"action": "draft"}, {"voice": audio}, {})
            draft = updated["drafts"]["timing"]
            self.assertEqual(updated["stage"], "timing")
            self.assertNotIn("timing", updated["approvals"])
            self.assertEqual(draft["source"], "script")
            self.assertEqual(draft["warnings"], [])
            self.assertEqual(draft["cues"], [
                {"start": .12, "end": .96, "text": "学会变量。"},
                {"start": 1.28, "end": 2.14, "text": "理解函数。"},
            ])
            detect.assert_called_once_with(audio["path"], 2.5)
            transcribe.assert_not_called()
            output = Path(tmp) / "字幕草稿.srt"
            output.write_text(captions.srt_text(draft["cues"]), encoding="utf-8")
            self.assertEqual(m.read_srt(output), draft["cues"])

    def test_caption_splitting_keeps_words_and_srt_preserves_timing(self):
        script = "先认识 Python，再用变量 my_variable_name 保存一个示例值并打印结果。"
        cues = captions.align_script(script, 6, [])
        self.assertTrue(any("my_variable_name" in cue["text"] for cue in cues))
        self.assertEqual("".join(cue["text"] for cue in cues).replace(" ", ""), script.replace(" ", ""))
        self.assertTrue(all(a["end"] <= b["start"] for a, b in zip(cues, cues[1:])))
        self.assertEqual(cues[-1]["end"], 6)

    def test_caption_keeps_short_clause_together_across_two_display_lines(self):
        line = "帮助大家了解 Python 的基本概念、常用表达和学习方法。"
        self.assertEqual(captions.split_script(line), [line])

    def test_template_leaves_space_for_the_image_without_changing_the_template(self):
        template = m.default_project({})["scenes"][1]
        title = template["layers"][0]["text"]
        shot = p.make_scene({"start": 0, "end": 4, "anchor": 0, "title": "学习内容概览",
                             "screen": "基本概念 · 常用表达 · 学习方法"},
                            template, {"asset": "image", "name": "人物"}, "16:9")
        image = shot["layers"][-1]
        self.assertEqual(image["asset"], "image")
        self.assertTrue(all(item["x"] + item["w"] <= image["x"] or item["x"] >= image["x"] + image["w"]
                            or item["y"] + item["h"] <= image["y"] or item["y"] >= image["y"] + image["h"]
                            for item in shot["layers"][:-1]))
        self.assertEqual(shot["layers"][0]["x"], template["layers"][0]["x"])
        self.assertNotIn("想法    →    分镜    →    制作", [item["text"] for item in shot["layers"] if item["type"]=="text"])
        self.assertEqual(template["layers"][0]["text"], title)

    def test_template_builds_distinct_editable_shots_and_matches_point_timings(self):
        template = m.normalize_project({"scenes": [{"bg": "#2E2E2E", "caption_style": {"top": 922},
            "layers": [
                {"type":"text","template_field":"header","name":"页眉","text":"系列页眉","x":90,"y":44,"h":62},
                {"type":"text","template_field":"subtitle","name":"章节小标签","text":"课程 · 第一字",
                 "x":136,"y":210,"h":66,"color":"#EA661B"},
                {"type":"text","template_field":"title","name":"主标题","text":"上一集标题",
                 "x":136,"y":300,"w":1080,"h":145,"size":86,"color":"#FFFFFF"},
                {"type":"shape","name":"标题绿线","x":136,"y":460,"h":3,"color":"#2FA37E"},
                {"type":"text","name":"旧视频统计","text":"旧视频示例数字","x":280,"y":610,"color":"#F1A347"},
            ]}]}, {})["scenes"][0]
        row = {"start":10,"end":16,"anchor":10.4,"title":"交付检查",
               "screen":"从目标到验收","points":["明确目标","选定步骤","验收交付"],
               "cues":[{"start":10.4,"text":"先明确目标"},{"start":12,"text":"再选定步骤"},{"start":14,"text":"最后验收交付"}]}
        variants = {}
        for layout in ("flow", "compare", "hierarchy", "list", "focus"):
            shot = p.make_scene({**row,"layout":layout},template,None,"16:9")
            self.assertEqual(shot["bg"],"#2E2E2E")
            self.assertEqual(shot["caption_style"],{"top":922})
            self.assertIn("系列页眉",[item.get("text") for item in shot["layers"]])
            self.assertNotIn("旧视频示例数字",[item.get("text") for item in shot["layers"]])
            contents = [item for item in shot["layers"] if item.get("theme_role")]
            self.assertTrue(contents)
            self.assertTrue(all(item["y"] + item["h"] < 922 for item in contents))
            variants[layout] = contents
        flow = variants["flow"]
        self.assertEqual([item["text"] for item in flow if item["name"].startswith("要点")],row["points"])
        self.assertEqual([item["start"] for item in flow if item["name"].startswith("要点")],[.4,2,4])
        self.assertEqual([item["shape"] for item in flow if item["name"].startswith("步骤连接")],["arrow","arrow"])
        self.assertEqual([item["motion"] for item in flow if item["name"].startswith("步骤连接")], ["reveal", "reveal"])
        self.assertEqual({item["color"] for item in flow if item["theme_role"]=="accent"},{"#ea661b"})
        self.assertFalse(any(item["name"].startswith("步骤连接") for item in variants["compare"]))
        self.assertEqual([item["motion_direction"] for item in variants["compare"] if item["name"].startswith("卡片")],
                         ["right", "left", "right"])
        branches = [item for item in variants["hierarchy"] if item["name"].startswith("分支连线")]
        self.assertEqual([(round(item["start"] - item["beat"]["offset"], 3), item["motion"]) for item in branches],
                         [(.4, "reveal"), (2, "reveal"), (4, "reveal")])
        self.assertEqual(len({item["y"] for item in variants["list"] if item["name"].startswith("要点")}),3)
        self.assertEqual(next(item["text"] for item in variants["focus"] if item["name"]=="屏显说明"),row["screen"])
        self.assertEqual(template["layers"][2]["text"],"上一集标题")

    def test_numeric_comparison_only_draws_values_supported_by_narration(self):
        row = {"start":0,"end":5,"anchor":.2,"title":"工期对比","layout":"compare",
               "points":["旧流程 12天","新流程 4天"],"spoken":"旧流程需要12天，新流程只要4天"}
        original = p.make_scene(row,None,None,"16:9")
        bars = [item for item in original["layers"] if item["name"].startswith("数值长度")]
        self.assertEqual(len(bars),2)
        self.assertAlmostEqual(bars[0]["w"],3*bars[1]["w"])
        for different in ("新流程 7天", "新流程 4小时"):
            other = p.make_scene({**row,"points":["旧流程 12天",different]},None,None,"16:9")
            self.assertFalse(any(item["name"].startswith("数值长度") for item in other["layers"]))

    def test_special_layouts_have_distinct_editable_shapes_for_both_ratios(self):
        examples=[
            ("需求变更导致交付推迟","cause",("diamond","hexagon","arrow")),
            ("收集反馈，再调整方案，进入下一次循环","cycle",("ring","arc","pill")),
            ("第一周立项，第二周验收","timeline",("ellipse","line")),
        ]
        for spoken,layout,expected in examples:
            self.assertEqual(p.motion_layout.classify_layout(spoken),layout)
            for ratio in ("16:9","9:16"):
                shot=p.make_scene({"start":0,"end":5,"anchor":.2,"title":"工作安排","layout":layout,
                                   "points":["落实目标","修订方案","复核结果"],"spoken":spoken},None,None,ratio)
                project=m.normalize_project({"ratio":ratio,"scenes":[shot]}, {})
                layers=project["scenes"][0]["layers"]
                self.assertEqual({item["shape"] for item in layers if item.get("shape")},set(expected))
                self.assertTrue(all(item["y"]+item["h"]<=901 for item in layers))

    def test_applying_template_keeps_the_existing_motion_and_recolors_generated_layers(self):
        row = {"start":0,"end":4,"anchor":.36,"title":"原镜头","screen":"新内容","layout":"focus"}
        shot = p.make_scene(row,None,None,"16:9")
        project = m.normalize_project({"scenes":[shot],"captions":[{"start":.5,"end":3,"text":"新内容"}]}, {})
        target = project["scenes"][0]
        template = m.normalize_project({"scenes":[{"bg":"#F5F7F5","layers":[
            {"name":"工作坊页眉","type":"text","template_field":"header","text":"工作坊","y":48},
            {"name":"主标题","type":"text","template_field":"title","text":"模板示例","color":"#233C31"},
        ]}]}, {})
        output = edits.apply_operations(project,{},0,4,{"main"},[
            {"target":target["id"],"op":"apply-template","fields":{"template":"workshop"}}],
            refs=("workshop",),templates={"workshop":{"project":template}})["project"]
        self.assertEqual(output["captions"],project["captions"])
        updated = output["scenes"][0]
        self.assertEqual((updated["id"],updated["duration"],updated["bg"]),(target["id"],4,"#F5F7F5"))
        self.assertEqual(updated["layers"][0]["text"],"工作坊")
        content = {item["id"]:item for item in updated["layers"] if item.get("theme_role")}
        self.assertEqual({key for key in content}, {item["id"] for item in target["layers"]})
        for item in target["layers"]:
            self.assertEqual((content[item["id"]]["start"],content[item["id"]]["motion"],content[item["id"]]["text"]),
                             (item["start"],item["motion"],item["text"]))
            self.assertNotEqual(content[item["id"]]["color"],item["color"])

    def test_shared_background_and_watermark_round_trip(self):
        from media_jobs import required_assets

        index = {"backdrop": {"kind": "图片"}, "logo": {"kind": "图片"}}
        project = m.normalize_project({
            "background": {"color": "#11261f", "asset": "backdrop", "fit": "contain"},
            "scenes": [{"name": "考核标准", "layers": [
                {"type": "image", "asset": "logo", "watermark": True},
                {"type": "text", "watermark": True, "text_source": "shot_title"},
            ]}],
        }, index)
        self.assertEqual(project, m.normalize_project(project, index))
        self.assertEqual(project["scenes"][0]["layers"][1]["text_source"], "shot_title")
        self.assertEqual(required_assets(project), ["backdrop", "logo"])

    def test_confirmed_storyboard_prepares_library_and_video_assets(self):
        pixel = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLttAAAAABJRU5ErkJggg==")
        with tempfile.TemporaryDirectory() as tmp, patch.object(m, "DATA", Path(tmp)), patch.object(
                m, "LIBRARY", Path(tmp) / "unused-library"):
            folder = p.add_folder("案例")["id"]
            existing = m.register_asset("路线地图.png", pixel + b"existing")
            p.add_assets(folder, [existing["id"]])
            state, _ = p.create_video(folder, "配图", "16:9")
            rows = [{"start": i, "end": i+1, "anchor": i, "spoken": f"旁白 {i+1}", "title": "标题",
                     "screen": "", "visual": "", "trigger": "", "role": role, "layout": "focus", "points": []}
                    for i, role in enumerate(("", "物流主管", "物流主管", "", ""))]
            state.update(stage="storyboard", drafts={"storyboard": {"shots": rows}, "audio": {"asset": "voice"},
                                                      "timing": {"cues": []}})
            m.save_json(p.meta_path(state["id"]), state)
            index = p.scoped_index(folder, m.asset_index())
            index["voice"] = {"id": "voice", "kind": "音频", "seconds": 5}

            def planner(instruction, context, validate):
                self.assertEqual(context["shots"][0]["visual"], "使用路线地图")
                return "mock", validate({"images": [{"shot": 1, "asset": existing["id"], "name": "路线地图"},
                    {"shot": 2, "name": "物流主管", "prompt": "可复用的物流主管", "reusable": True},
                    {"shot": 4, "name": "本次路线异常", "prompt": "本次路线异常", "reusable": False}]})

            def image(need):
                return ".png", pixel + need["name"].encode()

            def step(action, version, **data):
                return server.production_step({"id": state["id"], "version": version, "action": action, **data},
                                              folder, index)

            with patch("providers.structured", side_effect=planner), patch("providers.capabilities", return_value={"image": True}), patch(
                    "visual_assets.render_image", side_effect=image) as generate:
                edited = [{**rows[0], "visual": "使用路线地图"}, *rows[1:]]
                prepared = step("approve", 0, shots=edited)
                plan = prepared["state"]["drafts"]["roles"]["media"]
                reused, role, repeat, one_off, mg = plan["placements"]
                self.assertEqual(reused["asset"], existing["id"])
                self.assertEqual(role, repeat)
                self.assertEqual(role["status"], "stored")
                self.assertEqual(one_off["status"], "video")
                self.assertIsNone(mg)
                self.assertEqual([asset["id"] for asset in prepared["assets"]], [role["asset"]])
                step("prepare", 1)
                self.assertEqual(generate.call_count, 2)
                finished = step("approve", 2)

            loaded = p.scoped_index(folder, m.asset_index())
            self.assertEqual(loaded[role["asset"]]["role_name"], "物流主管")
            self.assertIn("物流主管", loaded[role["asset"]]["tags"])
            self.assertFalse(loaded[one_off["asset"]]["reusable"])
            self.assertNotIn(one_off["asset"], p.scoped_index(p.DEFAULT, m.asset_index()))
            self.assertEqual([[layer["asset"] for layer in shot["layers"] if layer["type"] == "image"]
                              for shot in finished["project"]["scenes"]],
                             [[existing["id"]], [role["asset"]], [role["asset"]], [one_off["asset"]], []])

    def test_stages_keep_audio_and_caption_lock_and_preserve_approved_history(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(m, "DATA", Path(tmp)), patch(
                "providers.structured", return_value=("local", None)):
            index = {"voice": {"kind": "音频", "seconds": 2.4}}
            folder = p.add_folder("培训")["id"]
            state, _ = p.create_video(folder, "开场", "16:9")
            with self.assertRaises(ValueError):
                p.transition(state, {"action": "synthesize"}, index, {})
            def run(action, **data):
                nonlocal state
                state, project = p.transition(state, {"action": action, **data}, index, {})
                m.save_json(p.timeline_path(state["id"]), project)
                return project
            run("draft", brief="先判断任务，再确定工具。")
            run("approve", text=state["drafts"]["script"]["text"])
            run("attach", asset="voice")
            run("approve")
            run("draft", cues=[{"start":0.1,"end":2.2,"text":"先判断任务，再确定工具。"}])
            run("approve")
            run("draft")
            run("approve")
            project = run("approve", cast={})
            self.assertEqual(state["stage"], "edit")
            self.assertTrue(project["audio"][0]["locked"])
            self.assertTrue(project["captions_locked"])
            self.assertEqual(sum(s["duration"] for s in project["scenes"]), 2.4)
            run("return", step="script")
            self.assertIn("audio", state["prior_approvals"][0])
            self.assertNotIn("audio", state["drafts"])

    def test_scoped_library_is_private_until_shared(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(m, "DATA", Path(tmp)):
            a, b = p.add_folder("A")["id"], p.add_folder("B")["id"]
            index = {"one": {"kind": "文档"}, "two": {"kind": "文档"}}
            p.add_assets(a, ["one"])
            p.add_assets(b, ["two"])
            self.assertEqual(set(p.scoped_index(a,index)), {"one"})
            self.assertEqual(set(p.scoped_index(p.DEFAULT,index)), set())
            p.add_assets(b, ["one"])
            self.assertEqual(set(p.scoped_index(b,index)), {"one","two"})

    def test_uploaded_directory_names_stay_with_the_project(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(m, "DATA", Path(tmp)):
            a, b = p.add_folder("A")["id"], p.add_folder("B")["id"]
            index = {"one": {"kind": "文档"}}
            directory = p.asset_directory("课程资料/参考/大纲.md", "大纲.md")
            p.add_assets(a, ["one"], directory)
            p.add_assets(a, ["one"], directory)
            p.add_assets(a, ["one"], "已归档")
            p.add_assets(b, ["one"])
            self.assertEqual(p.scoped_index(a, index)["one"]["directories"], ["课程资料/参考", "已归档"])
            self.assertNotIn("directories", p.scoped_index(b, index)["one"])
            for path in ("/大纲.md", "../大纲.md", "课程资料//大纲.md", "课程资料\\隐藏/大纲.md", "参考/别名.md"):
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, "文件夹路径无效"):
                    p.asset_directory(path, "大纲.md")

    def test_scope_preserves_original_elements_and_rejects_locked_changes(self):
        project = m.normalize_project({"name":"示例","scenes":[{
            "id":"main","duration":4,"groups":[{"id":"brand","locked":True}],
            "layers":[{"id":"headline","type":"text","name":"标题","text":"开场"},
                      {"id":"logo","type":"text","name":"页眉","text":"品牌","group":"brand"}]}]}, {})
        result = edits.apply_operations(project, {}, 1, 2, {"layer:headline"}, [
            {"target":"headline","fields":{"text":"新标题"}}])["project"]
        a, b = result["scenes"][0]["layers"]
        self.assertEqual(a["text"],"开场")
        self.assertEqual(a["changes"],[{"start":1,"end":2,"fields":{"text":"新标题"}}])
        self.assertEqual(b,project["scenes"][0]["layers"][1])
        with self.assertRaisesRegex(ValueError,"未选中、锁定"):
            edits.apply_operations(project, {}, 1, 2, {"layer:logo"}, [{"target":"logo","fields":{"text":"换标"}}])

    def test_change_audio_preserves_source_offsets_outside_selected_window(self):
        index = {"music":{"kind":"音频","seconds":5}}
        project = m.normalize_project({"scenes":[{"duration":4}],"audio":[
            {"id":"a","asset":"music","start":0,"end":4,"offset":.5,"role":"music"}]},index)
        result = edits.apply_operations(project,index,1,2,{"audio:a"},[
            {"target":"a","fields":{"volume":.25}}])["project"]["audio"]
        self.assertEqual([(clip["start"],clip["end"],clip["offset"],clip["volume"]) for clip in result],
                         [(0,1,.5,1),(1,2,1.5,.25),(2,4,2.5,1)])


if __name__ == "__main__":
    unittest.main()

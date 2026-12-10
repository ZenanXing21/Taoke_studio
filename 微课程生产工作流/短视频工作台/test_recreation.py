"""Check that derived projects keep editable layers and scoped media."""

from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

import captions
import chapter_navigation as chapters
import model as m
import production as flow
import providers
import server
import video_recreate


def picture(kind):
    raw = BytesIO()
    Image.new("RGB", (24, 18), (29, 61, 49)).save(raw, format=kind)
    return raw.getvalue()


class RecreationTests(unittest.TestCase):
    def setUp(self):
        data = TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.enterContext(patch.object(m, "DATA", Path(data.name)))
        self.enterContext(patch.object(m, "LIBRARY", Path(data.name) / "empty-library"))

    def test_recreation_waits_for_a_delayed_vision_response(self):
        configuration = [("bailian", "test", "qwen3.8-max", "https://example.test/vision")]
        design = {"background": "#1D3D31", "layers": [{"type": "text", "text": "可编辑标题"}]}

        def respond(_url, _key, payload, _limit, *, timeout):
            if timeout is not None and timeout < 55:
                raise ValueError("连接外部服务失败") from TimeoutError("slow response")
            self.assertTrue(payload["stream"])
            self.assertNotIn("max_tokens", payload)
            event = {"choices": [{"delta": {"content": json.dumps(design)}, "finish_reason": None}]}
            done = {"choices": [{"delta": {}, "finish_reason": "stop"}]}
            return ("data: " + json.dumps(event) + "\n\ndata: " + json.dumps(done) + "\n\ndata: [DONE]\n\n").encode()

        with patch("providers.vision_settings", return_value=configuration), \
             patch("providers.request", side_effect=respond), \
             patch("video_import.sample_frame", return_value=picture("JPEG")):
            _, result, _ = video_recreate.frame_design({}, "16:9", 0, 2)
        self.assertEqual(result["layers"][0]["text"], "可编辑标题")

    def test_recreation_can_try_the_next_vision_model_and_remove_the_idle_limit(self):
        data = {"choices": [{"finish_reason": "stop", "message": {"content": '{"layers":[]}'}}]}
        call = []

        def respond(_url, _key, payload, _limit, *, timeout):
            self.assertIsNone(timeout)
            call.append(payload["model"])
            if len(call) == 1:
                raise ValueError("连接外部服务失败") from TimeoutError("slow response")
            return json.dumps(data).encode()

        with patch.dict(os.environ, {"BAILIAN_API_KEY": "test", "BAILIAN_WORKSPACE_ID": "test",
                                     "BAILIAN_CHAT_MODEL": "qwen3.8-max", "BAILIAN_VISION_MODEL": "",
                                     "STUDIO_RECREATE_VISION_IDLE_SECONDS": "0"}, clear=True), \
             patch("providers.request", side_effect=respond):
            self.assertEqual(providers.recreate_frame(picture("JPEG"), "16:9"), {"layers": []})
        self.assertEqual(call, ["qwen3.6-flash", "qwen3.8-max"])

    def test_recreation_keeps_other_scenes_when_one_vision_request_fails(self):
        source = {"id": "source", "title": "示例.mp4", "seconds": 6, "sha256": "example", "kind": "视频"}
        voice = {"id": "voice", "path": m.DATA / "audio.m4a", "kind": "音频", "seconds": 6}
        base = {"name": "示例", "ratio": "16:9", "scenes": [{"asset": "source", "duration": 6}],
                "audio": [{"asset": "voice", "start": 0, "end": 6}]}
        raw = picture("JPEG")

        def design(_source, _ratio, start, _end):
            if start:
                raise providers.VisionError("视觉识别未完成。qwen3.8-max 连接超时")
            return raw, {"name": "开场", "layers": [{"type": "text", "name": "标题", "text": "开场",
                                                    "x": 150, "y": 150, "w": 450, "h": 120}]}, None

        captions = [{"start": .1, "end": 5.9, "text": "原来的字幕。"}]
        with patch("video_import.video_timeline", return_value=(base, ["source", "voice"])), \
             patch("video_recreate.find_cuts", return_value=[0, 3, 6]), patch("video_recreate.frame_design", side_effect=design), \
             patch.object(m, "asset_index", return_value={"voice": voice, "source": source}):
            project, _, _, notes = video_recreate.recreate(source, supplied_captions=captions)
        first, fallback = project["scenes"]
        self.assertEqual(first["layers"][0]["text"], "开场")
        self.assertEqual((fallback["asset"], fallback["offset"], fallback["duration"]), ("source", 3, 3))
        self.assertTrue(fallback["recreation_pending"])
        self.assertEqual(project["audio"][0]["asset"], "voice")
        self.assertEqual(project["captions"], captions)
        self.assertIn("第 2 镜", " ".join(notes))

    def test_markdown_template_keeps_explicit_text_and_its_image(self):
        design = {"title": "模型建议", "header": "模型改写", "footer": "页脚", "image": "深色卡片", "layout": "right"}
        reference = m.register_asset("参考.jpeg", picture("JPEG"))
        flow.add_assets(flow.DEFAULT, [reference["id"]])
        with patch("providers.structured", return_value=("bailian", design)) as text, patch(
                "providers.role_image", return_value=("template.png", picture("PNG"))) as image:
            result = server.StudioHandler.mutate(None,"/api/template-markdown", {
                "folder": flow.DEFAULT, "markdown": "# 课程开场\n- **页眉：** 学习中心\n- 标题：先确认目标\n- 页脚：",
                "ratio": "16:9", "reference": reference["id"], "mode": "artwork",
            })
        project = result["project"]
        fields = {layer["template_field"]: layer for layer in project["scenes"][0]["layers"] if layer.get("template_field")}
        self.assertEqual(fields["title"]["text"], "先确认目标")
        self.assertEqual(fields["header"]["text"], "学习中心")
        self.assertEqual(fields["footer"]["text"], "")
        asset = project["background"]["asset"]
        image.assert_called_once()
        self.assertEqual(image.call_args.args[1], m.find_asset(reference["id"])["path"])
        text.assert_called_once()
        self.assertTrue(flow.scoped_index(flow.DEFAULT, m.asset_index())[asset]["reusable"] is False)
        saved = server.StudioHandler.mutate(None,"/api/template-save", {
            "folder":flow.DEFAULT,"project":project,"name":"课堂模板",
        })
        self.assertEqual(saved["cover"], asset)
        self.assertTrue(flow.scoped_index(flow.DEFAULT, m.asset_index())[asset]["reusable"] is True)

    def test_local_series_master_uses_design_tokens_and_editable_text(self):
        logo = m.register_asset("logo.png", picture("PNG"))
        flow.add_assets(flow.DEFAULT, [logo["id"]])
        source = {"label": "本地课程母版", "content": '{"header_text":"学习中心","caption_text":"课后资料"}',
                  "theme": ':root{--bg:#f4f8f5;--left:96px;--title-size:72px}.series-header{border-bottom:2px solid #c3d9c9}',
                  "body": '<h1 class="demo-title">源文件标题</h1><p class="demo-sub">副标题</p>', "logo": logo["id"]}
        with patch("providers.role_image", side_effect=AssertionError("已有母版无需调用生图")):
            result = server.StudioHandler.mutate(None, "/api/template-markdown", {
                "folder": flow.DEFAULT, "master": source, "markdown": "- 页脚：新课程资料",
            })
        shot = result["project"]["scenes"][0]
        fields = {layer["template_field"]: layer for layer in shot["layers"] if layer.get("template_field")}
        self.assertEqual(shot["bg"], "#f4f8f5")
        self.assertEqual(fields["title"]["text"], "源文件标题")
        self.assertEqual((fields["title"]["x"], fields["title"]["size"]), (96, 72))
        self.assertEqual(fields["footer"]["text"], "新课程资料")
        self.assertEqual(shot["layers"][-1]["asset"], logo["id"])

    def test_markdown_template_survives_design_and_image_service_failures(self):
        with patch("providers.structured", side_effect=ValueError("设计模型连接超时")), patch(
                "providers.role_image", side_effect=ValueError("HTTP 429")):
            result = server.StudioHandler.mutate(None, "/api/template-markdown", {
                "folder": flow.DEFAULT, "markdown": "# 标准\n- 标题：明确交付结果\n- 背景色：#eef5ed",
                "ratio": "9:16", "mode": "artwork",
            })
        project = result["project"]
        self.assertEqual(project["background"]["color"], "#eef5ed")
        self.assertIn("明确交付结果", [layer["text"] for layer in project["scenes"][0]["layers"]])
        self.assertEqual(len(result["notes"]), 2)
        cover = project["background"]["asset"]
        with Image.open(m.find_asset(cover)["path"]) as image:
            self.assertEqual(image.size, (720, 1280))
        saved = server.StudioHandler.mutate(None, "/api/template-save", {
            "folder":flow.DEFAULT, "project":project, "name": "可编辑回退模板",
        })
        self.assertEqual(saved["cover"], cover)
        self.assertIs(flow.scoped_index(flow.DEFAULT, m.asset_index())[cover]["reusable"], True)

    def test_fixed_markdown_standard_compiles_title_watermark_and_caption_placement(self):
        document = """# 管理六字真经微课程 · 视频设计规范
适用范围：管理六字真经（道 / 谋 / 断 / 人 / 阵 / 法 六集及合集）
| 项目 | 要求 |
| --- | --- |
| 画布 | 1920×1080，30fps；左右安全边距 90px |
| 基底 | 深灰 `#2E2E2E` |
| 背景字 | 本集主字；宋体 620px、白色 6%；固定 (1500,620)；内容重叠 >3% 隐藏 |
| 页眉 | `淘课 · AI落地官赋能营 · 掌握六字体系`；32px/600/`#D9D9D9` |
| 页内标题 | 白色；标题下压 3px 绿线 `#2FA37E` |
| 字幕 | 36px/600 白；top 922 |
| 页眉 / logo | 44 / 38 | 页眉 left 90 |
| 大标题页 小标签 / 主标题 | 210 / 300 | 标题 88–96px/700；线 460 |
| 字幕 / 进度条 | 922 / 72 | 36px/600 |
- 页内标题示例：`道 · 企业的宪法`、`谋 · 商业模式`。
参考课件：`道-企业的宪法-S.pptx`、`谋-商业模式-S.pptx`。
"""
        with patch("providers.structured") as semantic, patch("providers.role_image") as image:
            result = server.StudioHandler.mutate(None, "/api/template-markdown", {
                "folder": flow.DEFAULT, "markdown": document, "ratio": "16:9",
            })
        semantic.assert_not_called()
        image.assert_not_called()
        shot = result["project"]["scenes"][0]
        fields = {layer["template_field"]: layer for layer in shot["layers"] if layer.get("template_field")}
        self.assertEqual(shot["bg"], "#2E2E2E")
        self.assertEqual((fields["title"]["text"], fields["title"]["y"]), ("道 · 企业的宪法",300))
        self.assertEqual((fields["subtitle"]["text"], fields["subtitle"]["y"]), ("管理六字真经 · 第一字",210))
        mark = fields["watermark"]
        self.assertEqual((mark["text"],mark["size"],mark["opacity"],mark["font"]), ("道",620,.06,"serif"))
        self.assertEqual((mark["x"]+mark["w"]/2, mark["y"]+mark["h"]/2),(1500,620))
        self.assertEqual(shot["caption_style"]["top"],922)
        self.assertEqual(shot["caption_style"]["size"],36)
        self.assertEqual(len([layer for layer in shot["layers"] if layer.get("chapter", {}).get("part")=="label"]),6)
        self.assertEqual(next(l["h"] for l in shot["layers"] if l["name"]=="标题绿线"),3)

    def test_reference_image_supplies_editable_geometry_instead_of_background_pixels(self):
        image = m.register_asset("版式参考.jpg",picture("JPEG"))
        flow.add_assets(flow.DEFAULT,[image["id"]])
        plan = {"subtitle":"章节导语","shade":"#333333","ink":"#ffffff",
                "slots":{"title":{"x":136,"y":305,"w":760,"h":100,"size":76}}}
        with patch("providers.analyze_video_frame", return_value=("vision",plan)) as vision, patch("providers.role_image") as paint:
            result = server.StudioHandler.mutate(None, "/api/template-markdown", {
                "folder": flow.DEFAULT, "markdown":"- 标题：准备进入案例", "ratio":"16:9","reference":image["id"],
            })
        vision.assert_called_once()
        paint.assert_not_called()
        self.assertFalse(result["project"].get("background", {}).get("asset"))
        title = next(layer for layer in result["project"]["scenes"][0]["layers"] if layer.get("template_field")=="title")
        self.assertEqual((title["text"],title["x"],title["y"]),("准备进入案例",136,305))

    def test_reconstruction_uses_photo_edge_and_a_matching_clean_frame(self):
        early = Image.new("RGB", (640, 360), "#f4f8f5")
        ImageDraw.Draw(early).rectangle((24, 106, 615, 280), fill="#b58160")
        late = early.copy()
        draw = ImageDraw.Draw(late)
        draw.rectangle((140, 95, 190, 100), fill="#293f36")
        draw.rectangle((45, 150, 160, 179), fill="#f4f8f5")
        cropped, pos = video_recreate.add_crop(late, (480,280,1000,560), "场景", [], early)
        with Image.open(m.find_asset(cropped)["path"]) as image:
            self.assertEqual(image.size, (592,175))
            self.assertEqual(image.getpixel((100,55)), (181,129,96))
        self.assertEqual(pos, (72,318,1776,525))

    def test_recreates_a_dark_table_at_source_resolution_and_snaps_card_edges(self):
        frame = Image.new("RGB", (1536, 864), (52, 52, 52))
        draw = ImageDraw.Draw(frame)
        draw.rectangle((864, 184, 1423, 655), fill=(32, 36, 40))
        for y in range(215, 640, 28):
            draw.line((875, y, 1412, y), fill=(180, 189, 197), width=2)
        draw.rectangle((88, 262, 599, 445), fill=(73, 95, 100))
        frame.save(m.DATA / "frame.png")
        video = m.DATA / "frame.mp4"
        subprocess.run([m.ff("ffmpeg"), "-v", "error", "-loop", "1", "-framerate", "15",
                        "-i", str(m.DATA / "frame.png"), "-t", "1.5", "-c:v", "libx264",
                        "-threads", "1", "-preset", "ultrafast", "-crf", "10",
                        "-pix_fmt", "yuv420p", str(video)], capture_output=True, check=True, timeout=30)
        design = {"layers": [
            {"type": "shape", "name": "说明板块", "x": 126, "y": 319, "w": 601, "h": 212, "color": "#495f64"},
            {"type": "image", "name": "表格", "x": 1100, "y": 246, "w": 650, "h": 556},
        ]}
        with patch("providers.recreate_frame", return_value=design) as visual:
            data = video_recreate.frame_design({"path": video, "seconds": 1.5}, "16:9", 0, 1.5)
        assets = []
        card, table = video_recreate.scene_from_frame(data, 1.5, assets)["layers"]
        with Image.open(m.find_asset(assets[0])["path"]) as crop:
            self.assertAlmostEqual(crop.width, 560, delta=4)
            self.assertAlmostEqual(crop.height, 472, delta=4)
            self.assertGreater(crop.getpixel((50, 31))[0], 140)
        self.assertAlmostEqual(table["x"], 1080, delta=5)
        self.assertAlmostEqual(table["y"], 230, delta=5)
        self.assertAlmostEqual(card["x"], 110, delta=5)
        self.assertAlmostEqual(card["y"], 327.5, delta=5)
        with Image.open(BytesIO(visual.call_args.args[0])) as thumbnail:
            self.assertEqual(thumbnail.size, (1280, 720))

    def test_reconstruction_has_native_scene_layers_separate_audio_and_captions(self):
        image = picture("JPEG")
        source = {"id":"source", "title":"示例.mp4", "seconds":6, "sha256":"example"}
        voice_path = m.DATA / "audio.m4a"
        audio = {"id":"voice", "path":voice_path, "kind":"音频", "seconds":6}
        base = {"name":"示例", "ratio":"16:9", "scenes":[{"asset":"source", "duration":6}],
                "audio":[{"asset":"voice", "start":0, "end":6}]}
        design = {"name":"内容", "layers":[{"type":"text", "name":"主标题", "text":"先看目标", "template_field":"title",
                   "x":150,"y":150,"w":450,"h":120}, {"type":"shape", "name":"卡片", "x":160,"y":300,"w":380,"h":180}]}
        captions = [{"start":.1,"end":2.1,"text":"先看目标。"}]
        with patch("video_import.video_timeline", return_value=(base,["source","voice"])), patch(
                "video_recreate.find_cuts", return_value=[0,3,6]), patch(
                "video_import.sample_frame", return_value=image), patch(
                "providers.recreate_frame", return_value=design) as vision, patch.object(
                m, "asset_index", return_value={"voice":audio}):
            project, assets, mode, notes = video_recreate.recreate(source,supplied_captions=captions)
        self.assertEqual(mode, "recreated")
        self.assertFalse(notes)
        self.assertEqual(vision.call_count, 2)
        self.assertTrue(all("asset" not in shot for shot in project["scenes"]))
        self.assertTrue(all(shot["layers"][0]["text"]=="先看目标" for shot in project["scenes"]))
        self.assertEqual(project["audio"][0]["asset"], "voice")
        self.assertIn("source", assets)
        self.assertEqual(project["captions"], captions)

    def test_reconstruction_keeps_the_fixed_footer_and_removes_repeated_captions(self):
        spoken = "每个步骤还要写明具体动作、所需输入和交付输出。"
        shot = {"layers": [
            {"type": "text", "name": "底部正文", "y": 930, "text": "每个步骤还要写明白具体动作，所需输入和交付输出"},
            {"type": "text", "name": "页脚", "y": 1000, "text": spoken, "template_field": "footer"},
            {"type": "shape", "name": "箭头1", "y": 400, "h": 60},
        ]}
        refined = video_recreate.refine_reference_scene(shot, [{"start": 2, "end": 5, "text": spoken}], 3)
        self.assertEqual([layer["name"] for layer in refined["layers"]], ["页脚", "箭头1"])
        self.assertEqual((refined["layers"][1]["type"], refined["layers"][1]["text"]), ("text", "→"))

    def test_recreated_watermark_spans_every_shot_without_a_background_crop(self):
        cue = {"start": 1, "end": 2, "text": "这是语音字幕"}
        lower = {"type": "text", "name": "底部口播字幕", "x": 500, "y": 750, "w": 800,
                 "h": 60, "text": "同一句的画面识别结果不同"}
        text_mark = {"type": "text", "name": "背景水印大字", "text": "道", "x": 1120, "y": 240,
                     "w": 730, "h": 730, "size": 160, "color": "#444444"}
        raster_mark = {"type": "image", "name": "背景大字", "asset": "opaque-crop", "x": 1120, "y": 240,
                       "w": 730, "h": 730}
        placeholder = {"type":"shape","name":"background_large_char","x":1120,"y":240,"w":730,"h":730}
        footer = {"type": "text", "name": "页脚标签", "y": 1000, "text": "道 企业的宪法", "template_field":"footer"}
        shots = [
            {"duration": 2, "bg": "#2F2F2F", "layers": [text_mark, lower, footer]},
            {"duration": 3, "bg": "#2F2F2F", "layers": [raster_mark,placeholder]},
            {"duration": 1.5, "bg": "#2F2F2F", "layers": []},
        ]
        result = video_recreate.refine_recreated_project({"scenes": shots, "captions": [cue]})
        self.assertEqual(result["captions"], [cue])
        self.assertEqual(result["scenes"][0]["layers"][1], footer)
        self.assertEqual([len(shot["layers"]) for shot in result["scenes"]], [2,1,1])
        marks = [shot["layers"][0] for shot in result["scenes"]]
        self.assertEqual([layer["end"] for layer in marks], [2,3,1.5])
        self.assertEqual(len({layer["id"] for layer in marks}), 3)
        for layer in marks:
            self.assertEqual((layer["start"],layer["text"],layer["opacity"], layer["font"]),(0,"道",.06,"serif"))
            self.assertGreater(layer["size"],500)
            self.assertNotIn("asset",layer)
            self.assertNotIn("hide_overlap",layer)

    def test_chapter_strip_traces_the_source_across_shots(self):
        def footer(active, fills):
            band = Image.new("RGB",(480,45),"#2D2D2D")
            draw = ImageDraw.Draw(band)
            for i,fill in enumerate(fills):
                left = 24+i*73
                if i==active:
                    draw.rectangle((left,19,left+63,33),fill="#2C413A")
                draw.rectangle((left,38,left+63,40),fill="#4B4B4B")
                if fill:
                    draw.rectangle((left,38,left+fill-1,40),fill="#2EA47B")
            return band
        samples = [(0,footer(0,[20,0,0,0,0,0])),(1,footer(0,[20,0,0,0,0,0])),
                   (1.5,footer(1,[64,20,0,0,0,0])),(2.5,footer(1,[64,20,0,0,0,0]))]
        track = chapters.analyze_samples(samples,canvas_height=270,offset=225,seconds=3)
        self.assertEqual(len(track["spans"]),6)
        self.assertEqual((track["line_y"],track["fill"]), (263,"#2EA47B"))
        labels = ["道 企业的宪法","谋 商业模式","断 合理定目标","人 人才标准","阵 定好阵型","法 奖罚分明"]
        old = [{"type":"shape","name":"页脚错位底板","y":953}]
        shot = {"duration":1.25,"bg":"#2D2D2D","layers":old,"_navigation":labels}
        raw = {"scenes":[shot,{**shot,"duration":1.75}],"captions":[]}
        normalized = m.normalize_project(video_recreate.refine_recreated_project(raw,chapter_track=track),{})
        first,second = normalized["scenes"]
        self.assertEqual(first["chapter_timing"][-1],{"t":1.25,"active":0,"fills":[.312,0,0,0,0,0]})
        self.assertEqual(second["chapter_timing"][0]["active"],0)
        self.assertEqual(second["chapter_timing"][1],{"t":.25,"active":1,"fills":[1,.312,0,0,0,0]})
        for scene in normalized["scenes"]:
            self.assertEqual([layer["text"] for layer in scene["layers"] if layer["type"]=="text"],labels)
            self.assertEqual(len(scene["layers"]),24)
            self.assertEqual(len({layer["group"] for layer in scene["layers"]}),1)
        self.assertEqual([layer["x"] for layer in first["layers"]],[layer["x"] for layer in second["layers"]])

    def test_reference_triangle_and_numbered_rows_remain_editable(self):
        buffer = BytesIO()
        frame = Image.new("RGB",(640,360),"#2D2D2D")
        ImageDraw.Draw(frame).polygon(((480,60),(380,232),(580,232)),fill="#E76419")
        frame.save(buffer, "PNG")
        shape = {"type":"shape","name":"金字塔主体","x":1110,"y":150,"w":640,"h":580,"color":"#F47E21"}
        markers = [{"type":"text","name":f"编号{i}","text":f"0{i}","x":140,"y":300+90*i,"w":80,"h":60,"size":42}
                   for i in (1,2)]
        texts = [{**marker,"name":"正文","text":f"0{i}    这是内容{i}","w":780}
                 for i,marker in enumerate(markers,1)]
        design = {"name":"片段","layers":[shape,*markers,*texts]}
        shot = video_recreate.scene_from_frame((buffer.getvalue(),design,None),5,[])
        cues = [{"start":1,"end":2,"text":"第一，看看目标"},{"start":3,"end":5,"text":"第二，选择方向"}]
        fixed = video_recreate.refine_reference_scene(shot,cues,4,window=(0,5))
        project = m.normalize_project({"scenes":[fixed],"captions":cues},{})
        triangle,*numbers,first,second = project["scenes"][0]["layers"]
        self.assertEqual((triangle["shape"],triangle["color"]),("triangle","#E76419"))
        self.assertAlmostEqual(triangle["x"],1140,delta=6)
        self.assertAlmostEqual(triangle["h"],516,delta=12)
        self.assertEqual([layer["start"] for layer in numbers],[1,3])
        self.assertEqual((first["text"],first["start"],second["text"],second["start"]),("这是内容1",1,"这是内容2",3))
        self.assertGreater(first["x"],numbers[0]["x"])

    def test_corner_logo_crop_recovers_pixels_beyond_the_guessed_box(self):
        frame = Image.new("RGB",(640,360),"#2D2D2D")
        ImageDraw.Draw(frame).rectangle((587,17,607,33),fill="#198971")
        asset, position = video_recreate.add_crop(frame,(1800,51,45,51),"页眉 Logo",[])
        with Image.open(m.find_asset(asset)["path"]) as image:
            self.assertEqual(image.size,(23,19))
            self.assertEqual(sum(pixel==(25,137,113) for pixel in image.getdata()),21*17)
        self.assertEqual(position,(1758,48,69,57))

    def test_reconstruction_uses_solid_color_and_keeps_watermark_crop_transparent(self):
        frame = Image.new("RGB", (640,360), "#2F2F2F")
        ImageDraw.Draw(frame).rectangle((440,130,560,200), fill="#3D3D3D")
        self.assertEqual(video_recreate.sampled_background(frame,"#333333"),"#2F2F2F")
        asset, _ = video_recreate.add_crop(frame,(1200,300,570,390),"背景水印",[],watermark_bg="#2F2F2F")
        with Image.open(m.find_asset(asset)["path"]) as crop:
            self.assertEqual(crop.mode,"RGBA")
            self.assertEqual(crop.getpixel((0,0))[3],0)
            self.assertGreater(crop.getpixel((50,60))[3],0)

    def test_subtitle_source_prefers_supplied_and_embedded_text_before_asr(self):
        supplied = [{"start": 0, "end": 1, "text": "随附字幕"}]
        embedded = [{"start": 1, "end": 2, "text": "原片字幕"}]
        with patch("video_import.embedded_captions",return_value=embedded) as extract, patch(
                "providers.transcribe",side_effect=AssertionError("no ASR for existing subtitles")):
            self.assertEqual(video_recreate.timed_captions([{"asset":"voice"}], supplied, {}), (supplied,""))
            extract.assert_not_called()
            source = {"id":"video"}
            self.assertEqual(video_recreate.timed_captions([{"asset":"voice"}], None, source), (embedded,""))
            extract.assert_called_once_with(source)

    def test_long_recognition_cues_are_shortened_within_the_original_interval(self):
        sounds = "先了解目标客户可能出现在哪里，再准备接触用的材料，找到合适的渠道后核实真实需求，留下客户和商机信息。"
        speech = [{"start":1.2, "end":12.6, "text":sounds}, {"start":13, "end":14, "text":"下一段"}]
        with patch("captions.audio_pauses", return_value=[(4320,4620),(7550,7910)]):
            shorter = captions.compact_recognition(speech, {"path":"speech", "seconds":14})
        self.assertGreater(len(shorter), len(speech))
        self.assertEqual("".join(cue["text"] for cue in shorter[:-1]), sounds)
        self.assertEqual(shorter[0]["start"], 1.2)
        self.assertEqual(shorter[-2]["end"], 12.6)
        self.assertEqual(shorter[-1], speech[-1])

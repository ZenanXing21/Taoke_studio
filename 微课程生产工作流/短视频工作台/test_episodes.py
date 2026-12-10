from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import episodes
from media_jobs import MediaJobs
import model as m
import production as flow
import server


class EpisodeTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for setting, value in (("DATA", self.root), ("LIBRARY", self.root / "inactive-library")):
            override = patch.object(m, setting, value)
            override.start()
            self.addCleanup(override.stop)

    def test_sections_preserve_native_layers_and_shift_audio_and_words(self):
        index = {"voice": {"kind": "音频", "seconds": 3}}
        section = m.normalize_project({
            "name": "原稿", "background": {"color": "#383838"}, "captions_locked": True,
            "scenes": [{"id": "shot", "duration": 160.125, "groups": [{"id": "group"}, {"id": "nav"}],
                        "layers": [{"id": "heading", "type": "text", "group": "group", "text": "可编辑",
                                    "keys": [{"t": 2, "x": 300, "y": 250}]},
                                   {"type": "shape", "group": "nav", "chapter": {"key": "道", "part": "rail"}}]}],
            "audio": [{"id": "audio", "asset": "voice", "start": 1, "end": 3, "offset": .4, "volume": .7}],
            "captions": [{"start": 1, "end": 2, "text": "一句", "words": [{"start": 1.234, "text": "一句"}]}],
        }, index)
        result = m.normalize_project(episodes.assemble("整集", [("第一节", section), ("第二节", section)]), index)
        first, second = result["scenes"]
        self.assertNotEqual(first["id"], second["id"])
        self.assertNotEqual(first["layers"][0]["id"], second["layers"][0]["id"])
        self.assertEqual(second["layers"][0]["group"], second["groups"][0]["id"])
        self.assertEqual(second["layers"][0]["keys"], section["scenes"][0]["layers"][0]["keys"])
        self.assertEqual(second["background"], section["background"])
        self.assertEqual([len(shot["groups"]) for shot in result["scenes"]], [1, 1])
        self.assertEqual(len(section["scenes"][0]["layers"]), 2)
        self.assertEqual(result["audio"][1]["offset"], .4)
        self.assertEqual(result["audio"][1]["start"], 161.125)
        self.assertEqual(result["captions"][1]["words"][0]["start"], 161.359)
        self.assertEqual([section["name"] for section in result["episode"]["chapters"]], ["第一节", "第二节"])
        self.assertTrue(result["captions_locked"])
        self.assertEqual(m.normalize_project(result, index), result)

    def test_mixed_ratio_fits_editable_frames_and_changes(self):
        landscape = m.normalize_project({"scenes": [{"duration": 1}]}, {})
        portrait = m.normalize_project({"ratio": "9:16", "scenes": [{"duration": 1, "layers": [
            {"type": "text", "x": 0, "y": 0, "w": 1920, "h": 150, "size": 100,
             "changes": [{"start": 0, "end": .5, "fields": {"x": 0, "dx": 50}}]}
        ]}]}, {})
        result = m.normalize_project(episodes.assemble("混合画幅", [("横版", landscape), ("竖版", portrait)]), {})
        shot = result["scenes"][1]
        self.assertEqual(shot["media_frame"], {"x": 656.25, "y": 0, "w": 607.5, "h": 1080})
        layer = shot["layers"][0]
        self.assertEqual((layer["x"], layer["w"], layer["size"]), (656.25, 607.5, 31.641))
        self.assertEqual(layer["changes"][0]["fields"], {"x": 656.25, "dx": 15.82})

    def test_unexported_sections_assemble_across_folders_and_remain_editable(self):
        asset = m.register_asset("封面.png", b"\x89PNG\r\n\x1a\n")
        source, original = flow.create_video(flow.DEFAULT, "小节一", "16:9", {
            "name": "小节一", "scenes": [{"layers": [{"type": "image", "asset": asset["id"]}]}],
        }, production=False)
        target = flow.add_folder("课程项目")["id"]
        second, _ = flow.create_video(target, "小节二", "16:9", production=False)
        unfinished, _ = flow.create_video(target, "待写口播", "16:9")
        jobs = MediaJobs(self.root, server.LOCK)
        ready = {row["id"]: row for row in episodes.catalog(jobs)}
        self.assertEqual(set(ready), {source["id"], second["id"]})
        self.assertEqual(ready[source["id"]]["status"], "draft")
        request = {"name": "完整课程", "sections": [
            {"id": source["id"], "kind": "project", "name": "引言"},
            {"id": second["id"], "kind": "project", "name": "示例"},
        ]}
        created = episodes.create(target, request, server.LOCK)["id"]
        self.assertEqual(flow.read_state(created)["stage"], "edit")
        self.assertEqual(m.read_json(flow.timeline_path(source["id"])), original)
        for folder in (flow.DEFAULT, target):
            self.assertIn(asset["id"], flow.scoped_index(folder, m.asset_index()))
        self.assertFalse((self.root / "exports").exists())
        request["sections"][1]["id"] = unfinished["id"]
        with self.assertRaisesRegex(ValueError, "尚未生成"):
            episodes.create(target, request, server.LOCK)

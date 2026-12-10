from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import model as m
import production as flow
import server


class TemplateLibraryTests(unittest.TestCase):
    def setUp(self):
        data = TemporaryDirectory()
        self.addCleanup(data.cleanup)
        override = patch.object(m, "DATA", Path(data.name))
        override.start()
        self.addCleanup(override.stop)

    def test_edit_updates_one_template_and_stale_delete_cannot_remove_newer_edit(self):
        folder = flow.DEFAULT
        draft = {"scenes": [{"duration": 2, "layers": [{"type": "text", "text": "修改前"}]}]}
        original = flow.save_template(folder, "模板", draft, {})
        key = original["id"]
        project = flow.read_template(folder, key, {})["project"]
        project["scenes"][0]["layers"][0].update(text="修改后", x=432)
        edited = flow.save_template(folder, "新名字", project, {}, template=key, revision=original["revision"])
        self.assertEqual(edited["id"], key)
        self.assertNotEqual(edited["revision"], original["revision"])
        saved = flow.read_template(folder, key, {})
        self.assertEqual(saved["project"]["name"], "新名字")
        self.assertEqual(saved["project"]["scenes"][0]["layers"][0]["x"], 432)
        with self.assertRaisesRegex(ValueError, "模板已更新"):
            flow.archive_template(folder, key, {}, original["revision"])
        with self.assertRaisesRegex(ValueError, "不存在"):
            flow.archive_template("other", key, {}, edited["revision"])
        flow.archive_template(folder, key, {}, edited["revision"])
        self.assertNotIn(key, server.library({}, folder))
        self.assertIsNone(flow.read_template(folder, key, {}))
        self.assertEqual(server.library({}, folder, applied=key)[key]["title"], "新名字")

    def test_builtin_template_edits_and_deletion_are_project_scoped(self):
        key = flow.BUILTIN_TEMPLATE
        default, other = flow.DEFAULT, flow.add_folder("另一项目")["id"]
        sample = flow.read_template(default, key, {})["project"]
        edited = flow.save_template(default, "我的内置版式", sample, {}, template=key, revision="")
        self.assertEqual(flow.read_template(default, key, {})["title"], "我的内置版式")
        self.assertEqual(flow.read_template(other, key, {})["title"], "深绿 · 信息开场")
        flow.archive_template(default, key, {}, edited["revision"])
        self.assertEqual({item["id"] for item in server.template_list({}, default)}, set(flow.COURSE_STYLES))
        self.assertEqual(server.template_list({}, other)[0]["id"], key)

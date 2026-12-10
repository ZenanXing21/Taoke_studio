import base64
from io import BytesIO
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

import server


class BackgroundEditorTest(unittest.TestCase):
    def test_replacement_is_saved_as_new_editable_template_version(self):
        with tempfile.TemporaryDirectory(dir=server.SERIES) as temporary:
            root = Path(temporary)
            shutil.copytree(server.SERIES / "mixed_gradient", root / "mixed_gradient")
            registry = json.loads((root / "mixed_gradient/registry.json").read_text(encoding="utf-8"))
            entry = registry["versions"][0]
            version = root / "mixed_gradient/v1"
            picture = BytesIO()
            Image.new("RGB", (8, 8), "green").save(picture, format="PNG")
            data = "data:image/png;base64," + base64.b64encode(picture.getvalue()).decode()
            shell = (version / "shell.html").read_text(encoding="utf-8").replace('data-has-image="false"', 'data-has-image="true"')
            payload = {
                "style": "mixed_gradient", "from_version": "v1",
                "shell_html": shell,
                "body_html": (version / "demo-body.html").read_text(encoding="utf-8"),
                "theme_css": (version / "theme.css").read_text(encoding="utf-8"),
                "header_text": "淘课 · AI落地官赋能营 · 01懂萃取",
                "caption_text": "先理解萃取的思路，再完成一次实操",
                "background_image_data_url": data,
                "remove_background": False,
            }

            def fake_render(command, **_):
                Image.new("RGB", (1920, 1080), "green").save(command[-1])

            with patch.object(server, "SERIES", root), patch.object(server.subprocess, "run", side_effect=fake_render):
                result = server.save_revision(payload)
                replacement = BytesIO()
                Image.new("RGB", (8, 8), "blue").save(replacement, format="PNG")
                v2 = root / "mixed_gradient/v2"
                payload.update(from_version="v2",
                               shell_html=(v2 / "shell.html").read_text(encoding="utf-8"),
                               body_html=(v2 / "demo-body.html").read_text(encoding="utf-8"),
                               theme_css=(v2 / "theme.css").read_text(encoding="utf-8"),
                               background_image_data_url="data:image/png;base64," + base64.b64encode(replacement.getvalue()).decode())
                second = server.save_revision(payload)
            self.assertEqual(result["version"], "v2")
            self.assertEqual(second["version"], "v3")
            self.assertEqual((root / "mixed_gradient/v2/assets/background.png").read_bytes(), picture.getvalue())
            self.assertEqual((root / "mixed_gradient/v3/assets/background.png").read_bytes(), replacement.getvalue())
            css = (root / "mixed_gradient/v2/theme.css").read_text(encoding="utf-8")
            self.assertIn("assets/background.png", css)
            updated = json.loads((root / "mixed_gradient/registry.json").read_text(encoding="utf-8"))
            self.assertEqual(updated["versions"][1]["preview_kind"], "rendered_html")
            self.assertEqual(updated["versions"][1]["status"], "pending_review")


if __name__ == "__main__":
    unittest.main()

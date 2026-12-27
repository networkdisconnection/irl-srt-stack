#!/usr/bin/env python3
"""The OBS scene template: every overlay has the size pc/README.md gives. One that is too small cuts off part of the page."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class Scene(unittest.TestCase):
    def test_overlay_sizes(self):
        scene = json.loads((ROOT / "pc/obs/scene-collection.example.json").read_text(encoding="utf-8"))
        readme = (ROOT / "pc/README.md").read_text(encoding="utf-8")
        used = {s["settings"]["url"]: (s["settings"]["width"], s["settings"]["height"])
                for s in scene["sources"] if "<PI_IP>" in s["settings"].get("url", "")}
        told = {url: (int(w), int(h)) for url, w, h in re.findall(r"^\| [^|]+ \| `([^`]+)` \| (\d+)×(\d+)", readme, re.M)}
        self.assertEqual(len(used), 4)
        self.assertEqual(used, told)


if __name__ == "__main__":
    unittest.main()

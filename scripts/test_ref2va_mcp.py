"""Offline regression tests. Run with python3 -B scripts/test_ref2va_mcp.py."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agents"))
import phosphene_mcp as m


class Ref2VATest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tools = m.Tools("http://127.0.0.1:8299")
        self.ph = self.tools._ph = m.Phosphene("http://127.0.0.1:8299")
        self.ph.info = Mock(return_value={"ref2va": {"api": 1, "h3_image_installed": True}})
        self.ph.post = Mock(side_effect=self.reply)

    def file(self, name):
        p = self.root / name
        p.touch()
        return str(p)

    def reply(self, route, **kw):
        if route == "/upload":
            return {"path": "/uploads/" + Path(next(iter(kw["files"].values()))).name, "duration_sec": 3}
        self.route = route
        self.form = kw.get("form") or kw.get("json_body")
        return {"id": "j1"}

    def call(self, name, **kw):
        return m.call_tool(self.tools, "phosphene_" + name, kw)

    def ok(self, name, **kw):
        result = self.call(name, **kw)
        self.assertFalse(result["isError"], result)
        return result["structuredContent"]

    def test_recipe_and_estimate(self):
        args = dict(prompt="@image9 says @audio2", references=[self.file("a.png")] * 9,
                    start_frame=self.file("s.png"), end_frame=self.file("e.png"),
                    previs={"path": self.file("p.mp4"), "in": 1},
                    dialogue=[{"path": self.file("d.wav"), "out": 1}] * 3)
        self.ok("h3_ref2va", check_only=True, **args)
        self.assertEqual(self.route, "/h3/references/estimate")
        media = self.form["h3_media"]
        self.assertEqual(media["refs"][-1]["id"], 9)
        self.assertEqual(media["audio"][2]["at"], 2)
        self.assertEqual(media["out"], 3)
        self.ok("h3_ref2va", **args)
        self.assertEqual(self.route, "/queue/add")
        self.assertEqual(json.loads(self.form["h3_media"]), media)
        self.assertEqual(self.form["separate_audio"], 1)

    def test_reject_before_upload(self):
        for bad in ({"references": ["a"] * 10}, {"dialogue": [{}] * 4}, {"separate_audio": "false"},
                    {"previs": {"path": "a", "out": float("nan")}}, {"start_frame": "relative.png"}):
            self.assertTrue(self.call("h3_ref2va", prompt="Shot", **bad)["isError"])
        self.ph.info.return_value = {}
        self.assertTrue(self.call("lip_sync", prompt="Shot", audio=self.file("line.wav"))["isError"])
        self.ph.post.assert_not_called()

    def test_audio_and_result(self):
        args = dict(prompt="Shot", audio=self.file("voice.wav"))
        self.ok("lip_sync", scene_prompt="Wind", **args)
        self.assertEqual(self.form["a2v_scene_sound"], "on")
        self.ok("lip_sync", engine="h3", seconds=3, **args)
        self.assertEqual(self.form["frames"], 72)
        self.ok("add_sound", prompt="Wind", video=self.file("clip.mp4"))
        self.assertEqual(self.form["mode"], "v2a")
        self.assertEqual(self.form["separate_audio"], 1)
        self.ph.wait = Mock(return_value={"status": "done", "params": self.form,
                                         "output_path": "/a.mp4", "scene_wav": "/a.scene.wav"})
        out = self.ok("wait", job_id="j1")
        self.assertEqual(out["files"], [out["silent_video"], out["scene_wav"]])

    def test_image_and_face_fix(self):
        self.ok("h3_image", prompt="Dawn", quality="high", references=[self.file("sky.png")])
        self.assertEqual(self.form["engine_override"], "h3image_high_inline")
        self.assertEqual(self.form["require_image_engine"], "1")
        self.ph.info.return_value["ref2va"]["h3_image_installed"] = False
        self.assertTrue(self.call("h3_image", prompt="Sky")["isError"])
        vid = self.file("v.mp4")
        self.ok("face_fix", video=vid, check_only=True)
        self.assertEqual(self.route, "/queue/facefix/plan")
        self.ok("face_fix", video=vid)
        self.assertEqual(self.route, "/queue/facefix")


if __name__ == "__main__":
    unittest.main()

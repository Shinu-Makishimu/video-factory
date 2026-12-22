import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import video_factory.postprocessing as f
from video_factory.postprocessing import media


class Finish(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = media.ff(
            self.root / "master.mp4",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x96:rate=25:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=2",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
        )
        self.before = f.digest(self.src)
        media.ff(self.root / "a.wav", "-f", "lavfi", "-i", "sine=duration=0.6")
        media.ff(
            self.root / "b.wav", "-f", "lavfi", "-i", "sine=frequency=880:duration=0.4"
        )
        self.s = dict(version=3, source="master.mp4")
        self.lines = [
            dict(start=0.1, end=0.8, text="One", speaker="X", file="a.wav"),
            dict(start=1, end=1.8, text="Two", speaker="Y", file="b.wav"),
        ]
        self.music = dict(
            enabled=True, provider="file", file="a.wav", loop=True, fade_out=0.15
        )

    def go(self, **kw):
        f.write(self.root / "job.json", self.s)
        out = f.run(self.root / "job.json", self.root / "cache", **kw)
        self.assertEqual(f.digest(self.src), self.before)
        return out

    def test_no_sound(self):
        self.assertIsNone(media.info(self.go()["final"])[-1])

    def test_audio_only(self):
        self.s.update(music=self.music)

        def stream(p):
            return subprocess.check_output(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-i",
                    str(p),
                    "-map",
                    "0:v",
                    "-c",
                    "copy",
                    "-f",
                    "hash",
                    "-",
                ]
            )

        with patch.object(f, "generate", side_effect=AssertionError):
            res = self.go()
            self.assertEqual(stream(self.src), stream(res["final"]))
            self.assertEqual(self.go()["final"], res["final"])
            self.music["volume"] = 0.2
            self.assertNotEqual(self.go()["final"], res["final"])
            self.assertTrue(Path(res["final"]).exists())

    def test_dialogue(self):
        self.s.update(
            dialogue=self.lines,
            output=dict(
                srt=True,
                burn=False,
                width=320,
                height=192,
                style=dict(size=18),
                fps=50,
                interpolate=True,
            ),
        )
        result = self.go()
        self.assertEqual(f.read(result["qa"])["frames"], 100)
        self.assertIn("srt", f.read(result["manifest"])["stages"])

    def test_buses(self):
        self.s.update(
            dialogue=self.lines,
            music=self.music,
            effects=[
                dict(provider="file", file="b.wav", start=0, end=1, bus=bus)
                for bus in ["effects", "ambient"]
            ],
            mix=dict(native=0.4, lufs=-18),
        )
        qa = f.read(self.go()["qa"])
        self.assertLess(qa["peak"], 1)
        self.assertLess(abs(qa["drift"]), 0.05)

    def test_fit(self):
        self.lines[0]["end"] = 0.45
        self.s.update(dialogue=self.lines)
        with self.assertRaises(ValueError):
            self.go()
        self.lines[0]["fit"] = "stretch"
        self.go()

    def test_roi(self):
        self.lines[0]["roi"] = [12, 20, 24, 16]
        self.s.update(
            dialogue=self.lines[:1], lip_sync=dict(mode="post", seed=1, prompt="raw")
        )
        with patch.object(f, "generate", return_value=self.src):
            self.go()

    def test_resume(self):
        for name in [
            "tts0",
            "line0",
            "video",
            "lip0",
            "effect0",
            "music",
            "upscale",
            "visual",
            "srt",
            "mix",
            "export",
            "qa",
            "semantic",
        ]:
            with self.subTest(name=name):
                cache = f.Cache(self.root)

                def fail(folder):
                    (folder / "tmp").write_bytes(b"broken")
                    raise RuntimeError

                with self.assertRaises(RuntimeError):
                    cache.stage(name, {}, fail)
                result = cache.stage(name, {}, lambda folder: self.src)
                self.assertEqual(f.Cache(self.root).stage(name, {}, fail), result)

    def test_native_music_change(self):
        self.s.pop("source")
        self.s.update(
            music=self.music,
            dialogue=self.lines,
            lip_sync=dict(
                mode="native",
                speakers=["X", "Y"],
                image="a.wav",
                frames=49,
                width=160,
                height=96,
                prompt="raw",
                seed=42,
            ),
        )
        with patch.object(f, "generate", return_value=self.src) as gen:
            self.go()
            self.music["file"] = "b.wav"
            self.go()
            self.assertEqual(gen.call_count, 1)
            self.assertEqual(gen.call_args.args[1]["audio_prompt_type"], "PAB")

    def test_contracts(self):
        t = dict(
            model="ace_step_v1_5",
            prompt="  unaltered  ",
            instrumental=True,
            duration=15,
            seed=12,
        )
        self.assertEqual(f.score(t)["alt_prompt"], t["prompt"])
        self.assertEqual(
            f.tts(
                dict(
                    provider="qwen3_tts_voicedesign",
                    language="english",
                    voice="deep",
                    seed=1,
                ),
                dict(text="word", emotion="happy"),
            )["alt_prompt"],
            "deep happy",
        )

    def test_flags_and_allowed_silence(self):
        movie = media.ff(
            self.root / "freeze.mp4",
            "-f",
            "lavfi",
            "-i",
            "color=black:size=96x96:rate=25:duration=2",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=d=2",
            "-vf",
            "drawbox=color=white:t=fill:enable='eq(n,10)'",
            "-c:a",
            "aac",
        )
        expected = (2, 25, 96, 96, True)
        report = f.read(f.qa(self.root, movie, expected, {}))
        self.assertTrue(
            {"black", "white", "flash", "cut", "freeze", "silence"}
            <= {x[0] for x in report["flags"]}
        )
        report = f.read(
            f.qa(self.root, movie, expected, {"allowed_silence": [[0, 2.1]]})
        )
        self.assertNotIn("silence", [x[0] for x in report["flags"]])
        with self.assertRaises(ValueError):
            f.qa(self.root, movie, (2, 30, 96, 96, True), {})

    def test_retry_bad_mix_and_redo(self):
        self.s.update(dialogue=self.lines)
        with patch.object(media, "mix", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.go()
        with patch.object(media, "speech", side_effect=AssertionError):
            a = self.go()
            b = self.go(redo="mix")
            self.assertNotEqual(a["final"], b["final"])
            self.assertEqual(f.digest(a["final"]), f.digest(b["final"]))

    def test_profile_and_schema(self):
        self.s.update(
            dialogue=self.lines,
            lip_sync={"mode": "post", "seed": 42, "prompt": "exact"},
        )
        with self.assertRaisesRegex(ValueError, "ROI"):
            self.go()
        self.s.update(
            lip_sync={"mode": "disabled"}, music={"enabled": True, "provider": "wangp"}
        )
        with self.assertRaises(f.jsonschema.ValidationError):
            self.go()
        with self.assertRaises(ValueError):
            f.tts(
                {"provider": "vieneu", "language": "vi", "voice": "A", "seed": 1},
                {"text": "a", "emotion": "angry"},
            )

from array import array
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

CLI = Path(__file__).resolve().parents[1] / "scripts" / "video_script_injection.py"
RATE = 48000


def tone_level(samples, start, end, hz):
    window = samples[round(start * RATE):round(end * RATE)]
    phase = 2 * math.pi * hz / RATE
    sine = sum(value * math.sin(index * phase) for index, value in enumerate(window))
    cosine = sum(value * math.cos(index * phase) for index, value in enumerate(window))
    return math.hypot(sine, cosine) / len(window)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg needed")
class FinishingWorkflowTests(unittest.TestCase):
    def test_repairs_direction_audio_and_applies_picture_effect_without_shortening(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "synthetic.mp4"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x96:r=24:d=4",
                 "-f", "lavfi", "-i", "aevalsrc='0.25*sin(2*PI*300*t)+"
                 "0.35*sin(2*PI*1000*t)*between(t,1,1.6)':s=48000:d=4",
                 "-c:v", "libx264", "-threads", "1", "-c:a", "aac", str(source)], check=True,
            )
            plan = {"version":1, "clips":{"fixture":{
                "file":source.name, "mute":[[1, 1.6]],
                "ambience":[{"start":1, "end":1.6, "donor_start":2.7, "fade":0.04}],
            }}, "segments":[
                {"clip":"fixture", "start":0.25, "end":2.25, "effects":[{"type":"look","preset":"mono"}]},
                {"clip":"fixture", "start":2.25, "end":3.25, "audio":{"gain_db":-2}},
            ], "audio_joins":[{"after_segment":0,"fade":0.04}]}
            plan_path = root / "plan.json"
            plan_path.write_text(json.dumps(plan))
            output = root / "result.mp4"
            command = [sys.executable, "-B", str(CLI), "render", str(plan_path), "--size", "160x96",
                       "--fps", "24", "--output", str(output)]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            frame_count = subprocess.check_output(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries",
                 "stream=nb_read_frames", "-of", "csv=p=0", str(output)], text=True,
            )
            self.assertEqual(int(frame_count), 72)
            samples = array("h", subprocess.check_output(
                ["ffmpeg", "-v", "error", "-i", str(output), "-vn", "-ac", "1", "-ar", str(RATE),
                 "-f", "s16le", "-"],))
            if sys.byteorder == "big":
                samples.byteswap()
            self.assertGreater(tone_level(samples, .82, 1.26, 300), 1500)
            self.assertLess(tone_level(samples, .82, 1.26, 1000), 40)
            self.assertGreater(tone_level(samples, 2.2, 2.7, 300), 1000)

            plan["clips"]["fixture"]["mute"].append([2.9,3.1])
            plan_path.write_text(json.dumps(plan))
            command[-1] = str(root / "rejected.mp4")
            invalid = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(invalid.returncode, 1)
            self.assertIn("outside every mute range", invalid.stderr)
            self.assertFalse(Path(command[-1]).exists())

    def test_late_microphone_keeps_its_offset_when_exporting_original_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "late.mkv"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x32:r=24:d=1",
                            "-f", "lavfi", "-i", "sine=frequency=370:sample_rate=96000:duration=0.625",
                            "-af", "asetpts=PTS+0.375/TB", "-c:v", "libx264", "-c:a", "pcm_s16le", source],
                           check=True)
            plan = {"version": 1, "clips": {"a": {"file": source.name, "mute": []}},
                    "segments": [{"clip": "a", "start": .125, "end": 1}]}
            path = root / "plan.json"
            path.write_text(json.dumps(plan))
            movie = root / "late.mp4"
            subprocess.run([sys.executable, CLI, "render", path, "--size", "64x32", "--fps", "24",
                            "--output", movie], check=True, capture_output=True)
            samples = array("h", subprocess.check_output(["ffmpeg", "-v", "error", "-i", movie,
                                                          "-vn", "-ac", "1", "-f", "s16le", "-"]))
            if sys.byteorder == "big":
                samples.byteswap()
            onset = next(i for i, sample in enumerate(samples) if abs(sample) > 500)
            self.assertAlmostEqual(onset / RATE, .25, delta=.002)
            self.assertGreater(tone_level(samples, .4, .6, 370), 1000)

    def test_muted_native_samples_cannot_affect_resampled_export(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            decoded = []
            for level in (.7, -.7):
                source = root / f"{level}.mkv"
                # A 50 ms packet gap precedes the protected interval.
                # Source samples 11025 through 33074 are the only difference.
                sound = f"aevalsrc='if(between(n,11025,33074),{level},.1*sin(2*PI*370*t))':s=44100:d=1"
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x32:r=24:d=1",
                                "-f", "lavfi", "-i", sound, "-af",
                                "asetnsamples=n=441:p=0,aselect='not(between(t,.05,.099))'",
                                "-c:v", "libx264", "-c:a", "pcm_s16le", source],
                               check=True)
                plan = {"version": 1, "clips": {"a": {"file": source.name, "mute": [[.25, .75]]}},
                        "segments": [{"clip": "a", "start": 0, "end": 1}]}
                path = root / "plan.json"
                path.write_text(json.dumps(plan))
                movie = source.with_suffix(".mp4")
                subprocess.run([sys.executable, CLI, "render", path, "--size", "64x32", "--fps", "24",
                                "--output", movie], check=True, capture_output=True)
                decoded.append(subprocess.check_output(["ffmpeg", "-v", "error", "-i", movie, "-vn",
                                                        "-ac", "1", "-f", "s16le", "-"]))
            self.assertEqual(decoded[0], decoded[1])
            samples = array("h", decoded[0])
            if sys.byteorder == "big":
                samples.byteswap()
            self.assertLess(max(map(abs, samples[round(.065 * RATE):round(.085 * RATE)])), 8)
            self.assertGreater(tone_level(samples, .12, .2, 370), 500)
            self.assertEqual(max(map(abs, samples[RATE // 3:2 * RATE // 3])), 0)

    def test_adjacent_fractional_split_preserves_picture_clock_and_sample_timed_sound(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "numbered.mov"
            # Frame k has a uniform luma of 16+k, so a repeated or missing
            # picture is observable even after the segments have been encoded.
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                "nullsrc=s=64x32:r=24:d=8,geq=lum='16+N':cb=128:cr=128",
                "-f", "lavfi", "-i", "aevalsrc=0.1*sin(2*PI*517*t)+"
                "0.25*sin(2*PI*3100*t)*(lt(t\\,1)+between(t\\,7.88\\,7.96)):s=48000:d=8",
                "-c:v", "libx264", "-qp", "0", "-c:a", "pcm_s16le", source,
            ], check=True)
            plan = {"version": 1, "delivery": {"output_size": [64, 32], "fps": 24},
                    "clips": {"scene": {"file": source.name, "mute": [[7.88, 7.96]],
                                        "direction_notes": [{"start": 7.88, "end": 7.96, "status": "closed"}],
                                        "direction_review": {"approved": [[0, 7.88], [7.96, 8]]}}},
                    "segments": [{"clip": "scene", "start": 0, "end": 5},
                                 {"clip": "scene", "start": 5, "end": 7.8, "audio": {"gain_db": -6}},
                                 {"clip": "scene", "start": 7.8, "end": 8}]}
            edit = root / "edit.json"
            edit.write_text(json.dumps(plan))
            output = root / "split.mp4"
            command = [sys.executable, CLI, "render", edit, "--timeline", "--output", output]
            checked = subprocess.run([*command, "--check-direction-audio"], capture_output=True, text=True)
            self.assertNotEqual(checked.returncode, 0)
            self.assertIn("needs a full ambience replacement", checked.stderr)
            self.assertFalse(output.exists())
            subprocess.run(command, check=True, capture_output=True)
            timeline = json.loads(output.with_suffix(".timeline.json").read_text())
            self.assertEqual([s["end_frame"] for s in timeline["segments"]], [120, 187, 192])
            probe = json.loads(subprocess.check_output([
                "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_frames",
                "-show_entries", "frame=best_effort_timestamp_time", "-of", "json", output,
            ]))
            self.assertEqual([round(float(f["best_effort_timestamp_time"]) * RATE) for f in probe["frames"]],
                             list(range(0, 8 * RATE, RATE // 24)))
            luma = subprocess.check_output([
                "ffmpeg", "-v", "error", "-i", output, "-an", "-vf", "extractplanes=y",
                "-fps_mode", "passthrough", "-f", "rawvideo", "-",
            ])
            self.assertEqual(list(luma[::64 * 32]), list(range(16, 208)))

            def decode(path):
                return array("h", subprocess.check_output([
                    "ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", "2", "-ar", str(RATE),
                    "-f", "s16le", "-",
                ]))
            reference, revised = decode(source), decode(output)
            self.assertEqual(len(revised), 8 * RATE * 2)
            private = slice(2 * round(7.89 * RATE), 2 * round(7.95 * RATE))
            self.assertGreater(max(map(abs, reference[private])), 1000)
            self.assertLess(max(map(abs, revised[private])), 8)
            for start, end, gain in [(0.1, 4.9, 0), (5.1, 7.7, -6), (7.793, 7.798, -6), (7.805, 7.87, 0),
                                     (7.97, 7.995, 0)]:
                span = slice(2 * round(start * RATE), 2 * round(end * RATE))
                original, edited = reference[span], revised[span]
                before, after = sum(x * x for x in original), sum(x * x for x in edited)
                self.assertAlmostEqual(10 * math.log10(after / before), gain, delta=0.25)
                self.assertGreater(sum(x * y for x, y in zip(original, edited)) / math.sqrt(before * after), 0.99)

            # On a reviewed edit that starts partway through this source, both
            # the unapproved opening and the private note contain a 3100 Hz marker.
            plan["segments"][0]["start"] = 1
            clip = plan["clips"]["scene"]
            clip["direction_review"]["approved"][0][0] = 1
            clip["ambience"] = [{"start": 7.88, "end": 7.96, "donor_start": 2.1}]
            edit.write_text(json.dumps(plan))
            reviewed = root / "reviewed.mp4"
            subprocess.run([sys.executable, CLI, "render", edit, "--check-direction-audio",
                            "--output", reviewed], check=True, capture_output=True)
            audience = decode(reviewed)[::2]
            audio_stream = json.loads(subprocess.check_output([
                "ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                "stream=duration_ts,time_base", "-of", "json", reviewed,
            ]))["streams"][0]
            self.assertEqual((audio_stream["time_base"], audio_stream["duration_ts"]), ("1/48000", 7 * RATE))
            # Some AAC decoders emit the remainder of the final 1024-sample
            # packet after the track's declared presentation end.
            self.assertGreaterEqual(len(audience), 7 * RATE)
            self.assertLess(len(audience), 7 * RATE + 1024)
            self.assertGreater(tone_level(reference[::2], 7.89, 7.95, 3100), 2000)
            for first, last in [(0.02, 0.1), (4.02, 4.1), (6.805, 6.87), (6.89, 6.95)]:
                self.assertGreater(tone_level(audience, first, last, 517), 400)
                self.assertLess(tone_level(audience, first, last, 3100), 30)

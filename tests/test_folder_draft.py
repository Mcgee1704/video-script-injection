from array import array
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from scripts.folder_draft import check_source
from scripts.source_evidence import unreviewed_audio


CLI = Path(__file__).resolve().parents[1] / "scripts" / "video_script_injection.py"


def run_cli(*arguments, **kwargs):
    return subprocess.run([sys.executable, "-B", CLI, *arguments], capture_output=True, text=True, **kwargs)


class SourceIntegrityTests(unittest.TestCase):
    def test_explicit_audio_review_coverage(self):
        def gaps(ranges):
            return unreviewed_audio({"reviewed_audio_ranges": ranges}, 8)
        self.assertEqual(unreviewed_audio({"words": []}, 8), [])
        self.assertEqual(gaps([]), [[0, 8]])
        self.assertEqual(gaps([[5, 7], [2, 3], [1, 2], [1.5, 2.5]]), [[0, 1], [3, 5], [7, 8]])
        for invalid in (None, {}, [[False, 1]], [[-1, 2]], [[0, 9]], [[3, 3]], [[0, float("nan")]]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                gaps(invalid)

    def test_refuses_paths_outside_root_and_same_size_hash_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            footage = base / "footage"
            footage.mkdir()
            outside = base / "outside.mp4"
            outside.write_bytes(b"outside")
            (footage / "different.mp4").symlink_to(outside)
            for name in (str(outside), "../outside.mp4", "different.mp4"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    check_source({"file": name}, footage)

            source = footage / "source.mp4"
            source.write_bytes(b"foo")
            before = source.stat()
            row = {"file": source.name, "size_bytes": before.st_size, "modified_ns": before.st_mtime_ns,
                   "sha256": "2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae"}
            self.assertEqual(check_source(row, footage)[0], source)
            os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
            self.assertEqual(check_source(row, footage)[0], source)
            without_hash = {key: value for key, value in row.items() if key != "sha256"}
            with self.assertRaisesRegex(ValueError, "source changed"):
                check_source(without_hash, footage)
            source.write_bytes(b"bar")
            os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
            with self.assertRaisesRegex(ValueError, "hash changed"):
                check_source(row, footage)
            source.write_bytes(b"longer")
            with self.assertRaisesRegex(ValueError, "source changed"):
                check_source(row, footage)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg needed")
class FolderDraftCommandTests(unittest.TestCase):
    def test_draft_renders_ordinary_media_and_reports_direction_and_staging(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            footage = root / "footage"
            footage.mkdir()
            source = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=128x72:r=24:d=2"]
            subprocess.run([*source, "-c:v", "mpeg4", footage / "a.avi"], check=True)
            subprocess.run([*source, "-f", "lavfi", "-i", "sine=frequency=340:duration=2",
                            "-c:v", "mpeg4", "-c:a", "pcm_s16le", footage / "b.mov"], check=True)
            (footage / "broken.mp4").write_bytes(b"broken")
            (footage / "native.insv").write_bytes(b"native 360 footage")
            evidence = root / "evidence"
            run_cli("inspect", footage, "--output", evidence, "--frames-per-clip", "0", "--hash", check=True)
            inventory = evidence / "inventory.json"
            first, second, *_ = json.loads(inventory.read_text())["sources"]
            transcripts = root / "transcripts"
            transcripts.mkdir()
            words = ["direction", "on", "push", "in", "back", "to", "filming", "direction", "on", "cut"]
            (transcripts / f"{second['clip']}.json").write_text(json.dumps({"words": [
                {"word": word, "start": index / 6, "end": (index + 0.6) / 6}
                for index, word in enumerate(words)
            ]}))
            (transcripts / "a.json").write_text("This filename is unrelated to the stable clip ID.")

            output = root / "plans" / "draft.json"
            command = ["draft", inventory, "--source", footage, "--transcripts", transcripts]
            result = run_cli(*command, "--output", output, check=True)
            plan = json.loads(output.read_text())
            self.assertEqual(plan["version"], 1)
            self.assertEqual([item["clip"] for item in plan["segments"]], [first["clip"], second["clip"]])
            self.assertEqual([item["end"] for item in plan["segments"]], [2, 2])
            first_plan, second_plan = [plan["clips"][row["clip"]] for row in (first, second)]
            self.assertEqual((output.parent / first_plan["file"]).resolve(), footage / "a.avi")
            self.assertEqual(first_plan["direction_notes"], [])
            self.assertEqual(len(second_plan["mute"]), 1)
            self.assertEqual(second_plan["mute"][0][0], 0)
            self.assertAlmostEqual(second_plan["mute"][0][1], 1.1)
            self.assertEqual([note["status"] for note in second_plan["direction_notes"]], ["closed", "unclosed"])
            self.assertEqual(plan["draft_review"]["warnings"], [
                {"clip": second["clip"], "code": "direction_unclosed", "start": 7 / 6}
            ])
            self.assertIn("unresolved direction note remains audible", result.stderr)
            self.assertEqual([item["status"] for item in plan["draft_review"]["excluded_sources"]],
                             ["unreadable", "needs_stitching"])

            reordered = output.with_name("reordered.json")
            run_cli(*command, "--output", reordered, "--clip", second["clip"], "--clip", first["clip"], check=True)
            self.assertEqual([item["clip"] for item in json.loads(reordered.read_text())["segments"]],
                             [second["clip"], first["clip"]])
            self.assertNotEqual(run_cli(*command, "--output", output).returncode, 0)

            render = root / "draft.mp4"
            run_cli("render", output, "--size", "128x72", "--fps", "24", "--output", render, check=True)
            self.assertGreater(render.stat().st_size, 0)
            original = footage / "a.avi"
            before = original.stat()
            with original.open("r+b") as stream:
                stream.seek(-1, os.SEEK_END)
                last_byte = stream.read(1)[0]
                stream.seek(-1, os.SEEK_END)
                stream.write(bytes([255 ^ last_byte]))
            os.utime(original, ns=(before.st_atime_ns, before.st_mtime_ns))
            target = root / "wrong.mp4"
            failed = run_cli("render", output, "--timeline", "--output", target)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("source_hash does not match", failed.stderr)
            self.assertFalse(target.exists())
            self.assertFalse(target.with_suffix(".timeline.json").exists())


    def test_imports_stitched_clip_into_mixed_folder_and_renders_with_stable_clip_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            footage = root / "footage"
            footage.mkdir()
            flat = footage / "a.mp4"
            panorama = footage / "b.mp4"
            for target, dimensions in ((flat, "160x90"), (panorama, "320x160")):
                subprocess.run([
                    "ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={dimensions}:r=24:d=2",
                    "-f", "lavfi", "-i", "sine=frequency=340:duration=2",
                    "-c:v", "mpeg4", "-c:a", "aac", target,
                ], check=True)
            evidence = root / "evidence"
            run_cli("inspect", footage, "--output", evidence, "--frames-per-clip", "0", check=True)
            inventory = evidence / "inventory.json"
            first, second = json.loads(inventory.read_text())["sources"]
            observations = root / "observations.json"
            observations.write_text(json.dumps({"version": 1, "windows": [
                {"start": 0, "end": 1, "targets": []}, {"start": 1, "end": 2, "targets": []},
            ]}))
            spherical_plan = root / "sphere.json"
            run_cli("auto-reframe", panorama, "--stitched", "--observations", observations,
                    "--size", "160x90", "--fps", "24", "--output", spherical_plan, check=True)
            draft = root / "draft.json"
            command = ["draft", inventory, "--source", footage, "--reframe", second["clip"], spherical_plan]
            run_cli(*command, "--output", draft, check=True)
            plan = json.loads(draft.read_text())
            self.assertEqual([segment["clip"] for segment in plan["segments"]],
                             [first["clip"], second["clip"], second["clip"]])
            self.assertIn("reframe", plan["segments"][1])
            self.assertEqual(plan["framing_analysis"]["fps"], 24)
            output = root / "render.mp4"
            render_result = run_cli("render", draft, "--timeline", "--output", output)
            self.assertEqual(render_result.returncode, 0, render_result.stderr or render_result.stdout)
            review = run_cli("verify-export", output, "--size", "160x90", "--fps", "24", "--duration", "4")
            self.assertEqual(review.returncode, 0, review.stderr or review.stdout)

            def mono_samples(path):
                return array("h", subprocess.check_output([
                    "ffmpeg", "-v", "error", "-i", path, "-map", "0:a:0", "-ac", "1",
                    "-ar", "48000", "-f", "s16le", "-",
                ]))

            original_audio, rendered_audio = mono_samples(panorama), mono_samples(output)
            original_slice = original_audio[46800:49200]
            rendered_slice = rendered_audio[142800:145200]
            norm = math.sqrt(sum(x * x for x in original_slice) * sum(y * y for y in rendered_slice))
            self.assertGreater(sum(x * y for x, y in zip(original_slice, rendered_slice)) / norm, .99)


            misassigned = run_cli("draft", inventory, "--source", footage, "--reframe", first["clip"],
                                  spherical_plan, "--output", root / "bad.json")
            self.assertNotEqual(misassigned.returncode, 0)
            self.assertFalse((root / "bad.json").exists())
            original = json.loads(spherical_plan.read_text())
            original["framing_analysis"]["source_identity"]["modified_ns"] -= 1
            spherical_plan.write_text(json.dumps(original))
            stale = run_cli(*command, "--output", root / "stale.json")
            self.assertIn("Source changed since automatic framing", stale.stderr)

            # A hashed panorama survives changed timestamp metadata and keeps its
            # content binding even when imported into an unhashed inventory.
            original["clips"]["clip-1"]["source_hash"] = hashlib.sha256(panorama.read_bytes()).hexdigest()
            spherical_plan.write_text(json.dumps(original))
            imported = root / "hashed.json"
            run_cli(*command, "--output", imported, check=True)
            self.assertEqual(json.loads(imported.read_text())["clips"][second["clip"]]["source_hash"],
                             original["clips"]["clip-1"]["source_hash"])
            transcripts = root / "partial"
            transcripts.mkdir()
            (transcripts / (second["clip"] + ".json")).write_text('{"words":[]}')
            private_note = {"start": 0.25, "end": 0.75, "status": "closed"}
            original["clips"]["clip-1"].update(direction_notes=[private_note], mute=[[0.25, 0.8]])
            spherical_plan.write_text(json.dumps(original))
            partial = root / "partial.json"
            run_cli(*command, "--transcripts", transcripts, "--output", partial, check=True)
            protected = json.loads(partial.read_text())["clips"][second["clip"]]
            self.assertEqual(protected["direction_notes"], [private_note])
            self.assertEqual(protected["mute"], [[0.25, 0.8]])

            words = [{"word": word, "start": start, "end": start + 0.1}
                     for word, start in (("begin", 1.1), ("instruction", 1.3), ("stop", 1.5))]
            (transcripts / (second["clip"] + ".json")).write_text(json.dumps({"words": words}))
            combined = root / "combined.json"
            run_cli(*command, "--transcripts", transcripts, "--opening", "begin", "--closing", "stop",
                    "--output", combined, check=True)
            combined_clip = json.loads(combined.read_text())["clips"][second["clip"]]
            self.assertEqual([n["start"] for n in combined_clip["direction_notes"]], [0.25, 1.1])
            self.assertEqual([bounds[0] for bounds in combined_clip["mute"]], [0.25, 1.1])

            first_cut = root / "first-cut-import"
            run_cli("first-cut", footage, "--framing-plan", panorama.name, spherical_plan,
                    "--output", first_cut, check=True)
            preview = json.loads((first_cut / "preview-plan.json").read_text())
            self.assertEqual(preview["delivery"], {"version": 1, "output_size": [160, 90], "fps": 24})
            self.assertEqual(preview["clips"][second["clip"]]["mute"], [[0, 2]])
            self.assertEqual(set(mono_samples(first_cut / "preview.mp4")), {0})
            (transcripts / (second["clip"] + ".json")).write_text(json.dumps({
                "words": [], "reviewed_audio_ranges": [[0.1, 1], [1.75, 2]],
            }))
            original["clips"]["clip-1"]["reviewed_audio_ranges"] = [[0, 1.9]]
            spherical_plan.write_text(json.dumps(original))
            limited = root / "limited"
            run_cli("first-cut", footage, "--framing-plan", panorama.name, spherical_plan,
                    "--transcripts", transcripts, "--output", limited, check=True)
            samples = mono_samples(limited / "preview.mp4")[96000:]
            for start, end in ((0.35, 0.65), (1.1, 1.65)):
                self.assertEqual(set(samples[round(start * 48000):round(end * 48000)]), {0})
            self.assertGreater(max(samples[43200:45600]), 100)
            report = json.loads((limited / "review.json").read_text())
            self.assertIn({"start": 1, "end": 1.75, "reason": "speech_not_reviewed"},
                          report["audio_withheld_in_preview"][second["clip"]])
            self.assertIn({"start": 1.9, "end": 2, "reason": "speech_not_reviewed"},
                          report["audio_withheld_in_preview"][second["clip"]])
            mismatch_size = run_cli("first-cut", footage, "--framing-plan", panorama.name, spherical_plan,
                                    "--fps", "30", "--output", root / "bad-fps")
            self.assertIn("same dimensions and frame rate", mismatch_size.stderr)

            original["clips"]["clip-1"]["source_hash"] = "0" * 64
            spherical_plan.write_text(json.dumps(original))
            mismatch = run_cli(*command, "--output", root / "mismatch.json")
            self.assertIn("Source changed since automatic framing", mismatch.stderr)


if __name__ == "__main__":
    unittest.main()

from array import array
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts.direction_audio_review import validate_direction_audio_review
from scripts.first_cut import withheld_in_segments
from scripts.revise_cut import apply_changes, protect_roll_audio, remaining_forward_overviews, request_changes


CLI = Path(__file__).resolve().parents[1] / "scripts" / "video_script_injection.py"


def run_cli(*arguments):
    return subprocess.run([sys.executable, "-B", CLI, *arguments], capture_output=True, text=True)


def stable_id(name):
    return "clip-" + hashlib.sha256(name.encode()).hexdigest()[:16]


class WithheldAudioReportTests(unittest.TestCase):
    def test_only_reports_selected_source_seconds_for_open_direction(self):
        note = {"start": 2, "end": 10, "reason": "unconfirmed_direction_boundary"}
        segments = [{"clip": "A", "start": start, "end": end}
                    for start, end in [(6, 8), (0, 3), (6, 8), (8, 9)]]
        report = withheld_in_segments({"A": [note], "B": [note]}, segments)
        self.assertEqual(report, {"A": [{**note, "end": 3},
                                        {**note, "start": 6, "end": 9}]})
        self.assertEqual(note["end"], 10)


class RollCutTests(unittest.TestCase):
    def setUp(self):
        self.base = {"segments": [{"clip": "A", "start": 1, "end": 3},
                                  {"clip": "B", "start": 4, "end": 7}]}
        self.rows = {"A": {"duration_seconds": 4}, "B": {"duration_seconds": 8}}
        self.change = {"version": 1, "request": "Move the switch", "segments": [{"from": 0}, {"from": 1}]}

    def roll(self, delta, edge=0):
        return apply_changes(self.base, {**self.change, "roll_cut": {"after_segment": edge, "seconds": delta}},
                             self.rows)

    def test_frame_offset_at_60_fps(self):
        self.base["delivery"] = {"fps": 60}
        def apply(offset):
            return apply_changes(self.base, {**self.change, "roll_cut": {"after_segment": 0, **offset}}, self.rows)
        self.assertEqual(apply({"frames": -1}), self.roll(-1 / 60))
        self.assertAlmostEqual(apply({"frames": -1})["segments"][1]["start"], 4 - 1 / 60)
        for offset in ({"frames": 0}, {"frames": True}, {"frames": 0.5}, {"seconds": -1, "frames": -60}):
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                apply(offset)

    def test_later_keeps_source_offset_and_moves_audio_join(self):
        self.base["audio_joins"] = [{"after_segment": 0, "fade": .2}]
        self.change["segments"][0]["gain_db_delta"] = -2
        result = self.roll(1)
        self.assertEqual([(s["start"], s["end"]) for s in result["segments"]], [(1, 4), (5, 7)])
        self.assertEqual(result["audio_joins"], self.base["audio_joins"])

    def test_roll_moves_dissolve_unless_explicitly_replaced(self):
        self.base["picture_joins"] = [{"after_segment": 0, "duration": .2, "type": "dissolve"}]
        self.assertEqual(self.roll(.5)["picture_joins"], self.base["picture_joins"])
        self.change["picture_joins"] = []
        self.assertEqual(self.roll(.5)["picture_joins"], [])

    def test_invalid_edges_offsets_inventory_and_animation(self):
        for edge, delta in ((1, 1), (-1, 1), (True, 1), (0, 0), (0, 1.2), (0, -2),
                            (0, True), (0, float("nan")), (0, float("inf")), (0, .0123)):
            with self.subTest(edge=edge, delta=delta), self.assertRaises(ValueError):
                self.roll(delta, edge)
        self.base["segments"][1]["start"] = .25
        with self.assertRaisesRegex(ValueError, "source inventory"):
            self.roll(-.5)
        self.base["segments"][0]["effects"] = [{"type": "push_in"}]
        with self.assertRaisesRegex(ValueError, "animated crop"):
            self.roll(.5)

    def test_another_parent_shot_and_reviewed_approval(self):
        parent = {"segments": [{"clip": "A", "start": 0, "end": .5},
                               {"clip": "A", "start": 1, "end": 2}]}
        clip = {"mute": [[.4, .8]], "direction_review": {"approved": [[2, 2.2]]}}
        preview = {"segments": [{"clip": "A", "start": 0, "end": 3}], "clips": {"A": clip}}
        review = {"audio_withheld_in_preview": {}, "direction_audio_checked": True}
        report = protect_roll_audio(parent, preview, review, {"A": {"audio": True}})
        self.assertEqual(clip["mute"], [[.4, .8], [.8, 1], [2.2, 3]])
        self.assertEqual([r["reason"] for r in report["A"]],
                         ["parent_preview_mute", "new_source_audio_not_reviewed", "new_source_audio_not_reviewed"])

    def test_checked_cut_revalidates_new_audio(self):
        parent = {"segments": [{"clip": "A", "start": 1, "end": 2}]}
        for approval_end in (2, 3):
            with self.subTest(approval_end=approval_end):
                clip = {"mute": [], "direction_review": {"approved": [[1, approval_end]]}}
                preview = {"segments": [{"clip": "A", "start": 1, "end": 3}], "clips": {"A": clip}}
                protect_roll_audio(parent, preview, {"audio_withheld_in_preview": {}, "direction_audio_checked": True},
                                   {"A": {"audio": True}})
                if approval_end == 3:
                    validate_direction_audio_review(preview, {"A": 3}, {"A": True})
                else:
                    with self.assertRaisesRegex(ValueError, "needs a full ambience replacement"):
                        validate_direction_audio_review(preview, {"A": 3}, {"A": True})


class SoundRevisionTests(unittest.TestCase):
    def test_adjust_source_replacement_once_across_reused_shots(self):
        repair = {"start": 1, "end": 2, "donor_start": 3, "donor_gain_db": -1}
        base = {"clips": {"A": {"ambience": [repair]}},
                "segments": [{"clip": "A", "start": 0, "end": 4}] * 2}
        change = {"from": 1, "source_seconds": 1.25, "gain_db_delta": -6}
        changes = {"version": 1, "request": "Lower just the room tone",
                   "segments": [{"from": 0}], "room_tone_gains": [change]}
        revised = apply_changes(base, changes)
        self.assertEqual(revised["clips"]["A"]["ambience"], [{**repair, "donor_gain_db": -7}])
        self.assertEqual(repair["donor_gain_db"], -1)
        for bad in ([change, {**change, "from": 0}], [{**change, "source_seconds": 2}],
                    [{**change, "gain_db_delta": 15}]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                apply_changes(base, {**changes, "room_tone_gains": bad})
        with self.assertRaises(ValueError):
            apply_changes(base, {**changes, "segments": [{"from": 0, "start": 2}]})

    def test_relative_gain_preserves_other_sound_controls(self):
        original = {"clip": "A", "start": 0, "end": 4, "audio": {"gain_db": -2, "highpass_hz": 80}}
        base = {"segments": [original]}
        changes = {"version": 1, "request": "Three decibels quieter",
                   "segments": [{"from": 0, "gain_db_delta": -3}]}
        revised = apply_changes(base, changes)["segments"][0]
        self.assertEqual(revised["audio"], {"gain_db": -5, "highpass_hz": 80})
        self.assertEqual(original["audio"]["gain_db"], -2)
        for invalid in (True, float("nan"), 0, -29, 15):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                apply_changes(base, {**changes, "segments": [{"from": 0, "gain_db_delta": invalid}]})


class LensRevisionTests(unittest.TestCase):
    def test_overview_report_follows_each_occurrence_of_a_panorama(self):
        neutral = {"clip": "A", "start": 0, "end": 1, "reframe": {"yaw": 0},
                   "framing_diagnostics": {"layout": "overview"}}
        layout = {"kind": "stacked", "views": [{"yaw": 10}, {"yaw": -10}]}
        changes = {"version": 1, "request": "Stack both views", "segments": [
            {"from": 0, "spherical_layout": layout}, {"from": 0}]}
        shots = apply_changes({"segments": [neutral]}, changes)["segments"]
        self.assertEqual(remaining_forward_overviews(shots, ["A"]), ["A"])
        self.assertEqual(remaining_forward_overviews(shots[:1], ["A"]), [])

    def test_trim_after_camera_move_preserves_inherited_final_pose(self):
        view = {"projection": "equirectangular", "yaw": 20, "hfov": 85,
                "keyframes": [{"time": .2, "pitch": 8}, {"time": .51, "yaw": 24}]}
        base = {"segments": [{"clip": "A", "start": 3, "end": 5, "reframe": view}],
                "delivery": {"fps": 24}}
        changes = {"version": 1, "request": "Keep the settled camera", "segments": [
            {"from": 0, "start": 3 + 13 / 24, "hfov_delta": -5}]}
        shot = apply_changes(base, changes)["segments"][0]
        self.assertEqual(shot["reframe"], {"projection": "equirectangular", "yaw": 24,
                                           "pitch": 8, "hfov": 80})
        changes["segments"][0]["start"] = 3.5
        with self.assertRaisesRegex(ValueError, "moving view"):
            apply_changes(base, changes)

    def test_replace_single_view_with_simultaneous_split(self):
        shot = {"clip": "A", "start": 2, "end": 4, "reframe": {"yaw": 20}}
        layout = {"kind": "split", "views": [{"yaw": 10}, {"pitch": -20}]}
        changes = {"version": 1, "request": "Show face and hands",
                   "segments": [{"from": 0, "spherical_layout": layout}]}
        revised = apply_changes({"segments": [shot]}, changes)["segments"][0]
        self.assertNotIn("reframe", revised)
        self.assertEqual(revised["spherical_layout"]["views"],
                         [{**view, "projection": "equirectangular"} for view in layout["views"]])
        self.assertEqual((revised["start"], revised["end"]), (2, 4))
        with self.assertRaises(ValueError):
            apply_changes({"segments": [{"clip": "A", "start": 2, "end": 4}]}, changes)
        with self.assertRaises(ValueError):
            apply_changes({"segments": [shot]}, {**changes, "segments": [
                {**changes["segments"][0], "reframe": {"yaw": 1}}]})

    def test_relative_change_keeps_split_and_animated_camera(self):
        view = {"projection": "equirectangular", "yaw": -130, "keyframes": [
            {"time": .2, "yaw": -125}, {"time": .4, "hfov": 80}]}
        layout = {"kind": "split", "views": [view, {**view, "hfov": 100}]}
        shot = {"clip": "A", "start": 2, "end": 4, "spherical_layout": layout}
        base = {"segments": [shot]}
        changes = {"version": 1, "request": "Ten degrees tighter",
                   "segments": [{"from": 0, "hfov_delta": -10}]}
        revised = apply_changes(base, changes)["segments"][0]["spherical_layout"]
        self.assertEqual(revised["kind"], "split")
        self.assertEqual([v["hfov"] for v in revised["views"]], [80, 90])
        for camera in revised["views"]:
            self.assertEqual(camera["yaw"], -130)
            self.assertEqual(camera["keyframes"], [{"time": .2, "yaw": -125},
                                                    {"time": .4, "hfov": 70}])
        self.assertEqual(view["keyframes"][-1]["hfov"], 80)
        tail = apply_changes(base, {**changes, "segments": [{"from": 0, "hfov_delta": -10, "start": 3}]})
        for camera in tail["segments"][0]["spherical_layout"]["views"]:
            self.assertEqual(camera, {"projection": "equirectangular", "yaw": -125, "hfov": 70})
        for adjustment in ({"hfov_delta": -73}, {"hfov_delta": True}, {"hfov_delta": 0},
                           {"hfov_delta": -10, "reframe": {}}, {"hfov_delta": -10, "start": 2.1}):
            with self.subTest(adjustment=adjustment), self.assertRaises(ValueError):
                apply_changes(base, {**changes, "segments": [{"from": 0, **adjustment}]})


class RevisionTransitionTests(unittest.TestCase):
    def test_existing_transition_follows_only_the_original_source_edges(self):
        shots = [{"clip": str(i), "start": 2, "end": 5} for i in range(3)]
        for field, transition in (("audio_joins", {"fade": .08}),
                                  ("picture_joins", {"type": "dissolve", "duration": .5})):
            with self.subTest(field=field):
                base = {"segments": shots, field: [{"after_segment": 1, **transition}]}
                changes = {"version": 1, "request": "Move the first shot to the end.",
                           "segments": [{"from": 1, "start": 3}, {"from": 2, "end": 4}, {"from": 0}]}
                result = apply_changes(base, changes)
                self.assertEqual(result[field], [{"after_segment": 0, **transition}])
                self.assertEqual(apply_changes(base, {**changes, field: []})[field], [])
                changes["segments"][1]["start"] = 3
                self.assertNotIn(field, apply_changes(base, changes))


class NaturalRevisionTests(unittest.TestCase):
    def test_repairs_a_removed_adjustment_target_only_once(self):
        plan = {"segments": [{"clip": "one", "start": i, "end": i + 1} for i in range(3)]}
        timeline = {"segments": [{"start_seconds": i, "end_seconds": i + 1} for i in range(3)]}
        rows = {"one": {"file": "scene.mp4"}}
        def reply(adjustments):
            return {"done": True, "message": {"role": "assistant", "content": json.dumps(
                {"status": "ready", "order": [1, 2], "adjustments": adjustments})}}
        invalid = reply([{"from": 0, "head_trim_seconds": .2}])
        for repaired in (True, False):
            with (self.subTest(repaired=repaired),
                  patch("scripts.revise_cut.local_model", return_value={"name": "local:small"}),
                  patch("scripts.revise_cut.ollama", side_effect=[invalid, reply([]) if repaired else invalid]) as route):
                args = (11434, "local:small", "Remove the first segment.", plan, timeline, rows)
                if repaired:
                    changes, _ = request_changes(*args)
                    self.assertEqual(changes["segments"], [{"from": 1}, {"from": 2}])
                else:
                    with self.assertRaisesRegex(ValueError, "conflicting adjustment targets"):
                        request_changes(*args)
                self.assertEqual(route.call_count, 2)

    def test_invalid_trim_can_be_repaired_as_a_lens_only_edit(self):
        plan = {"segments": [{"clip": "one", "start": 2, "end": 3,
                              "reframe": {"yaw": -130, "hfov": 100}}]}
        timeline = {"segments": [{"start_seconds": 0, "end_seconds": 1}]}
        responses = [{"status": "ready", "order": [0], "adjustments": [edit]} for edit in
                     ({"from": 0, "source_in": 0}, {"from": 0, "hfov_delta": -20})]
        with (patch("scripts.revise_cut.local_model", return_value={"name": "local:small"}),
              patch("scripts.revise_cut.revision_response", side_effect=responses) as route):
            result, _ = request_changes(11434, "local:small", "Twenty degrees tighter.",
                                        plan, timeline, {"one": {"file": "interview.mp4"}})
        self.assertEqual(route.call_count, 2)
        self.assertEqual(result["segments"], [{"from": 0, "hfov_delta": -20}])

    def test_sends_only_bounded_picture_metadata_and_preserves_creator_request(self):
        plan = {"segments": [{"clip": "one", "start": 10, "end": 14},
                             {"clip": "two", "start": 0, "end": 5,
                              "editorial": {"reason": "The clock tower fills the frame."}}],
                "clips": {"one": {"file": "/private/source.mp4", "direction_notes": ["private words"]}}}
        timeline = {"segments": [{"start_seconds": 0, "end_seconds": 4},
                                 {"start_seconds": 4, "end_seconds": 9}]}
        rows = {"one": {"file": "intro.mp4"}, "two": {"file": "bench.mp4"}}
        model = {"name": "local:small", "digest": "a" * 64}
        content = json.dumps({"status": "ready", "order": [1, 0],
                              "adjustments": [{"from": 0, "head_trim_seconds": 1}]})
        result = {"done": True, "done_reason": "stop",
                  "message": {"role": "assistant", "content": content}}
        with (patch("scripts.revise_cut.local_model", return_value=model),
              patch("scripts.revise_cut.ollama", return_value=result) as route):
            changes, selected = request_changes(11434, "local:small", "Start mit der Werkbank, vom Intro vorne eine Sekunde kürzen.",
                                                plan, timeline, rows)
        self.assertEqual(changes["segments"], [{"from": 1}, {"from": 0, "start": 11}])
        self.assertEqual(changes["request"], "Start mit der Werkbank, vom Intro vorne eine Sekunde kürzen.")
        self.assertEqual(selected, model)
        request = route.call_args.args[2]
        self.assertEqual(request["model"], "local:small:local")
        scenes = json.loads(request["messages"][1]["content"])["segments"]
        self.assertEqual(scenes[1]["editorial_reason"], "The clock tower fills the frame.")
        self.assertIsNone(scenes[0]["editorial_reason"])
        self.assertNotIn("/private/", str(request))
        self.assertNotIn("private words", str(request))
        self.assertNotIn("images", request["messages"][1])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg needed")
class FirstCutTests(unittest.TestCase):
    def test_revision_inserts_omitted_inventory_picture_and_withholds_new_audio(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            footage = root / "footage"
            transcripts = root / "transcripts"
            footage.mkdir()
            transcripts.mkdir()
            kept, alternate = "kept.mp4", "outtake.mp4"
            alternate_id = stable_id(alternate)
            for filename, colour in ((kept, "black"), (alternate, "white")):
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                                f"color={colour}:s=160x90:r=24:d=2", "-f", "lavfi", "-i",
                                "sine=frequency=440:duration=2", "-c:v", "libx264", "-c:a", "aac",
                                footage / filename], check=True)
                words = []
                if filename == alternate:
                    words = [{"word": "Regiepause", "start": .75, "end": .85},
                             {"word": "Werkzeug", "start": .9, "end": 1.1},
                             {"word": "Weiterfilmen", "start": 1.15, "end": 1.25}]
                (transcripts / f"{stable_id(filename)}.json").write_text(json.dumps({"words": words}))
            first = root / "first"
            selection = root / "selection.json"
            selection.write_text(json.dumps({"version": 1, "summary": "Use the full opening.",
                "choices": [{"file": kept, "start": 0, "end": 1, "reason": "Complete introduction"}],
                "unused_takes": [{"file": alternate, "reason": "False start"}]}))
            result = run_cli("first-cut", footage, "--transcripts", transcripts, "--hash",
                             "--opening", "Regiepause", "--closing", "Weiterfilmen",
                             "--size", "160x90", "--fps", "24", "--editorial-plan", selection, "--output", first)
            self.assertEqual(result.returncode, 0, result.stderr)
            received = root / "received cut"
            received.mkdir()
            first = first.rename(received / first.name)
            footage = footage.rename(received / footage.name)
            verified_movie = json.loads((first / "export-check.json").read_text())["source"]
            self.assertEqual(verified_movie, "preview.mp4")
            self.assertTrue((first / verified_movie).is_file())
            source_hash = hashlib.sha256((footage / alternate).read_bytes()).hexdigest()
            sidecar = json.loads((first / "evidence/omitted-source-plans.json").read_text())
            note = {"start": .75, "end": 1.25, "status": "closed", "text": "Werkzeug"}
            self.assertEqual(sidecar[alternate_id], {"source_hash": source_hash, "direction_notes": [note],
                                                     "mute": [[.75, 1.25]]})
            insert = {"inventory_clip": alternate_id, "source_hash": source_hash, "start": .5, "end": 1.5}
            change = root / "change.json"
            child = root / "child"

            def render(entry):
                change.write_text(json.dumps({"version": 1, "request": "Add the outtake after the opening.",
                                              "segments": [{"from": 0}, entry]}))
                return run_cli("revise-cut", first, "--changes", change, "--output", child)

            for invalid in ({"source_hash": "0" * 64}, {"end": 2.5}, {"start": 1.5},
                            {"inventory_clip": "absent"}, {"from": 0}):
                with self.subTest(invalid=invalid):
                    self.assertNotEqual(render({**insert, **invalid}).returncode, 0)
                    self.assertFalse(child.exists())

            # Preserve the name and size while replacing one byte in the catalogued original.
            alternate_path = footage / alternate
            original = alternate_path.read_bytes()
            alternate_path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
            self.assertNotEqual(render(insert).returncode, 0)
            self.assertFalse(child.exists())
            alternate_path.write_bytes(original)

            result = render(insert)
            self.assertEqual(result.returncode, 0, result.stderr)
            review = json.loads((child / "review.json").read_text())
            self.assertEqual((child / review["parent"]).resolve(), first)
            self.assertEqual(review["parent_fingerprints"]["parent_preview_sha256"],
                             hashlib.sha256((first / "preview-plan.json").read_bytes()).hexdigest())
            withheld = review["audio_withheld_in_preview"][alternate_id]
            self.assertEqual(sorted((span["start"], span["end"]) for span in withheld),
                             [(.5, .75), (.75, 1.25), (1.25, 1.5)])
            for name in ("edit.json", "preview-plan.json"):
                plan = json.loads((child / name).read_text())
                clip = plan["clips"][alternate_id]
                self.assertEqual(clip["direction_notes"], [note])
                self.assertIn([.75, 1.25], clip["mute"])
            self.assertEqual(json.loads((child / "export-check.json").read_text())["status"], "passed")
            timeline = json.loads((child / "preview.timeline.json").read_text())
            self.assertEqual(timeline["frame_count"], 48)
            self.assertEqual(timeline["segments"][1]["source_range"], [.5, 1.5])
            movie = child / review["preview"]
            pixels = subprocess.check_output(["ffmpeg", "-v", "error", "-i", movie, "-an", "-vf", "scale=1:1",
                                              "-pix_fmt", "gray", "-f", "rawvideo", "-"])
            self.assertEqual(len(pixels), 48)
            self.assertLess(max(pixels[:24]), 10)
            self.assertGreater(min(pixels[24:]), 245)
            samples = array("h", subprocess.check_output(["ffmpeg", "-v", "error", "-i", movie,
                            "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"]))
            self.assertGreater(max(abs(s) for s in samples[800:7200]), 1000)
            self.assertLess(max(abs(s) for s in samples[8800:15200]), 20)

    def test_builds_mixed_verified_preview_and_keeps_private_audio_out(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            footage, transcripts = root / "footage", root / "transcripts"
            footage.mkdir()
            transcripts.mkdir()
            names = ("01-known.mp4", "02-unknown.mp4", "03-panorama.mp4")
            ids = [stable_id(name) for name in names]
            for name in names:
                size = "320x160" if name.endswith("panorama.mp4") else "160x90"
                subprocess.run([
                    "ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=25:d=2.12",
                    "-f", "lavfi", "-i", "sine=frequency=340:duration=2.12",
                    "-c:v", "libx264", "-c:a", "aac", footage / name,
                ], check=True)
            direction = ("direction", "on", "keep", "the", "detail", "back", "to", "filming")
            words = [{"word": word, "start": .4 + i * .1, "end": .45 + i * .1}
                     for i, word in enumerate(direction)]
            for clip, data in zip((ids[0], ids[2]), (words, [])):
                (transcripts / f"{clip}.json").write_text(json.dumps({"words": data}))
            workspace = root / "review"
            command = ("first-cut", footage, "--transcripts", transcripts, "--stitched", names[2],
                       "--size", "160x90", "--fps", "24", "--output", workspace)
            result = run_cli(*command)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            review = json.loads((workspace / "review.json").read_text())
            plan = json.loads((workspace / "edit.json").read_text())
            preview = json.loads((workspace / "preview-plan.json").read_text())
            timeline = json.loads((workspace / "preview.timeline.json").read_text())
            technical = json.loads((workspace / "export-check.json").read_text())
            self.assertEqual(review["status"], "preview_ready")
            self.assertEqual(review["default_forward_overviews"], [ids[2]])
            self.assertEqual([seg["clip"] for seg in plan["segments"]], ids)
            self.assertTrue(plan["segments"][-1]["reframe"])
            self.assertEqual(plan["clips"][ids[1]]["mute"], [])
            self.assertEqual(preview["clips"][ids[1]]["mute"], [[0, 2.12]])
            self.assertEqual(review["audio_withheld_in_preview"][ids[1]][0]["reason"], "speech_not_reviewed")
            self.assertEqual(review["audio_withheld_in_preview"][ids[0]][0]["reason"], "direction_cue")
            self.assertEqual(technical["status"], "passed")
            self.assertEqual(technical["measurements"]["fps"], 24)
            self.assertEqual(timeline["frame_count"], 153)
            self.assertTrue((workspace / "preview.mp4").is_file())

            def mono_samples(path):
                return array("h", subprocess.check_output([
                    "ffmpeg", "-v", "error", "-i", path, "-map", "0:a:0", "-ac", "1",
                    "-ar", "8000", "-f", "s16le", "-",
                ]))

            def peak(samples, start, end):
                return max(abs(value) for value in samples[round(start * 8000):round(end * 8000)])

            original_samples = mono_samples(workspace / "preview.mp4")
            self.assertGreater(peak(original_samples, .1, .3), 1000)
            self.assertLess(peak(original_samples, .6, .9), 20)
            self.assertLess(peak(original_samples, 2.4, 3.8), 20)
            self.assertGreater(peak(original_samples, 4.5, 5), 1000)
            change = root / "change.json"
            change.write_text(json.dumps({
                "version": 1, "request": "Start with the panorama, then use the end of the first clip.",
                "interpretation": "Use the selected panorama opening.",
                "segments": [{"from": 2, "reframe": {"yaw": 40, "hfov": 70}},
                             {"from": 0, "start": .5, "end": 1.5}],
            }))
            version = workspace / "revisions" / "02"
            result = run_cli("revise-cut", workspace, "--changes", change, "--output", version)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            self.assertEqual(json.loads((version / "review.json").read_text())["default_forward_overviews"], [])
            context = run_cli("revision-context", workspace)
            self.assertEqual(context.returncode, 0, context.stderr)
            handoff = json.loads(context.stdout)
            self.assertEqual(handoff["parent_preview_sha256"],
                             hashlib.sha256((workspace / "preview-plan.json").read_bytes()).hexdigest())
            binding = handoff["parent_timeline_sha256"]
            self.assertEqual(binding, hashlib.sha256((workspace / review["timeline"]).read_bytes()).hexdigest())
            stored = json.loads((version / "review.json").read_text())["parent_fingerprints"]
            self.assertEqual(stored, {key: handoff[key] for key in ("parent_timeline_sha256", "parent_preview_sha256")})
            stale_changes = root / "stale.json"
            stale_changes.write_text(json.dumps({**json.loads(change.read_text()), "parent_timeline_sha256": binding}))
            stale_output = root / "wrong-parent"
            rejected = run_cli("revise-cut", version, "--changes", stale_changes, "--output", stale_output)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("different parent timeline", rejected.stderr)
            self.assertFalse(stale_output.exists())
            screened = run_cli("revision-context", workspace, "--include-film-hash")
            self.assertEqual(screened.returncode, 0, screened.stderr)
            movie_hash = hashlib.sha256((workspace / review["preview"]).read_bytes()).hexdigest()
            self.assertEqual(json.loads(screened.stdout)["parent_film_sha256"], movie_hash)
            stale_changes.write_text(json.dumps({**json.loads(change.read_text()),
                                                "parent_film_sha256": movie_hash}))
            rejected = run_cli("revise-cut", version, "--changes", stale_changes, "--output", stale_output)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("different parent film", rejected.stderr)
            self.assertFalse(stale_output.exists())
            revision = json.loads((version / "edit.json").read_text())
            self.assertEqual([seg["clip"] for seg in revision["segments"]], [ids[2], ids[0]])
            self.assertEqual(revision["segments"][0]["reframe"]["yaw"], 40)
            self.assertEqual((version / revision["clips"][ids[0]]["file"]).resolve(), footage / names[0])
            self.assertEqual(json.loads((workspace / "edit.json").read_text()), plan)
            revised_report = json.loads((version / "review.json").read_text())
            selections = json.loads((version / revised_report["editorial_review"]).read_text())
            self.assertEqual(selections["summary"], revised_report["editorial_summary"])
            self.assertEqual(selections["interpretation"], "Use the selected panorama opening.")
            self.assertNotIn("creator_revision", json.loads(run_cli("revision-context", version).stdout))
            prior = json.loads(run_cli("revision-context", version, "--include-request").stdout)
            self.assertEqual(prior["creator_revision"], {"request": revised_report["request"],
                                                        "interpretation": selections["interpretation"]})
            self.assertNotIn("creator_revision", json.loads(run_cli("revision-context", workspace,
                                                                    "--include-request").stdout))
            self.assertEqual([(shot["file"], shot["start"], shot["end"])
                              for shot in selections["selected"]],
                             [(names[2], 0, 2.12), (names[0], .5, 1.5)])
            revised_samples = mono_samples(version / "preview.mp4")
            self.assertLess(peak(revised_samples, 2.3, 2.6), 20)
            self.assertGreater(peak(revised_samples, 2.91, 3), 1000)
            self.assertEqual(json.loads((version / "export-check.json").read_text())["status"], "passed")

            # The panorama ends half a second earlier. Source A begins half a second earlier,
            # including both a previously hidden direction cue and newly exposed original sound.
            rolled = root / "rolled"
            roll = {"version": 1, "request": "Switch half a second earlier",
                    "segments": [{"from": 0}, {"from": 1}], "roll_cut": {"after_segment": 0, "seconds": -.5}}
            change.write_text(json.dumps(roll))
            result = run_cli("revise-cut", version, "--changes", change, "--output", rolled)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            self.assertEqual(json.loads((rolled / "changes.json").read_text()), roll)
            mapping = json.loads((rolled / "preview.timeline.json").read_text())
            previous = json.loads((version / "preview.timeline.json").read_text())
            self.assertEqual(mapping["frame_count"], previous["frame_count"])
            self.assertEqual(mapping["segments"][1]["start_frame"], previous["segments"][1]["start_frame"] - 12)
            self.assertEqual([s["source_range"] for s in mapping["segments"]], [[0, 1.62], [0, 1.5]])
            muted = json.loads((rolled / "review.json").read_text())["audio_withheld_in_preview"][ids[0]]
            self.assertIn({"reason": "new_source_audio_not_reviewed", "start": 0, "end": .4}, muted)
            self.assertIn({"reason": "parent_preview_mute", "start": .4, "end": .5}, muted)
            editable_mutes = json.loads((rolled / "edit.json").read_bytes())["clips"][ids[0]]["mute"]
            self.assertIn([0, .4], editable_mutes)
            direct = root / "rolled-edit.mp4"
            rendered = run_cli("render", rolled / "edit.json", "--output", direct)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            self.assertLess(peak(mono_samples(direct), 1.74, 1.95), 20)
            samples = mono_samples(rolled / "preview.mp4")
            self.assertLess(peak(samples, 1.74, 2.4), 20)
            self.assertGreater(peak(samples, 2.95, 3.08), 1000)

            # A one-frame opener followed by a longer piece must keep a regular decode clock.
            short = root / "one-frame-opener"
            change.write_text(json.dumps({"version": 1, "request": "Keep one opening frame",
                                          "segments": [{"from": 0, "end": 1 / 24}, {"from": 1}]}))
            result = run_cli("revise-cut", version, "--changes", change, "--output", short)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            one_frame = json.loads((short / "preview.timeline.json").read_text())
            self.assertEqual(one_frame["segments"][1]["start_frame"], 1)
            rate = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                            "-show_entries", "stream=avg_frame_rate", "-of", "csv=p=0",
                                            short / "preview.mp4"], text=True)
            self.assertEqual(rate.strip(), "24/1")

            # An audio-only request with no recognized words must stop before model selection.
            voice = root / "feedback.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc",
                            "-t", "0.1", voice], check=True)
            provider = root / "empty_provider.py"
            provider.write_text("import sys\nfrom pathlib import Path\n"
                                "d = Path(sys.argv[sys.argv.index('--edit-dir')+1]) / 'transcripts'\n"
                                "d.mkdir()\n(d / 'feedback.json').write_text('{\"words\": []}')\n")
            silent = root / "silent-revision"
            with patch.dict(os.environ, {"HOME": str(root)}):
                failed = run_cli("revise-cut", workspace, "--request-audio", voice,
                                 "--local-model", "unused", "--transcribe-provider", provider, "--output", silent)
            self.assertIn("No words were recognized", failed.stderr)
            self.assertFalse(silent.exists())

            change.write_text(json.dumps({"version": 1, "request": "Extend the clip.",
                                          "segments": [{"from": 0, "start": 0, "end": 10}]}))
            invalid = workspace / "invalid"
            bad = run_cli("revise-cut", workspace, "--changes", change, "--output", invalid)
            self.assertIn("must stay inside the selected source segment", bad.stderr)
            self.assertFalse(invalid.exists())

            change.write_text(json.dumps({"version": 1, "request": "Use the last second.",
                                          "segments": [{"from": 0, "start": 1.12}]}))
            with (footage / names[0]).open("ab") as original:
                original.write(b"changed")
            stale = workspace / "stale"
            result = run_cli("revise-cut", workspace, "--changes", change, "--output", stale)
            self.assertIn("Inventory source changed", result.stderr)
            self.assertFalse(stale.exists())
            duplicate = run_cli(*command)
            self.assertNotEqual(duplicate.returncode, 0)
            self.assertEqual(json.loads((workspace / "review.json").read_text()), review)

    def test_preview_withholds_audio_when_transcript_misses_expected_cue(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            footage, transcripts = root / "footage", root / "transcripts"
            footage.mkdir()
            transcripts.mkdir()
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=24:d=1",
                            "-f", "lavfi", "-i", "sine=frequency=340:duration=1",
                            "-c:v", "libx264", "-c:a", "aac", footage / "scene.mp4"], check=True)
            clip_id = stable_id("scene.mp4")
            (transcripts / f"{clip_id}.json").write_text(json.dumps({
                "words": [{"word": "Hier", "start": .1, "end": .4}]}))
            out = root / "first"
            result = run_cli("first-cut", footage, "--size", "160x90", "--transcripts", transcripts,
                             "--expect-direction", "scene.mp4", "--output", out)
            self.assertEqual(result.returncode, 0, result.stderr)
            edit = json.loads((out / "edit.json").read_text())
            self.assertIn({"clip": clip_id, "code": "expected_direction_not_found"},
                          edit["draft_review"]["warnings"])
            report = json.loads((out / "review.json").read_text())
            self.assertEqual(report["audio_withheld_in_preview"][clip_id],
                             [{"start": 0, "end": 1, "reason": "expected_direction_not_found"}])
            samples = subprocess.check_output(["ffmpeg", "-v", "error", "-i", out / "preview.mp4",
                                               "-vn", "-f", "s16le", "-"])
            self.assertTrue(samples)
            self.assertFalse(any(samples))

            words = [{"word": word, "start": i / 10, "end": (i + 1) / 10}
                     for i, word in enumerate("direction on zoom back to filming".split())]
            (transcripts / f"{clip_id}.json").write_text(json.dumps({"words": words}))
            partial = root / "partial"
            result = run_cli("first-cut", footage, "--size", "160x90", "--transcripts", transcripts,
                             "--expect-direction-count", "scene.mp4", "2", "--output", partial)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads((partial / "review.json").read_text())
            self.assertIn({"clip": clip_id, "code": "expected_direction_not_found",
                           "minimum_expected": 2, "found": 1}, report["warnings"])
            samples = subprocess.check_output(["ffmpeg", "-v", "error", "-i", partial / "preview.mp4",
                                               "-vn", "-f", "s16le", "-"])
            self.assertTrue(samples)
            self.assertFalse(any(samples))

    def test_space_preflight_leaves_no_partial_workspace(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            footage = root / "footage"
            footage.mkdir()
            output = root / "new" / "workspace"
            for command in (("first-cut", footage),
                            ("revise-cut", root, "--changes", root / "changes.json")):
                with self.subTest(command=command[0]):
                    result = run_cli(*command, "--output", output, "--reserve-mib", str(2**60))
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("protect disk space", result.stderr)
                    self.assertFalse(output.parent.exists())

    def test_does_not_create_workspace_inside_footage(self):
        with tempfile.TemporaryDirectory() as work:
            footage = Path(work)
            result = run_cli("first-cut", footage, "--output", footage / "output")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("beside the footage folder", result.stderr)
            self.assertFalse((footage / "output").exists())

"""Provider-neutral handoff must render without a model service."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from scripts.agent_edit import apply_agent_plan
from scripts.revise_cut import revision_context


CLI = Path(__file__).resolve().parents[1] / "scripts" / "video_script_injection.py"


class AgentPlanTests(unittest.TestCase):
    def test_unused_take_is_identified_in_audit_and_excluded_from_edit(self):
        edit = {"clips": {"a": {}, "b": {}}, "segments": [
            {"clip": clip, "start": 0, "end": 2} for clip in ("a", "b")]}
        rows = {"a": {"file": "good.mp4"}, "b": {"file": "restart.mp4", "sha256": "a" * 64}}
        choice = {"file": "good.mp4", "start": 0, "end": 2, "reason": "Complete sentence"}
        entry = {"file": "restart.mp4", "reason": "False start"}
        plan = {"version": 1, "summary": "Intro", "choices": [choice], "unused_takes": [entry]}
        cut, report = apply_agent_plan(edit, rows, plan, 24)
        self.assertEqual(set(cut["clips"]), {"a"})
        self.assertEqual(report["unused_takes"], [{**entry, "clip": "b", "source_hash": "a" * 64}])
        for invalid in ([entry, entry], [{**entry, "file": "good.mp4"}], [{**entry, "file": "other.mp4"}],
                        [{**entry, "reason": ""}]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                apply_agent_plan(edit, rows, {**plan, "unused_takes": invalid}, 24)


    def test_omitted_shots_follow_recorded_indices_across_repeated_uses_of_a_clip(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory) / "first"
            child = Path(directory) / "second"
            parent.mkdir()
            child.mkdir()
            def workspace(path, ranges, **review):
                (path / "review.json").write_text(json.dumps({
                    "status": "preview_ready", "timeline": "timeline.json", **review}))
                segments = [{"clip": "private clip ID", "source_range": r,
                             "start_seconds": i, "end_seconds": i + 1} for i, r in enumerate(ranges)]
                (path / "timeline.json").write_text(json.dumps({"segments": segments}))
            workspace(parent, [[0, 1], [0, 1], [1, 2]])
            workspace(child, [[1, 2], [0, 1], [0, 1]], parent="../first")
            changes = {"segments": [{"from": 2}, {"from": 0}, {"from": 0}],
                       "parent_timeline_sha256": revision_context(parent)["parent_timeline_sha256"]}
            (child / "changes.json").write_text(json.dumps(changes))
            self.assertNotIn("parent", revision_context(child))
            self.assertIsNone(revision_context(parent, include_parent=True)["parent"])
            context = revision_context(child, include_parent=True)
            self.assertEqual([s["parent_segment"] for s in context["segments"]], [2, 0, 0])
            self.assertEqual(context["parent"]["omitted"], [
                {"from": 1, "source": 0, "source_seconds": [0, 1], "film_seconds": [1, 2]}])
            self.assertEqual(context["parent"]["fingerprints_checked"], ["parent_timeline_sha256"])
            self.assertNotIn("private clip ID", json.dumps(context))
            portable = revision_context(child, include_parent_shots=True)
            self.assertEqual(portable["parent"], {k: v for k, v in context["parent"].items() if k != "base"})
            self.assertEqual(portable["segments"], context["segments"])
            self.assertNotIn(directory, json.dumps(portable))
            changes["segments"][0] = {"inventory_clip": "private clip ID", "start": 1, "end": 2}
            (child / "changes.json").write_text(json.dumps(changes))
            inserted = revision_context(child, include_parent=True, include_parent_shots=True)
            self.assertIsNone(inserted["segments"][0]["parent_segment"])
            self.assertNotIn("private clip ID", json.dumps(inserted))
            self.assertNotIn(directory, json.dumps(inserted))
            workspace(parent, [[0, 1], [0, 1], [2, 3]])
            with self.assertRaisesRegex(ValueError, "recorded parent has changed"):
                revision_context(child, include_parent=True)

    def test_parent_camera_decision_requires_matching_plan_and_filters_private_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            parent, child = (Path(directory) / name for name in ("before", "after"))
            for base in (parent, child):
                base.mkdir()
                review = {"status": "preview_ready", "timeline": "timeline.json"}
                if base == child:
                    review["parent"] = "../before"
                (base / "review.json").write_text(json.dumps(review))
                shot = {"clip": "private source", "source_range": [0, 1], "start_seconds": 0, "end_seconds": 1}
                (base / "timeline.json").write_text(json.dumps({"segments": [shot]}))
                shot.update(framing_diagnostics={"reason": "requested field-of-view adjustment",
                                                 "hfov_delta": -20, "note": "private comment"})
                (base / "preview-plan.json").write_text(json.dumps({"segments": [shot]}))
            changes = {"segments": [{"from": 0}]}
            def handoff():
                (child / "changes.json").write_text(json.dumps(changes))
                return revision_context(child, include_camera=True, include_parent_shots=True)
            self.assertNotIn("parent_camera_decision", handoff()["segments"][0])
            changes["parent_preview_sha256"] = revision_context(parent)["parent_preview_sha256"]
            result = handoff()
            self.assertEqual(result["segments"][0]["parent_camera_decision"],
                             {"reason": "requested field-of-view adjustment", "hfov_delta": -20})
            self.assertNotIn("private", json.dumps(result))
            (parent / "preview-plan.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "recorded parent has changed"):
                handoff()

    def test_transition_handoff_returns_only_validated_join_fields_and_measured_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "review.json").write_text(json.dumps({"status": "preview_ready", "timeline": "t.json"}))
            picture = [{"after_segment": 1, "type": "dissolve", "duration": 0.25}]
            audio = [{"after_segment": 0, "fade": 0.1}]
            plan = {"segments": [{"clip": "private"}] * 3, "picture_joins": picture, "audio_joins": audio}
            ranges = [(0, 24), (24, 48), (42, 66)]
            timing = [{"clip": "private", "source_range": [0, 1], "start_seconds": a / 24,
                       "end_seconds": b / 24, "start_frame": a, "end_frame": b} for a, b in ranges]
            (root / "t.json").write_text(json.dumps({"segments": timing, "fps": 24}))
            path = root / "preview-plan.json"
            path.write_text(json.dumps(plan))
            self.assertNotIn("picture_joins", revision_context(root))
            context = revision_context(root, include_joins=True)
            self.assertEqual(context["picture_joins"], picture)
            self.assertEqual(context["audio_joins"], audio)
            self.assertEqual([s["film_frames"] for s in context["segments"]], list(map(list, ranges)))
            self.assertNotIn("private", json.dumps(context))
            audio[0]["note"] = "private"
            path.write_text(json.dumps(plan))
            with self.assertRaises(ValueError):
                revision_context(root, include_joins=True)

    def test_sparse_updates_keep_order_and_reject_conflicts(self):
        from scripts.revise_cut import expand_segment_updates
        update = {"from": 1, "effects": [{"type": "crop", "zoom": 1.08}]}
        sparse = {"version": 1, "request": "Wider", "segment_updates": [update]}
        merged = expand_segment_updates(sparse, 3)
        self.assertEqual(merged["segments"], [{"from": 0}, update, {"from": 2}])
        self.assertNotIn("segments", sparse)
        for invalid in ([], [update, update], [{"from": 3, "effects": []}], [{"from": 0}]):
            with self.assertRaises(ValueError):
                expand_segment_updates({**sparse, "segment_updates": invalid}, 3)
        with self.assertRaises(ValueError):
            expand_segment_updates({**sparse, "segments": [update]}, 3)

    def test_effects_context_preserves_order_and_excludes_unvalidated_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "review.json").write_text(json.dumps({"status": "preview_ready", "timeline": "t.json"}))
            timing = {"clip": "a", "source_range": [0, 1], "start_seconds": 0, "end_seconds": 1}
            (root / "t.json").write_text(json.dumps({"segments": [timing], "fps": 24}))
            effects = [{"type": "crop", "zoom": 1.09}, {"type": "look", "preset": "warm"}]
            segment = {"clip": "a", "effects": effects}
            plan = root / "preview-plan.json"
            plan.write_text(json.dumps({"segments": [segment]}))
            self.assertNotIn("effects", revision_context(root)["segments"][0])
            self.assertEqual(revision_context(root, include_effects=True)["segments"][0]["effects"], effects)
            effects[0]["note"] = "private"
            plan.write_text(json.dumps({"segments": [segment]}))
            with self.assertRaises(ValueError):
                revision_context(root, include_effects=True)

    def test_static_view_continuity_ignores_tracker_windows(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "review.json").write_text(json.dumps({"status": "preview_ready", "timeline": "t.json"}))
            segments = [{"clip": "a", "reframe": {"yaw": 10}} for _ in range(8)]
            segments[2]["reframe"] = {"yaw": 20}
            segments[5]["effects"] = [{"type": "push_in"}]
            segments[6]["reframe"] = segments[7]["reframe"] = {"keyframes": [{"time": .5, "yaw": 30}]}
            (root / "preview-plan.json").write_text(json.dumps({"segments": segments, "picture_joins": [
                {"after_segment": 3, "type": "dissolve", "duration": .2}]}))
            timing = [{"clip": "a", "source_range": [i, i + 1], "start_seconds": i, "end_seconds": i + 1}
                      for i in range(len(segments))]
            (root / "t.json").write_text(json.dumps({"segments": timing}))
            shots = revision_context(root, include_camera=True)["segments"]
            self.assertEqual([s["from"] for s in shots if s.get("continues_static_view")], [1])
            timing[1]["source_range"] = [1.1, 2]
            (root / "t.json").write_text(json.dumps({"segments": timing}))
            self.assertNotIn("continues_static_view", revision_context(root, include_camera=True)["segments"][1])

    def test_handoff_keeps_matched_camera_times_at_an_aligned_cut(self):
        rows = {key: {"file": key + ".mp4"} for key in ("A", "B")}
        edit = {"clips": rows, "segments": [{"clip": key, "start": 0, "end": 9} for key in rows]}
        plan = {"version": 1, "summary": "Match the lift", "choices": [
            {"file": "A.mp4", "start": 1, "end": 7.8, "reason": "Establish the work area"},
            {"file": "B.mp4", "start": 7.3, "end": 9, "reason": "Show the end of the box",
             "match_action": "private cue description"}]}
        result, _ = apply_agent_plan(edit, rows, plan, 60)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "review.json").write_text(json.dumps({"status": "preview_ready", "timeline": "t.json"}))
            for new_start, aligned in ((7.3, True), (7.2, False)):
                result["segments"][1]["start"] = new_start
                (root / "preview-plan.json").write_text(json.dumps(result))
                timeline = {"fps": 60, "segments": [{"clip": s["clip"], "source_range": [s["start"], s["end"]],
                            "start_seconds": 0, "end_seconds": s["end"] - s["start"]} for s in result["segments"]]}
                (root / "t.json").write_text(json.dumps(timeline))
                context = revision_context(root, include_sync=True)
                self.assertEqual(context["fps"], 60)
                self.assertNotIn("private", json.dumps(context))
                mark = context["segments"][1].get("sync_with_previous")
                self.assertEqual(mark, {"previous_source_seconds": 7.8, "source_seconds": 7.3} if aligned else None)
            self.assertNotIn("source_roll_range_frames", context["segments"][1])
            (root / "inventory.json").write_text(json.dumps({"sources": [
                {"clip": key, "status": "ready", "duration_seconds": 8 if key == "A" else 9}
                for key in rows]}))
            (root / "review.json").write_text(json.dumps({"status": "preview_ready", "timeline": "t.json",
                                                         "inventory": "inventory.json"}))
            context = revision_context(root, include_sync=True)
            self.assertEqual(context["segments"][1]["source_roll_range_frames"], [-407, 12])
            basic = revision_context(root)["segments"][1]
            self.assertNotIn("source_roll_range_frames", basic)
            self.assertNotIn("sync_with_previous", basic)

    def test_rejects_source_paths_outside_the_inventory(self):
        plan = {"version": 1, "summary": "Cut", "choices": [
            {"file": "../private.mp4", "start": 0, "end": 1, "reason": "Unknown source"},
        ]}
        with self.assertRaisesRegex(ValueError, "from the footage inventory"):
            apply_agent_plan({"clips": {}, "segments": []}, {}, plan, 24)

    def test_authored_stacked_first_cut_replaces_source_camera_across_windows(self):
        clip = {"file": "pair.mp4"}
        segments = [{"clip": "a", "start": i, "end": i+1, "reframe": {"yaw": 0}} for i in (0, 1)]
        edit = {"clips": {"a": clip}, "segments": segments}
        layout = {"kind": "stacked", "views": [{"yaw": 10}, {"yaw": -16}]}
        choice = {"file": "pair.mp4", "start": .5, "end": 2, "reason": "Open on the question",
                  "spherical_layout": layout}
        plan = {"version": 1, "summary": "Question", "choices": [choice]}
        result, _ = apply_agent_plan(edit, {"a": clip}, plan, 24)
        for shot in result["segments"]:
            self.assertNotIn("reframe", shot)
            self.assertEqual([v["yaw"] for v in shot["spherical_layout"]["views"]], [10, -16])
            self.assertTrue(shot["editorial"]["camera_override"])
        with self.assertRaisesRegex(ValueError, "two camera layouts"):
            apply_agent_plan(edit, {"a": clip}, {**plan, "choices": [{**choice, "reframe": {}}]}, 24)

    def test_does_not_trim_an_animated_view_without_explicit_replacement(self):
        clip = {"file": "panorama.mp4"}
        view = {"projection": "equirectangular", "keyframes": [{"time": 1, "yaw": 40}]}
        edit = {"clips": {"a": clip}, "segments": [
            {"clip": "a", "start": 0, "end": 2, "reframe": view},
        ]}
        rows = {"a": clip}
        plan = {"version": 1, "summary": "Cut", "choices": [
            {"file": "panorama.mp4", "start": .5, "end": 1.5, "reason": "Keep the central action"},
        ]}
        with self.assertRaisesRegex(ValueError, "cuts an animated view"):
            apply_agent_plan(edit, rows, plan, 24)
        plan["choices"][0]["reframe"] = {"yaw": 36}
        revised, _ = apply_agent_plan(edit, rows, plan, 24)
        self.assertEqual(revised["segments"][0]["reframe"], {"projection": "equirectangular", "yaw": 36})

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg needed")
    def test_external_agent_plan_and_panorama_observations_render(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            footage = root / "footage"
            footage.mkdir()
            for filename, size in (("normal.mp4", "160x90"), ("panorama.mp4", "320x160")):
                subprocess.run([
                    "ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=24:d=2",
                    "-an", "-c:v", "libx264", footage / filename,
                ], check=True)
            digest = hashlib.sha256((footage / "panorama.mp4").read_bytes()).hexdigest()
            external = root / "agent.json"
            external.write_text(json.dumps({"version": 1, "summary": "Panorama, then a short detail.",
                "choices": [{"file": "panorama.mp4", "source_hash": digest, "start": 0, "end": 2, "reason": "Establish the setting"},
                            {"file": "normal.mp4", "start": .5, "end": 1.5, "reason": "Keep one second"}]}))
            observations = root / "observations.json"
            observations.write_text(json.dumps({"version": 1, "windows": [{
                "start": 0, "end": 2, "targets": [
                    {"id": "bench", "kind": "area", "tile": 1, "x": .5, "y": .5,
                     "visibility": 1, "span": 45},
                ],
            }]}))
            workspace = root / "review"
            result = subprocess.run([
                sys.executable, "-B", CLI, "first-cut", footage, "--size", "160x90", "--fps", "24",
                "--editorial-plan", external, "--observations", "panorama.mp4", observations,
                "--stitched", "panorama.mp4", "--port", "1", "--output", workspace,
            ], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            rendered = json.loads((workspace / "export-check.json").read_text())
            self.assertEqual(rendered["status"], "passed")
            self.assertAlmostEqual(rendered["measurements"]["duration"], 3.0)
            edit = json.loads((workspace / "edit.json").read_text())
            self.assertEqual(edit["segments"][0]["reframe"]["yaw"], 90)
            self.assertEqual(edit["segments"][1]["start"], .5)
            audit = json.loads((workspace / "editorial.json").read_text())
            self.assertEqual(audit["source"], "agent_plan")
            self.assertEqual(audit["selected"][0]["source_hash"], digest)
            self.assertEqual(edit["clips"][edit["segments"][0]["clip"]]["source_hash"], digest)
            stale = json.loads(external.read_text())
            stale["choices"][0]["source_hash"] = "0" * 64
            failed = subprocess.run([sys.executable, CLI, "first-cut", footage, "--size", "160x90",
                                     "--editorial-plan-stdin", "--output", root / "wrong"],
                                    input=json.dumps(stale), capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("source_hash does not match", failed.stderr)
            self.assertFalse((root / "wrong/edit.json").exists())
            self.assertFalse((root / "wrong/preview.mp4").exists())
            self.assertEqual([item["file"] for item in audit["selected"]], ["panorama.mp4", "normal.mp4"])

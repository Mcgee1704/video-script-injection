from array import array
import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json
import shutil
import subprocess
import sys
import tempfile
import unittest

from scripts.auto_reframe import align_windows, camera_angles, direction, fit_recorded_interview, gaze_evidence, gaze_fit, interview_pair_window, normalize_model_window, observed_targets, plan_segments, sampled_border, tile_box_target, tile_ray, window_observation


def target(ident, kind="object", **updates):
    return {"id": ident, "kind": kind, "tile": 0, "x": .5, "y": .5,
            "span": 20, "visibility": 1, **updates}


TABLE = target("table", "area", span=55)
SCREW = target("screw", y=.7, contact=1, tool_motion=1)
HOST = target("host", "person", y=.25, mouth=1)


def window(start, targets, **extra):
    return {"start": start, "end": start + 1, "targets": targets, **extra}


def plan(windows, size=(1920, 1080)):
    return plan_segments(windows, hold=1.5, margin=.12, size=size)


def decisions(segments):
    return [segment["framing_diagnostics"] for segment in segments]


class ChoiceTests(unittest.TestCase):
    def test_model_cache_skips_frames_and_inference_and_checks_source_context_model(self):
        with tempfile.TemporaryDirectory() as work:
            args = SimpleNamespace(cache=Path(work), port=11434)
            model = {"name": "local:small", "digest": "1" * 64}
            context = {"end": 1, "sample_times": (.2, .7), "words": []}
            source = Path("unused.mp4")
            with (patch("scripts.auto_reframe.visual_sample", side_effect=lambda source, stream, time: ("jpeg", time)) as frame,
                  patch("scripts.auto_reframe.model_window", return_value={"targets": []}) as infer):
                result, hit = window_observation(args, source, 0, "source-one", model, context)
                self.assertFalse(hit)
                self.assertEqual(frame.call_count, 2)
                self.assertEqual(window_observation(args, source, 0, "source-one", model, context),
                                 (result, True))
                self.assertEqual(frame.call_count, 2)
                self.assertEqual(infer.call_count, 1)
                for changed_source, changed_model, changed_context in (
                    ("source-two", model, context),
                    ("source-one", {**model, "digest": "2" * 64}, context),
                    ("source-one", model, {**context, "words": ["new"]}),
                ):
                    self.assertFalse(window_observation(args, source, 0, changed_source,
                                                        changed_model, changed_context)[1])
                self.assertEqual(infer.call_count, 4)

    def test_contact_needs_two_distinct_pictures_inside_window(self):
        args = SimpleNamespace(cache=None, port=11434)
        context = {"sample_times": (.2, .7), "end": 1}
        for frames in [(("jpeg", .75), ("jpeg", .75)), (("jpeg", .25), ("jpeg", 1)), (None, None)]:
            with patch("scripts.auto_reframe.visual_sample", side_effect=frames), patch("scripts.auto_reframe.model_window") as model:
                observation, hit = window_observation(args, Path("unused"), 0, None, {}, context)
                self.assertEqual(observation["targets"], [])
                self.assertEqual(observation["sample_frames_sent"], 0)
                model.assert_not_called()

    def test_interview_pair_requires_one_unambiguous_direction(self):
        left = [(.15, .2, .4, .8)]
        right = [(.5, .25, .75, .85)]
        for crops, tile in (
            ([[], [], [], [], [], [], left, right], 3),
            ([left, right, [], [], [], [], left, right], None),
            ([[], [], left, left, [], [], [], [], [], [], [], []], None),
            ([[]] * 8, None),
        ):
            with self.subTest(tile=tile), patch("scripts.auto_reframe.crop_people",
                                                side_effect=crops) as detector:
                result = interview_pair_window(11434, {}, Path("test.mp4"), 0, 1)
                self.assertEqual(detector.call_count, len(crops))
                self.assertEqual([item["tile"] for item in result["targets"]],
                                 [] if tile is None else [tile])

    def test_pair_across_panorama_wrap_keeps_spherical_center_and_span(self):
        left = [(.15, .12, .4, .75)]
        right = [(.53, .2, .8, .83)]
        # Last view sees a person on its right, first view sees one on its left.
        scans = [right, [], [], [], [], [], [], left, left, right]
        with patch("scripts.auto_reframe.crop_people", side_effect=scans):
            result = interview_pair_window(11434, {}, Path("test.mp4"), 0, 1)
        self.assertEqual(result["scan_yaws"], [0, 90, 180, -90, -45])
        target, = result["targets"]
        original = tile_box_target({"tile": 0, "bbox": [.15, .12, .8, .83]})
        heading, pitch = camera_angles(tile_ray(original))
        actual_heading, actual_pitch = camera_angles(tile_ray(target))
        self.assertAlmostEqual(actual_heading, heading - 45)
        self.assertAlmostEqual(actual_pitch, pitch)
        self.assertAlmostEqual(target["span"], original["span"])

    def test_interview_crop_requires_persistent_border_and_clear_fitted_view(self):
        people = [{"id": ident, "kind": "person", "tile": 0, "bbox": bounds, "visibility": 1}
                  for ident, bounds in [("left", [.312, .374, .474, .57]),
                                        ("right", [.524, .382, .69, .562])]]
        row = window(0, people, interview=True)
        for samples, accepted in [([True, True, False, False], True), ([False], False),
                                  ([True, False], False), ([True, True, None, False], False),
                                  ([True, True, False, True], False)]:
            with self.subTest(samples=samples), patch("scripts.auto_reframe.sampled_border", side_effect=samples):
                camera = fit_recorded_interview("clip.mp4", 0, row, 16 / 9, 24)
                if accepted:
                    self.assertAlmostEqual(camera["hfov"], 61.63, places=1)
                else:
                    self.assertIsNone(camera)

    def test_portrait_stacks_only_when_both_individual_crops_clear_both_samples(self):
        people = [{"id": name, "kind": "person", "tile": 0, "bbox": box, "visibility": 1}
                  for name, box in [("A", [.312, .374, .474, .57]), ("B", [.524, .382, .69, .562])]]
        row = window(0, people, interview=True)
        for last in (False, True, None):
            with self.subTest(last=last), patch("scripts.auto_reframe.sampled_border",
                                               side_effect=[True] * 4 + [False] * 3 + [last]):
                result = fit_recorded_interview("clip.mp4", 0, row, 9/16, 24, (360, 640))
                if last is False:
                    normalized = {**row, "targets": [tile_box_target(p) for p in people],
                                  "_recorded_interview": result}
                    shot, = plan([normalized], (360, 640))
                    self.assertEqual(shot["spherical_layout"]["kind"], "stacked")
                    self.assertLess(shot["framing_diagnostics"]["views"][0]["vfov"], 40)
                    self.assertEqual(shot["spherical_layout"]["views"],
                                     [result["panes"]["A"], result["panes"]["B"]])
                else:
                    self.assertIsNone(result)

    def test_interview_probe_checks_each_picture_edge(self):
        camera = {"yaw": 0, "pitch": 0, "hfov": 85}
        for edge in ("left", "right", "top", "bottom", "clear"):
            frame = bytes(0 if ((edge == "left" and x < 3) or (edge == "right" and x >= 125)
                                or (edge == "top" and y < 3) or (edge == "bottom" and y >= 69))
                          else 160 for y in range(72) for x in range(128))
            with self.subTest(edge=edge), patch("scripts.auto_reframe.subprocess.run",
                                               return_value=SimpleNamespace(returncode=0, stdout=frame)):
                self.assertEqual(sampled_border("clip.mp4", 0, .25, camera, 9/16), edge != "clear")

    def test_portrait_interview_fits_tall_boxes_when_bounding_cones_would_split(self):
        people = [{"id": ident, "kind": "person", "tile": 0, "bbox": [x, .236, x + .085, .711],
                   "visibility": 1} for ident, x in [("left", .336), ("right", .579)]]
        row = window(0, people, interview=True)
        with patch("scripts.auto_reframe.sampled_border", side_effect=[False, False]):
            fitted = fit_recorded_interview("clip.mp4", 0, row, 9/16, 24)
        normalized = {**row, "targets": [tile_box_target(p) for p in people]}
        original, = decisions(plan([normalized], (360, 640)))
        result, = decisions(plan([{**normalized, "_recorded_interview": fitted}], (360, 640)))
        self.assertEqual(original["target_regions"], ["left"])
        self.assertEqual(result["target_regions"], ["left", "right"])
        self.assertAlmostEqual(result["views"][0]["hfov"], 56, delta=.2)

    def test_tile_box_converts_to_angular_coverage(self):
        item = {"id": "person", "kind": "person", "tile": 3, "visibility": 1}
        small = tile_box_target({**item, "bbox": [.25, .25, .75, .75]})
        self.assertEqual((small["x"], small["y"], small["tile"]), (.5, .5, 3))
        self.assertAlmostEqual(small["span"], 90.56, delta=.2)
        for box in ([.4, .4, .4, .6], [0, -.1, 1, 1]):
            with self.assertRaises(ValueError):
                tile_box_target({**item, "bbox": box})
        with self.assertRaises(ValueError):
            tile_box_target({**small, "bbox": [0, 0, 1, 1]})

    def test_fractional_analysis_boundaries_snap_to_output_frames(self):
        rows = [{"start": start, "end": end, "targets": []}
                for start, end in zip((0, .25, .51, .77), (.25, .51, .77, .79))]
        aligned = align_windows(rows, .79, 30)
        self.assertEqual(len(aligned), 3)
        self.assertEqual([row["start"] for row in aligned], [0, 8 / 30, .5])
        self.assertEqual([row["end"] for row in aligned], [8 / 30, .5, .79])

    def test_model_deduplicates_views_and_discards_conflicting_ids(self):
        results = normalize_model_window({
            "targets": [target("screw", visibility=.8), target("screw", visibility=.9),
                        target("person", "person"), target("person", "person", tile=2)]})
        self.assertEqual(len(results["targets"]), 1)
        self.assertEqual(results["targets"][0]["visibility"], .9)
        self.assertTrue(results["observation_warnings"])

    def test_model_gaze_needs_a_visible_person_in_the_same_window(self):
        gaze = {"head": [0, 0, 1]}
        for visibility in (0, .2, .8):
            with self.subTest(visibility=visibility):
                result = normalize_model_window({
                    "targets": [target("workpiece"), target("host", "person", visibility=visibility)],
                    "gaze": gaze,
                })
                if visibility < .45:
                    self.assertNotIn("gaze", result)
                    self.assertIn("model gaze without a visible person discarded", result["observation_warnings"])
                else:
                    self.assertEqual(result["gaze"], gaze)

    def test_gaze_uses_eye_origin_and_uncertain_depth(self):
        # The +x eye position sees the object diagonally to the left.
        gaze = {"origin": [1, 0, 0], "head": [-1, 0, 1]}
        fits = gaze_fit(direction(0, 0), {"depth": [.5, 1.5]}, gaze, 10)
        self.assertAlmostEqual(fits[1], 1)
        self.assertLess(fits[0], .3)
        self.assertLess(fits[2], .6)

    def test_depth_between_samples_can_reverse_the_framing_decision(self):
        screw = {**SCREW, "y": .5, "depth": [.4, 2]}
        gaze = {"origin": [.35, 0, .94], "head": [-1, 0, 0]}
        rows = [window(i, [TABLE, screw], gaze=gaze) for i in range(4)]
        choice = decisions(plan(rows))[-1]
        self.assertEqual((choice["layout"], choice["target_regions"]), ("overview", ["table"]))
        trace = choice["worksite_evidence"]
        self.assertLess(max(trace["gaze_fit"]), .3)
        self.assertEqual(trace["gaze_fit_bounds"][1], 1)
        screw["depth"] = [.9, .98]
        self.assertEqual(decisions(plan(rows))[-1]["layout"], "detail")

    def test_continuous_gaze_bounds_cover_each_visible_ray_and_an_interior_minimum(self):
        ray = direction(0, 0)
        gaze = {"origin": [.35, 0, .94], "head": [1, 0, 0]}
        for extra in ([], [direction(12, 5), direction(-8, 16)]):
            target = {"depth": [.4, 2], "rays": extra}
            _, (lower, upper) = gaze_evidence(ray, target, gaze, 60)
            for i in range(101):
                d = .4 + 1.6 * i / 100
                score_at_depth = gaze_fit(ray, {**target, "depth": [d, d]}, gaze, 60)[0]
                self.assertLessEqual(lower, score_at_depth + 1e-12)
                self.assertGreaterEqual(upper + 1e-12, score_at_depth)
            if not extra:
                self.assertAlmostEqual(lower, math.exp(-4.5))
        _, bounds = gaze_evidence(ray, {"depth": [.5, 2]}, {"origin": [0, 0, 1], "head": ray}, 10)
        self.assertEqual(bounds, (0, 1))

    def test_eye_midpoint_and_contact_point_are_independent_of_framing_bounds(self):
        eye = {"tile": 1, "x": .5, "y": .5}
        junction = {"tile": 0, "x": .6, "y": .35}
        origin = [2 * n for n in tile_ray(eye)]
        head = [3 * n - a for n, a in zip(tile_ray(junction), origin)]
        item = {**SCREW, "depth": [3, 3], "contact_point": junction}
        scene = window(0, [HOST, item], host="host", gaze={"head": head, "eye_position": eye})
        selected = observed_targets(scene, sigma=5, eye_distance=2)["screw"]
        self.assertAlmostEqual(selected["gaze"], 1)
        self.assertEqual(selected["ray"], tile_ray(SCREW))
        self.assertEqual(selected["span"], SCREW["span"])
        fixed = {**scene, "gaze": {**scene["gaze"], "origin": [0, 0, 0]}}
        self.assertLess(observed_targets(fixed, sigma=5)["screw"]["gaze"], .01)
        shifted = {**item, "contact_point": eye, "rays": [tile_ray(junction)]}
        self.assertLess(observed_targets({**scene, "targets": [HOST, shifted]}, sigma=5,
                                         eye_distance=2)["screw"]["gaze"], .01)

    def test_workbench_holds_through_short_occlusion_then_opens(self):
        rows = [window(0, [TABLE, HOST]), window(1, [TABLE, SCREW, HOST]),
                window(2, [TABLE, SCREW, HOST]), window(3, [TABLE, SCREW, HOST]),
                {**window(4, [TABLE, HOST]), "end": 8}]
        segments = plan(rows)
        entries = decisions(segments)
        self.assertEqual([item["layout"] for item in entries],
                         ["overview", "overview", "overview", "detail", "detail", "detail", "overview"])
        self.assertEqual(segments[3]["start"], 2.5)
        self.assertEqual(entries[5]["target_regions"], ["screw"])
        self.assertEqual((segments[5]["start"], segments[5]["end"]), (4, 4.9))
        self.assertEqual((segments[6]["start"], segments[6]["end"]), (4.9, 8))
        self.assertIn("keyframes", segments[6]["reframe"])
        film = plan_segments(rows, hold=1.5, margin=.12, size=(640, 360), fps=24)
        self.assertEqual(film[-1]["start"], 118 / 24)

    def test_one_long_observation_cannot_backdate_the_detail_shot(self):
        row = {**window(0, [TABLE, SCREW]), "end": 3}
        for hold, expected_frame in ((1.51, 37), (3, 72)):
            film = plan_segments([row], hold=hold, margin=.12, size=(640, 360), fps=24)
            self.assertEqual(film[0]["framing_diagnostics"]["layout"], "overview")
            self.assertEqual(film[0]["end"], expected_frame / 24)
            if expected_frame < 72:
                self.assertEqual(film[1]["framing_diagnostics"]["layout"], "detail")
                self.assertEqual(film[1]["start"], expected_frame / 24)
            else:
                self.assertEqual(len(film), 1)

    def test_single_contact_onset_uses_elapsed_time_across_observation_rates(self):
        site = target("seated-bit", contact=1)
        for step in (48, 36, 24, 16, 7, 1):
            rows = [{**window(frame / 24, [TABLE, site]), "end": min(frame + step, 72) / 24}
                    for frame in range(0, 72, step)]
            for hold, expected_frame in ((1.5, 36), (.1, 25)):
                with self.subTest(step=step, hold=hold):
                    film = plan_segments(rows, hold=hold, margin=.12, size=(480, 480), fps=24)
                    first = next(s for s in film if s["framing_diagnostics"]["layout"] == "detail")
                    self.assertEqual(round(first["start"] * 24), expected_frame)

    def test_competing_contacts_wait_for_a_stable_lead_at_any_observation_rate(self):
        left = target("left", x=.4, contact=1)
        for step in (48, 24, 12, 6, 1):
            rows = []
            for begin, end, contact in ((0, 48, 1), (48, 144, 0)):
                right = target("right", x=.6, contact=contact)
                for frame in range(begin, end, step):
                    rows.append({**window(frame / 24, [TABLE, left, right]),
                                 "end": min(frame + step, end) / 24})
            with self.subTest(step=step):
                film = plan_segments(rows, hold=1.5, margin=.12, size=(480, 270), fps=24)
                details = [s for s in film if s["framing_diagnostics"]["layout"] == "detail"]
                tied = film[0]["framing_diagnostics"]["worksite_evidence"]["competition"]
                self.assertEqual(tied, {"source_end_seconds": step / 24, "score_lead": 0, "required_lead": .12})
                resolved = details[0]["framing_diagnostics"]["worksite_evidence"]["competition"]
                self.assertGreaterEqual(resolved["score_lead"], resolved["required_lead"])
                # The .12 lead is reached .187 seconds after the tie ends.
                self.assertEqual(details[0]["start"], 89 / 24)
                self.assertTrue(all(s["framing_diagnostics"]["target_regions"] == ["left"] for s in details))

    def test_hands_only_contact_requires_clear_persistent_and_unambiguous_evidence(self):
        site = target("bit", contact=.96, visibility=.96)
        for candidates, expected in (([site], "detail"), ([{**site, "contact": .75}], "overview"),
                                     ([{**site, "visibility": .7}], "overview"),
                                     ([site, {**site, "id": "other"}], "overview")):
            with self.subTest(candidates=candidates):
                chosen = decisions(plan([window(i, [TABLE, *candidates]) for i in range(4)]))
                self.assertEqual(chosen[0]["layout"], "overview")
                self.assertEqual(chosen[-1]["layout"], expected)
                evidence = chosen[-1]["worksite_evidence"]
                self.assertIn(evidence["target"], [t["id"] for t in candidates])
                self.assertEqual(evidence["contact"], candidates[0]["contact"])
                self.assertNotIn("gaze_fit_bounds", evidence)
                self.assertNotIn("gaze_fit", evidence)
        away = {"head": [1, 0, 0]}
        chosen = decisions(plan([window(i, [TABLE, site], gaze=away) for i in range(4)]))
        self.assertEqual(chosen[-1]["layout"], "overview")

    def test_brief_contrary_gaze_holds_detail_without_renewing_contact_support(self):
        site = target("screw", contact=1, tool_motion=1, depth=[1, 1.5])
        def observed(start, end, head):
            return {**window(start, [TABLE, site], gaze={"head": head}), "end": end}
        working, away = [0, 0, 1], [1, 0, 0]
        initial = [observed(i, i + 1, working) for i in range(3)]
        sustained = plan(initial + [observed(3, 5, away)])
        self.assertEqual(sustained[-2]["framing_diagnostics"]["layout"], "detail")
        self.assertAlmostEqual(sustained[-2]["end"], 3.9)
        self.assertEqual(sustained[-1]["framing_diagnostics"]["layout"], "overview")
        trace = sustained[-1]["framing_diagnostics"]["worksite_evidence"]
        self.assertEqual(trace["target"], "screw")
        self.assertLess(trace["gaze_fit_bounds"][1], .012)
        recovered = plan(initial + [observed(3, 3.5, away), observed(3.5, 4, working)])
        self.assertTrue(all(s["framing_diagnostics"]["layout"] == "detail" for s in recovered if s["start"] >= 3))

    def test_same_worksite_resumes_during_hold_before_prolonged_occlusion(self):
        rows = [window(0, [TABLE, SCREW]), window(1, [TABLE, SCREW]),
                window(2, [TABLE, SCREW]), {**window(3, [TABLE]), "end": 3.5},
                {**window(3.5, [TABLE, SCREW]), "end": 4}, {**window(4, [TABLE]), "end": 8}]
        film = plan_segments(rows, hold=1.5, margin=.12, size=(640, 360), fps=24)
        self.assertEqual([s["framing_diagnostics"]["layout"] for s in film],
                         ["overview", "overview", "detail", "detail", "detail", "detail", "detail", "overview"])
        self.assertEqual(film[-1]["start"], 118 / 24)
        self.assertEqual(film[4]["reframe"], film[5]["reframe"])

    def test_occluded_table_keeps_last_reliable_overview_until_motion_or_expiry(self):
        bench = {**TABLE, "tile": 1}
        unreliable = {**bench, "tile": 2, "visibility": .1}
        rows = [window(0, [bench]), window(1, [unreliable]), window(2, []),
                window(3, []), window(4, [])]
        for extra in ({}, {"rotation": .8}, {"forward": .8}):
            with self.subTest(extra=extra):
                sequence = [*rows[:2], {**rows[2], **extra}, *rows[3:]]
                entries = decisions(plan(sequence))
                self.assertEqual(entries[1]["target_regions"], ["table"])
                self.assertAlmostEqual(entries[1]["views"][0]["yaw"], 90)
                self.assertEqual(entries[2]["target_regions"], [] if extra else ["table"])
                self.assertEqual(entries[4]["target_regions"], [])

    def test_ambiguous_near_depth_widens_and_head_estimate_ignores_weak_eye_signal(self):
        screw = {**SCREW, "y": .5, "depth": [.5, 1.5]}
        gaze = {"origin": [1, 0, 0], "head": [-1, 0, .5],
                "eyes": [1, 0, 0], "eye_confidence": .2}
        rows = [window(i, [TABLE, screw], gaze=gaze) for i in range(4)]
        entries = decisions(plan_segments(rows, hold=1.5, margin=.12, sigma=12,
                                          size=(1920, 1080)))
        self.assertEqual(entries[-1]["layout"], "overview")
        self.assertEqual(entries[-1]["reason"], "depth changes gaze agreement")
        trace = entries[-1]["worksite_evidence"]
        self.assertEqual(trace["target"], "screw")
        self.assertEqual(trace["depth_metres"], [.5, 1, 1.5])
        self.assertGreater(trace["gaze_fit"][0], trace["gaze_fit"][-1])
        screw["depth"] = [.5, .55]
        entries = decisions(plan_segments(rows, hold=1.5, margin=.12, sigma=12,
                                          size=(1920, 1080)))
        self.assertEqual(entries[-1]["layout"], "detail")

    def test_confirmation_starts_when_near_depth_becomes_reliable(self):
        gaze = {"origin": [1, 0, 0], "head": [-1, 0, .5]}
        for uncertain_windows in (1, 3):
            with self.subTest(uncertain_windows=uncertain_windows):
                rows = []
                for i in range(uncertain_windows + 3):
                    depth = [.5, 1.5] if i < uncertain_windows else [.5, .55]
                    rows.append(window(i, [TABLE, {**SCREW, "y": .5, "depth": depth}], gaze=gaze))
                shots = plan_segments(rows, hold=1.5, margin=.12, sigma=12, size=(640, 360), fps=24)
                detail = next(s for s in shots if s["framing_diagnostics"]["layout"] == "detail")
                self.assertEqual(detail["start"], uncertain_windows + 1.5)

    def test_height_and_forward_motion_respect_camera_rotation_and_restore_base_view(self):
        workspace = {**TABLE, "span": 26}
        rows = [window(0, [workspace]), window(1, [workspace], height="high"),
                window(2, [workspace], height="low"), window(3, [workspace], forward=1),
                window(4, [workspace], forward=1, rotation=1)]
        entries = decisions(plan(rows))

        def final_view(index):
            camera = entries[index]["views"][0]
            return camera.get("keyframes", [camera])[-1]

        self.assertGreater(final_view(1)["hfov"], final_view(0)["hfov"])
        self.assertLess(final_view(2)["pitch"], final_view(0)["pitch"])
        self.assertLess(final_view(3)["hfov"], final_view(0)["hfov"])
        self.assertEqual(final_view(4)["hfov"], final_view(0)["hfov"])

    def test_worksite_acquisition_and_brief_occlusion_in_two_pane_layouts(self):
        for kind, item, extra in (
            ("split", SCREW, {"host": "host", "explanation": True}),
            ("inset", {**SCREW, "kind": "label", "sharp": 1}, {"inset_corner": "top-left"}),
        ):
            with self.subTest(kind=kind):
                visible = [TABLE, item, HOST]
                rows = [{**window(0, visible, **extra), "end": 3},
                        {**window(3, [TABLE, HOST], **extra), "end": 3.25},
                        {**window(3.25, visible, **extra), "end": 4}]
                film = plan_segments(rows, hold=1.51, margin=.12, size=(640, 360), fps=24)
                self.assertEqual([(s["start"], s["framing_diagnostics"]["layout"]) for s in film],
                                 [(0, "overview"), (37 / 24, kind), (3, kind), (3.25, kind)])
                self.assertNotIn("holding", film[-1]["framing_diagnostics"]["reason"])

    def test_explanation_and_interview_share_source_time(self):
        rows = [window(i, [TABLE, SCREW, HOST], host="host", explanation=True) for i in range(4)]
        self.assertEqual(decisions(plan(rows))[-1]["layout"], "split")
        self.assertEqual(decisions(plan(rows, (1080, 1920)))[-1]["layout"], "detail")
        other = target("guest", "person", tile=2, mouth=.9, reaction=.9)
        rows = [window(0, [HOST, other], interview=True, speaker="host"),
                window(1, [other, HOST], interview=True, overlap=True),
                window(2, [HOST, other], speaker="host"),
                window(3, [HOST, other], speaker="guest", backchannel=True)]
        film = plan(rows)
        self.assertEqual([(s["start"], s["framing_diagnostics"]["target_regions"]) for s in film],
                         [(0, ["host", "guest"]), (.9, ["guest"]), (1, ["host", "guest"]),
                          (2, ["host", "guest"]), (2.9, ["guest"]), (3, ["guest"])])
        self.assertIn("reaction", film[4]["framing_diagnostics"]["reason"])
        nearby = target("guest", "person", x=.62, mouth=.9)
        shared = decisions(plan([window(0, [HOST, nearby], speaker="host", interview=True)]))
        self.assertEqual(shared[0]["layout"], "overview")

    def test_shared_interview_view_fits_vertical_extent_for_delivery_aspect(self):
        tile_scale = math.tan(math.radians(55))
        shift = math.tan(math.radians(23)) / (2 * tile_scale)
        high = target("high", "person", y=.5 - shift, span=18)
        low = target("low", "person", y=.5 + shift, span=18)
        rows = [window(0, [high, low], interview=True)]
        shared, = decisions(plan(rows, (480, 270)))
        self.assertEqual(shared["layout"], "overview")
        self.assertGreaterEqual(shared["views"][0]["vfov"], 64)
        cinema, = decisions(plan(rows, (960, 270)))
        self.assertEqual(cinema["layout"], "split")
        horizontal = [window(0, [dict(high, x=.5-shift, y=.5), dict(low, x=.5+shift, y=.5)], interview=True)]
        self.assertEqual(decisions(plan(horizontal, (480, 270)))[0]["views"][0]["hfov"], 85)

    def test_interview_keeps_the_visible_speaker_when_listener_is_lost(self):
        host = target("host", "person", tile=1, mouth=.9)
        guest = target("guest", "person", tile=3, mouth=.9)
        rows = [window(0, [host, guest], interview=True, speaker="host"),
                window(1, [host], speaker="host"),
                window(2, [host], interview=True, overlap=True, speaker="host"),
                {**window(3, [host], interview=True, speaker="host"), "end": 5}]
        shots = plan_segments(rows, hold=1.5, margin=.12, size=(480, 270), fps=24)
        self.assertEqual([(round(24*s["start"]), s["framing_diagnostics"]["layout"]) for s in shots],
                         [(0, "split"), (22, "detail"), (24, "detail"), (48, "overview"),
                          (72, "overview"), (94, "detail")])
        for shot in shots[1:]:
            self.assertEqual(shot["framing_diagnostics"]["target_regions"], ["host"])
            self.assertAlmostEqual(shot["reframe"]["yaw"], 90)

    def test_listener_entering_frame_does_not_restart_a_confirmed_speaker(self):
        host = target("host", "person", tile=1, mouth=.9)
        guest = target("guest", "person", tile=3)
        rows = [window(0, [host], interview=True, speaker="host"), window(1, [host], speaker="host"),
                window(2, [guest, host], speaker="host")]
        film = plan(rows)
        self.assertEqual([(s["start"], s["framing_diagnostics"]["layout"]) for s in film],
                         [(0, "overview"), (.9, "detail"), (1, "detail"), (2, "detail")])

    def test_interview_switch_uses_continuous_visible_speech_within_long_windows(self):
        guest = target("guest", "person", tile=1, mouth=1)
        turns = [(0, 3, "host", {}), (3, 3.25, "guest", {"backchannel": True}),
                 (3.25, 4, "guest", {}), (4, 4.5, None, {}), (4.5, 8, "guest", {})]
        rows = [{**window(a, [HOST, guest], interview=True, speaker=s, **extra), "end": b}
                for a, b, s, extra in turns]
        film = plan_segments(rows, hold=1.5, margin=.12, size=(640, 360), fps=24)
        self.assertEqual([(round(s["start"] * 24), s["framing_diagnostics"]["target_regions"])
                          for s in film], [(0, ["host", "guest"]), (22, ["host"]), (72, ["host"]),
                                           (78, ["host"]), (96, ["host", "guest"]),
                                           (108, ["host", "guest"]), (130, ["guest"])])

    def test_gesture_confirmation_uses_the_first_eligible_output_frame(self):
        for gesture in ("point", "present"):
            for parts in ((0, 3), (0, 1, 2, 3), (0, .5, 1.5, 3)):
                with self.subTest(gesture=gesture, parts=parts):
                    item = target("sample", tile=1, **{gesture: 1})
                    rows = [{**window(start, [TABLE, item]), "end": end}
                            for start, end in zip(parts, parts[1:])]
                    segments = plan_segments(rows, hold=1.51, margin=.12, size=(480, 270), fps=24)
                    first = next(s for s in segments if s["framing_diagnostics"]["layout"] == "detail")
                    self.assertEqual(first["start"], 37 / 24)
                    self.assertEqual(first["framing_diagnostics"]["target_regions"], ["sample"])

    def test_gesture_evidence_follows_framed_object_and_expires_when_hidden(self):
        screw = target("screw", contact=1, tool_motion=1)
        for gesture in ("point", "present"):
            with self.subTest(gesture=gesture):
                guide = target("guide", tile=1, **{gesture: 1})
                rows = [window(i, [screw, guide], gaze={"head": [0, 0, 1]}) for i in range(3)]
                rows.append(window(3, [screw], gaze={"head": [0, 0, 1]}))
                selected, hidden = decisions(plan(rows))[-2:]
                self.assertEqual(selected["target_regions"], ["guide"])
                evidence = selected["worksite_evidence"]
                self.assertEqual((evidence["target"], evidence["contact"], evidence[gesture]), ("guide", 0, 1))
                self.assertLess(evidence["gaze_fit_bounds"][1], .01)
                self.assertEqual(hidden["target_regions"], ["guide"])
                self.assertNotIn("worksite_evidence", hidden)

    def test_two_held_points_compare_and_weak_gesture_does_not_switch(self):
        one, two = target("one", point=.95), target("two", tile=1, point=.95)
        neither = [target("one"), target("two", tile=1)]
        rows = [window(0, [one, neither[1]]), window(1, [one, neither[1]]),
                window(2, [target("one", point=.84), target("two", tile=1, point=.80)]),
                window(3, [neither[0], two]), window(4, [neither[0], two]),
                *[window(i, neither, compare=True) for i in range(5, 9)]]
        entries = {s["start"]: s["framing_diagnostics"] for s in plan(rows)}
        self.assertEqual(entries[2]["target_regions"], ["one"])
        self.assertEqual(entries[4]["target_regions"], ["one"])
        self.assertEqual(entries[4.5]["target_regions"], ["two"])
        self.assertEqual(entries[5]["target_regions"], ["one", "two"])
        portrait = {s["start"]: s["framing_diagnostics"] for s in plan(rows, (1080, 1920))}
        self.assertEqual(portrait[5]["target_regions"], ["one"])
        self.assertEqual(portrait[7]["target_regions"], ["two"])
        rows[5]["compare"] = False
        self.assertEqual(next(s for s in plan(rows) if s["start"] == 5)["framing_diagnostics"]["target_regions"], ["two"])

    def test_portrait_comparison_switches_within_one_long_observation(self):
        one, two = target("one"), target("two", tile=1)
        initial = {**window(0, [{**one, "point": 1}, two]), "end": 2}
        for parts in ((2, 6), (2, 3.5, 4, 4.5, 5, 6)):
            rows = [initial] + [{**window(a, [one, {**two, "point": 1}], compare=True), "end": b}
                                for a, b in zip(parts, parts[1:])]
            shots = plan_segments(rows, hold=1.51, margin=.12, size=(270, 480), fps=24)
            comparisons = [s for s in shots if s["framing_diagnostics"]["reason"] == "sequential comparison"]
            first, second = [next(s for s in comparisons if s["framing_diagnostics"]["target_regions"] == [name])
                             for name in ("one", "two")]
            self.assertEqual(first["start"], 85 / 24)
            self.assertEqual(second["start"], 121 / 24)

    def test_presentation_requires_hold_and_label_requires_a_sharp_source(self):
        ordinary = target("ordinary", present=.95)
        present = target("part", present=.95)
        label = target("plate", "label", span=5, point=.95, sharp=.95)
        rows = [window(0, [ordinary]), window(1, [present]),
                window(2, [present]), window(3, []), window(4, []), window(5, []),
                window(6, [TABLE, label], inset_corner="top-left"),
                window(7, [TABLE, label], inset_corner="top-left"),
                window(8, [TABLE, {**label, "sharp": .2}], inset_corner="top-left")]
        entries = {segment["start"]: segment["framing_diagnostics"] for segment in plan(rows)}
        self.assertEqual(entries[0]["layout"], "overview")
        self.assertEqual(entries[2.5]["target_regions"], ["part"])
        self.assertEqual(entries[5]["layout"], "overview")
        self.assertEqual(entries[7.5]["layout"], "inset")
        self.assertEqual(entries[8]["layout"], "overview")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class CommandTests(unittest.TestCase):
    def test_rendered_worksite_stays_still_through_glance(self):
        cli = [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts/video_script_injection.py")]
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source, evidence, edit, movie = (root / name for name in
                                              ("panorama.mp4", "obs.json", "edit.json", "preview.mp4"))
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=384x192:r=24",
                            "-vf", "loop=loop=-1:size=1:start=0,setpts=N/(24*TB)", "-frames:v", "192",
                            source], check=True)
            origin = [-.75, .60, .27]
            area = {**TABLE, "x": .47, "y": .51, "span": 65}
            contact = {**SCREW, "x": .6, "y": .63, "span": 14, "depth": [1.5, 1.5]}
            head = [1.5 * ray - eye for ray, eye in zip(tile_ray(contact), origin)]
            rows = []
            for start, end, visible, glance in ((0, 1, False, False), (1, 2, True, False),
                                                (2, 3, True, False), (3, 3.5, False, True),
                                                (3.5, 4, True, False), (4, 8, False, True)):
                rows.append({"start": start, "end": end, "targets": [area, contact] if visible else [area],
                             "gaze": {"head": [-1, 0, 0] if glance else head, "origin": origin}})
            evidence.write_text(json.dumps({"version": 1, "windows": rows}))
            subprocess.run([*cli, "auto-reframe", source, "--stitched", "--observations", evidence,
                            "--size", "192x108", "--fps", "24", "--output", edit], check=True, capture_output=True)
            # Transfer only the source and plan, preserving their relative locations.
            received = root / "received"
            received.mkdir()
            source.rename(received / source.name)
            edit = edit.rename(received / edit.name)
            subprocess.run([*cli, "render", edit, "--timeline", "--output", movie], check=True, capture_output=True)
            data = subprocess.check_output(["ffmpeg", "-v", "error", "-i", movie, "-vf", "scale=64:36,format=gray",
                                            "-f", "rawvideo", "-"])
            stride = 64 * 36
            frames = [data[i:i + stride] for i in range(0, len(data), stride)]
            def difference(i, j):
                return sum(abs(a - b) for a, b in zip(frames[i], frames[j])) / stride
            self.assertEqual(len(frames), 192)
            self.assertLess(max(difference(60, i) for i in range(72, 118)), 1)
            self.assertGreater(difference(60, 150), 10)
            self.assertLess(difference(0, 150), 1)

    def test_rendered_split_and_inset_use_two_views_and_one_continuous_audio_track(self):
        cli = [sys.executable, "-B", str(Path(__file__).resolve().parents[1]
                                        / "scripts/video_script_injection.py")]
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            source, evidence, output, edit = [folder / name for name in
                                             ("source.mkv", "evidence.json", "render.mp4", "edit.json")]
            panorama = ("color=gray:s=360x180:r=30:d=4,"
                        "drawbox=x=145:y=55:w=68:h=68:color=red:t=fill,"
                        "drawbox=x=245:y=55:w=48:h=68:color=blue:t=fill")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", panorama,
                            "-f", "lavfi", "-i", "sine=frequency=437:sample_rate=48000:duration=4",
                            "-c:v", "libx264", "-c:a", "pcm_s16le", str(source)], check=True)
            blue = target("detail", "label", tile=1, span=5, point=.95, sharp=.95)
            one = target("left", "person")
            two = target("right", "person", tile=1)
            rows = [window(0, [one, two], interview=True),
                    window(1, [TABLE, blue], inset_corner="top-left"),
                    window(2, [TABLE, blue], inset_corner="top-left"),
                    window(3, [TABLE, {**blue, "sharp": 0}], inset_corner="top-left")]
            evidence.write_text(json.dumps({"version": 1, "windows": rows}))
            subprocess.run([*cli, "auto-reframe", str(source), "--stitched",
                            "--observations", str(evidence), "--size", "320x180",
                            "--output", str(edit)], check=True, capture_output=True)
            rendered = json.loads(edit.read_text())
            self.assertEqual(rendered["segments"][0]["spherical_layout"]["kind"], "split")
            inset = next(s for s in rendered["segments"] if s.get("spherical_layout", {}).get("kind") == "inset")
            self.assertEqual(inset["start"], 2.5)
            subprocess.run([*cli, "render", str(edit), "--output", str(output)],
                           check=True, capture_output=True)

            def pixel(time, x, y):
                data = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", str(time),
                                                "-i", str(output), "-frames:v", "1",
                                                "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
                pos = (y * 320 + x) * 3
                return data[pos:pos + 3]

            self.assertGreater(pixel(.3, 80, 90)[0], 200)
            self.assertGreater(pixel(.3, 240, 90)[2], 200)
            self.assertLess(pixel(2.4, 55, 40)[2], 200)
            self.assertGreater(pixel(2.6, 55, 40)[2], 200)
            self.assertGreater(pixel(2.4, 160, 90)[0], 200)
            info = json.loads(subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(output)]))
            video, audio = info["streams"]
            self.assertEqual((video["width"], video["height"], int(video["nb_frames"])),
                             (320, 180, 120))
            self.assertEqual(audio["codec_type"], "audio")
            self.assertAlmostEqual(float(audio["duration"]), 4, delta=.04)

            def waveform(file):
                return array("h", subprocess.check_output([
                    "ffmpeg", "-v", "error", "-i", str(file), "-map", "0:a:0", "-ac", "1",
                    "-ar", "48000", "-f", "s16le", "-",
                ]))

            # A frame-aligned camera cut can still fall between container timestamp ticks.
            opening = rendered["segments"][0]
            rendered["segments"][:1] = [{**opening, "end": 7 / 30}, {**opening, "start": 7 / 30}]
            for segment in rendered["segments"]:
                segment["audio"] = {"gain_db": -3}
            edit.write_text(json.dumps(rendered))
            quiet = folder / "quiet.mp4"
            subprocess.run([*cli, "render", str(edit), "--output", str(quiet)],
                           check=True, capture_output=True)
            quieter = waveform(quiet)
            # Changing just one view must keep the same source samples at its cut.
            for segment in rendered["segments"]:
                del segment["audio"]
            rendered["segments"][1]["audio"] = {"gain_db": -3}
            edit.write_text(json.dumps(rendered))
            selective = folder / "selective.mp4"
            subprocess.run([*cli, "render", str(edit), "--output", str(selective)],
                           check=True, capture_output=True)
            selected = waveform(selective)
            for time, gain in ((.1, 0), (.3, -3)):
                begin = round(time * 48000)
                observed = selected[begin:begin + 2400]
                reference = waveform(output)[begin:begin + 2400]
                dot = sum(a * b for a, b in zip(observed, reference))
                ref_energy = sum(a * a for a in reference)
                energy = sum(a * a for a in observed)
                self.assertGreater(dot / math.sqrt(ref_energy * energy), .99)
                self.assertAlmostEqual(10 * math.log10(energy / ref_energy), gain, delta=.15)
            original, result = waveform(source), waveform(output)
            for second in (1, 2, 3):
                center = second * 48000
                start, stop = center - 1200, center + 1200
                expected, actual = original[start:stop], result[start:stop]
                dot = sum(a * b for a, b in zip(expected, actual))
                norm = math.sqrt(sum(x * x for x in expected) * sum(y * y for y in actual))
                self.assertGreater(dot / norm, .99, f"Original audio shifted at {second}s")
                reduced = quieter[start:stop]
                energy = sum(x * x for x in actual)
                reduced_energy = sum(x * x for x in reduced)
                self.assertAlmostEqual(10 * math.log10(reduced_energy / energy), -3, delta=.15)
                similarity = sum(a * b for a, b in zip(actual, reduced)) / math.sqrt(energy * reduced_energy)
                self.assertGreater(similarity, .99, f"Gain adjustment shifted audio at {second}s")

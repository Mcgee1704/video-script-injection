import math
import shutil
import subprocess
import unittest

from scripts import sphere_reframe


WIDTH, HEIGHT, FPS = 96, 54, 12
FRAME_BYTES = WIDTH * HEIGHT * 3
PROJECTION = {"projection": "equirectangular"}
PANORAMA = (
    "color=c=gray:s=360x180:r=12:d=1,"
    "drawbox=x=190:y=53:w=72:h=72:c=red:t=fill,"
    "drawbox=x=160:y=25:w=70:h=27:c=blue:t=fill,"
    "drawbox=x=0:y=70:w=29:h=40:c=white:t=fill,"
    "drawbox=x=331:y=70:w=29:h=40:c=white:t=fill"
)
LATITUDE_GRID = (
    "color=c=black:s=360x180:r=12:d=1,"
    "drawbox=x=168:y=78:w=24:h=24:c=white:t=fill,"
    "drawbox=x=185:y=82:w=5:h=4:c=red:t=fill"
)


def compile_reframe(reframe, **overrides):
    options = dict(width=WIDTH, height=HEIGHT, fps=FPS, duration=1)
    return sphere_reframe.compile_reframe(reframe, **(options | overrides))


def render(reframe, source=PANORAMA, output_format="rawvideo"):
    filtergraph = ",".join(compile_reframe(PROJECTION | reframe))
    return subprocess.check_output([
        "ffmpeg", "-v", "error", "-copyts", "-filter_threads", "1",
        "-f", "lavfi", "-i", source,
        "-vf", filtergraph, "-pix_fmt", "rgb24", "-threads", "1",
        "-fps_mode", "passthrough", "-f", output_format, "-",
    ])


def frames(data):
    return [data[offset:offset + FRAME_BYTES] for offset in range(0, len(data), FRAME_BYTES)]


def pixel(frame, x=WIDTH // 2, y=HEIGHT // 2):
    index = (y * WIDTH + x) * 3
    return tuple(frame[index:index + 3])


class ValidationTests(unittest.TestCase):
    def test_requires_an_explicit_supported_projection(self):
        for value in (None, {}, "equirectangular", {"projection": "dual_fisheye"},
                      {"projection": "equirectangular,negate"}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                compile_reframe(value)

    def test_rejects_malformed_angles_or_unsupported_options(self):
        for value in ({"yaw": "0,negate"}, {"pitch": math.nan}, {"roll": True},
                      {"yaw": 181}, {"pitch": -90}, {"hfov": 180}, {"hfov": 0},
                      {"level": True}, {"keyframes": {}}, {"keyframes": [{"yaw": 30}]},
                      {"keyframes": [{"time": 0.1, "raw": "negate"}]}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                compile_reframe(PROJECTION | value)

    def test_requires_increasing_keyframes_on_distinct_rendered_frames(self):
        for times in ((0,), (1.01,), (0.25, 0.15), (0.1, 0.11), (0.2, 0.2)):
            with self.subTest(times=times), self.assertRaises(ValueError):
                compile_reframe(PROJECTION | {"keyframes": [{"time": time} for time in times]})

    def test_shared_lens_adjustment_range_includes_both_views_and_inherited_keyframes(self):
        views = [{"hfov": 60, "keyframes": [{"time": 1, "hfov": 8}]},
                 {"hfov": 100, "keyframes": [{"time": .5, "pitch": 5}, {"time": 1, "hfov": 116}]}]
        self.assertEqual(sphere_reframe.field_of_view_shift_range(views), [0, 4])
        for camera in views:
            sphere_reframe.shift_field_of_view(camera, 4)
        with self.assertRaises(ValueError):
            sphere_reframe.shift_field_of_view(views[0], -1)
        with self.assertRaises(ValueError):
            sphere_reframe.shift_field_of_view(views[1], 5)

    def test_bounds_active_motion_without_limiting_fixed_views_or_holds(self):
        with self.assertRaisesRegex(ValueError, "moving frames"):
            compile_reframe(PROJECTION | {"keyframes": [{"time": 100, "yaw": 90}]},
                            duration=100)
        self.assertTrue(compile_reframe(PROJECTION | {
            "keyframes": [{"time": 99.5}, {"time": 100, "yaw": 90}],
        }, duration=100))


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
class RenderTests(unittest.TestCase):
    def test_stacked_layout_preserves_camera_order_and_total_height(self):
        layout = {"kind": "stacked", "views": [PROJECTION | {"yaw": 25}, PROJECTION | {"yaw": 180}]}
        graph = sphere_reframe.compile_layout(layout, width=WIDTH, height=HEIGHT, fps=FPS, duration=1)
        raw = subprocess.check_output(["ffmpeg", "-v", "error", "-filter_complex_threads", "1",
                                       "-f", "lavfi", "-i", PANORAMA, "-filter_complex", graph,
                                       "-pix_fmt", "rgb24", "-threads", "1", "-f", "rawvideo", "-"])
        self.assertEqual(len(raw), FPS * FRAME_BYTES)
        for frame in frames(raw):
            red, green, blue = pixel(frame, y=13)
            self.assertGreater(red, max(green, blue) + 100)
            self.assertGreater(min(pixel(frame, y=40)), 220)

    def test_static_pose_looks_right_and_up(self):
        neutral = frames(render({}))[0]
        right = frames(render({"yaw": 40}))[0]
        up = frames(render({"pitch": 50}))[0]
        self.assertTrue(all(110 < channel < 140 for channel in pixel(neutral)))
        r, g, b = pixel(right)
        self.assertGreater(r, 230)
        self.assertLess(max(g, b), 25)
        r, g, b = pixel(up)
        self.assertGreater(b, 230)
        self.assertLess(max(r, g), 25)

    def test_hfov_changes_subject_scale_without_distorting_aspect(self):
        narrow = frames(render({"hfov": 45}, LATITUDE_GRID))[0]
        wide = frames(render({"hfov": 90}, LATITUDE_GRID))[0]
        narrow_width = sum(pixel(narrow, x=x)[0] > 220 for x in range(WIDTH))
        narrow_height = sum(pixel(narrow, y=y)[0] > 220 for y in range(HEIGHT))
        wide_width = sum(pixel(wide, x=x)[0] > 220 for x in range(WIDTH))
        self.assertGreater(narrow_width, wide_width * 1.8)
        self.assertLess(abs(narrow_width - narrow_height), 3)

    def test_roll_rotates_off_axis_detail(self):
        neutral = frames(render({"hfov": 45}, LATITUDE_GRID))[0]
        rolled = frames(render({"roll": 90, "hfov": 45}, LATITUDE_GRID))[0]

        def centroid(frame):
            red = [
                (x, y) for y in range(HEIGHT) for x in range(WIDTH)
                if pixel(frame, x, y)[0] > 180 and pixel(frame, x, y)[1] < 60
            ]
            self.assertTrue(red)
            return tuple(sum(point[i] for point in red) / len(red) for i in range(2))

        x, y = centroid(neutral)
        rotated_x, rotated_y = centroid(rolled)
        self.assertAlmostEqual(rotated_x - WIDTH / 2, y - HEIGHT / 2, delta=2)
        self.assertAlmostEqual(rotated_y - HEIGHT / 2, -(x - WIDTH / 2), delta=2)

    def test_yaw_uses_the_short_path_across_the_seam(self):
        result = frames(render({"yaw": 170, "hfov": 55,
                                "keyframes": [{"time": 1, "yaw": -170}]}))
        self.assertEqual(len(result), FPS)
        self.assertTrue(all(min(pixel(frame)) > 230 for frame in result))
        self.assertEqual(result[0], frames(render({"yaw": 170, "hfov": 55}))[0])
        self.assertEqual(result[-1], frames(render({"yaw": -170, "hfov": 55}))[0])

    def test_camera_eases_into_and_out_of_a_move(self):
        gradient = ("color=c=gray:s=360x180:r=12:d=1,"
                    "geq=lum='16+219*X/W':cb=128:cr=128")
        result = frames(render({"keyframes": [{"time": 1, "yaw": 80}]}, gradient))
        centers = [pixel(frame)[0] for frame in result]
        self.assertEqual(centers, sorted(centers))
        peak_step = centers[6] - centers[5]
        self.assertGreater(peak_step, centers[1] - centers[0] + 3)
        self.assertGreater(peak_step, centers[-1] - centers[-2] + 3)

    def test_delayed_video_keeps_its_timestamps_and_segment_relative_pose(self):
        camera = {"yaw": 30, "keyframes": [{"time": 0.25, "pitch": 30, "yaw": 10}]}
        delayed = PANORAMA + ",trim=start_frame=3"
        late = frames(render(camera, delayed))
        on_time = frames(render(camera))
        self.assertEqual(late, on_time[3:])
        timed = render(camera, delayed, output_format="framehash").decode()
        self.assertEqual(int(timed.splitlines()[10].split(",")[2]), 3)

    def test_dynamic_camera_reaches_exact_pose_then_holds_without_retiming(self):
        initial = {"yaw": 22, "pitch": 4, "roll": -10, "hfov": 85}
        target = {"yaw": 35, "pitch": 28, "roll": 18, "hfov": 52}
        camera = initial | {"keyframes": [{"time": 0.75} | target]}
        result = frames(render(camera))
        self.assertEqual(result[0], frames(render(initial))[0])
        self.assertEqual(result[9:], [frames(render(target))[0]] * 3)
        self.assertNotEqual(result[3], result[6])
        dynamic = render(camera, output_format="framehash").decode().splitlines()
        static = render(initial, output_format="framehash").decode().splitlines()
        self.assertEqual([line.rsplit(",", 1)[0] for line in dynamic],
                         [line.rsplit(",", 1)[0] for line in static])


if __name__ == "__main__":
    unittest.main()

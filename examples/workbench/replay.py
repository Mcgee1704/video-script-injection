"""Render two controlled 360-degree workbench cuts and check their visible landmarks."""

import argparse
import copy
import math
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
CLI = HERE.parents[1] / "scripts/video_script_injection.py"


def measure(movie):
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", movie, "-map", "0:v:0",
                                   "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
    stride = 480 * 270 * 3
    if len(raw) != 144 * stride:
        raise ValueError("Expected six seconds at 24 frames per second")
    areas = []
    for offset in range(0, len(raw), stride):
        frame = raw[offset:offset + stride]
        screw = tool = left = right = 0
        for i, (r, g, b) in enumerate(zip(frame[::3], frame[1::3], frame[2::3])):
            if r > g + 75 and r > b + 75:
                screw += 1
            elif b > r + 65 and b > g + 45:
                tool += 1
            elif g > r + 45 and g > b + 35:
                if i % 480 < 240:
                    left += 1
                else:
                    right += 1
        if min(screw, tool, left, right) < 2:
            raise ValueError(f"Lost a worksite landmark in {movie} at frame {offset // stride}")
        areas.append(screw)
    return areas


def replay(work, seam=False):
    material = work / "material"
    work.mkdir(parents=True, exist_ok=False)
    material.mkdir()
    source = material / "panorama.mp4"
    image = HERE / "landmarks.png"
    observations = json.loads((HERE / "observations.json").read_bytes())
    if seam:
        image = work / "seam.png"
        subprocess.run(["ffmpeg", "-v", "error", "-i", HERE / "landmarks.png", "-filter_complex",
                        "split[a][b];[a]crop=iw/4:ih:3*iw/4:0[right];[b]crop=3*iw/4:ih:0:0[left];"
                        "[right][left]hstack", "-frames:v", "1", image], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-loop", "1", "-framerate", "24", "-i", image,
                    "-t", "6", "-pix_fmt", "yuv420p", source], check=True)
    report = {}
    for name in ("worksite", "looking-away"):
        scenario = copy.deepcopy(observations)
        for window in scenario["windows"]:
            gaze = window["gaze"]
            if name == "looking-away":
                gaze["head"] = [-1, 0, 0]
            if seam:
                for target in window["targets"]:
                    target["tile"] = (target["tile"] + 1) % 4
                for field in ("origin", "head"):
                    x, y, z = gaze[field]
                    gaze[field] = [z, y, -x]
        path = work / f"{name}.json"
        path.write_text(json.dumps(scenario), encoding="utf-8")
        cut = work / name
        subprocess.run([sys.executable, CLI, "first-cut", material, "--stitched", source.name,
                        "--observations", source.name, path, "--size", "480x270", "--fps", "24",
                        "--output", cut], check=True)
        context = json.loads(subprocess.check_output(
            [sys.executable, CLI, "revision-context", cut, "--include-camera"]))
        decision = next(shot["camera_decision"] for shot in context["segments"]
                        if shot["source_seconds"][0] <= 2.75 < shot["source_seconds"][1])
        expected = ("gaze points away from visible contact sites" if name == "looking-away"
                    else "sustained support for the selected target")
        if decision["reason"] != expected or decision["contact"] != 1:
            raise ValueError(f"Revision handoff lost the framing decision in {name}: {decision}")
        areas = measure(cut / "preview.mp4")
        # Measure at export resolution to retain the narrow tool across the panorama seam.
        if name == "looking-away":
            if max(areas) > 270:
                raise ValueError("Sustained contrary gaze must keep the table overview")
        elif max(areas[:60]) > 270 or min(areas[61:117]) < 540 or max(areas[132:]) > 270:
            raise ValueError("Expected overview, sustained detail through a brief glance, then overview")
        report[name] = {"frames": len(areas), "min_screw_pixels": min(areas), "max_screw_pixels": max(areas),
                        "decision_at_2_75s": decision}
    (work / "check.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New output directory")
    work = parser.parse_args().output.resolve()
    replay(work)
    seam = work / "seam"
    replay(seam, seam=True)
    for name in ("worksite", "looking-away"):
        control = json.loads((work / name / "edit.json").read_bytes())["segments"]
        rotated = json.loads((seam / name / "edit.json").read_bytes())["segments"]
        for a, b in zip(control, rotated, strict=True):
            if (a["start"], a["end"]) != (b["start"], b["end"]):
                raise ValueError(f"Seam rotation changed shot timing in {name}")
            x, y = a["reframe"], b["reframe"]
            if (abs(math.remainder(y["yaw"] - x["yaw"] - 90, 360)) > 1e-6
                    or any(abs(x[k] - y[k]) > 1e-6 for k in ("pitch", "hfov"))):
                raise ValueError(f"Seam rotation changed the virtual view in {name}")

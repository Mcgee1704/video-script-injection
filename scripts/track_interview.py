"""Follow two marked interview participants on one perspective tile using patch correlation."""

import argparse
import json
import math
from pathlib import Path
import subprocess

try:
    import numpy as np
except ImportError:
    np = None

if __package__:
    from .auto_reframe import TILE_FOV, TILE_YAWS, tile_box_target
    from .local_model_review import write_json
    from .source_evidence import probe_media
else:
    from auto_reframe import TILE_FOV, TILE_YAWS, tile_box_target
    from local_model_review import write_json
    from source_evidence import probe_media


SIZE = 500
RATE = 8


class Track:
    def __init__(self, target):
        self.target = {key: target[key] for key in ("id", "kind", "tile")}
        self.box = np.array(target["bbox"]) * SIZE
        left, top, right, bottom = self.box
        self.anchors = [(left + (right-left)*u, top + (bottom-top)*v)
                        for u in (.35, .5, .65) for v in (.18, .36, .55)]
        self.offset = np.zeros(2, dtype=int)
        self.last = None
        self.last_index = 0

    def observe(self, frame, index):
        if self.last is not None:
            gap = index - self.last_index
            if gap > RATE:
                return None
            radius = min(24, 8 * gap)
            votes = []
            for anchor in self.anchors:
                x, y = np.rint(anchor + self.offset).astype(int)
                pad = radius + 5
                if min(x, y, SIZE-1-x, SIZE-1-y) < pad:
                    continue
                template = self.last[y-5:y+6, x-5:x+6].astype(np.float32)
                template -= template.mean()
                if template.std() < 8:
                    continue
                search = frame[y-pad:y+pad+1, x-pad:x+pad+1]
                patches = np.lib.stride_tricks.sliding_window_view(search, (11, 11)).astype(np.float32)
                patches -= patches.mean(axis=(-2, -1), keepdims=True)
                energy = (patches**2).sum(axis=(-2, -1)) * (template**2).sum()
                scores = (patches * template).sum(axis=(-2, -1)) / (np.sqrt(energy) + 1e-6)
                dy, dx = np.unravel_index(scores.argmax(), scores.shape)
                if scores[dy, dx] > .75:
                    votes.append((dx-radius, dy-radius))
            if len(votes) < 3:
                return None
            displacement = np.median(votes, axis=0)
            agreeing = np.max(np.abs(votes-displacement), axis=1) <= 3
            if agreeing.sum() < max(3, len(votes)//2 + 1):
                return None
            step = np.rint(np.median(np.asarray(votes)[agreeing], axis=0)).astype(int)
            self.offset += step
        self.last, self.last_index = frame, index
        bounds = (self.box + np.tile(self.offset, 2)) / SIZE
        if min(bounds) < 0 or max(bounds) > 1:
            return None
        return {**self.target, "bbox": bounds.tolist(), "visibility": 1}


def measure(source, seeds):
    duration, video, _ = probe_media(source)
    if video["width"] != 2 * video["height"] or abs(video.get("start_offset_seconds", 0)) > .001:
        raise ValueError("Expected a stitched 2:1 panorama with video starting at source time zero.")
    if len(seeds) != 2 or any(p.get("kind") != "person" or "bbox" not in p for p in seeds):
        raise ValueError("Mark two people with tile-local bounding boxes on the first frame.")
    for p in seeds:
        tile_box_target(p)
        if not isinstance(p.get("id"), str) or not p["id"].strip():
            raise ValueError("Each person needs a stable ID.")
    if seeds[0]["id"] == seeds[1]["id"] or seeds[0]["tile"] != seeds[1]["tile"]:
        raise ValueError("Use distinct person IDs on the same tile.")
    tracks = [Track(p) for p in seeds]
    yaw = TILE_YAWS[seeds[0]["tile"]]
    projection = f"v360=input=e:output=flat:yaw={yaw}:h_fov={TILE_FOV}:v_fov={TILE_FOV}:w={SIZE}:h={SIZE}"
    command = ["ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file", "-i", str(source),
               "-map", f"0:{video['index']}", "-vf", f"fps={RATE}:round=up,{projection}",
               "-pix_fmt", "gray", "-f", "rawvideo", "-"]
    windows = []
    with subprocess.Popen(command, stdout=subprocess.PIPE) as decoder:
        try:
            index = 0
            while raw := decoder.stdout.read(SIZE * SIZE):
                if len(raw) != SIZE * SIZE:
                    raise ValueError("Incomplete decoded tile.")
                start = index / RATE
                if start < duration:
                    frame = np.frombuffer(raw, np.uint8).reshape(SIZE, SIZE)
                    targets = [p for track in tracks if (p := track.observe(frame, index)) is not None]
                    ids = [p["id"] for p in targets]
                    if index % RATE == 0 or ids != [p["id"] for p in windows[-1]["targets"]]:
                        windows.append({"start": start, "interview": True, "targets": targets})
                    else:
                        for old, new in zip(windows[-1]["targets"], targets):
                            old["bbox"] = [fn(a, b) for fn, a, b in zip((min, min, max, max), old["bbox"], new["bbox"])]
                    windows[-1]["end"] = min(duration, (index+1) / RATE)
                index += 1
        finally:
            decoder.stdout.close()
        if decoder.wait():
            raise ValueError("Could not decode the panorama.")
    if not windows or not math.isclose(windows[-1]["end"], duration, abs_tol=.001):
        raise ValueError("The decoded video does not cover its reported duration.")
    windows[-1]["end"] = duration
    return {"version": 1, "windows": windows}


def write_observations(source, seeds, output):
    if np is None:
        raise ValueError("This optional tracker requires NumPy.")
    if output.exists():
        raise ValueError("Choose a new observations file.")
    write_json(output, measure(source, seeds))
    return str(output.resolve())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("seeds", type=Path, help="JSON array with the two marked people")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(write_observations(args.source, json.loads(args.seeds.read_text()), args.output))


if __name__ == "__main__":
    main()

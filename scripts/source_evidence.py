"""Collect local, timecoded evidence from a folder of media."""
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile


VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".mts", ".m2ts", ".mpg", ".mpeg"}
NATIVE_360_EXTENSIONS = {".insv", ".360"}
COLOR_FIELDS = ("color_range", "color_space", "color_transfer", "color_primaries")


def file_sha256(source):
    with source.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_source_transcript(path, source, verified_sha256=None):
    document = json.loads(path.read_text(encoding="utf-8"))
    if "source_hash" in document:
        if verified_sha256 is None:
            verified_sha256 = file_sha256(source)
        if document["source_hash"] != verified_sha256:
            raise ValueError(f"Transcript source_hash does not match the footage: {source.name}")
    return document


def unreviewed_audio(document, duration):
    """Return source-time gaps in explicitly declared audio review coverage."""
    if "reviewed_audio_ranges" not in document:
        return []
    ranges = document["reviewed_audio_ranges"]
    if not isinstance(ranges, list):
        raise ValueError("reviewed_audio_ranges must be a list of source-time intervals.")
    for bounds in ranges:
        if (not isinstance(bounds, list) or len(bounds) != 2
                or any(type(value) not in (int, float) for value in bounds)
                or not 0 <= bounds[0] < bounds[1] <= duration):
            raise ValueError("Each reviewed audio interval must be within the source duration.")
    gaps, cursor = [], 0
    for start, end in sorted(ranges):
        if start > cursor:
            gaps.append([cursor, start])
        cursor = max(cursor, end)
    if cursor < duration:
        gaps.append([cursor, duration])
    return gaps


def probe_media(source, *, format_whitelist=None):
    if not source.is_file():
        raise ValueError(f"Media file does not exist: {source}")
    input_options = ["-protocol_whitelist", "file"]
    if format_whitelist:
        input_options.extend(["-format_whitelist", format_whitelist])
    result = subprocess.run(
        ["ffprobe", "-v", "error", *input_options,
         "-show_format", "-show_streams", "-of", "json", str(source)],
        check=True, capture_output=True, text=True, timeout=30,
    )
    document = json.loads(result.stdout)
    video = next((stream for stream in document["streams"]
                  if stream["codec_type"] == "video"
                  and not stream.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise ValueError("The file contains no usable video stream.")
    # Input -ss is relative to the container origin; stream timestamps need not be.
    container_start = document["format"].get("start_time")
    stream_start = video.get("start_time")
    if stream_start not in (None, "N/A") and container_start not in (None, "N/A"):
        video["start_offset_seconds"] = float(stream_start) - float(container_start)
    duration = video.get("duration")
    if duration in (None, "N/A"):
        duration = document["format"].get("duration", 0)
    else:
        duration = float(duration) + video.get("start_offset_seconds", 0)
    duration = float(duration)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("The video duration is missing or invalid.")
    audio = [stream for stream in document["streams"] if stream["codec_type"] == "audio"]
    # Matroska may report the container origin for video when the first picture
    # falls outside ffprobe's initial analysis window. Use the first packet PTS
    # before deciding whether an input seek would discard early microphone audio.
    formats = document["format"].get("format_name", "").split(",")
    if audio and "matroska" in formats and video.get("start_offset_seconds", 0) == 0:
        packet = subprocess.run(
            ["ffprobe", "-v", "error", *input_options, "-select_streams", str(video["index"]),
             "-read_intervals", "%+#1", "-show_entries", "packet=pts_time", "-of", "json", str(source)],
            check=True, capture_output=True, text=True, timeout=30,
        )
        packets = json.loads(packet.stdout).get("packets", [])
        if packets and packets[0].get("pts_time") not in (None, "N/A") and container_start not in (None, "N/A"):
            video["start_offset_seconds"] = float(packets[0]["pts_time"]) - float(container_start)
    return duration, video, audio


def scan_sources(root, output):
    for directory, folders, files in os.walk(root, followlinks=False):
        location = Path(directory)
        folders[:] = sorted(folder for folder in folders
                            if not folder.startswith(".") and location / folder != output)
        for name in sorted(files):
            source = location / name
            if (not name.startswith(".") and not source.is_symlink() and source.is_file()
                    and source.suffix.lower() in VIDEO_EXTENSIONS | NATIVE_360_EXTENSIONS):
                yield source


def inventory_row(source, root, include_hash):
    relative = source.relative_to(root).as_posix()
    identity = hashlib.sha256(relative.encode("utf-8", errors="surrogateescape")).hexdigest()[:16]
    stat = source.stat()
    row = {
        "clip": f"clip-{identity}", "file": relative,
        "size_bytes": stat.st_size, "modified_ns": stat.st_mtime_ns,
    }
    if include_hash:
        row["sha256"] = file_sha256(source)
    if source.suffix.lower() in NATIVE_360_EXTENSIONS:
        row.update(status="needs_stitching", frames=[])
        return row

    duration, video, audio = probe_media(source)
    side_data = video.get("side_data_list", [])
    spherical = next((entry.get("projection") for entry in side_data
                      if entry.get("side_data_type") == "Spherical Mapping"), None)
    rotation = next((entry.get("rotation") for entry in side_data
                     if entry.get("side_data_type") == "Display Matrix"), None)
    width, height = video["width"], video["height"]
    fps = video.get("avg_frame_rate")
    try:
        if not fps or Fraction(fps) <= 0:
            fps = None
    except (ValueError, ZeroDivisionError):
        fps = None
    row.update(
        status="ready", duration_seconds=round(duration, 6), video_stream=video["index"],
        video_codec=video.get("codec_name"), encoded_size=[width, height],
        picture_start_seconds=max(0, video.get("start_offset_seconds", 0)),
        average_frame_rate=fps, display_rotation_degrees=rotation,
        color={name: video[name] for name in COLOR_FIELDS if name in video},
        # Aspect ratio is a clue worth reviewing, rather than a projection declaration.
        projection_metadata=spherical, wide_frame_review=width >= 2 * height and height > 0,
        audio=[{key: stream[key] for key in ("index", "codec_name", "sample_rate", "channels")
                if key in stream} for stream in audio],
        frames=[],
    )
    return row


def sample_jpeg(source, stream, seek, filters, quality, *, end_seconds=None, time_base=None, format_whitelist=None):
    """Return a projected JPEG and its input frame's container-relative time."""
    # Keep a short preroll to reconstruct transport-stream pictures after a seek.
    preroll = max(0, seek - 5)
    seek_options = ["-ss", f"{preroll:.6f}"] if preroll else []
    formats = ["-format_whitelist", format_whitelist] if format_whitelist else []
    select = f"trim=start={seek:.6f}"
    if end_seconds is not None:
        tick = Fraction(time_base)
        def first_tick_at_or_after(seconds):
            nearest = round(Fraction(seconds) / tick)
            return nearest + int(float(nearest * tick) < seconds)

        select = f"trim=start_pts={first_tick_at_or_after(seek)}:end_pts={first_tick_at_or_after(end_seconds)}"
    graph = f"[0:{stream}]{select},trim=end_frame=1,showinfo,{filters}[out]"
    result = subprocess.run(
        ["ffmpeg", "-v", "info", "-hide_banner", "-nostats", "-nostdin", "-copyts", "-start_at_zero",
         *seek_options, "-protocol_whitelist", "file", *formats, "-i", str(source),
         "-filter_complex_threads", "1", "-filter_complex", graph, "-map", "[out]", "-frames:v", "1",
         "-fps_mode", "passthrough", "-an", "-sn", "-dn", "-map_metadata", "-1",
         "-q:v", str(quality), "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1"],
        check=True, capture_output=True, timeout=45,
    )
    timestamp = re.search(rb"\[Parsed_showinfo_[^\]]+\] n:\s*0 pts:\s*(-?\d+) ", result.stderr)
    time_base = re.search(rb"\[Parsed_showinfo_[^\]]+\] config in time_base: (\d+)/(\d+)", result.stderr)
    if timestamp is None or time_base is None or not result.stdout:
        return None
    # Compare on the same seconds representation returned through MCP so a
    # previously reported frame time can be reused as an exclusive boundary.
    actual = float(Fraction(int(timestamp[1]) * int(time_base[1]), int(time_base[2])))
    if end_seconds is not None and not seek <= actual < end_seconds:
        return None
    return result.stdout, actual


def extract_sample(source, destination, stream, seek):
    frame = sample_jpeg(source, stream, seek, "scale=384:384:force_original_aspect_ratio=decrease", 4)
    if frame is None:
        return None
    data, actual = frame
    with tempfile.TemporaryDirectory(dir=destination.parent) as stage:
        image = Path(stage) / "sample.jpg"
        image.write_bytes(data)
        image.replace(destination)
    return round(actual, 6)


def inspect_sources(args):
    root, output = args.source.resolve(), args.output.resolve()
    if not root.is_dir():
        raise ValueError("Choose a directory of original footage.")
    if not 0 <= args.frames_per_clip <= 12:
        raise ValueError("Choose 0–12 evidence frames per clip.")
    if root == output or output in root.parents:
        raise ValueError("Put the evidence beside or inside the source folder.")
    sources = list(scan_sources(root, output))
    if not sources:
        raise ValueError("No supported video files were found.")
    output.mkdir(parents=True, exist_ok=False)
    if args.frames_per_clip:
        (output / "frames").mkdir()

    rows = []
    for source in sources:
        try:
            row = inventory_row(source, root, args.hash)
        except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
            rows.append({"file": source.relative_to(root).as_posix(), "status": "unreadable",
                         "error": type(error).__name__})
            continue
        rows.append(row)
        if row["status"] != "ready":
            continue
        duration = row["duration_seconds"]
        picture_start = row["picture_start_seconds"]
        sampled_times = set()
        for index in range(args.frames_per_clip):
            seek = picture_start + (duration - picture_start) * (index + 0.5) / args.frames_per_clip
            if args.frames_per_clip == 1 and duration - picture_start < 0.1:
                seek = picture_start
            name = Path("frames") / f"{row['clip']}-{index + 1:02d}.jpg"
            try:
                frame_time = extract_sample(source, output / name, row["video_stream"], seek)
            except (subprocess.SubprocessError, OSError):
                frame_time = None
            if frame_time in sampled_times:
                (output / name).unlink()
                continue
            if frame_time is not None:
                sampled_times.add(frame_time)
                row["frames"].append({"seek_seconds": frame_time, "requested_seconds": round(seek, 6),
                                      "file": name.as_posix()})
            else:
                row.setdefault("missing_frame_seeks", []).append(round(seek, 6))

    with (output / "inventory.json").open("x", encoding="utf-8") as file:
        json.dump({"version": 1, "sources": rows}, file, ensure_ascii=True, indent=2)
        file.write("\n")
    print(output / "inventory.json")


def add_inspect_command(commands):
    inspect = commands.add_parser("inspect", help="Build a local source inventory and timecoded samples")
    inspect.add_argument("source", type=Path, help="Directory of original media")
    inspect.add_argument("--output", type=Path, required=True, help="New evidence directory")
    inspect.add_argument("--frames-per-clip", type=int, default=3, help="Use 0 for a metadata-only pass")
    inspect.add_argument("--hash", action="store_true", help="Compute full SHA-256 source identities")
    inspect.set_defaults(handler=inspect_sources)

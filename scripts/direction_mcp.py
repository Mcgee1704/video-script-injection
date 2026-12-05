# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=1.12,<2"]
# ///
"""Start the editing tools on stdio in a trusted, shared editing workspace."""

from array import array
import base64
import hashlib
import io
import json
import math
from decimal import Decimal
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import wave

from mcp.types import AudioContent, ImageContent, TextContent
from mcp.server.fastmcp import FastMCP
from audio_comparison import compare_audio_protection as compare_protection
from audio_finish import source_clock_filter
from auto_reframe import TILE_FOV, TILE_YAWS, tile_sheet_filters
from dialogue_edges import locate_dialogue, review_dialogue_edges, word_timing_metadata
from direction_audio_review import validate_direction_audio_review
from edit_timeline import frame_sources
from first_cut import framing_check_flags, merge_ranges, withheld_in_segments
from folder_draft import check_source, load_json
from review_context import local_ai_disabled
from revise_cut import rebase_sources, revision_context
from source_evidence import NATIVE_360_EXTENSIONS, file_sha256, probe_media, read_source_transcript, sample_jpeg
from video_script_injection import timed_words, tokens, word_entries
from sphere_reframe import compile_reframe


SOURCE_FORMATS = "mov,matroska,webm,avi,mpeg,mpegts"
ROOT = Path(__file__).resolve().parents[1]
server = FastMCP("In-Camera Direction")


def run_edit(*arguments: str, input_text: str | None = None) -> str:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/video_script_injection.py"), *arguments],
        capture_output=True, text=True, input=input_text,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip()[-2000:] or "The editing command failed.")
    return result.stdout.strip().splitlines()[-1]


@server.prompt()
def direction_editor() -> str:
    """Load the portable editor role and skill for this session."""
    role = (ROOT / "agents/direction-editor.md").read_text(encoding="utf-8")
    skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    sections = [role, skill]
    if local_ai_disabled():
        sections.insert(0, "Local AI is disabled on this editing computer. "
                        "Use the authorized assistant for interpretation. For a spoken revision, "
                        "retrieve the approved request with get_revision_audio, inspect get_revision_context "
                        "and submit decisions with revise_cut. For 360 footage, inspect get_panorama_sample "
                        "and pass your observations or editorial_plan to first_cut. "
                        "Python and FFmpeg can inventory, render and verify here.")
    return "\n\n".join(sections)


@server.tool()
def inspect_footage(source: str, output: str) -> str:
    """Inventory a footage folder and sample frames. Return the inventory path in a fresh directory."""
    return run_edit("inspect", source, "--output", output, "--hash")


@server.tool()
def restore_sources(inventory: str, candidates: str, output: str) -> str:
    """Copy SHA-256 matched originals from an approved search directory into a fresh media folder.
    Place output at the original relative location expected by the transferred edit workspace."""
    return run_edit("restore-sources", inventory, candidates, "--output", output)


def inventory_sources(inventory):
    location = Path(inventory)
    if location.name != "inventory.json":
        raise ValueError("Choose the inventory.json produced by inspect_footage.")
    document = json.loads(location.read_bytes())
    if document.get("version") != 1 or not isinstance(document.get("sources"), list):
        raise ValueError("Expected a version 1 footage inventory.")
    return document["sources"]


@server.tool()
def get_source_catalog(inventory: str, offset: int = 0, limit: int = 50) -> dict:
    """List relative filenames, source durations and available sample times from an approved inventory."""
    if offset < 0 or not 1 <= limit <= 100:
        raise ValueError("Use a nonnegative offset and a limit between 1 and 100.")
    rows = inventory_sources(inventory)
    sources = []
    for row in rows[offset:offset + limit]:
        item = {key: row[key] for key in ("file", "clip", "status", "duration_seconds",
                                          "encoded_size", "picture_start_seconds", "projection_metadata", "sha256") if key in row}
        item["sample_seconds"] = [frame["seek_seconds"] for frame in row.get("frames", [])]
        if "audio" in row:
            item["has_audio"] = bool(row["audio"])
        sources.append(item)
    return {"version": 1, "total": len(rows), "offset": offset, "sources": sources}


@server.tool(structured_output=False)
def get_source_sample(inventory: str, clip: str, sample: int) -> list[TextContent | ImageContent]:
    """Return one approved source JPEG and its source time using the zero-based catalog sample index."""
    row = next((row for row in inventory_sources(inventory) if row.get("clip") == clip), None)
    if not row or not 0 <= sample < len(row.get("frames", [])):
        raise ValueError("Choose a clip and an existing sample index from get_source_catalog.")
    frame = row["frames"][sample]
    directory = Path(inventory).resolve().parent
    path = (directory / frame["file"]).resolve(strict=True)
    if path.parent != directory / "frames" or path.suffix != ".jpg":
        raise ValueError("The sample must be an inventory JPEG in the frames directory.")
    data = path.read_bytes()
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        raise ValueError("The inventory sample is not a complete JPEG.")
    label = {"clip": clip, "sample": sample, "source_seconds": frame["seek_seconds"]}
    return [TextContent(type="text", text=json.dumps(label)),
            ImageContent(type="image", mimeType="image/jpeg", data=base64.b64encode(data).decode("ascii"))]


@server.tool(structured_output=False)
def get_source_frame(source: str, inventory: str, clip: str, start_seconds: float,
                     end_seconds: float) -> list[TextContent | ImageContent]:
    """Return the first original picture in the approved interval [start_seconds, end_seconds).
    Source is the footage directory used for the inventory. The JPEG fits within 640 × 640 pixels."""
    row = next((item for item in inventory_sources(inventory) if item.get("clip") == clip), None)
    if not row or row.get("status") != "ready":
        raise ValueError("Choose a ready clip from get_source_catalog.")
    if not 0 <= start_seconds < end_seconds <= row["duration_seconds"]:
        raise ValueError("Choose a source interval within the inventoried clip.")
    path, _ = check_source(row, Path(source).resolve(strict=True))
    _, video, _ = probe_media(path, format_whitelist=SOURCE_FORMATS)
    frame = sample_jpeg(path, video["index"], start_seconds, "scale=640:640:force_original_aspect_ratio=decrease",
                        3, end_seconds=end_seconds, time_base=video["time_base"], format_whitelist=SOURCE_FORMATS)
    if frame is None:
        raise ValueError("No source picture in the selected interval.")
    data, actual = frame
    label = {"clip": clip, "source_range": [start_seconds, end_seconds], "source_frame_seconds": actual}
    if "sha256" in row:
        label["source_hash"] = row["sha256"]
    return [TextContent(type="text", text=json.dumps(label)),
            ImageContent(type="image", mimeType="image/jpeg", data=base64.b64encode(data).decode("ascii"))]


@server.tool(structured_output=False)
def get_source_audio(source: str, inventory: str, clip: str, start_seconds: float,
                     end_seconds: float) -> list[TextContent | AudioContent]:
    """Return a creator-approved original audio excerpt for this client, up to ten seconds in source time."""
    row = next((item for item in inventory_sources(inventory) if item.get("clip") == clip), None)
    if not row or row.get("status") != "ready" or not row.get("audio"):
        raise ValueError("Choose an inventoried clip with source audio.")
    if not 0 <= start_seconds < end_seconds <= row["duration_seconds"]:
        raise ValueError("Select an interval inside the inventoried source.")
    rate = 48000
    start, end = Decimal(str(start_seconds)), Decimal(str(end_seconds))
    first, last = math.ceil(start * rate), math.floor(end * rate)
    if end - start > 10 or first >= last:
        raise ValueError("Select at least one sample and at most ten seconds of source audio.")
    path, _ = check_source(row, Path(source).resolve(strict=True))
    # Decode on the source clock, including delayed tracks. Round inward at both
    # ends so the payload contains only samples inside the selected interval.
    seek = max(0, first // rate - 1)
    # A video-keyframe seek can discard earlier microphone packets in Matroska.
    # Decode from the container origin while the preroll precedes the first picture.
    _, video, audio = probe_media(path, format_whitelist=SOURCE_FORMATS)
    if seek < video.get("start_offset_seconds", 0):
        seek = 0
    native_rate = int(audio[0]["sample_rate"])
    filters = []
    if native_rate != rate:
        # Keep the original clock and silence unapproved neighbours before
        # resampling. Trimming only the converted signal would mix them in.
        begin = math.ceil((start - seek) * native_rate)
        stop = math.floor((end - seek) * native_rate)
        if begin >= stop:
            raise ValueError("Select at least one complete source sample.")
        filters.extend([source_clock_filter(native_rate), "aformat=channel_layouts=stereo",
                        f"aeval=exprs='if(between(n,{begin},{stop - 1}),val(ch),0)':c=same"])
    seek_args = ["-ss", str(seek)] if seek else []
    offset = seek * rate
    filters.extend([source_clock_filter(rate), f"atrim=start_sample={first-offset}:end_sample={last-offset}"])
    result = subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-xerror", *seek_args, "-protocol_whitelist", "file",
        "-format_whitelist", SOURCE_FORMATS, "-i", str(path),
        "-map", "0:a:0", "-vn", "-af",
        ",".join(filters),
        "-ac", "2", "-f", "s16le", "pipe:1",
    ], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
    if result.returncode or len(result.stdout) != (last - first) * 4:
        raise ValueError("Could not decode the requested source audio interval in full.")
    label = {"clip": clip, "sample_rate": rate, "source_samples": [first, last]}
    return [TextContent(type="text", text=json.dumps(label)), wav_content(result.stdout, rate, 2)]


@server.tool(structured_output=False)
def get_panorama_sample(source: str, source_seconds: float, tile: int | None = None,
                        bbox: list[float] | None = None, end_seconds: float | None = None) -> list[TextContent | ImageContent]:
    """Inspect an approved stitched panorama. Omit tile for a four-view sheet, or select a tile
    (0–3) and optional normalized [left, top, right, bottom] for a closer look at source details.
    Set end_seconds to return only a picture inside [source_seconds, end_seconds)."""
    path = Path(source).resolve(strict=True)
    if path.suffix.lower() in NATIVE_360_EXTENSIONS:
        raise ValueError("Stitch native 360 footage before sampling it.")
    duration, stream, _ = probe_media(path)
    if stream["width"] != 2 * stream["height"]:
        raise ValueError("Choose a confirmed stitched 2:1 panorama.")
    if not 0 <= source_seconds < duration:
        raise ValueError("Choose a source time within the clip.")
    if end_seconds is not None and not source_seconds < end_seconds <= duration:
        raise ValueError("Choose an exclusive end after the start and within the clip.")
    if end_seconds is None and source_seconds < stream.get("start_offset_seconds", 0):
        raise ValueError("No panorama picture is available at this source time.")
    if tile is None:
        if bbox is not None:
            raise ValueError("Choose a tile when requesting a region.")
        graph = tile_sheet_filters()
        label = {"seek_seconds": source_seconds, "tile_order": "row-major",
                 "tile_yaws": TILE_YAWS, "tile_hfov": TILE_FOV}
    else:
        if not 0 <= tile < len(TILE_YAWS):
            raise ValueError("Choose a perspective tile from 0 to 3.")
        box = [0, 0, 1, 1] if bbox is None else bbox
        if len(box) != 4 or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1):
            raise ValueError("Choose a normalized tile bbox [left, top, right, bottom].")
        side = 1024
        left, top = (math.floor(value * side) for value in box[:2])
        right, bottom = (math.ceil(value * side) for value in box[2:])
        filters = compile_reframe({"projection": "equirectangular", "yaw": TILE_YAWS[tile], "hfov": TILE_FOV},
                                  width=side, height=side, fps=1, duration=1)
        filters.extend(["format=yuv444p", f"crop={right-left}:{bottom-top}:{left}:{top}:exact=1"])
        graph = ",".join(filters)
        label = {"seek_seconds": source_seconds, "tile": tile, "tile_yaw": TILE_YAWS[tile],
                 "tile_hfov": TILE_FOV, "tile_size_pixels": side, "crop_pixels": [left, top, right, bottom]}
    frame = sample_jpeg(path, stream["index"], source_seconds, graph, 2, end_seconds=end_seconds,
                        time_base=stream["time_base"])
    if end_seconds is not None:
        label["end_seconds"] = end_seconds
        if frame is None:
            raise ValueError("No panorama picture in the selected interval.")
    if frame is None:
        raise ValueError("No usable panorama frame at the selected time.")
    data, actual = frame
    label["source_frame_seconds"] = actual
    sheet = base64.b64encode(data).decode("ascii")
    label["source_panorama_size_pixels"] = [stream["width"], stream["height"]]
    return [TextContent(type="text", text=json.dumps(label)),
            ImageContent(type="image", mimeType="image/jpeg", data=sheet)]


@server.tool()
def track_interview_pair(source: str, seeds: list[dict], output: str) -> str:
    """Track two people on a stitched panorama. On the first frame mark both on the same
    110-degree tile with id, kind="person", tile and normalized bbox [left, top, right, bottom].
    Return a new server-side observations file for first_cut. Requires NumPy and FFmpeg."""
    from track_interview import write_observations
    return write_observations(Path(source), seeds, Path(output))


@server.tool()
def first_cut(source: str, output: str, transcripts: str | dict[str, dict] | None = None,
              editorial_plan: str | dict | None = None, opening: str = "direction on",
              closing: str = "back to filming", expect_direction: list[str] | None = None,
              stitched: list[str] | None = None, observations: dict[str, str | dict] | None = None,
              vision_model: str | None = None, interview_pair: list[str] | None = None,
              eye_distance: float = 1, expect_direction_count: dict[str, int] | None = None,
              framing_plans: dict[str, str] | None = None, size: str | None = None,
              fps: int | None = None) -> str:
    """Render a verified preview. Pass transcripts as a server directory or timed-word objects keyed by catalog clip ID.
    Pass editorial decisions and per-clip observations as JSON objects or server file paths.
    framing_plans maps source-relative names to existing auto-reframe plan paths on the server.
    size (e.g. 360x640) and fps select delivery dimensions and frame rate.
    eye_distance is the assumed camera-to-eyes distance in metres for panorama framing.
    """
    args = ["first-cut", source, "--output", output, "--hash", "--opening", opening, "--closing", closing]
    args.extend(["--eye-distance", str(eye_distance)])
    if size is not None:
        args.extend(["--size", size])
    if fps is not None:
        args.extend(["--fps", str(fps)])
    for filename, path in (framing_plans or {}).items():
        args.extend(["--framing-plan", filename, path])
    inline = isinstance(editorial_plan, dict)
    if inline:
        args.append("--editorial-plan-stdin")
    elif editorial_plan is not None:
        args.extend(["--editorial-plan", editorial_plan])
    for clip, minimum in (expect_direction_count or {}).items():
        args.extend(["--expect-direction-count", clip, str(minimum)])
    for clip in expect_direction or []:
        args.extend(["--expect-direction", clip])
    if vision_model:
        args.extend(["--vision-model", vision_model])
    for clip in interview_pair or []:
        args.extend(["--interview-pair", clip])
    for clip in stitched or []:
        args.extend(["--stitched", clip])
    with tempfile.TemporaryDirectory() as scratch:
        if isinstance(transcripts, dict):
            directory = Path(scratch) / "transcripts"
            directory.mkdir()
            for clip_id, transcript in transcripts.items():
                if not re.fullmatch(r"clip-[0-9a-f]{16}", clip_id):
                    raise ValueError("Key each timed transcript by the clip ID from get_source_catalog.")
                (directory / f"{clip_id}.json").write_text(json.dumps(transcript, allow_nan=False), encoding="utf-8")
            args.extend(["--transcripts", str(directory)])
        elif transcripts is not None:
            args.extend(["--transcripts", transcripts])
        for index, (clip, evidence) in enumerate((observations or {}).items()):
            if isinstance(evidence, dict):
                path = Path(scratch) / f"observations-{index}.json"
                path.write_text(json.dumps(evidence, allow_nan=False), encoding="utf-8")
                evidence = str(path)
            args.extend(["--observations", clip, evidence])
        return run_edit(*args, input_text=json.dumps(editorial_plan) if inline else None)


@server.tool()
def get_revision_context(base: str, include_camera: bool = False, include_sound: bool = False,
                         include_sync: bool = False, include_joins: bool = False, include_parent: bool = False,
                         include_film_hash: bool = False, include_request: bool = False,
                         include_effects: bool = False, include_parent_shots: bool = False) -> dict:
    """Return source and film times. Optionally include camera geometry, ordered picture effects, sound levels, matched camera times, available roll frames, transitions with film frame ranges, the rendered movie checksum, approved previous request text and interpretation, or the preceding workspace with retained and omitted shot indices. Use include_parent_shots for the mapping without the local path or inventory IDs."""
    return revision_context(Path(base), include_camera, include_sound, include_sync, include_joins, include_parent,
                            include_film_hash, include_request, include_effects, include_parent_shots)


@server.tool()
def get_shot_history(base: str, segment: int) -> dict:
    """Trace one shot to its first cut or inventory insertion, including earlier trim boundaries."""
    workspace = Path(base).resolve()
    seen = set()
    history = []
    while workspace not in seen:
        seen.add(workspace)
        reviewed_preview(str(workspace))
        context = revision_context(workspace, include_parent=True)
        if not 0 <= segment < len(context["segments"]):
            raise ValueError("Choose an existing segment from the revision context.")
        shot = context["segments"][segment]
        history.append({"base": str(workspace), "segment": segment,
                        "source_seconds": shot["source_seconds"], "film_seconds": shot["film_seconds"]})
        if "inventory_clip" in shot:
            history[-1]["inventory_clip"] = shot["inventory_clip"]
        if context["parent"] is None or shot["parent_segment"] is None:
            return {"version": 1, "history": history}
        segment = shot["parent_segment"]
        workspace = Path(context["parent"]["base"])
    raise ValueError("The revision history contains a cycle.")


@server.tool()
def get_unused_takes(base: str) -> dict:
    """Find first-cut omissions and where their footage appears in the requested version."""
    workspace = Path(base).resolve()
    _, current = reviewed_preview(str(workspace))
    uses = {}
    for shot in current["segments"]:
        uses.setdefault(shot["clip"], []).append({
            "segment": shot["segment_index"], "source_seconds": shot["source_range"],
            "film_frames": [shot["start_frame"], shot["end_frame"]],
            "film_seconds": [shot["start_seconds"], shot["end_seconds"]],
        })
    visited = set()
    while workspace not in visited:
        visited.add(workspace)
        review = load_json(workspace / "review.json")
        if "parent" not in review:
            break
        parent = revision_context(workspace, include_parent=True)["parent"]
        workspace = Path(parent["base"])
        reviewed_preview(str(workspace))
    else:
        raise ValueError("The revision history contains a cycle.")

    inventory = (workspace / review["inventory"]).resolve()
    source = (workspace / review["source_root"]).resolve()
    editorial = load_json(workspace / review["editorial_review"]) if review.get("editorial_review") else {}
    rows = {row["clip"]: row for row in inventory_sources(inventory)}
    takes = []
    for entry in editorial.get("unused_takes", []):
        row = rows.get(entry["clip"])
        if (row is None or row.get("status") != "ready" or row["file"] != entry["file"]
                or ("source_hash" in entry and entry["source_hash"] != row.get("sha256"))):
            raise ValueError("The discarded take does not match the first-cut inventory.")
        check_source(row, source)
        takes.append({"clip": row["clip"], "file": row["file"], "reason": entry["reason"],
                      "source_hash": row.get("sha256"), "duration_seconds": row["duration_seconds"],
                      "current_uses": uses.get(row["clip"], []),
                      "sample_seconds": [frame["seek_seconds"] for frame in row.get("frames", [])]})
    return {"first_cut": str(workspace), "inventory": str(inventory), "source": str(source),
            "unused_takes": takes}


def reviewed_preview(base: str):
    workspace = Path(base)
    review = json.loads((workspace / "review.json").read_bytes())
    if review.get("status") != "preview_ready":
        raise ValueError("Choose a verified preview workspace.")
    if review.get("preview") not in ("preview.mp4", "film.mp4"):
        raise ValueError("Choose a rendered preview or reviewed film.")
    preview = workspace / review["preview"]
    if preview.is_symlink() or not preview.is_file():
        raise ValueError("The rendered preview must be present in its review workspace.")
    timeline = json.loads((workspace / review["timeline"]).read_bytes())
    return preview, timeline


@server.tool()
def compare_audio_protection(reference: str, candidate: str) -> dict:
    """Find previously muted or replaced source ranges used as original audio or room tone in another cut."""
    return compare_protection(Path(reference), Path(candidate))


def preview_transcripts(workspace, timeline, review):
    inventory = (workspace / review["inventory"]).resolve()
    rows = {row["clip"]: row for row in load_json(inventory)["sources"]}
    directory = ((workspace / review["transcripts"]).resolve() if "transcripts" in review
                 else inventory.parent.parent / "transcripts")
    source_root = (workspace / review["source_root"]).resolve()
    for clip in dict.fromkeys(s["clip"] for s in timeline["segments"] if s["audio"]["source"] == "original"):
        path = directory / f"{clip}.json"
        if path.parent != directory or path.is_symlink() or not path.is_file():
            yield clip, None
            continue
        source, _ = check_source(rows[clip], source_root)
        transcript = read_source_transcript(path, source, rows[clip].get("sha256"))
        yield clip, transcript


@server.tool()
def find_preview_phrase(base: str, phrase: str) -> dict:
    """Locate an approved exact phrase in the cut's original dialogue. Return times without transcript text."""
    preview, timeline = reviewed_preview(base)
    workspace = preview.parent
    query = tokens(phrase)
    if not query:
        raise ValueError("Supply a phrase containing words.")
    review = load_json(workspace / "review.json")
    matches, missing, timing = {}, [], {}
    for clip, transcript in preview_transcripts(workspace, timeline, review):
        if transcript is None:
            missing.append(clip)
            continue
        timing[clip] = word_timing_metadata(transcript)
        words = list(timed_words(transcript))
        labels = [word[0] for word in words]
        matches[clip] = [(words[i][1], max(word[2] for word in words[i:i + len(query)]))
                         for i, label in enumerate(labels) if label == query[0] and labels[i:i + len(query)] == query]
    locations = locate_dialogue(timeline, matches)
    for location in locations:
        location.update(timing[location["clip"]])
    return {"matches": locations, "missing_transcripts": missing}


@server.tool()
def get_reviewed_dialogue(base: str) -> dict:
    """Return transcript words wholly inside approved original sound in a sound-reviewed film, in film order."""
    preview, timeline = reviewed_preview(base)
    workspace = preview.parent
    review = load_json(workspace / "review.json")
    if not review.get("direction_audio_checked"):
        raise ValueError("Choose a workspace with reviewed original audio from export_reviewed_cut.")
    clips = load_json(workspace / "preview-plan.json")["clips"]
    labels, timing, missing = {}, {}, []
    for clip, transcript in preview_transcripts(workspace, timeline, review):
        if transcript is None:
            missing.append(clip)
            continue
        approved = merge_ranges(clips[clip].get("direction_review", {}).get("approved", []))
        timing[clip] = word_timing_metadata(transcript)
        words = {}
        for start, end, label in word_entries(transcript):
            if any(a <= start < end <= b for a, b in approved):
                words.setdefault((start, end), []).append(label)
        labels[clip] = words
    words = []
    for location in locate_dialogue(timeline, labels):
        clip = location["clip"]
        for label in labels[clip][tuple(location["source_seconds"])]:
            words.append({**location, "word": label, **timing[clip]})
    return {"words": words, "missing_transcripts": missing}


@server.tool()
def get_preview_review(base: str, include_direction_notes: bool = False) -> dict:
    """Locate warnings and withheld audio. Optionally return indexed source-time direction boundaries for sound review."""
    preview, timeline = reviewed_preview(base)
    workspace = preview.parent
    review = json.loads((workspace / "review.json").read_bytes())
    technical = json.loads((workspace / review["technical_review"]).read_bytes())
    withheld = []
    for shot in timeline["segments"]:
        source_start, source_end = shot["source_range"]
        for span in review["audio_withheld_in_preview"].get(shot["clip"], []):
            first = max(source_start, span["start"])
            last = min(source_end, span["end"])
            if first < last:
                samples = shot.get("audio", {}).get("film_samples")
                if samples is None:
                    film_start, film_end = shot["start_seconds"], shot["end_seconds"]
                else:
                    film_start, film_end = (s / timeline["audio_sample_rate"] for s in samples)
                bounds = [min(film_end, film_start + (t - source_start)) for t in (first, last)]
                if bounds[0] < bounds[1]:
                    withheld.append({"segment_index": shot["segment_index"], "reason": span["reason"],
                                     "source_range": [first, last], "film_seconds": bounds})
    result = {"version": 1, "fps": timeline["fps"], "frame_count": timeline["frame_count"],
              "export_status": technical["status"], "technical_warnings": technical["warnings"],
              "edit_warnings": review["warnings"], "dialogue_review": review.get("dialogue_review"),
              "withheld_audio": withheld}
    if include_direction_notes:
        raw_plan = (workspace / "preview-plan.json").read_bytes()
        clips = json.loads(raw_plan)["clips"]
        result["parent_preview_sha256"] = hashlib.sha256(raw_plan).hexdigest()
        result["direction_notes"] = {
            clip_id: [{"index": index, "status": note["status"], "start": note["start"], "end": note["end"]}
                      for index, note in enumerate(clips[clip_id].get("direction_notes", []))]
            for clip_id in dict.fromkeys(shot["clip"] for shot in timeline["segments"])
        }
    return result


@server.tool(structured_output=False)
def get_preview_frame(base: str, frame: int, include_sources: bool = False) -> list[TextContent | ImageContent]:
    """Return one approved rendered picture and its film time. Optionally trace contributing shots through a transition."""
    preview, timeline = reviewed_preview(base)
    fps = timeline["fps"]
    if type(fps) is not int or fps <= 0 or not 0 <= frame < timeline["frame_count"]:
        raise ValueError("Choose an existing preview frame using its zero-based index.")
    # Seek between consecutive frame timestamps so rounding cannot skip the requested frame.
    seek = max(0, (frame - .5) / fps)
    result = subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-ss", f"{seek:.9f}", "-protocol_whitelist", "file",
        "-f", "mov", "-i", str(preview), "-map", "0:v:0", "-frames:v", "1",
        "-vf", "scale=640:640:force_original_aspect_ratio=decrease:force_divisible_by=2",
        "-c:v", "mjpeg", "-q:v", "3", "-f", "image2pipe", "pipe:1",
    ], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
    if result.returncode or not result.stdout:
        raise ValueError("Could not decode the requested preview frame.")
    label = {"frame": frame, "fps": fps, "film_seconds": frame / fps}
    if include_sources:
        label["picture_sources"] = frame_sources(timeline, frame)
    return [TextContent(type="text", text=json.dumps(label)),
            ImageContent(type="image", mimeType="image/jpeg",
                         data=base64.b64encode(result.stdout).decode("ascii"))]


@server.tool(structured_output=False)
def get_preview_audio(base: str, start_frame: int, end_frame: int,
                      include_audio: bool = True) -> list[TextContent | AudioContent]:
    """Measure an approved preview interval of up to ten seconds (exclusive end frame).
    Set include_audio=False to receive only level measurements without a sound recording."""
    preview, timeline = reviewed_preview(base)
    fps = timeline["fps"]
    if not 0 <= start_frame < end_frame <= timeline["frame_count"] or end_frame - start_frame > 10 * fps:
        raise ValueError("Choose a nonempty interval of at most ten seconds within the preview.")
    rate = 48000
    first = round(start_frame * rate / fps)
    last = round(end_frame * rate / fps)
    # Decode some preceding AAC packets to restore the decoder's overlap state.
    seek = max(0, start_frame // fps - 1)
    offset = seek * rate
    audio = subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-ss", str(seek), "-protocol_whitelist", "file",
        "-f", "mov", "-i", str(preview), "-map", "0:a:0", "-vn",
        "-af", f"aresample={rate},atrim=start_sample={first-offset}:end_sample={last-offset}",
        "-ac", "2", "-f", "s16le", "pipe:1",
    ], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
    if audio.returncode or len(audio.stdout) != (last - first) * 4:
        raise ValueError("Could not decode the full requested preview audio interval.")
    label = {"start_frame": start_frame, "end_frame": end_frame, "fps": fps}
    samples = array("h")
    samples.frombytes(audio.stdout)
    if sys.byteorder != "little":
        samples.byteswap()
    power = sum(value * value for value in samples) / (len(samples) * 32768 ** 2)
    label["rms_dbfs"] = 10 * math.log10(power) if power else None
    label["digital_silence"] = power == 0
    metadata = TextContent(type="text", text=json.dumps(label))
    return [metadata, wav_content(audio.stdout, rate, 2)] if include_audio else [metadata]


def wav_content(samples: bytes, rate: int, channels: int) -> AudioContent:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as recording:
        recording.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        recording.writeframes(samples)
    return AudioContent(type="audio", mimeType="audio/wav",
                        data=base64.b64encode(buffer.getvalue()).decode("ascii"))


@server.tool()
def get_revision_transcript(request_audio: str, transcript: str) -> dict:
    """Read an approved saved transcript after matching its audio_sha256 to the original recording."""
    recording = Path(request_audio)
    if not recording.is_file():
        raise ValueError("Choose the original feedback recording.")
    document = load_json(Path(transcript))
    if not isinstance(document, dict) or not isinstance(document.get("text"), str) or not document["text"].strip():
        raise ValueError("Expected a revision transcript with nonempty text.")
    digest = file_sha256(recording)
    if document.get("audio_sha256") != digest:
        raise ValueError("The saved transcript does not match the feedback recording.")
    return {"text": document["text"], "audio_sha256": digest}


@server.tool(structured_output=False)
def get_revision_audio(request_audio: str) -> AudioContent:
    """Return a creator-approved feedback recording (up to two minutes) for an audio-capable client."""
    source = Path(request_audio)
    if not source.is_file():
        raise ValueError("Choose a recorded feedback file in the shared workspace.")
    rate = 16000
    seconds = 120
    with source.open("rb", buffering=0) as stream:
        # Phone recordings may keep the sample index after the audio/video data.
        # Give the MOV demuxer a seekable file, with external tracks disabled.
        box_type = stream.read(8)[4:8]
        stream.seek(0)
        if box_type in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip"):
            input_args = ["-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0",
                          "-use_absolute_path", "0", "-i", str(source.resolve())]
        else:
            input_args = ["-protocol_whitelist", "pipe", "-i", "pipe:0"]
        result = subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-xerror", *input_args, "-map", "0:a:0", "-vn", "-ar", str(rate), "-ac", "1",
            "-t", str(seconds + 1), "-f", "s16le", "pipe:1",
        ], stdin=stream, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
    if result.returncode or not result.stdout:
        raise ValueError("Could not decode the feedback audio. Supply a playable voice note.")
    if len(result.stdout) > seconds * rate * 2:
        raise ValueError("Split feedback longer than two minutes before submitting it.")
    return wav_content(result.stdout, rate, 1)


@server.tool()
def revise_cut(base: str, changes: str | dict, output: str) -> str:
    """Render version 1 changes from an object or server path. Use segment_updates for individual adjustments
    preserving the full sequence, or segments for the complete new shot order. Return the review path."""
    if isinstance(changes, dict):
        return run_edit("revise-cut", base, "--changes-stdin", "--output", output, input_text=json.dumps(changes))
    return run_edit("revise-cut", base, "--changes", changes, "--output", output)


@server.tool()
def export_reviewed_cut(base: str, output: str, parent_preview_sha256: str, sound_reviews: dict[str, dict]) -> dict:
    """Finish the verified picture cut with reviewed source-time audio decisions keyed by clip ID."""
    workspace = Path(base).resolve()
    destination = Path(output).resolve()
    _, timeline = reviewed_preview(str(workspace))
    review = json.loads((workspace / "review.json").read_bytes())
    raw_plan = (workspace / "preview-plan.json").read_bytes()
    if hashlib.sha256(raw_plan).hexdigest() != parent_preview_sha256:
        raise ValueError("Sound review refers to a different preview plan.")
    inventory = json.loads((workspace / review["inventory"]).read_bytes())
    rows = {row["clip"]: row for row in inventory["sources"] if row["status"] == "ready"}
    source_root = (workspace / review["source_root"]).resolve()
    if destination.is_relative_to(source_root):
        raise ValueError("Choose a fresh export folder outside the source material.")
    plan = rebase_sources(json.loads(raw_plan), workspace, destination, source_root, rows, check_source)
    for clip, decision in sound_reviews.items():
        if clip not in plan["clips"] or decision.keys() - {"direction_review", "ambience", "mute"}:
            raise ValueError("Supply only reviewed audio fields for clips in the current picture cut.")
        plan["clips"][clip].update(decision)
    validate_direction_audio_review(plan,
                                    {clip: rows[clip]["duration_seconds"] for clip in plan["clips"]},
                                    {clip: bool(rows[clip]["audio"]) for clip in plan["clips"]})
    destination.mkdir(parents=True, exist_ok=False)
    edit = destination / "edit.json"
    edit.write_text(json.dumps(plan, indent=2), encoding="utf-8")
    movie = destination / "film.mp4"
    run_edit("render", str(edit), "--check-direction-audio", "--timeline", "--output", str(movie))
    report = destination / "export-check.json"
    size = "x".join(map(str, plan["delivery"]["output_size"]))
    run_edit("verify-export", str(movie), *framing_check_flags(plan), "--relative-source", "--size", size, "--fps", str(timeline["fps"]),
             "--duration", str(timeline["duration_seconds"]), "--output", str(report))
    verification = json.loads(report.read_bytes())
    # Keep a revision-ready workspace around the same media export.
    (destination / "preview-plan.json").write_bytes(edit.read_bytes())
    mapping = load_json(movie.with_suffix(".timeline.json"))
    repairs = {clip: [{"start": r["start"], "end": r["end"], "reason": "ambience_replacement"}
                      for r in data.get("ambience", [])] for clip, data in plan["clips"].items()}
    inventory_path = (workspace / review["inventory"]).resolve()
    transcripts = ((workspace / review["transcripts"]).resolve() if "transcripts" in review
                   else inventory_path.parent.parent / "transcripts")
    final_review = {**review, "direction_audio_checked": True, "preview": movie.name,
                    "timeline": movie.with_suffix(".timeline.json").name, "technical_review": report.name,
                    "parent": os.path.relpath(workspace, destination),
                    "inventory": os.path.relpath(inventory_path, destination),
                    "source_root": os.path.relpath(source_root, destination),
                    "transcripts": os.path.relpath(transcripts, destination),
                    "dialogue_review": review_dialogue_edges(mapping, transcripts, load_json),
                    "audio_withheld_in_preview": withheld_in_segments(repairs, plan["segments"])}
    for key in ("editorial_review", "request_transcript"):
        if key in review:
            final_review[key] = os.path.relpath(workspace / review[key], destination)
    changes = {"version": 1, "request": "Apply the reviewed soundtrack.",
               "parent_preview_sha256": parent_preview_sha256,
               "parent_timeline_sha256": revision_context(workspace)["parent_timeline_sha256"],
               "segments": [{"from": i} for i in range(len(plan["segments"]))]}
    final_review["parent_fingerprints"] = {key: changes[key] for key in ("parent_timeline_sha256", "parent_preview_sha256")}
    (destination / "changes.json").write_text(json.dumps(changes, indent=2), encoding="utf-8")
    (destination / "review.json").write_text(json.dumps(final_review, indent=2), encoding="utf-8")
    return {"movie": str(movie), "plan": str(edit), "timeline": str(movie.with_suffix(".timeline.json")),
            "verification": str(report), "status": verification["status"], "warnings": verification["warnings"]}


@server.tool()
def revise_cut_from_voice(base: str, request_audio: str, output: str, local_model: str,
                          language: str | None = None, speech_model: str = "small") -> str:
    """Transcribe a recorded change request and render its revision into a fresh server workspace."""
    if local_ai_disabled():
        raise ValueError("Local AI is disabled. Use get_revision_audio and get_revision_context, "
                         "then submit the assistant’s decisions with revise_cut.")
    provider = os.environ.get("IN_CAMERA_DIRECTION_TRANSCRIBE_PROVIDER")
    if not provider or not Path(provider).is_absolute() or not Path(provider).is_file():
        raise ValueError("Configure IN_CAMERA_DIRECTION_TRANSCRIBE_PROVIDER with the absolute path "
                         "of the server's installed transcription provider.")
    args = ["revise-cut", base, "--request-audio", request_audio, "--local-model", local_model,
            "--transcribe-provider", provider, "--speech-model", speech_model, "--output", output]
    if language:
        args.extend(["--language", language])
    return run_edit(*args)


if __name__ == "__main__":
    server.run(transport="stdio")

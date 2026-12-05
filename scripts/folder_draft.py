"""Build a local first edit in inventory order or an explicitly supplied order."""

import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

if __package__:
    from .sphere_reframe import compile_layout, compile_reframe
    from .source_evidence import NATIVE_360_EXTENSIONS, VIDEO_EXTENSIONS, file_sha256, read_source_transcript, unreviewed_audio
else:
    from sphere_reframe import compile_layout, compile_reframe
    from source_evidence import NATIVE_360_EXTENSIONS, VIDEO_EXTENSIONS, file_sha256, read_source_transcript, unreviewed_audio


CLIP_ID = re.compile(r"clip-[0-9a-f]{16}\Z")


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def check_source(row, root):
    relative = Path(row["file"])
    if relative.is_absolute() or ".." in relative.parts or relative.suffix.lower() not in VIDEO_EXTENSIONS:
        raise ValueError(f"Invalid footage path in the inventory: {row['file']}")
    candidate = root / relative
    try:
        source = candidate.resolve(strict=True)
        current = source.stat()
    except (OSError, RuntimeError) as error:
        raise ValueError(f"Inventory source is unavailable: {relative}. Run inspect again.") from error
    if not source.is_relative_to(root) or source != candidate or not stat.S_ISREG(current.st_mode):
        raise ValueError(f"Expected a regular footage file inside the source folder: {relative}")
    if row.get("size_bytes") != current.st_size or (
            "sha256" not in row and row.get("modified_ns") != current.st_mtime_ns):
        raise ValueError(f"Inventory source changed: {relative}. Run inspect again.")
    if "sha256" in row:
        if file_sha256(source) != row["sha256"]:
            raise ValueError(f"Inventory source hash changed: {relative}. Run inspect again.")
    return source, current


def ready_rows(inventory, reframes):
    if (not isinstance(inventory, dict) or type(inventory.get("version")) is not int
            or inventory["version"] != 1 or not isinstance(inventory.get("sources"), list)):
        raise ValueError("Expected a version 1 source inventory from inspect.")
    ready, excluded = {}, []
    for row in inventory["sources"]:
        if not isinstance(row, dict) or not isinstance(row.get("file"), str):
            raise ValueError("Each inventory source needs a file name.")
        status = row.get("status")
        if status not in ("ready", "unreadable", "needs_stitching"):
            raise ValueError(f"Unknown inventory status for {row['file']}: {status}")
        if status == "ready" and Path(row["file"]).suffix.lower() in NATIVE_360_EXTENSIONS:
            status = "needs_stitching"
        if status == "ready" and row.get("projection_metadata") and row.get("clip") not in reframes:
            status = "needs_reframing"
        clip_id = row.get("clip")
        if status == "ready":
            if not isinstance(clip_id, str) or not CLIP_ID.fullmatch(clip_id) or clip_id in ready:
                raise ValueError(f"Invalid or duplicate inventory clip ID: {clip_id}")
            ready[clip_id] = row
        else:
            item = {key: row[key] for key in ("clip", "file", "error") if key in row}
            excluded.append({**item, "status": status})
    return ready, excluded


def clip_notes(source, clip_id, args, duration, has_audio, find_notes, audio_pauses, mute_end, verified_sha256):
    transcript = args.transcripts / f"{clip_id}.json" if args.transcripts is not None else None
    if transcript is None or not (transcript.exists() or transcript.is_symlink()):
        warnings = [{"clip": clip_id, "code": "transcript_missing"}] if has_audio else []
        return [], [], warnings
    if transcript.is_symlink() or not transcript.is_file():
        raise ValueError(f"Expected a regular transcript file: {transcript}")
    try:
        document = read_source_transcript(transcript, source, verified_sha256)
        notes = find_notes(document, args.opening, args.closing)
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise ValueError(f"Invalid transcript {transcript}: {error}") from error
    for note in notes:
        if note["start"] >= duration or (note["end"] is not None and note["end"] > duration + 0.1):
            raise ValueError(f"Transcript exceeds the video duration: {transcript}")
    resolved = [note for note in notes if note["end"] is not None]
    pauses = audio_pauses(source, duration) if has_audio and resolved else []
    mutes = unreviewed_audio(document, duration)
    warnings = [{"clip": clip_id, "code": "audio_outside_review", "start": start, "end": end}
                for start, end in mutes]
    for note in notes:
        if note["status"] == "missing_open":
            warnings.append({"clip": clip_id, "code": "direction_missing_open", "start": note["start"]})
        if note["end"] is None:
            warnings.append({"clip": clip_id, "code": "direction_unclosed", "start": note["start"]})
            continue
        end = mute_end(note["end"], pauses, duration, note.get("resumes_at"))
        if end <= note["start"]:
            raise ValueError(f"Direction note has no duration: {transcript}")
        mutes.append([note["start"], end])
    return notes, mutes, warnings



def reframe_settings(path, document):
    settings = document.get("framing_analysis")
    if document.get("version") != 1 or not isinstance(settings, dict) or settings.get("version") != 1:
        raise ValueError(f"Expected a version 1 auto-reframe plan: {path}")
    size, fps = settings.get("output_size"), settings.get("fps")
    if (not isinstance(size, list) or len(size) != 2 or
            any(type(axis) is not int or axis < 64 or axis > 32766 or axis % 2 for axis in size) or
            type(fps) is not int or not 6 <= fps <= 240):
        raise ValueError(f"Invalid framing delivery settings: {path}")
    return {"output_size": size, "fps": fps}


def import_reframe(path, source, information, clip_id, verified_sha256):
    document = load_json(path)
    settings = reframe_settings(path, document)
    width, height = settings["output_size"]
    fps = settings["fps"]
    duration, video = information
    if video["width"] != 2 * video["height"] or len(document["clips"]) != 1:
        raise ValueError(f"Expected a single stitched 2:1 source in {path}")
    old_id, original = next(iter(document["clips"].items()))
    if (path.parent / original["file"]).resolve() != source:
        raise ValueError(f"Auto-reframe plan refers to a different source: {path}")
    identity = document["framing_analysis"].get("source_identity")
    if "source_hash" in original:
        if original["source_hash"] != (verified_sha256 or file_sha256(source)):
            raise ValueError(f"Source changed since automatic framing: {source}")
    elif identity is not None:
        current = source.stat()
        if identity != {"size_bytes": current.st_size, "modified_ns": current.st_mtime_ns}:
            raise ValueError(f"Source changed since automatic framing: {source}")

    segments = []
    position = 0.0
    for segment in document["segments"]:
        start, end = segment["start"], segment["end"]
        if (segment["clip"] != old_id or type(start) not in (int, float)
                or type(end) not in (int, float) or not abs(position - start) < 1e-6
                or not math.isfinite(end) or not start < end <= duration + 1e-6):
            raise ValueError(f"Expected contiguous source-time framing in {path}")
        options = {"width": width, "height": height, "fps": fps, "duration": end - start}
        if ("reframe" in segment) == ("spherical_layout" in segment):
            raise ValueError(f"Expected exactly one virtual camera layout per segment: {path}")
        if "reframe" in segment:
            compile_reframe(segment["reframe"], **options)
        else:
            compile_layout(segment["spherical_layout"], **options)
        fields = ("reframe", "spherical_layout", "framing_diagnostics")
        segments.append({"clip": clip_id, "start": start, "end": end,
                         **{key: segment[key] for key in fields if key in segment}})
        position = end
    if not segments or abs(position - duration) > 1e-6:
        raise ValueError(f"Framing plan must cover the entire inventory clip: {path}")
    return original, segments, settings


def draft_folder(args, find_notes, probe_media, audio_pauses, mute_end):
    root = args.source.resolve()
    if not root.is_dir():
        raise ValueError("Choose a directory of original footage.")
    if args.transcripts is not None and not args.transcripts.is_dir():
        raise ValueError("Choose a directory of word-timed transcripts.")
    # Validate the markers even when none of the selected clips has a transcript.
    find_notes({"words": []}, args.opening, args.closing)
    inventory = load_json(args.inventory)
    reframes = {clip_id: Path(path).resolve() for clip_id, path in args.reframe}
    if len(reframes) != len(args.reframe):
        raise ValueError("Supply at most one framing plan per inventory clip.")
    ready, excluded = ready_rows(inventory, reframes)
    selected = args.clip if args.clip is not None else list(ready)
    if len(set(selected)) != len(selected):
        raise ValueError("Choose each clip ID at most once in the draft order.")
    for clip_id in selected:
        if clip_id not in ready:
            raise ValueError(f"Clip ID is absent or unavailable for drafting: {clip_id}")

    if reframes.keys() - set(selected):
        raise ValueError("Each framing plan must refer to a selected, ready inventory clip.")
    clips, segments, warnings = {}, [], []
    delivery = None
    plan_directory = args.output.resolve().parent
    for clip_id in selected:
        row = ready[clip_id]
        source, before = check_source(row, root)
        try:
            duration, video, audio = probe_media(source)
        except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
            raise ValueError(f"Cannot probe {row['file']}. Run inspect again.") from error
        if (abs(duration - row["duration_seconds"]) > 0.000001
                or video["index"] != row["video_stream"]):
            raise ValueError(f"Inventory video metadata changed: {row['file']}. Run inspect again.")
        spherical = any(item.get("side_data_type") == "Spherical Mapping"
                        for item in video.get("side_data_list", []))
        framing_path = reframes.get(clip_id)
        if spherical and framing_path is None:
            excluded.append({"clip": clip_id, "file": row["file"], "status": "needs_reframing"})
            continue
        notes, mutes, review = clip_notes(
            source, clip_id, args, duration, bool(audio), find_notes, audio_pauses, mute_end, row.get("sha256"),
        )
        clip_segments = [{"clip": clip_id, "start": 0.0, "end": duration}]
        source_hash = row.get("sha256")
        if framing_path is not None:
            framed, clip_segments, settings = import_reframe(
                framing_path, source, (duration, video), clip_id, source_hash)
            source_hash = framed.get("source_hash", source_hash)
            if delivery is not None and delivery != settings:
                raise ValueError("Use the same output dimensions and frame rate for all framing plans.")
            delivery = settings
            # A second transcript may cover only part of the same recording.
            for note in framed["direction_notes"]:
                if note not in notes:
                    notes.append(note)
            notes.sort(key=lambda note: note["start"])
            inherited_gaps = unreviewed_audio(framed, duration)
            for start, end in inherited_gaps:
                warning = {"clip": clip_id, "code": "audio_outside_review", "start": start, "end": end}
                if warning not in review:
                    review.append(warning)
            mutes = [list(bounds) for bounds in sorted(set(map(tuple, mutes + framed["mute"] + inherited_gaps)))]
            for note in notes:
                if note["status"] in {"unclosed", "missing_open"}:
                    warning = {"clip": clip_id, "code": "direction_" + note["status"], "start": note["start"]}
                    if warning not in review:
                        review.append(warning)
        after = source.stat()
        if not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
            raise ValueError(f"Inventory source changed while drafting: {row['file']}. Run inspect again.")
        clips[clip_id] = {"file": os.path.relpath(source, plan_directory), "direction_notes": notes, "mute": mutes}
        if source_hash is not None:
            clips[clip_id]["source_hash"] = source_hash
        segments.extend(clip_segments)
        warnings.extend(review)
        if row.get("wide_frame_review") and framing_path is None:
            warnings.append({"clip": clip_id, "code": "wide_frame_review"})

    for item in excluded:
        print(f"Excluded {item['file']} ({item['status']}).", file=sys.stderr)
    if not segments:
        raise ValueError("The inventory has no selected sources available for drafting.")
    warning_text = {
        "audio_outside_review": "audio outside the declared review intervals is muted",
        "transcript_missing": "no transcript supplied. Recorded direction may still be audible.",
        "direction_unclosed": "an unresolved direction note remains audible in the editable draft",
        "direction_missing_open": "a closing marker has no matching opening; review the preceding audio",
        "wide_frame_review": "check framing before export",
    }
    plan = {"version": 1, "clips": clips, "segments": segments,
            "draft_review": {"excluded_sources": excluded, "warnings": warnings}}
    if delivery:
        plan["framing_analysis"] = {"version": 1, **delivery}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(plan, file, indent=2)
        file.write("\n")
    for item in warnings:
        spot = f" at {item['start']:.3f}s" if "start" in item else ""
        print(f"Review {item['clip']}{spot}: {warning_text[item['code']]}", file=sys.stderr)
    print(args.output)


def add_draft_command(commands, find_notes, probe_media, audio_pauses, mute_end):
    draft = commands.add_parser("draft", help="Lay out full clips in a first edit from an inspect inventory")
    draft.add_argument("inventory", type=Path, help="Version 1 inventory generated by inspect")
    draft.add_argument("--source", type=Path, required=True, help="Original footage root used by inspect")
    draft.add_argument("--output", type=Path, required=True, help="New version 1 plan JSON")
    draft.add_argument("--transcripts", type=Path, help="Directory with word-timed <clip-id>.json files")
    draft.add_argument("--clip", action="append", metavar="CLIP_ID", help="Repeat in the desired clip order")
    draft.add_argument("--reframe", action="append", nargs=2, default=[], metavar=("CLIP_ID", "PLAN"),
                       help="Reuse a matching auto-reframe plan for a selected inventory clip")
    draft.add_argument("--opening", default="direction on")
    draft.add_argument("--closing", default="back to filming")
    draft.set_defaults(handler=lambda args: draft_folder(args, find_notes, probe_media, audio_pauses, mute_end))

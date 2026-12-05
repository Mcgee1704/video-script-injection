"""Orchestrate the existing local editing commands for a reviewable folder preview."""

import json
import math
import os
from pathlib import Path
import shutil
import sys

if __package__:
    from .folder_draft import reframe_settings
    from .render_storage import DEFAULT_RESERVE_MIB, check_workspace_space
    from .dialogue_edges import review_dialogue_edges
    from .agent_edit import apply_agent_plan, check_pinned_sources
    from .editorial_cut import assemble_first_cut
else:
    from folder_draft import reframe_settings
    from render_storage import DEFAULT_RESERVE_MIB, check_workspace_space
    from dialogue_edges import review_dialogue_edges
    from agent_edit import apply_agent_plan, check_pinned_sources
    from editorial_cut import assemble_first_cut


def merge_ranges(ranges):
    merged = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(end, merged[-1][1])
        else:
            merged.append([start, end])
    return merged


def withheld_in_segments(restrictions, segments):
    """Report source seconds withheld in the pictures that survived the edit."""
    selected = {}
    for segment in segments:
        selected.setdefault(segment["clip"], []).append((segment["start"], segment["end"]))
    report = {}
    for clip, spans in selected.items():
        covered = merge_ranges(spans)
        retained = []
        for reason in restrictions.get(clip, []):
            for first, last in covered:
                start, end = max(first, reason["start"]), min(last, reason["end"])
                if start < end:
                    retained.append({**reason, "start": start, "end": end})
        if retained:
            report[clip] = retained
    return report


def preview_edit(edit, inventory_rows):
    """Keep the original edit available while withholding uncertain preview audio."""
    withheld = {}
    missing = {item["clip"] for item in edit["draft_review"]["warnings"]
               if item["code"] == "transcript_missing"}
    unmatched = {item["clip"] for item in edit["draft_review"]["warnings"]
                 if item["code"] == "expected_direction_not_found"}
    outside_review = {(w["clip"], w["start"], w["end"]) for w in edit["draft_review"]["warnings"]
                      if w["code"] == "audio_outside_review"}
    clips = {}
    for clip_id, clip in edit["clips"].items():
        row = inventory_rows[clip_id]
        if not row.get("audio"):
            clips[clip_id] = clip
            continue
        duration = row["duration_seconds"]
        restrictions = [(max(0, start), min(duration, end),
                         "speech_not_reviewed" if (clip_id, start, end) in outside_review else "direction_cue")
                        for start, end in clip.get("mute", [])]
        for note in clip["direction_notes"]:
            if note["status"] in {"unclosed", "inferred"}:
                restrictions.append((note["start"], duration, "unconfirmed_direction_boundary"))
        if clip_id in missing:
            restrictions = [(0, duration, "speech_not_reviewed")]
        elif clip_id in unmatched:
            restrictions = [(0, duration, "expected_direction_not_found")]
        if restrictions:
            withheld[clip_id] = [{"start": start, "end": end, "reason": reason}
                                 for start, end, reason in restrictions]
        clips[clip_id] = {**clip, "mute": merge_ranges((start, end)
                                                      for start, end, _ in restrictions)}
    return {**edit, "clips": clips}, withheld


def stage_transcripts(args, rows, workspace, dispatch, paths):
    transcripts = workspace / "transcripts"
    transcripts.mkdir()
    for row in rows:
        clip_id = row["clip"]
        target = transcripts / f"{clip_id}.json"
        source = paths[clip_id]
        supplied = args.transcripts / target.name if args.transcripts else None
        if supplied is not None and (supplied.exists() or supplied.is_symlink()):
            if supplied.is_symlink() or not supplied.is_file():
                raise ValueError(f"Expected a regular transcript file: {supplied}")
            shutil.copyfile(supplied, target)
        elif args.transcribe_provider and row.get("audio"):
            language = ["--language", args.language] if args.language else []
            dispatch("transcribe", source, "--provider", args.transcribe_provider,
                     "--model", args.speech_model, *language, "--output", target)
    return transcripts


def neutral_observations(duration):
    return {"version": 1, "windows": [{"start": 0.0, "end": duration, "targets": []}]}


def stage_framing(args, rows, panorama_ids, supplied, workspace, transcripts, dispatch, paths, save):
    directory = workspace / "framing"
    reframes, neutral = [], []
    for row in rows:
        clip_id = row["clip"]
        if clip_id not in panorama_ids:
            continue
        directory.mkdir(exist_ok=True)
        plan = directory / f"{clip_id}.json"
        transcript = transcripts / f"{clip_id}.json"
        evidence = ["--transcript", transcript] if transcript.is_file() else []
        if "sha256" in row:
            evidence.append("--hash")
        if clip_id in supplied:
            evidence += ["--observations", supplied[clip_id]]
        elif args.vision_model:
            evidence += ["--model", args.vision_model, "--port", args.port]
            if row["file"] in args.interview_pair:
                evidence.append("--interview-pair")
            if args.cache:
                evidence += ["--cache", args.cache]
        else:
            observations = directory / f"{clip_id}.observations.json"
            save(observations, neutral_observations(row["duration_seconds"]))
            evidence += ["--observations", observations]
            neutral.append(clip_id)
        dispatch("auto-reframe", paths[clip_id], "--stitched", *evidence,
                 "--opening", args.opening, "--closing", args.closing,
                 "--size", args.size, "--fps", args.fps, "--eye-distance", args.eye_distance, "--output", plan)
        reframes.extend(("--reframe", clip_id, plan))
    return reframes, neutral


def framing_check_flags(plan):
    return ["--check-borders"] if any("reframe" in s or "spherical_layout" in s for s in plan["segments"]) else []


def render_preview(workspace, preview, dispatch, read, save, reserve_mib, transcripts, check_audio=False):
    preview_plan = workspace / "preview-plan.json"
    save(preview_plan, preview)
    output = workspace / "preview.mp4"
    report = workspace / "export-check.json"
    audio_flags = ["--check-direction-audio"] if check_audio else []
    dispatch("render", preview_plan, "--timeline", *audio_flags, "--reserve-mib", str(reserve_mib), "--output", output)
    timeline = output.with_suffix(".timeline.json")
    mapping = read(timeline)
    duration = mapping["duration_seconds"]
    size = "x".join(map(str, preview["delivery"]["output_size"]))
    dispatch("verify-export", output, *framing_check_flags(preview), "--relative-source", "--size", size, "--fps", preview["delivery"]["fps"],
             "--duration", f"{duration:.6f}", "--output", report)
    return {"preview": output.name, "timeline": timeline.name, "technical_review": report.name,
            "transcripts": os.path.relpath(transcripts, workspace),
            "dialogue_review": review_dialogue_edges(mapping, transcripts, read)}


def first_cut(args, dispatch, read, save, check_source):
    source, workspace = args.source.resolve(), args.output.resolve()
    if not source.is_dir():
        raise ValueError("Choose an existing footage folder.")
    if source.is_relative_to(workspace) or workspace.is_relative_to(source):
        raise ValueError("Place the first-cut workspace beside the footage folder.")
    if args.transcripts is not None and not args.transcripts.is_dir():
        raise ValueError("Choose a directory of word-timed transcripts.")
    if args.transcribe_provider is not None and not args.transcribe_provider.is_file():
        raise ValueError("Choose an existing local transcription provider.")
    imported = {}
    for filename, path in args.framing_plan:
        if filename in imported:
            raise ValueError("Supply at most one framing plan per source.")
        path = Path(path).resolve()
        settings = reframe_settings(path, read(path))
        dimensions = "x".join(map(str, settings["output_size"]))
        if ((args.size and args.size.lower() != dimensions)
                or (args.fps is not None and args.fps != settings["fps"])):
            raise ValueError("Framing plans and preview must use the same dimensions and frame rate.")
        args.size, args.fps = dimensions, settings["fps"]
        imported[filename] = path
    args.size = args.size if args.size is not None else "1920x1080"
    args.fps = args.fps if args.fps is not None else 30
    size = args.size.lower().split("x")
    if len(size) != 2 or any(not axis.isascii() or not axis.isdigit() or
                             not 64 <= int(axis) <= 32766 or int(axis) % 2 for axis in size):
        raise ValueError("Choose even output dimensions such as 1920x1080.")
    args.size = "x".join(size)
    if not 6 <= args.fps <= 240:
        raise ValueError("Choose an output rate from 6 to 240 fps.")
    if not .1 <= args.eye_distance <= 20:
        raise ValueError("Choose a camera-to-eyes distance from 0.1 to 20 metres.")
    has_plan = args.editorial_plan is not None or args.editorial_plan_stdin
    if has_plan:
        plan = json.load(sys.stdin) if args.editorial_plan_stdin else read(args.editorial_plan)
        if not isinstance(plan, dict):
            raise ValueError("Supply the editorial plan as a version 1 JSON object.")
    if (args.brief is not None or args.scene_model or args.target_seconds is not None) and not (args.editorial_model or has_plan):
        raise ValueError("Supply an agent --editorial-plan or an optional --editorial-model.")
    if args.brief is not None and not args.brief.strip():
        raise ValueError("Describe what the viewer should see or understand in the cut.")
    if args.target_seconds is not None and (not math.isfinite(args.target_seconds) or args.target_seconds <= 0):
        raise ValueError("The target length must be a positive number of seconds.")

    if args.interview_pair and not args.vision_model:
        raise ValueError("--interview-pair requires --vision-model.")
    check_workspace_space(workspace, args.reserve_mib)
    expected_files = dict.fromkeys(args.expect_direction, 1)
    for path, raw in args.expect_direction_count:
        if not raw.isascii() or not raw.isdigit() or int(raw) < 1:
            raise ValueError("Expected direction count must be a positive integer.")
        expected_files[path] = max(expected_files.get(path, 0), int(raw))
    workspace.mkdir(parents=True, exist_ok=False)
    evidence = workspace / "evidence"
    inspect_options = ["--hash"] if args.hash or has_plan else []
    dispatch("inspect", source, "--output", evidence, *inspect_options)
    inventory = evidence / "inventory.json"
    ready = [row for row in read(inventory)["sources"] if row["status"] == "ready"]
    by_file = {row["file"]: row for row in ready}
    if has_plan:
        check_pinned_sources(plan, by_file)
    if set(args.stitched) - by_file.keys():
        raise ValueError("Each --stitched path must name a ready file relative to the footage folder.")
    if any(path not in by_file or not by_file[path].get("audio") for path in expected_files):
        raise ValueError("Each --expect-direction path must name a ready source with audio.")
    expected_direction = {by_file[path]["clip"]: count for path, count in expected_files.items()}
    # Check against the same source identity and path rules used by the folder draft.
    paths = {row["clip"]: check_source(row, source)[0] for row in ready}
    panorama_ids = {row["clip"] for row in ready if row["projection_metadata"] == "equirectangular"}
    panorama_ids.update(by_file[path]["clip"] for path in args.stitched)
    if imported.keys() - by_file.keys():
        raise ValueError("Each framing plan must name a ready file relative to the footage folder.")
    if imported.keys() & ({name for name, _ in args.observations} | set(args.interview_pair)):
        raise ValueError("Choose one camera plan or one source of framing observations per panorama.")
    imported_ids = {by_file[name]["clip"] for name in imported}
    panorama_ids.update(imported_ids)
    supplied = {}
    for filename, observations in args.observations:
        row = by_file.get(filename)
        if row is None or row["clip"] not in panorama_ids:
            raise ValueError("Each observation file must refer to a declared stitched panorama.")
        if row["clip"] in supplied:
            raise ValueError("Supply at most one observation file per panorama.")
        supplied[row["clip"]] = Path(observations)
    for filename in args.interview_pair:
        if filename not in by_file or by_file[filename]["clip"] not in panorama_ids:
            raise ValueError("Each --interview-pair path must identify a stitched panorama.")
        if by_file[filename]["clip"] in supplied:
            raise ValueError("Choose supplied observations or a live interview scan for each panorama.")
    transcripts = stage_transcripts(args, ready, workspace, dispatch, paths)
    reframes, neutral = stage_framing(args, ready, panorama_ids - imported_ids, supplied, workspace, transcripts,
                                     dispatch, paths, save)

    for filename, path in imported.items():
        reframes.extend(("--reframe", by_file[filename]["clip"], path))
    edit_path = workspace / "edit.json"
    dispatch("draft", inventory, "--source", source, "--transcripts", transcripts, *reframes,
             "--opening", args.opening, "--closing", args.closing, "--output", edit_path)
    edit = read(edit_path)
    draft_clips = edit["clips"]
    rows = {row["clip"]: row for row in ready}
    editorial = None
    if has_plan:
        edit, editorial = apply_agent_plan(edit, rows, plan, args.fps)
        editorial.update({"brief": args.brief, "target_seconds": args.target_seconds})
    elif args.editorial_model:
        edit, editorial = assemble_first_cut(args, edit, rows, workspace, transcripts, paths, read)
    omitted_sources = {}
    for clip_id in draft_clips.keys() - edit["clips"].keys():
        clip = draft_clips[clip_id]
        if "source_hash" in clip:
            record = {field: clip[field] for field in ("source_hash", "direction_notes", "mute")}
            if clip_id in panorama_ids:
                record["projection"] = "equirectangular"
            omitted_sources[clip_id] = record
    if omitted_sources:
        save(evidence / "omitted-source-plans.json", omitted_sources)
    if editorial:
        save(workspace / "editorial.json", editorial)
    for clip_id in sorted(expected_direction.keys() & edit["clips"].keys()):
        found = sum(note["status"] != "missing_open" for note in edit["clips"][clip_id]["direction_notes"])
        if found < expected_direction[clip_id]:
            warning = {"clip": clip_id, "code": "expected_direction_not_found"}
            if expected_direction[clip_id] > 1:
                warning.update(minimum_expected=expected_direction[clip_id], found=found)
            edit["draft_review"]["warnings"].append(warning)
    preview, withheld = preview_edit(edit, rows)
    # Keep one exact frame grid for the preview and future revisions.
    delivery = {"version": 1, "output_size": list(map(int, size)), "fps": args.fps}
    edit["delivery"] = delivery
    preview["delivery"] = delivery
    temporary = workspace / "edit-with-delivery.json"
    save(temporary, edit)
    temporary.replace(edit_path)
    artifacts = render_preview(workspace, preview, dispatch, read, save, args.reserve_mib, transcripts)
    review = {
        "version": 1, "status": "preview_ready", "edit_plan": edit_path.name,
        **artifacts, "inventory": str(inventory.relative_to(workspace)),
        "source_root": os.path.relpath(source, workspace),
        "picture_order": "editorial selection" if editorial else "inventory order",
        "default_forward_overviews": sorted({segment["clip"] for segment in edit["segments"]
                                             if segment["clip"] in neutral
                                             and not segment.get("editorial", {}).get("camera_override")}),
        "audio_withheld_in_preview": withheld_in_segments(withheld, preview["segments"]), **edit["draft_review"],
    }
    if editorial:
        review["editorial_review"] = "editorial.json"
        review["editorial_summary"] = editorial["summary"]
    save(workspace / "review.json", review)
    print(workspace / "review.json")


def add_first_cut_command(commands, dispatch, read, save, check_source):
    parser = commands.add_parser("first-cut", help="Build and verify a local first-cut preview from a footage folder")
    parser.add_argument("source", type=Path)
    parser.add_argument("--reserve-mib", type=int, default=DEFAULT_RESERVE_MIB,
                        help="Free space to retain on the workspace filesystem during rendering")
    parser.add_argument("--output", type=Path, required=True, help="New workspace beside the footage folder")
    parser.add_argument("--transcripts", type=Path, help="Existing word-timed transcripts named by inventory clip ID")
    parser.add_argument("--transcribe-provider", type=Path, help="Local provider for missing transcripts")
    parser.add_argument("--hash", action="store_true", help="Verify original contents across workspace transfers with SHA-256")
    parser.add_argument("--speech-model", default="small")
    parser.add_argument("--language", help="Language code for local transcription")
    parser.add_argument("--stitched", action="append", default=[], metavar="RELATIVE_FILE",
                        help="Declare a stitched panorama that lacks equirectangular metadata")
    parser.add_argument("--framing-plan", action="append", nargs=2, default=[],
                        metavar=("RELATIVE_FILE", "PLAN"), help="Reuse a matching auto-reframe plan and its delivery settings")
    parser.add_argument("--observations", action="append", nargs=2, default=[],
                        metavar=("RELATIVE_FILE", "JSON"), help="Agent observations for a stitched panorama")
    parser.add_argument("--eye-distance", type=float, default=1, help="Assumed camera-to-eyes distance in metres")
    parser.add_argument("--vision-model", help="Optional Ollama model for virtual camera selection")
    parser.add_argument("--interview-pair", action="append", default=[], metavar="RELATIVE_FILE",
                        help="Use the vision model to frame two interviewees together in this panorama")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--editorial-plan", type=Path, help="Source-time decisions from any editing agent")
    selection.add_argument("--editorial-plan-stdin", action="store_true", help="Read source-time decisions as JSON from stdin")
    selection.add_argument("--editorial-model", help="Optional Ollama model for scene selection and order")
    parser.add_argument("--scene-model", help="Optional smaller local vision model for scene observations")
    parser.add_argument("--brief", help="What viewers should see, feel or understand")
    parser.add_argument("--target-seconds", type=float, help="Desired length for scene selection")
    parser.add_argument("--cache", type=Path, help="Local model observation cache")
    parser.add_argument("--port", type=int, default=11434)
    parser.add_argument("--expect-direction", action="append", default=[], metavar="RELATIVE_FILE",
                        help="Withhold preview audio if this source has no recognized direction note")
    parser.add_argument("--expect-direction-count", action="append", nargs=2, default=[],
                        metavar=("RELATIVE_FILE", "MINIMUM"),
                        help="Withhold this source's preview audio when fewer direction notes are found")
    parser.add_argument("--opening", default="direction on")
    parser.add_argument("--closing", default="back to filming")
    parser.add_argument("--size", help="Output dimensions (default 1920x1080 or imported framing size)")
    parser.add_argument("--fps", type=int, help="Output frame rate (default 30 or imported framing rate)")
    parser.set_defaults(handler=lambda args: first_cut(args, dispatch, read, save, check_source))

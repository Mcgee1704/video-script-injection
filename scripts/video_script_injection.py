#!/usr/bin/env python3
"""Find spoken direction ranges and render a local edit plan."""

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from decimal import Decimal

if __package__:
    from .audio_comparison import compare_audio_protection
    from .ambience_candidates import add_ambience_candidates_command
    from .auto_reframe import add_auto_reframe_command
    from .audio_finish import SAMPLE_RATE, repair_track, source_clock_filter, tone_filters, validate_replacements
    from .audio_transitions import join_audio, validate_audio_joins
    from .direction_audio_review import validate_direction_audio_review
    from .edit_timeline import build_edit_timeline
    from .export_quality import add_verify_command
    from .first_cut import add_first_cut_command
    from .folder_draft import add_draft_command, check_source
    from .local_model_review import add_review_model_command
    from .picture_transitions import render_picture_joins, validate_picture_joins
    from .render_storage import DEFAULT_RESERVE_MIB, RenderStorage
    from .review_context import add_review_command, local_ai_disabled
    from .revise_cut import add_revise_cut_command
    from .source_evidence import add_inspect_command, file_sha256, probe_media, read_source_transcript
    from .sphere_reframe import compile_layout, compile_reframe
    from .visual_effects import compile_effects
else:
    from audio_comparison import compare_audio_protection
    from ambience_candidates import add_ambience_candidates_command
    from auto_reframe import add_auto_reframe_command
    from audio_finish import SAMPLE_RATE, repair_track, source_clock_filter, tone_filters, validate_replacements
    from audio_transitions import join_audio, validate_audio_joins
    from direction_audio_review import validate_direction_audio_review
    from edit_timeline import build_edit_timeline
    from export_quality import add_verify_command
    from first_cut import add_first_cut_command
    from folder_draft import add_draft_command, check_source
    from local_model_review import add_review_model_command
    from picture_transitions import render_picture_joins, validate_picture_joins
    from render_storage import DEFAULT_RESERVE_MIB, RenderStorage
    from review_context import add_review_command, local_ai_disabled
    from revise_cut import add_revise_cut_command
    from source_evidence import add_inspect_command, file_sha256, probe_media, read_source_transcript
    from sphere_reframe import compile_layout, compile_reframe
    from visual_effects import compile_effects


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def run(*arguments):
    return subprocess.check_output([str(arg) for arg in arguments], text=True)


def media_info(path):
    duration, video, audio = probe_media(path)
    return duration, video["index"], bool(audio)


def tokens(text):
    return re.findall(r"[^\W_]+", text.casefold())


def word_entries(document):
    words = document["words"]
    if not isinstance(words, list):
        raise ValueError("Transcript needs a list of timed words")
    last_start = 0
    for word in words:
        start, end = float(word["start"]), float(word["end"])
        if not (math.isfinite(start) and math.isfinite(end) and last_start <= start <= end):
            raise ValueError("Transcript word times must be finite and ordered")
        last_start = start
        yield start, end, word["word"].strip()


def timed_words(document):
    for start, end, label in word_entries(document):
        for token in tokens(label):
            yield token, start, end, label


def marker_at(words, index, marker):
    group = words[index:index + len(marker)]
    return ([word[0] for word in group] == marker
            and all(right[1] - left[2] <= 0.8 for left, right in zip(group, group[1:])))


def note_text(words):
    # A source word can yield several normalized tokens, for example "wide-angle".
    original_words = dict.fromkeys((start, end, text) for _, start, end, text in words)
    return " ".join(text for _, _, text in original_words)


# Viewer-facing phrases in German and English. Require a completed sentence
# and a pause so an ordinary continuation of the direction stays ambiguous.
VLOG_RESUMPTION = re.compile(
    r"(?:(?:und|so|and) )?(?:"
    r"(?:hier|jetzt) geht (?:es|unser(?:e)? (?:spaziergang|tour|reise)|der vlog) weiter"
    r"|(?:schaut|seht) mal|wie ihr seht|(?:da vorne|hier) seht ihr|willkommen zurück"
    r"|(?:wir sind jetzt|jetzt sind wir)"
    r"|welcome back|as you can see|take a look|(?:now )?we are (?:back|at|here)"
    r"|(?:here|now) we (?:go|continue)"
    r")\b"
)


def note_without_closing_marker(words, opened, content, stop):
    for index in range(content + 1, stop):
        previous = words[index - 1]
        current = words[index]
        if current[1] - previous[2] < 0.35 or not previous[3].endswith((".", "!", "?")):
            continue
        if current[3].startswith(('"', "'", "„", "“", "‘", "»", "«")):
            continue
        following = " ".join(word[0] for word in words[index:min(index + 12, stop)])
        if VLOG_RESUMPTION.match(following):
            return {"start": opened, "end": previous[2],
                    "text": note_text(words[content:index]), "status": "inferred",
                    "resumes_at": current[1]}
    return {"start": opened, "end": None, "text": note_text(words[content:stop]),
            "status": "unclosed"}


def find_notes(document, opening, closing):
    start_marker, end_marker = tokens(opening), tokens(closing)
    if not start_marker or not end_marker or start_marker == end_marker:
        raise ValueError("Choose two distinct spoken markers")
    words = list(timed_words(document))
    notes = []
    opened = None
    content = 0
    last_close = 0.0
    index = 0
    while index < len(words):
        if marker_at(words, index, start_marker):
            if opened is not None:
                notes.append(note_without_closing_marker(words, opened, content, index))
            opened = words[index][1]
            index += len(start_marker)
            content = index
        elif marker_at(words, index, end_marker):
            end = words[index + len(end_marker) - 1][2]
            if opened is not None:
                notes.append({"start": opened, "end": end,
                              "text": note_text(words[content:index]), "status": "closed"})
            elif end > last_close:
                # The opening might be absent from the recording or its transcript.
                notes.append({"start": last_close, "end": end, "text": "", "status": "missing_open"})
            last_close = max(last_close, end)
            opened = None
            index += len(end_marker)
        else:
            index += 1
    if opened is not None:
        notes.append(note_without_closing_marker(words, opened, content, len(words)))
    return notes


def save_new(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as file:
        json.dump(document, file, ensure_ascii=False, indent=2)
        file.write("\n")


def audio_pauses(source, duration):
    result = subprocess.run([
        "ffmpeg", "-hide_banner", "-nostdin", "-protocol_whitelist", "file", "-i", str(source), "-map", "0:a:0",
        "-af", "silencedetect=noise=-38dB:d=0.07", "-f", "null", "-",
    ], check=True, capture_output=True, text=True)
    pauses = []
    opened = None
    for kind, value in re.findall(r"silence_(start|end):\s*(-?\d+(?:\.\d+)?)", result.stderr):
        if kind == "start":
            opened = float(value)
        elif opened is not None:
            pauses.append((opened, float(value)))
            opened = None
    if opened is not None:
        pauses.append((opened, duration))
    return pauses


def mute_end(end, pauses, duration, resumes_at=None):
    if resumes_at is None:
        resumes_at = duration
    limit = min(duration, resumes_at, end + 0.20)
    for start, stop in pauses:
        if start > limit:
            break
        if stop > end and start < stop:
            # Give low-energy final consonants room inside the measured pause.
            point = min(start + 0.08, stop - 0.015, limit)
            if point > end and point >= start + 0.01:
                return round(point, 6)
    return min(end, duration)


def prepare(args):
    clips, segments = {}, []
    for index, (source, transcript) in enumerate(args.clip, 1):
        source = Path(source).resolve()
        duration, _, has_audio = media_info(source)
        notes = [] if transcript == "-" else find_notes(
            read_source_transcript(Path(transcript), source), args.opening, args.closing
        )
        clip_id = f"clip-{index}"
        for note in notes:
            if note["start"] >= duration or (note["end"] is not None
                                             and note["end"] > duration + 0.1):
                raise ValueError(f"Transcript exceeds the video duration: {source}")
        resolved = [note for note in notes if note["end"] is not None]
        pauses = audio_pauses(source, duration) if has_audio and resolved else []
        clips[clip_id] = {
            "file": str(source),
            "direction_notes": notes,
            "mute": [[note["start"], mute_end(note["end"], pauses, duration,
                                              note.get("resumes_at"))]
                     for note in resolved],
        }
        segments.append({"clip": clip_id, "start": 0.0, "end": duration})
    save_new(args.output, {"version": 1, "clips": clips, "segments": segments})
    print(args.output)


def transcribe_words(source, provider, model, language, scratch):
    source = source.resolve(strict=True)
    if not provider.is_file():
        raise ValueError("Choose an existing transcription provider.")
    audio = run("ffprobe", "-v", "error", "-protocol_whitelist", "file", "-select_streams", "a:0",
                "-show_entries", "stream=index", "-of", "csv=p=0", source)
    if not audio.strip():
        raise ValueError("The transcription source has no audio stream.")
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vsi-transcript-", dir=scratch) as work:
        command = [
            sys.executable, str(provider.resolve()), str(source),
            "--model", model, "--edit-dir", work,
        ]
        if language:
            command += ["--language", language]
        env = os.environ.copy()
        env.setdefault("CUDA_VISIBLE_DEVICES", "")
        subprocess.run(command, check=True, capture_output=True, text=True, env=env)
        document = read_json(Path(work) / "transcripts" / f"{source.stem}.json")
        list(timed_words(document))
        return document


def transcribe(args):
    target = args.output.resolve()
    if target.exists():
        raise ValueError(f"Output already exists: {target}")
    document = transcribe_words(args.source, args.provider, args.model, args.language, target.parent)
    save_new(target, document)
    print(target)


def extract_frames(args):
    source = args.source.resolve()
    target = args.output.resolve()
    if target.exists() or args.max_frames < 1:
        raise ValueError("Choose a new output file and a positive frame limit")
    media_info(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="vsi-frames-", dir=target.parent))
    staged = work / source.name
    try:
        staged.symlink_to(source)
        provider_output = work / "report.json"
        subprocess.run([
            sys.executable, str(args.provider.resolve()), str(staged),
            "--no-transcribe", "--mode", args.mode, "--max-frames", str(args.max_frames),
            "--quiet", "--output", str(provider_output),
        ], check=True)
        document = read_json(provider_output)
        if not document.get("frames"):
            raise ValueError("OpenMontage produced no frames")
        provider_output.unlink()
        staged.unlink()
        document["video"] = str(source)
        save_new(target, document)
    except (OSError, ValueError, subprocess.CalledProcessError):
        shutil.rmtree(work)
        raise
    print(target)


def detect_shots(args):
    output = args.output.resolve()
    if output.exists():
        raise ValueError(f"Output already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vsi-shots-", dir=output.parent) as work:
        staged = Path(work) / "shots.json"
        subprocess.run([args.provider, "shots", str(args.source.resolve()),
                        "-o", str(staged), "--json"], check=True, stdout=subprocess.DEVNULL)
        save_new(output, read_json(staged))
    print(output)


def sphere_plan(args):
    from kinocut import Client

    source = args.source.resolve()
    if args.output.exists() or source.suffix.lower() != ".mp4":
        raise ValueError("Choose a new plan output and a stitched 360 MP4 source")
    media_info(source)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    board = Path(tempfile.mkdtemp(prefix="vsi-360-", dir=args.output.parent))
    try:
        plan = Client().propose_360_assembly(str(source), goal=args.goal,
                                             storyboard_dir=str(board), allow_cloud=False)
        if plan.get("artifact_kind") != "360_assembly_plan":
            raise ValueError(f"Kinocut could not propose a 360 assembly: {plan}")
        save_new(args.output, plan)
    except (OSError, ValueError, RuntimeError):
        shutil.rmtree(board)
        raise
    print(args.output)


def sphere_render(args):
    from kinocut import Client

    if args.output.suffix.lower() != ".mp4" or args.output.exists():
        raise ValueError("Choose a new .mp4 output")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    client = Client()
    plan = client.decide_360_assembly(read_json(args.plan), "approve")
    with tempfile.TemporaryDirectory(prefix="vsi-360-render-", dir=args.output.parent) as work:
        staged = Path(work) / "reframed.mp4"
        receipt = client.render_360_assembly(plan, str(staged))
        if not staged.is_file():
            raise ValueError(f"Kinocut could not render the 360 assembly: {receipt}")
        media_info(staged)
        os.link(staged, args.output)
    print(args.output)


def interval(bounds, duration):
    start, end = map(float, bounds)
    if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end <= duration + 0.001):
        raise ValueError(f"Invalid range {bounds!r} for {duration:.3f}-second clip")
    return start, min(end, duration)


def segment_audio_filters(start, end, mutes, audio_effects):
    length = end - start
    audio = [source_clock_filter(SAMPLE_RATE), "aformat=channel_layouts=stereo", "apad"]
    overlaps = [
        f"(gte(t,{max(first - start, 0):.6f})*lt(t,{min(last - start, length):.6f}))"
        for first, last in mutes if first < end and start < last
    ]
    if overlaps:
        muted = "+".join(overlaps)
        channels = "|".join(f"if({muted},0,val({index}))" for index in range(2))
        mute_filter = f"aeval=exprs='{channels}':c=same,aformat=channel_layouts=stereo"
        audio.append(mute_filter)
    audio.extend(audio_effects)
    if overlaps and audio_effects:
        audio.append(mute_filter)
    return ",".join(audio)


@dataclass(frozen=True)
class SplitTiming:
    origin: float
    first_frame: int
    end_frame: int
    audio_seconds: float


def contiguous_frame_ranges(jobs, fps):
    """Assign both sides of fractional source splits to one CFR frame clock."""
    ranges = [None] * len(jobs)
    first = 0
    while first < len(jobs):
        stop = first + 1
        while stop < len(jobs) and jobs[stop][0] == jobs[first][0] and jobs[stop][2] == jobs[stop - 1][3]:
            stop += 1
        origin = jobs[first][2]
        edges = [(jobs[i][3] - origin) * fps for i in range(first, stop)]
        if any(abs(edge - round(edge)) > 1e-7 for edge in edges[:-1]):
            previous = 0
            for i, edge in enumerate(edges, first):
                last = math.floor(edge + 0.5)
                # Keep interior audio edits sample-timed. The end of the run is
                # padded/trimmed to its final picture boundary during audio assembly.
                audio_end = origin + last / fps if i == stop - 1 else jobs[i][3]
                ranges[i] = SplitTiming(origin, previous, last, audio_end - jobs[i][2])
                previous = last
        first = stop
    return ranges


def render_segment(source, output, start, end, stream, has_audio, mutes, size, fps,
                   video_effects, audio_effects, repaired, projection, storage, frame_range=None, disable_reordering=False, video_start=None):
    width, height = size
    length = end - start
    fit = [f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2",
           f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2", "setsar=1"]
    clock = f"fps={fps}"
    picture_start = start
    seek_options = []
    origin = frame_range.origin if frame_range else start
    late_picture = video_start is not None and origin < video_start
    if late_picture:
        # Preserve source audio before the camera starts. Seeking the container
        # here can skip those packets up to its first video keyframe.
        black_frames = math.ceil((video_start - origin) * fps - 1e-9)
        clock += f",setpts=PTS-STARTPTS,tpad=start={black_frames}:start_mode=add"
        if frame_range:
            clock += (f",trim=start_frame={frame_range.first_frame}:end_frame={frame_range.end_frame}"
                      ",setpts=PTS-STARTPTS")
    elif frame_range:
        # Normalize before trimming so every piece selects from the same frame sequence.
        # Seek whole seconds along that clock. Keep decoder preroll so VFR
        # holds that started before the seek survive the fps filter.
        skip_seconds = max(0, frame_range.first_frame // fps - 1)
        if skip_seconds:
            seek_options.append("-noaccurate_seek")
        picture_start = frame_range.origin + skip_seconds
        first = frame_range.first_frame - skip_seconds * fps
        last = frame_range.end_frame - skip_seconds * fps
        clock += f":start_time=0,trim=start_frame={first}:end_frame={last},setpts=PTS-STARTPTS"
    elif video_start is not None and start > video_start and abs(start * fps - round(start * fps)) > 1e-7:
        # Keep the preceding source picture available to fps at an off-grid cut.
        # Negative preroll frames are discarded after resampling the picture clock.
        seek_options.append("-noaccurate_seek")
        clock += ",trim=start_pts=0"
    if not late_picture:
        seek_options.extend(["-ss", f"{picture_start:.6f}"])
    command = ["ffmpeg", "-v", "error", "-nostdin", *seek_options,
               "-protocol_whitelist", "file", "-i", str(source)]
    audio_seek = audio_seek_start(start)
    separate_audio = repaired is not None or (
        has_audio and not late_picture and (picture_start != start or audio_seek != start or "-noaccurate_seek" in seek_options)
    )
    if separate_audio:
        command += ["-ss", f"{audio_seek:.6f}", "-protocol_whitelist", "file", "-i", str(repaired or source)]
    elif not has_audio:
        command += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    if isinstance(projection, str):
        effects = ",".join(video_effects or ["null"])
        command += ["-filter_complex_threads", "1", "-filter_complex",
                    f"[0:{stream}]{clock},{projection},{effects}[picture]", "-map", "[picture]"]
    else:
        command += ["-map", f"0:{stream}", "-vf", ",".join([clock, *(projection or fit), *video_effects])]
    audio_filter = segment_audio_filters(start, end, mutes, audio_effects)
    if late_picture and has_audio and not separate_audio:
        audio_filter = source_audio_trim(start) + audio_filter
    elif separate_audio and audio_seek != start:
        audio_filter = source_audio_trim(start - audio_seek) + audio_filter
    if frame_range:
        # Sound changes keep their sample-time boundaries even between picture frames.
        audio_filter += f",atrim=end_sample={round(end * SAMPLE_RATE) - round(start * SAMPLE_RATE)}"
    else:
        command += ["-t", f"{length:.6f}"]
    if disable_reordering:
        command += ["-bf", "0"]
    command += [
        "-map", "0:a:0" if has_audio and not separate_audio else "1:a:0", "-af", audio_filter,
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "fast",
        "-c:a", "pcm_s16le", str(output),
    ]
    storage.run(command)


def remaining_mutes(mutes, repairs):
    remaining = []
    for start, end in mutes:
        first = math.floor(Decimal(str(start)) * SAMPLE_RATE)
        last = math.ceil(Decimal(str(end)) * SAMPLE_RATE)
        if any(first < repair.donor_end + repair.fade and repair.donor_start - repair.fade < last
               for repair in repairs):
            raise ValueError("An ambience donor and its fades must stay outside every mute range.")
        if any(repair.start <= first and last <= repair.end for repair in repairs):
            continue
        if any(first < repair.end and repair.start < last for repair in repairs):
            raise ValueError("An ambience repair must cover a whole mute range or stay outside it.")
        remaining.append((start, end))
    return remaining


def count_video_frames(path):
    count = int(run("ffprobe", "-v", "error", "-protocol_whitelist", "file",
                    "-select_streams", "v:0", "-count_frames",
                    "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", path))
    if count < 1:
        raise ValueError("A rendered video has no decoded frames.")
    return count


def audio_seek_start(start):
    # A millisecond container clock can round a seek between ticks. Select the
    # remainder on the decoded sample clock after seeking a nearby whole second.
    return start if abs(start * 1000 - round(start * 1000)) < 1e-7 else math.floor(start)


def mask_before_resampling(source, rate, duration, mutes, output, storage):
    # The resampling filter mixes neighbouring samples. Remove protected samples
    # on the source clock before converting to the renderer's 48 kHz clock.
    intervals = []
    for start, end in mutes:
        first = math.floor(Decimal(str(start)) * rate)
        stop = math.ceil(Decimal(str(end)) * rate)
        intervals.append(f"between(n,{first},{stop - 1})")
    muted = "+".join(intervals)
    filters = (f"{source_clock_filter(rate)},aformat=channel_layouts=stereo,"
               f"aeval=exprs='if({muted},0,val(ch))':c=same,aresample={SAMPLE_RATE}")
    storage.check(math.ceil(duration * SAMPLE_RATE) * 4 + 128)
    storage.run(["ffmpeg", "-v", "error", "-nostdin", "-xerror", "-protocol_whitelist", "file",
                 "-i", source, "-map", "0:a:0", "-af", filters, "-t", f"{duration:.9f}",
                 "-c:a", "pcm_s16le", "-rf64", "auto", output])


def source_audio_trim(start):
    # Restore the container clock before selecting samples from an unseeked input.
    return f"{source_clock_filter(SAMPLE_RATE)},atrim=start_sample={round(start * SAMPLE_RATE)},asetpts=PTS-STARTPTS,"


def continuous_camera_audio(jobs, pieces, lengths, repaired, folder, storage, *, video_starts, align=False):
    """Reuse one uninterrupted audio decode across successive virtual-camera views."""
    groups = []
    for index, (clip_id, _, start, _, _, has_audio, _, _, sound, projection) in enumerate(jobs):
        contiguous = index > 0 and abs(jobs[index - 1][3] - start) < 1e-6
        if (contiguous and has_audio and projection and clip_id not in repaired
                and jobs[index - 1][0] == clip_id and jobs[index - 1][8] == sound
                and jobs[index - 1][9]):
            groups[-1].append(index)
        else:
            groups.append([index])
    if len(groups) == len(jobs) and not align:
        return None

    audio_sources, durations = [], []
    for group in groups:
        first, last = group[0], group[-1]
        duration = sum(lengths[index] for index in group)
        if first == last:
            audio_sources.append(pieces[first])
        else:
            clip_id, source, start, _, _, _, mutes, _, sound, _ = jobs[first]
            end = jobs[last][3]
            audio = folder / f"camera-audio-{first}.wav"
            late_picture = video_starts[clip_id] is not None and start < video_starts[clip_id]
            audio_seek = 0 if late_picture else audio_seek_start(start)
            seek = [] if late_picture else ["-ss", f"{audio_seek:.6f}"]
            audio_filter = segment_audio_filters(start, end, mutes, sound)
            if start != audio_seek or late_picture:
                audio_filter = source_audio_trim(start - audio_seek) + audio_filter
            storage.run([
                "ffmpeg", "-v", "error", "-nostdin", *seek,
                "-protocol_whitelist", "file", "-i", str(source), "-map", "0:a:0",
                "-af", audio_filter,
                "-t", f"{end - start:.6f}", "-c:a", "pcm_s16le", audio,
            ])
            audio_sources.append(audio)
        durations.append(duration)
    joined = folder / "continuous-camera-audio.wav"
    join_audio(audio_sources, durations, [], joined, storage=storage)
    return joined


def render(args):
    if args.output.suffix.lower() != ".mp4":
        raise ValueError("Render output must have an .mp4 extension")
    if args.output.exists():
        raise ValueError(f"Output already exists: {args.output}")
    timeline = args.output.with_suffix(".timeline.json") if args.timeline else None
    if timeline and os.path.lexists(timeline):
        raise ValueError(f"Timeline output already exists: {timeline}")
    plan = read_json(args.plan)
    delivery = plan.get("delivery")
    settings = delivery or plan.get("framing_analysis", {})
    planned_size = settings.get("output_size")
    planned_fps = settings.get("fps")
    args.fps = args.fps if args.fps is not None else (planned_fps or 30)
    if planned_fps and args.fps != planned_fps:
        raise ValueError("Use the frame rate recorded in the edit plan")
    size = (tuple(int(axis) for axis in args.size.lower().split("x")) if args.size else
            tuple(planned_size or [1920, 1080]))
    if planned_size and list(size) != planned_size:
        raise ValueError("Use the output size recorded in the edit plan")
    if len(size) != 2 or any(axis < 2 or axis % 2 for axis in size) or args.fps < 1:
        raise ValueError("Use a positive frame rate and an even size such as 1920x1080")
    if plan["version"] != 1 or not plan["segments"]:
        raise ValueError("Expected a version 1 plan with at least one segment")
    clips = {}
    checked_sources = {}
    video_starts = {}
    native_masks = {}
    jobs = []
    joins = plan.get("audio_joins", [])
    picture_joins = plan.get("picture_joins", [])
    for segment in plan["segments"]:
        clip_id = segment["clip"]
        if clip_id not in clips:
            clip = plan["clips"][clip_id]
            source = (args.plan.resolve().parent / clip["file"]).resolve()
            if "source_hash" in clip:
                before = source.stat()
                if file_sha256(source) != clip["source_hash"]:
                    raise ValueError(f"Edit plan source_hash does not match the footage: {source.name}")
                checked_sources[source] = before
            duration, video, audio_tracks = probe_media(source)
            stream, audio = video["index"], bool(audio_tracks)
            video_starts[clip_id] = video.get("start_offset_seconds")
            mutes = [interval(bounds, duration) for bounds in clip["mute"]]
            ambience = clip.get("ambience", [])
            repairs = validate_replacements(duration, ambience) if ambience != [] else ()
            if repairs and not audio:
                raise ValueError("An ambience repair needs a source audio track.")
            if audio and mutes:
                rate = int(audio_tracks[0]["sample_rate"])
                if rate != SAMPLE_RATE:
                    native_masks[clip_id] = rate, mutes
            if repairs:
                mutes = remaining_mutes(mutes, repairs)
            clips[clip_id] = source, duration, stream, audio, mutes, ambience
        source, duration, stream, audio, mutes, _ = clips[clip_id]
        start, end = interval((segment["start"], segment["end"]), duration)
        if end - start < 1 / args.fps - 1e-8:
            raise ValueError("An output segment must span at least one frame")
        picture = compile_effects(segment.get("effects", []), width=size[0],
                                  height=size[1], fps=args.fps, duration=end - start)
        sound = tone_filters(segment.get("audio", {}))
        projection = compile_reframe(segment["reframe"], width=size[0], height=size[1],
                                     fps=args.fps, duration=end - start) if "reframe" in segment else []
        if "spherical_layout" in segment:
            if "reframe" in segment:
                raise ValueError("Choose one spherical layout per segment")
            projection = compile_layout(segment["spherical_layout"], width=size[0],
                                        height=size[1], fps=args.fps, duration=end - start, normalized=True)
        jobs.append((clip_id, source, start, end, stream, audio, mutes, picture, sound, projection))
    if args.check_direction_audio:
        validate_direction_audio_review(
            plan, {clip_id: clip[1] for clip_id, clip in clips.items()},
            {clip_id: clip[3] for clip_id, clip in clips.items()},
        )
    planned_lengths = [job[3] - job[2] for job in jobs]
    if joins != []:
        validate_audio_joins(planned_lengths, joins)
    if picture_joins != []:
        validate_picture_joins(planned_lengths, args.fps, picture_joins)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    storage = RenderStorage(args.output.parent, args.reserve_mib)
    storage.check()
    with tempfile.TemporaryDirectory(prefix="vsi-", dir=args.output.parent) as temp:
        folder = Path(temp)
        repaired = {}
        for index, (clip_id, clip) in enumerate(clips.items()):
            source, duration, _, _, _, ambience = clip
            if clip_id in native_masks:
                rate, masks = native_masks[clip_id]
                masked = folder / f"protected-{index}.wav"
                mask_before_resampling(source, rate, duration, masks, masked, storage)
                source = repaired[clip_id] = masked
            if ambience:
                target = folder / f"ambience-{index}.wav"
                repair_track(source, duration, ambience, target, storage=storage)
                repaired[clip_id] = target
        pieces = []
        # MOV keeps an exact frame grid for planned rates such as 24 fps.
        # FFmpeg 6 rounds Matroska packet times to milliseconds before concatenation.
        frame_ranges = contiguous_frame_ranges(jobs, args.fps)
        fractional_splits = any(frame_ranges)
        # A one-frame piece has no B-frame delay. Use the same decode clock across
        # the splice so the concat demuxer does not clamp the following DTS.
        disable_reordering = (len(jobs) > 1 and not picture_joins
                              and any((job[3] - job[2]) * args.fps < 3 for job in jobs))
        extension = "mov" if planned_fps or fractional_splits else "mkv"
        for index, (clip_id, source, start, end, stream, audio, mutes, picture, sound, projection) in enumerate(jobs):
            target = folder / f"{index}.{extension}"
            render_segment(source, target, start, end, stream, audio,
                           mutes, size, args.fps, picture, sound, repaired.get(clip_id), projection, storage,
                           frame_ranges[index], disable_reordering, video_starts[clip_id])
            pieces.append(target)
        manifest = folder / "concat.txt"
        entries = [f"file '{piece.name}'" for piece in pieces]
        final = folder / "final.mp4"
        if joins or picture_joins or timeline or planned_fps or fractional_splits:
            frame_counts = [count_video_frames(piece) for piece in pieces]
            durations = [count / args.fps for count in frame_counts]
        if fractional_splits:
            for timing, count in zip(frame_ranges, frame_counts):
                if timing and count != timing.end_frame - timing.first_frame:
                    raise ValueError("A contiguous source split did not produce its assigned picture frames.")
        if picture_joins:
            render_picture_joins(pieces, durations, args.fps, picture_joins, final, storage=storage, audio_joins=joins)
        else:
            mux = ["ffmpeg", "-v", "error", "-nostdin", "-f", "concat", "-safe", "1", "-i", manifest]
            if joins or planned_size or fractional_splits:
                lengths = durations if (joins or planned_fps or fractional_splits) else planned_lengths
                audio_lengths = [timing.audio_seconds if timing else length
                                 for timing, length in zip(frame_ranges, lengths)]
            if joins:
                joined = folder / "joined.wav"
                join_audio(pieces, audio_lengths, joins, joined, storage=storage)
                entries = [f"{entry}\nduration {duration:.9f}" for entry, duration in zip(entries, durations)]
                mux += ["-i", joined, "-map", "0:v:0", "-map", "1:a:0"]
            elif planned_size or fractional_splits:
                continuous = continuous_camera_audio(
                    jobs, pieces, audio_lengths, repaired, folder, storage,
                    video_starts=video_starts, align=bool(delivery) or fractional_splits)
                if continuous is not None:
                    mux += ["-i", continuous, "-map", "0:v:0", "-map", "1:a:0"]
            if not joins and (planned_fps or fractional_splits):
                entries = [f"{entry}\nduration {duration:.9f}"
                           for entry, duration in zip(entries, durations)]
            manifest.write_text("\n".join(entries) + "\n", encoding="utf-8")
            storage.run([*mux, "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", final])
        media_info(final)
        for source, before in checked_sources.items():
            after = source.stat()
            if not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
                raise ValueError(f"Source changed while rendering: {source.name}")
        if timeline:
            timeline_data = build_edit_timeline(
                plan, frame_counts, args.fps, final_frame_count=count_video_frames(final),
                source_ranges=[(job[2], job[3]) for job in jobs], source_has_audio=[job[5] for job in jobs],
                audio_lengths=audio_lengths if fractional_splits and not picture_joins else None,
            )
            staged_timeline = folder / "timeline.json"
            save_new(staged_timeline, timeline_data)
            os.link(staged_timeline, timeline)
        try:
            os.link(final, args.output)
        except OSError:
            if timeline and timeline.exists() and timeline.samefile(staged_timeline):
                timeline.unlink()
            raise
    print(args.output)
    if timeline:
        print(timeline)


def restore_sources(args):
    """Rebuild the original relative layout from authorized, content-matched files."""
    rows = read_json(args.inventory)["sources"]
    expected = {}
    for row in rows:
        name = row["file"]
        path = Path(name)
        if (not path.parts or path.is_absolute() or PureWindowsPath(name).drive
                or '\\' in name or ".." in path.parts or path in expected):
            raise ValueError("Invalid or duplicate relative source path")
        size, digest = row.get("size_bytes"), row.get("sha256", "")
        if type(size) is not int or size < 0 or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Every inventory entry needs a size and SHA-256")
        expected[path] = (size, digest)
    if not expected or not args.candidates.is_dir():
        raise ValueError("Supply a populated inventory and a candidate directory")
    wanted = set(expected.values())
    sizes = {size for size, _ in wanted}
    matches = {}
    for candidate in args.candidates.rglob("*"):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        size = candidate.stat().st_size
        if size in sizes:
            key = (size, file_sha256(candidate))
            if key in wanted:
                matches[key] = candidate
                if len(matches) == len(wanted):
                    break
    if matches.keys() != wanted:
        raise ValueError("Some original media are missing or have different contents")
    storage = RenderStorage(args.output.parent, args.reserve_mib)
    storage.check(sum(size for size, _ in expected.values()))
    args.output.mkdir()
    try:
        for path, key in expected.items():
            size, digest = key
            storage.check(size)
            target = args.output / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with matches[key].open("rb") as source, target.open("xb") as destination:
                remaining = size
                while remaining:
                    chunk = source.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        break
                    destination.write(chunk)
                    remaining -= len(chunk)
                if remaining or source.read(1):
                    raise ValueError("Source size changed during transfer")
            if file_sha256(target) != digest:
                raise ValueError("Source contents changed during transfer")
    except BaseException:
        shutil.rmtree(args.output)
        raise
    print(args.output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="command")

    def execute(args):
        if local_ai_disabled():
            model_options = ("vision_model", "editorial_model", "scene_model", "local_model",
                             "transcribe_provider", "model")
            if args.command == "sphere-plan" or any(
                    getattr(args, option, None) for option in model_options):
                raise ValueError("Local AI is disabled on this editing computer. Supply timed words, "
                                 "framing observations or revision decisions from an authorized assistant.")
        args.handler(args)

    def dispatch(*arguments):
        execute(parser.parse_args([str(value) for value in arguments]))

    restore = commands.add_parser("restore-sources", help="Restore inventoried filenames from matching media")
    restore.add_argument("inventory", type=Path)
    restore.add_argument("candidates", type=Path, help="Authorized folder to search recursively")
    restore.add_argument("--output", type=Path, required=True, help="New folder at the original relative location")
    restore.add_argument("--reserve-mib", type=int, default=DEFAULT_RESERVE_MIB)
    restore.set_defaults(handler=restore_sources)

    compare = commands.add_parser("compare-audio-protection", help="Compare withheld source audio across rendered versions")
    compare.add_argument("reference", type=Path)
    compare.add_argument("candidate", type=Path)
    compare.set_defaults(handler=lambda args: print(json.dumps(
        compare_audio_protection(args.reference, args.candidate), indent=2)))

    add_first_cut_command(commands, dispatch, read_json, save_new, check_source)
    add_revise_cut_command(commands, dispatch, read_json, save_new, check_source, transcribe_words)
    add_auto_reframe_command(commands, probe_media, read_json, save_new, timed_words,
                             find_notes, audio_pauses, mute_end)
    add_ambience_candidates_command(commands, probe_media, read_json, save_new)
    add_inspect_command(commands)
    add_review_command(commands)
    add_review_model_command(commands)
    add_draft_command(commands, find_notes, probe_media, audio_pauses, mute_end)
    add_verify_command(commands)

    draft = commands.add_parser("prepare", help="Build an edit plan from word-timed transcripts")
    draft.add_argument("--clip", nargs=2, action="append", required=True,
                       metavar=("VIDEO", "TRANSCRIPT"),
                       help="Repeat in source order. Use - for a clip without speech.")
    draft.add_argument("--opening", default="direction on")
    draft.add_argument("--closing", default="back to filming")
    draft.add_argument("--output", type=Path, required=True)
    draft.set_defaults(handler=prepare)

    speech = commands.add_parser("transcribe", help="Run video-cut's local transcription")
    speech.add_argument("source", type=Path)
    speech.add_argument("--provider", type=Path, required=True,
                        help="Path to video-cut's transcribe_local.py")
    speech.add_argument("--language", help="Transcription language code")
    speech.add_argument("--model", default="small")
    speech.add_argument("--output", type=Path, required=True)
    speech.set_defaults(handler=transcribe)

    frames = commands.add_parser("frames", help="Collect timecoded images with OpenMontage")
    frames.add_argument("source", type=Path)
    frames.add_argument("--provider", type=Path, required=True,
                        help="Path to OpenMontage's understand_video.py")
    frames.add_argument("--mode", choices=("scene", "keyframe", "interval"), default="interval")
    frames.add_argument("--max-frames", type=int, default=24)
    frames.add_argument("--output", type=Path, required=True)
    frames.set_defaults(handler=extract_frames)

    shots = commands.add_parser("shots", help="Measure cuts and dissolves with detection-skill")
    shots.add_argument("source", type=Path)
    shots.add_argument("--provider", default="detection", help="Path to the detection CLI")
    shots.add_argument("--output", type=Path, required=True)
    shots.set_defaults(handler=detect_shots)

    sphere = commands.add_parser("sphere-plan", help="Propose virtual cameras with Kinocut")
    sphere.add_argument("source", type=Path)
    sphere.add_argument("--goal", default="360 single 16:9")
    sphere.add_argument("--output", type=Path, required=True)
    sphere.set_defaults(handler=sphere_plan)

    reframed = commands.add_parser("sphere-render", help="Render a reviewed Kinocut plan")
    reframed.add_argument("plan", type=Path)
    reframed.add_argument("--output", type=Path, required=True)
    reframed.set_defaults(handler=sphere_render)

    export = commands.add_parser("render", help="Render a version 1 edit plan to MP4")
    export.add_argument("plan", type=Path)
    export.add_argument("--size", help="Output dimensions, defaulting to plan size or 1920x1080")
    export.add_argument("--fps", type=int, help="Frame rate, defaulting to plan rate or 30")
    export.add_argument("--timeline", action="store_true",
                        help="Write an adjacent .timeline.json from decoded frame counts")
    export.add_argument("--check-direction-audio", action="store_true",
                        help="Require reviewed speech ranges and ambience coverage for known direction")
    export.add_argument("--reserve-mib", type=int, default=DEFAULT_RESERVE_MIB,
                        help="Free space to preserve on the output filesystem (default: %(default)s MiB)")
    export.add_argument("--output", type=Path, required=True)
    export.set_defaults(handler=render)

    args = parser.parse_args()
    try:
        execute(args)
    except subprocess.CalledProcessError as error:
        parser.exit(1, f"Media command failed: {error.cmd[0]} (exit {error.returncode})\n"
                       + (error.stderr or ""))
    except (OSError, ValueError, KeyError, TypeError, ImportError, RuntimeError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()

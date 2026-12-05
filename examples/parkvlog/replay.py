"""Rebuild and check a recorded two-editor handoff using only the repository and FFmpeg."""

import argparse
from array import array
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys


FIXTURE = Path(__file__).resolve().parent
CLI = FIXTURE.parents[1] / "scripts/video_script_injection.py"


def read(path):
    return json.loads(path.read_bytes())


def run(*args):
    subprocess.run([sys.executable, CLI, *args], check=True)


def sound(path):
    data = subprocess.check_output(["ffmpeg", "-v", "error", "-i", path, "-map", "0:a:0",
                                    "-ac", "1", "-ar", "48000", "-f", "s16le", "-"])
    samples = array("h", data)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def correlation(a, b):
    if len(a) != len(b) or not a:
        raise ValueError("Missing dialogue samples")
    return sum(x * y for x, y in zip(a, b)) / math.sqrt(sum(x*x for x in a) * sum(y*y for y in b))


def pictures(path):
    result = subprocess.check_output(["ffmpeg", "-v", "error", "-i", path, "-map", "0:v:0",
                                     "-f", "framemd5", "-"], text=True)
    return [line.split(",")[-1].strip() for line in result.splitlines() if not line.startswith("#")]


def check_partial_transcript(work, material):
    """Check the failed take separately so its private retake cue is actually exercised."""
    take = "C002.mp4"
    clip_id = "clip-" + hashlib.sha256(take.encode()).hexdigest()[:16]
    transcript = read(FIXTURE / "words" / f"{clip_id}.json")
    transcript["reviewed_audio_ranges"] = [[0, .75], [1.25, 4.1]]
    transcript["words"] = [word for word in transcript["words"] if any(
        start <= word["start"] and word["end"] <= end for start, end in transcript["reviewed_audio_ranges"])]
    words = work / "words"
    words.mkdir(parents=True)
    (words / f"{clip_id}.json").write_text(json.dumps(transcript), encoding="utf-8")
    decision = {"version": 1, "summary": "Tonprüfung am abgebrochenen Take.", "choices": [
        {"file": take, "source_hash": transcript["source_hash"], "start": 0, "end": 4.125,
         "reason": "Die Wiederholungsansage liegt innerhalb des geprüften Bildausschnitts."}]}
    plan = work / "selection.json"
    plan.write_text(json.dumps(decision), encoding="utf-8")
    first, revision = work / "first", work / "revision"
    run("first-cut", material, "--transcripts", words, "--editorial-plan", plan,
        "--opening", "Ach", "--closing", "einmal", "--size", "640x360", "--fps", "24", "--output", first)
    changes = work / "changes.json"
    changes.write_text(json.dumps({"version": 1, "request": "Beginne eine Viertelsekunde später.",
                                   "segments": [{"from": 0, "start": .25}]}), encoding="utf-8")
    run("revise-cut", first, "--changes", changes, "--output", revision)

    source = sound(material / take)
    results = {}
    # Probe inside each interval, outside AAC boundary transients.
    for version, offset in ((first, 0), (revision, .25)):
        audio = sound(version / "preview.mp4")
        scores = []
        for start, end, muted in ((.34, .68, False), (.82, 1.18, True),
                                  (1.33, 1.80, False), (2.47, 3.90, True)):
            original = source[round(start * 48000):round(end * 48000)]
            first_sample = round((start - offset) * 48000)
            last_sample = round((end - offset) * 48000)
            output = audio[first_sample:last_sample]
            if len(output) != len(original) or max(map(abs, original)) < 300:
                raise ValueError(f"Missing source speech or rendered samples at {start}s in {version.name}")
            if muted:
                if any(output):
                    raise ValueError(f"Withheld source speech is audible at {start}s in {version.name}")
            else:
                # At 22.05 kHz a 0.25 s trim lies halfway between two source samples.
                # Permit one output sample of resampling phase at 48 kHz.
                scores.append(max(correlation(original, audio[first_sample+k:last_sample+k])
                                  for k in (-1, 0, 1)))
                # The source is mono. The renderer distributes it to stereo at equal power.
                expected_energy = .5 * sum(v*v for v in original)
                delivered_energy = sum(v*v for v in output)
                if not .89 <= delivered_energy / expected_energy <= 1.13:
                    raise ValueError(f"Retained dialogue level differs at {start}s in {version.name}")
        if min(scores) < .99:
            raise ValueError(f"Retained dialogue differs in {version.name}: {scores}")
        results[version.name] = scores
    return results


def replay(work):
    feedback = read(FIXTURE / "feedback.json")
    decision = read(FIXTURE / "gemini.json")
    if hashlib.sha256((FIXTURE / "revision.wav").read_bytes()).hexdigest() != feedback["audio_sha256"]:
        raise ValueError("The archived transcript belongs to a different voice recording")
    if decision["request"] != feedback["text"]:
        raise ValueError("The editor decision belongs to a different request")

    work.mkdir(parents=True, exist_ok=False)
    material = work / "material"
    shutil.copytree(FIXTURE / "material", material)
    draft, first, final = (work / name for name in ("checked", "Erstfassung", "Revision"))
    run("first-cut", material, "--output", draft, "--transcripts", FIXTURE / "words",
        "--editorial-plan", FIXTURE / "audited.json", "--hash", "--size", "640x360", "--fps", "24")
    run("revise-cut", draft, "--changes", FIXTURE / "crop.json", "--output", first)
    context = json.loads(subprocess.check_output([sys.executable, CLI, "revision-context", first, "--include-film-hash"]))
    # Match the exact plan and timeline seen by the second editor. The codec build may change MP4 bytes.
    if (context["parent_preview_sha256"] != "e46aa0b91ed3500288f8db209bfe3c9367cd4c94df4e65245612599daad5516c"
            or context["parent_timeline_sha256"] != "47e3e7b6b3f34376c7d6cb164ab3df07a89d3e6464f1a5c14eb64706d35cb535"):
        raise ValueError("Rebuilt parent does not match the reviewed handoff")
    changes = {**decision, "version": 1, **{k: v for k, v in context.items() if k.startswith("parent_")}}
    request = work / "changes.json"
    request.write_text(json.dumps(changes, ensure_ascii=False), encoding="utf-8")
    run("revise-cut", first, "--changes", request, "--output", final)

    a, b = pictures(first / "preview.mp4"), pictures(final / "preview.mp4")
    if len(a) != 202 or len(b) != 126 or a[143:] != b[67:]:
        raise ValueError("The revision must preserve all 59 pictures of the return shot")
    for version in (first, final):
        if read(version / "export-check.json")["status"] != "passed":
            raise ValueError(f"Technical export check failed in {version.name}")
        if any(read(version / "review.json")["dialogue_review"].values()):
            raise ValueError(f"Dialogue boundary check requires review in {version.name}")
    movie = sound(final / "preview.mp4")
    scores = []
    for filename, source_frame, film_frame, length in [("C001.mp4", 76, 0, 67), ("C003.mp4", 0, 67, 59)]:
        # Compare the decoded dialogue against its own take away from the AAC join edges.
        original = sound(material / filename)
        start = source_frame * 2000
        offset = film_frame * 2000
        end = length * 2000 - 2400
        scores.append(correlation(original[start+2400:start+end], movie[offset+2400:offset+end]))
    if min(scores) < .99:
        raise ValueError(f"Revised dialogue differs from its source intervals: {scores}")
    report = {"first_frames": len(a), "revised_frames": len(b), "matching_return_frames": 59,
              "dialogue_correlations": scores, "editor": "Google Gemini (archived decision)"}
    report["partial_transcript_dialogue_correlations"] = check_partial_transcript(work / "Tonpruefung", material)
    (work / "Pruefung.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New render workspace")
    replay(parser.parse_args().output.resolve())

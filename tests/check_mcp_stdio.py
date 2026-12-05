"""Verify the shipped MCP entry point using a client over real stdio."""

import asyncio
import base64
import io
import wave
import hashlib
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
from zipfile import ZipFile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.package_skill import SKILL, package


async def check():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        archive = root / "skill.zip"
        package(archive)
        with ZipFile(archive) as distribution:
            distribution.extractall(root)
        server = root / SKILL / "scripts/direction_mcp.py"
        setting = root / ".config/in-camera-direction/no-local-ai"
        setting.parent.mkdir(parents=True)
        setting.touch()
        process = StdioServerParameters(command=sys.executable, args=[str(server)],
                                        env={"HOME": str(root), "IN_CAMERA_DIRECTION_TRANSCRIBE_PROVIDER": ""})
        async with stdio_client(process) as streams, ClientSession(*streams) as client:
            await client.initialize()
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert {"inspect_footage", "first_cut", "revise_cut", "revise_cut_from_voice"} <= tools.keys()
            assert {"stitched", "observations", "vision_model", "interview_pair"} <= tools["first_cut"].inputSchema["properties"].keys()
            assert "get_revision_context" in tools
            parent = root / "parent"
            parent.mkdir()
            (parent / "review.json").write_text(json.dumps({"status": "preview_ready", "timeline": "timeline.json"}))
            timeline = json.dumps({"segments": [{"clip": "private filename", "source_range": [1, 4],
                                  "start_seconds": 0, "end_seconds": 3, "note": "private direction"}]}).encode()
            (parent / "timeline.json").write_bytes(timeline)
            voice_output = root / "voice-revision"
            blocked_voice = await client.call_tool("revise_cut_from_voice", {
                "base": str(parent), "request_audio": str(root / "feedback.wav"),
                "local_model": "local:small", "output": str(voice_output),
            })
            assert blocked_voice.isError and not voice_output.exists()
            assert "get_revision_audio" in blocked_voice.content[0].text and "Local AI is disabled" in blocked_voice.content[0].text
            blocked = await client.call_tool("first_cut", {"source": str(root / "absent"),
                "vision_model": "test", "output": str(root / "blocked")})
            assert blocked.isError and "Local AI is disabled" in blocked.content[0].text
            assert not (root / "blocked").exists()
            context = await client.call_tool("get_revision_context", {"base": str(parent)})
            assert not context.isError
            assert json.loads(context.content[0].text) == {
                "version": 1, "parent_timeline_sha256": hashlib.sha256(timeline).hexdigest(),
                "segments": [{"from": 0, "source": 0, "source_seconds": [1, 4], "film_seconds": [0, 3]}],
            }
            camera_plan = {"segments": [{"clip": "private filename", "reframe": {
                "yaw": -130, "note": "private direction", "keyframes": [
                    {"time": .5, "hfov": 70, "description": "private direction"}]}}]}
            raw_plan = json.dumps(camera_plan).encode()
            (parent / "preview-plan.json").write_bytes(raw_plan)
            result = await client.call_tool("get_revision_context", {"base": str(parent), "include_camera": True})
            assert not result.isError and "private" not in result.content[0].text
            handoff = json.loads(result.content[0].text)
            assert handoff["parent_preview_sha256"] == hashlib.sha256(raw_plan).hexdigest()
            assert handoff["segments"][0]["camera"] == {"layout": "single", "views": [
                {"yaw": -130, "pitch": 0, "roll": 0, "hfov": 90, "keyframes": [{"time": .5, "hfov": 70}]}]}
            camera_plan["segments"][0]["framing_diagnostics"] = {"reason": "sustained support for the selected target",
                "target_regions": ["private filename"], "worksite_evidence": {
                    "contact": 1, "target": "private filename", "visibility": "private filename",
                    "gaze_fit_bounds": [0.8, 1]}}
            (parent / "preview-plan.json").write_text(json.dumps(camera_plan))
            result = await client.call_tool("get_revision_context", {"base": str(parent), "include_camera": True})
            assert not result.isError and "private" not in result.content[0].text
            shot, = json.loads(result.content[0].text)["segments"]
            assert shot["hfov_delta_range"] == [-62, 30]
            assert shot["camera_decision"] == {"reason": "sustained support for the selected target",
                                               "contact": 1, "gaze_fit_bounds": [.8, 1]}
            camera_plan["segments"][0]["framing_diagnostics"]["worksite_evidence"]["target"] = "other private object"
            (parent / "preview-plan.json").write_text(json.dumps(camera_plan))
            result = await client.call_tool("get_revision_context", {"base": str(parent), "include_camera": True})
            assert not result.isError
            shot, = json.loads(result.content[0].text)["segments"]
            assert shot["camera_decision"] == {"reason": "sustained support for the selected target"}
            camera_plan["segments"][0]["framing_diagnostics"]["reason"] = "private narrative"
            (parent / "preview-plan.json").write_text(json.dumps(camera_plan))
            result = await client.call_tool("get_revision_context", {"base": str(parent), "include_camera": True})
            assert not result.isError and "private" not in result.content[0].text
            assert "camera_decision" not in json.loads(result.content[0].text)["segments"][0]
            camera_plan["clips"] = {"private filename": {"ambience": [
                {"start": .5, "end": 2, "donor_start": 9, "donor_gain_db": -6},
                {"start": 5, "end": 6, "donor_start": 10}]}}
            (parent / "preview-plan.json").write_text(json.dumps(camera_plan))
            result = await client.call_tool("get_revision_context", {"base": str(parent), "include_sound": True})
            assert not result.isError and "private" not in result.content[0].text
            shot, = json.loads(result.content[0].text)["segments"]
            assert "camera" not in shot
            assert shot["sound"] == {"gain_db": 0, "room_tone": [{"source_seconds": [1, 2], "donor_gain_db": -6}]}
            note = root / "note.wav"
            samples = bytes(range(256)) * 125
            with wave.open(str(note), "wb") as writer:
                writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                writer.writeframes(samples)
            reply = await client.call_tool("get_revision_audio", {"request_audio": str(note)})
            block, = reply.content
            assert not reply.isError and block.type == "audio" and block.mimeType == "audio/wav"
            with wave.open(io.BytesIO(base64.b64decode(block.data)), "rb") as reader:
                assert reader.getframerate() == 16000 and reader.readframes(reader.getnframes()) == samples
            transcript = root / "feedback.json"
            payload = {"text": "Keep the return shot.", "audio_sha256": hashlib.sha256(note.read_bytes()).hexdigest()}
            transcript.write_text(json.dumps({**payload, "private_metadata": "withheld"}))
            args = {"request_audio": str(note), "transcript": str(transcript)}
            result = await client.call_tool("get_revision_transcript", args)
            assert not result.isError and json.loads(result.content[0].text) == payload
            # A phone-style movie with a trailing index must support backward seeks.
            movie_note = root / "feedback.mov"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=s=640x360:r=24:d=1", "-i", str(note),
                            "-c:v", "mpeg4", "-q:v", "3", "-c:a", "pcm_s16le", str(movie_note)], check=True)
            boxes = movie_note.read_bytes()
            assert boxes.index(b"moov") > boxes.index(b"mdat") + 65536
            reply = await client.call_tool("get_revision_audio", {"request_audio": str(movie_note)})
            assert not reply.isError, reply.content
            with wave.open(io.BytesIO(base64.b64decode(reply.content[0].data))) as reader:
                assert reader.readframes(reader.getnframes()) == samples
            mismatch = await client.call_tool("get_revision_transcript", {**args, "request_audio": str(movie_note)})
            assert mismatch.isError and payload["text"] not in mismatch.content[0].text
            fake_movie = root / "playlist.mp4"
            fake_movie.write_text("ffconcat version 1.0\nfile note.wav\n")
            rejected = await client.call_tool("get_revision_audio", {"request_audio": str(fake_movie)})
            assert rejected.isError
            with wave.open(str(note), "wb") as writer:
                writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                writer.writeframes(samples * 121)
            rejected = await client.call_tool("get_revision_audio", {"request_audio": str(note)})
            assert rejected.isError and "two minutes" in rejected.content[0].text
            footage = root / "footage"
            footage.mkdir()
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=24:d=2",
                "-c:v", "libx264", str(footage / "demo.mp4"),
            ], check=True)
            inspection = await client.call_tool("inspect_footage", {"source": str(footage),
                                                                  "output": str(root / "catalog-evidence")})
            assert not inspection.isError, inspection.content
            inventory = inspection.content[0].text
            received = root / "received"
            received.mkdir()
            original = (footage / "demo.mp4").read_bytes()
            renamed = received / "take.bin"
            renamed.write_bytes(bytes(len(original)))
            restored = root / "restored"
            transfer = {"inventory": inventory, "candidates": str(received), "output": str(restored)}
            rejected = await client.call_tool("restore_sources", transfer)
            assert rejected.isError and not restored.exists()
            renamed.write_bytes(original)
            accepted = await client.call_tool("restore_sources", transfer)
            assert not accepted.isError and (restored / "demo.mp4").read_bytes() == original
            result = await client.call_tool("get_source_catalog", {"inventory": inventory, "limit": 1})
            catalog = json.loads(result.content[0].text)
            source, = catalog["sources"]
            assert catalog["total"] == 1 and source["file"] == "demo.mp4" and source["duration_seconds"] == 2
            assert len(source["sample_seconds"]) == 3 and not source["has_audio"]
            result = await client.call_tool("get_source_sample", {"inventory": inventory,
                                                                 "clip": source["clip"], "sample": 2})
            label, image = result.content
            assert json.loads(label.text)["source_seconds"] == source["sample_seconds"][2]
            sample = json.loads(Path(inventory).read_bytes())["sources"][0]["frames"][2]
            assert base64.b64decode(image.data) == (Path(inventory).parent / sample["file"]).read_bytes()
            request_frame = {"source": str(footage), "inventory": inventory, "clip": source["clip"],
                             "start_seconds": .49, "end_seconds": .51}
            frame = await client.call_tool("get_source_frame", request_frame)
            assert not frame.isError and [item.type for item in frame.content] == ["text", "image"]
            assert json.loads(frame.content[0].text) == {"clip": source["clip"], "source_range": [.49, .51],
                "source_frame_seconds": .5, "source_hash": source["sha256"]}
            ref = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(footage / "demo.mp4"), "-an",
                "-vf", r"select=eq(n\,12),scale=640:640:force_original_aspect_ratio=decrease",
                "-frames:v", "1", "-q:v", "3", "-c:v", "mjpeg", "-f", "image2pipe", "-"])
            assert base64.b64decode(frame.content[1].data) == ref
            for invalid in ({"clip": "missing"}, {"end_seconds": .5}, {"end_seconds": 2.01}):
                empty_frame = await client.call_tool("get_source_frame", {**request_frame, **invalid})
                assert empty_frame.isError and all(item.type == "text" for item in empty_frame.content)
            empty = await client.call_tool("get_source_catalog", {"inventory": inventory, "offset": 1})
            assert not json.loads(empty.content[0].text)["sources"]
            invalid = await client.call_tool("get_source_sample", {"inventory": inventory,
                                                                  "clip": source["clip"], "sample": -1})
            assert invalid.isError
            silent_clip = await client.call_tool("get_source_audio", {
                "source": str(footage), "inventory": inventory, "clip": source["clip"],
                "start_seconds": 0, "end_seconds": .5})
            assert silent_clip.isError
            audio_folder = root / "camera-sound"
            audio_folder.mkdir()
            raw = random.Random(24).randbytes(4 * 48000 * 4)
            wav = root / "stereo.wav"
            with wave.open(str(wav), "wb") as writer:
                writer.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
                writer.writeframes(raw)
            original = audio_folder / "delayed.mov"
            subprocess.run(["ffmpeg", "-v", "error", "-stream_loop", "1", "-i", str(footage / "demo.mp4"),
                            "-itsoffset", "0.25", "-i", str(wav), "-map", "0:v", "-map", "1:a",
                            "-c:v", "copy", "-c:a", "pcm_s16le", str(original)], check=True)
            inspected = await client.call_tool("inspect_footage", {"source": str(audio_folder),
                                               "output": str(root / "sound-evidence")})
            sound_inventory = inspected.content[0].text
            clip_id = json.loads(Path(sound_inventory).read_bytes())["sources"][0]["clip"]
            interval = {"source": str(audio_folder), "inventory": sound_inventory, "clip": clip_id,
                        "start_seconds": .200001, "end_seconds": .449999}
            result = await client.call_tool("get_source_audio", interval)
            assert not result.isError, result.content
            label, block = result.content
            assert json.loads(label.text)["source_samples"] == [9601, 21599]
            with wave.open(io.BytesIO(base64.b64decode(block.data)), "rb") as excerpt:
                assert (excerpt.getframerate(), excerpt.getnchannels()) == (48000, 2)
                assert excerpt.readframes(excerpt.getnframes()) == bytes((12000 - 9601) * 4) + raw[:(21599 - 12000) * 4]
            late = await client.call_tool("get_source_audio", {**interval, "start_seconds": 2.7, "end_seconds": 3.1})
            assert not late.isError, late.content
            with wave.open(io.BytesIO(base64.b64decode(late.content[1].data)), "rb") as excerpt:
                assert excerpt.readframes(excerpt.getnframes()) == raw[117600 * 4:136800 * 4]
            # Resampling an approved excerpt must not mix in adjacent private samples.
            excerpts = []
            for name, outside in (("plus", .7), ("minus", -.7)):
                folder = root / name
                folder.mkdir()
                sound = f"aevalsrc='if(between(n,11025,22049),.15*sin(2*PI*370*t),{outside})':s=44100:d=1"
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x32:r=24:d=1",
                                "-f", "lavfi", "-i", sound, "-c:v", "libx264", "-c:a", "pcm_s16le",
                                str(folder / "example.mkv")], check=True)
                inspected = await client.call_tool("inspect_footage", {"source": str(folder),
                                                   "output": str(root / (name + "-inventory"))})
                inventory = inspected.content[0].text
                row, = json.loads(Path(inventory).read_bytes())["sources"]
                response = await client.call_tool("get_source_audio", {"source": str(folder), "inventory": inventory,
                                                  "clip": row["clip"], "start_seconds": .25, "end_seconds": .5})
                assert not response.isError, response.content
                with wave.open(io.BytesIO(base64.b64decode(response.content[1].data)), "rb") as excerpt:
                    assert (excerpt.getnframes(), excerpt.getframerate(), excerpt.getnchannels()) == (12000, 48000, 2)
                    excerpts.append(excerpt.readframes(12000))
            assert any(excerpts[0]) and excerpts[0] == excerpts[1], "Unapproved audio influenced the excerpt"
            # Matroska seeks to the first video keyframe even for an input seek of zero.
            early_folder = root / "mic-before-picture"
            early_folder.mkdir()
            subprocess.run(["ffmpeg", "-v", "error", "-itsoffset", "2.5", "-i", str(footage / "demo.mp4"),
                            "-i", str(wav), "-map", "0:v", "-map", "1:a", "-c", "copy",
                            str(early_folder / "interview.mkv")], check=True)
            inspected = await client.call_tool("inspect_footage", {"source": str(early_folder),
                                               "output": str(root / "early-evidence")})
            early_inventory = inspected.content[0].text
            early_id = json.loads(Path(early_inventory).read_bytes())["sources"][0]["clip"]
            catalog = await client.call_tool("get_source_catalog", {"inventory": early_inventory})
            item, = json.loads(catalog.content[0].text)["sources"]
            assert item["picture_start_seconds"] == 2.5
            assert all(t >= 2.5 for t in item["sample_seconds"])
            for start in (.125, 2.125):
                end = start + .125
                result = await client.call_tool("get_source_audio", {"source": str(early_folder),
                    "inventory": early_inventory, "clip": early_id, "start_seconds": start, "end_seconds": end})
                assert not result.isError, result.content
                with wave.open(io.BytesIO(base64.b64decode(result.content[1].data)), "rb") as excerpt:
                    assert excerpt.readframes(excerpt.getnframes()) == raw[int(start * 48000) * 4:int(end * 48000) * 4]
            sound_cut = root / "sound-first"
            first_sound = await client.call_tool("first_cut", {"source": str(audio_folder), "output": str(sound_cut),
                "opening": "cue", "closing": "end", "transcripts": {clip_id: {"words": [
                    {"word": "Shown!", "start": .31, "end": .42},
                    {"word": "cue", "start": .5, "end": .55},
                    {"word": "editor-only", "start": .55, "end": .70},
                    {"word": "end", "start": .70, "end": .75}]}},
                "editorial_plan": {"version": 1, "summary": "Listen",
                    "choices": [{"file": original.name, "start": .25, "end": 1.25, "reason": "Keep first second"}]}})
            assert not first_sound.isError, first_sound.content
            sound_output = root / "reviewed-sound"
            review_args = {"base": str(sound_cut), "output": str(sound_output),
                "parent_preview_sha256": hashlib.sha256((sound_cut / "preview-plan.json").read_bytes()).hexdigest()}
            boundaries = await client.call_tool("get_preview_review", {"base": str(sound_cut),
                                                                       "include_direction_notes": True})
            assert not boundaries.isError and "editor-only" not in boundaries.content[0].text
            handoff = json.loads(boundaries.content[0].text)
            assert handoff["direction_notes"] == {clip_id: [{"index": 0, "status": "closed", "start": .5, "end": .75}]}
            assert handoff["parent_preview_sha256"] == review_args["parent_preview_sha256"]
            hidden = await client.call_tool("find_preview_phrase", {"base": str(sound_cut), "phrase": "editor-only"})
            assert not hidden.isError and json.loads(hidden.content[0].text) == {"matches": [], "missing_transcripts": []}
            selection = {"mute": [[.5, .75]], "direction_review": {"approved": [[.25, .5], [.75, 1.25]]}}
            missing = await client.call_tool("export_reviewed_cut", {**review_args, "sound_reviews": {clip_id: selection}})
            assert missing.isError and "full ambience replacement" in missing.content[0].text
            assert not sound_output.exists()
            selection["ambience"] = [{"start": .5, "end": .75, "donor_start": .8}]
            retried = await client.call_tool("export_reviewed_cut", {**review_args, "sound_reviews": {clip_id: selection}})
            assert not retried.isError and (sound_output / "film.mp4").is_file(), retried.content
            unchecked = await client.call_tool("get_reviewed_dialogue", {"base": str(sound_cut)})
            assert unchecked.isError
            dialogue = await client.call_tool("get_reviewed_dialogue", {"base": str(sound_output)})
            assert not dialogue.isError and "editor-only" not in dialogue.content[0].text
            exposed, = json.loads(dialogue.content[0].text)["words"]
            assert exposed["word"] == "Shown!" and exposed["source_seconds"] == [.31, .42]
            assert all(abs(a - b) < 1e-8 for a, b in zip(exposed["film_seconds"], [.06, .17]))
            with original.open("ab") as modified:
                modified.write(b"x")
            changed = await client.call_tool("get_source_audio", interval)
            assert changed.isError and "source changed" in changed.content[0].text
            changed_frame = await client.call_tool("get_source_frame", interval)
            assert changed_frame.isError and "source changed" in changed_frame.content[0].text
            inline = root / "inline-first"
            choice = {"file": "demo.mp4", "start": .5, "end": 1.5, "reason": "Keep the middle second."}
            decision = {"version": 1, "summary": "Show one second of motion.", "choices": [choice]}
            assert source["sha256"] == hashlib.sha256((footage / "demo.mp4").read_bytes()).hexdigest()
            stale = root / "stale"
            refused = await client.call_tool("first_cut", {"source": str(footage), "output": str(stale),
                "transcripts": {source["clip"]: {"source_hash": "0" * 64, "words": []}}})
            assert refused.isError and "source_hash does not match" in refused.content[0].text
            assert not (stale / "preview.mp4").exists()
            transcript = {"source_hash": source["sha256"], "words": []}
            result = await client.call_tool("first_cut", {"source": str(footage), "output": str(inline),
                                                         "editorial_plan": decision,
                                                         "transcripts": {source["clip"]: transcript}})
            assert not result.isError, result.content
            assert json.loads((inline / "transcripts" / (source["clip"] + ".json")).read_bytes()) == transcript
            selected, = json.loads((inline / "editorial.json").read_text())["selected"]
            assert all(selected[key] == value for key, value in choice.items())
            assert json.loads((inline / "preview.timeline.json").read_text())["frame_count"] == 30
            panorama = root / "panorama"
            panorama.mkdir()
            delayed_panorama = root / "delayed-panorama.mkv"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=192x96:r=24:d=1",
                            "-i", str(wav), "-vf", "setpts=PTS+1/TB", "-fps_mode", "passthrough",
                            "-c:v", "libx264", "-c:a", "pcm_s16le", delayed_panorama], check=True)
            empty = await client.call_tool("get_panorama_sample", {"source": str(delayed_panorama),
                                                                   "source_seconds": .5})
            assert empty.isError and "No panorama picture" in empty.content[0].text

            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=192x96:r=24:d=2",
                            "-c:v", "libx264", str(panorama / "demo.mp4")], check=True)
            view = await client.call_tool("get_panorama_sample", {"source": str(panorama / "demo.mp4"),
                                                                 "source_seconds": 1.25})
            assert not view.isError, view.content
            label, picture = view.content
            assert json.loads(label.text) == {"seek_seconds": 1.25, "source_frame_seconds": 1.25, "tile_order": "row-major",
                                              "tile_yaws": [0, 90, 180, -90], "tile_hfov": 110,
                                              "source_panorama_size_pixels": [192, 96]}
            encoded = base64.b64decode(picture.data)
            dimensions = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                "stream=width,height", "-of", "csv=p=0", "pipe:0"], input=encoded)
            assert picture.mimeType == "image/jpeg" and dimensions.strip() == b"640,640"
            sample = {"source": str(panorama / "demo.mp4"), "source_seconds": 1.25}
            for options in ({}, {"tile": 3}, {"tile": 3, "bbox": [.2, .4, .45, .6]}):
                early = await client.call_tool("get_panorama_sample", {**sample, **options, "source_seconds": 1.21})
                exact = await client.call_tool("get_panorama_sample", {**sample, **options})
                assert not early.isError and not exact.isError
                assert json.loads(early.content[0].text)["source_frame_seconds"] == 1.25
                assert early.content[1].data == exact.content[1].data
                boundary = {**sample, **options, "source_seconds": 1.21, "end_seconds": 1.25}
                excluded = await client.call_tool("get_panorama_sample", boundary)
                assert excluded.isError and all(item.type == "text" for item in excluded.content)
                included = await client.call_tool("get_panorama_sample", {**boundary, "end_seconds": 1.250001})
                assert not included.isError and included.content[1].data == exact.content[1].data
            # Native 1/24 s is inside this interval even though rounding to microseconds puts it outside.
            submicro = await client.call_tool("get_panorama_sample", {**sample, "source_seconds": .0416666,
                                              "end_seconds": .0416668})
            assert not submicro.isError and json.loads(submicro.content[0].text)["source_frame_seconds"] == 1 / 24
            too_early = await client.call_tool("get_panorama_sample", {**sample, "source_seconds": .08,
                                               "end_seconds": .0833332})
            assert too_early.isError and all(item.type == "text" for item in too_early.content)
            round_trip = await client.call_tool("get_panorama_sample", {**sample, "source_seconds": .28})
            reported = json.loads(round_trip.content[0].text)["source_frame_seconds"]
            assert reported == 7 / 24
            exclusive = await client.call_tool("get_panorama_sample", {**sample, "source_seconds": .28,
                                                "end_seconds": reported})
            assert exclusive.isError and all(item.type == "text" for item in exclusive.content)
            inclusive = await client.call_tool("get_panorama_sample", {**sample, "source_seconds": reported,
                                                "end_seconds": reported + .001})
            assert not inclusive.isError and inclusive.content[1].data == round_trip.content[1].data
            across_start = await client.call_tool("get_panorama_sample", {"source": str(delayed_panorama),
                                                  "source_seconds": .5, "end_seconds": 1.1})
            assert not across_start.isError and json.loads(across_start.content[0].text)["source_frame_seconds"] == 1
            def gray_image(image):
                return subprocess.check_output(["ffmpeg", "-v", "error", "-i", "pipe:0", "-pix_fmt", "gray",
                                                "-f", "rawvideo", "pipe:1"], input=base64.b64decode(image.data))
            full = await client.call_tool("get_panorama_sample", {**sample, "tile": 3})
            detail = await client.call_tool("get_panorama_sample", {**sample, "tile": 3,
                                                                     "bbox": [.211, .403, .432, .568]})
            assert not full.isError and not detail.isError
            label, image = detail.content
            meta = json.loads(label.text)
            assert meta["tile_yaw"] == -90 and meta["tile_size_pixels"] == 1024
            assert meta["source_panorama_size_pixels"] == [192, 96]
            left, top, right, bottom = meta["crop_pixels"]
            assert (left, top, right, bottom) == (216, 412, 443, 582)
            full_gray, crop_gray = gray_image(full.content[1]), gray_image(image)
            expected = b"".join(full_gray[y * 1024 + left:y * 1024 + right] for y in range(top, bottom))
            assert len(crop_gray) == len(expected) == 227 * 170
            assert sum(abs(a - b) for a, b in zip(crop_gray, expected)) / len(expected) < 2
            for options in ({"tile": -1}, {"bbox": [0, 0, 1, 1]}, {"tile": 0, "bbox": [.4, .3, .2, .5]}):
                invalid = await client.call_tool("get_panorama_sample", {**sample, **options})
                assert invalid.isError
            outside = await client.call_tool("get_panorama_sample", {"source": str(panorama / "demo.mp4"),
                                                                    "source_seconds": 2})
            assert outside.isError
            seeds = [{"id": name, "kind": "person", "tile": 0, "bbox": box}
                     for name, box in [("A", [.2, .3, .4, .7]), ("B", [.6, .3, .8, .7])]]
            tracked = await client.call_tool("track_interview_pair", {"source": str(panorama / "demo.mp4"),
                "seeds": seeds, "output": str(root / "pair.json")})
            assert not tracked.isError, tracked.content
            observations_path = tracked.content[0].text
            windows = json.loads(Path(observations_path).read_text())["windows"]
            assert windows[0]["targets"][0]["id"] == "A" and windows[-1]["end"] == 2
            portrait = root / "portrait"
            paired = await client.call_tool("first_cut", {"source": str(panorama), "output": str(portrait),
                "stitched": ["demo.mp4"], "observations": {"demo.mp4": observations_path},
                "size": "180x320", "fps": 24})
            assert not paired.isError, paired.content
            measured = json.loads((portrait / "export-check.json").read_text())["measurements"]
            assert measured["size"] == [180, 320] and measured["fps"] == 24
            bench = {"id": "bench", "kind": "area", "tile": 1, "x": .5, "y": .5,
                     "visibility": 1, "span": 60}
            observations = {"version": 1, "windows": [{"start": 0, "end": 2, "targets": [bench]}]}
            framed = root / "framed"
            result = await client.call_tool("first_cut", {"source": str(panorama), "output": str(framed),
                "stitched": ["demo.mp4"], "observations": {"demo.mp4": observations},
                "eye_distance": 1.3, "editorial_plan": decision})
            assert not result.isError, result.content
            plan, = (framed / "framing").glob("*.json")
            analysis = json.loads(plan.read_bytes())["framing_analysis"]
            assert analysis["eye_distance_metres"] == 1.3
            window, = analysis["windows"]
            assert window["targets"][0]["id"] == "bench"
            shot, = json.loads((framed / "preview-plan.json").read_bytes())["segments"]
            assert shot["reframe"]["yaw"] == 90 and shot["start"] == .5 and shot["end"] == 1.5
            reused = root / "reused-framing"
            result = await client.call_tool("first_cut", {"source": str(panorama), "output": str(reused),
                "framing_plans": {"demo.mp4": str(plan)}, "editorial_plan": decision})
            assert not result.isError, result.content
            assert json.loads((reused / "preview-plan.json").read_bytes())["segments"] == [shot]
            first = root / "first"
            alternate = footage / "alternate.mp4"
            alternate.write_bytes((footage / "demo.mp4").read_bytes())
            selection = root / "selection.json"
            selection.write_text(json.dumps({"version": 1, "summary": "Use the complete take.",
                "choices": [{"file": "demo.mp4", "start": 0, "end": 2, "reason": "Complete"}],
                "unused_takes": [{"file": alternate.name, "reason": "False start"}]}))
            subprocess.run([
                sys.executable, server.with_name("video_script_injection.py"), "first-cut", footage,
                "--editorial-plan", selection, "--size", "160x90", "--fps", "24", "--output", first,
            ], check=True, capture_output=True)
            context = await client.call_tool("get_revision_context", {"base": str(first)})
            changes = {"version": 1, "request": "Trim the opening half second.",
                       "parent_timeline_sha256": json.loads(context.content[0].text)["parent_timeline_sha256"],
                       "segments": [{"from": 0, "start": .5}]}
            wrong = root / "wrong-camera"
            rejected = await client.call_tool("revise_cut", {"base": str(first), "output": str(wrong),
                "changes": {**changes, "parent_preview_sha256": "0" * 64}})
            assert rejected.isError and "different parent preview plan" in rejected.content[0].text
            assert not wrong.exists()
            revised = root / "revision"
            result = await client.call_tool("revise_cut", {"base": str(first), "changes": changes, "output": str(revised)})
            assert not result.isError, result.content
            assert json.loads((revised / "changes.json").read_text()) == changes
            assert json.loads((revised / "preview.timeline.json").read_text())["frame_count"] == 36
            summary = await client.call_tool("get_preview_review", {"base": str(revised)})
            assert not summary.isError, summary.content
            review = json.loads(summary.content[0].text)
            assert review["frame_count"] == 36 and review["export_status"] == "passed"
            assert review["dialogue_review"]["possible_word_cuts"] == [] and review["withheld_audio"] == []
            assert "audio_silence" in [w["code"] for w in review["technical_warnings"]]
            linked = await client.call_tool("get_revision_context", {"base": str(revised), "include_camera": True})
            fingerprint = json.loads(linked.content[0].text)["parent_preview_sha256"]
            final = root / "master"
            finished = await client.call_tool("export_reviewed_cut", {"base": str(revised), "output": str(final),
                "parent_preview_sha256": fingerprint, "sound_reviews": {}})
            assert not finished.isError, finished.content
            assert json.loads(finished.content[0].text)["status"] == "passed"
            assert json.loads((final / "export-check.json").read_bytes())["source"] == "film.mp4"
            assert json.loads((final / "film.timeline.json").read_bytes())["frame_count"] == 36
            next_cut = root / "after-master"
            clipped = await client.call_tool("revise_cut", {"base": str(final), "output": str(next_cut),
                "changes": {"version": 1, "request": "Trim the last half second.", "segments": [{"from": 0, "end": 1.5}]}})
            assert not clipped.isError, clipped.content
            assert json.loads((next_cut / "review.json").read_bytes())["direction_audio_checked"]
            assert json.loads((next_cut / "preview.timeline.json").read_bytes())["frame_count"] == 24
            takes = await client.call_tool("get_unused_takes", {"base": str(next_cut)})
            assert not takes.isError, takes.content
            take, = json.loads(takes.content[0].text)["unused_takes"]
            assert take["file"] == alternate.name and take["reason"] == "False start"
            assert take["source_hash"] == hashlib.sha256(alternate.read_bytes()).hexdigest()
            assert take["current_uses"] == []
            restored = root / "restore-outtake"
            inserted = await client.call_tool("revise_cut", {"base": str(next_cut), "output": str(restored),
                "changes": {"version": 1, "request": "Append the false start.", "segments": [
                    {"from": 0}, {"inventory_clip": take["clip"], "source_hash": take["source_hash"],
                                  "start": 0, "end": .5}]}})
            assert not inserted.isError, inserted.content
            reordered = root / "outtake-first"
            moved = await client.call_tool("revise_cut", {"base": str(restored), "output": str(reordered),
                "changes": {"version": 1, "request": "Use the false start at both ends.",
                            "segments": [{"from": 1}, {"from": 0}, {"from": 1}]}})
            assert not moved.isError, moved.content
            origin = await client.call_tool("get_shot_history", {"base": str(reordered), "segment": 0})
            assert not origin.isError, origin.content
            steps = json.loads(origin.content[0].text)["history"]
            assert [(s["base"], s["segment"]) for s in steps] == [(str(reordered), 0), (str(restored), 1)]
            assert steps[-1]["inventory_clip"] == take["clip"]
            for cut, appearances in [(restored, [(1, 24, 36)]), (reordered, [(0, 0, 12), (2, 36, 48)])]:
                report = await client.call_tool("get_unused_takes", {"base": str(cut)})
                assert not report.isError, report.content
                omission, = json.loads(report.content[0].text)["unused_takes"]
                assert omission["current_uses"] == [
                    {"segment": index, "source_seconds": [0, .5], "film_frames": [start, end],
                     "film_seconds": [start / 24, end / 24]} for index, start, end in appearances]
            alternate.write_bytes(b"changed")
            stale = await client.call_tool("get_unused_takes", {"base": str(next_cut)})
            assert stale.isError and "Inventory source changed" in stale.content[0].text
            parent_link = await client.call_tool("get_revision_context", {"base": str(revised), "include_parent": True})
            assert not parent_link.isError, parent_link.content
            mapping = json.loads(parent_link.content[0].text)
            assert mapping["parent"] == {"base": str(first), "omitted": [],
                                         "fingerprints_checked": ["parent_timeline_sha256", "parent_preview_sha256"]}
            assert mapping["segments"][0]["parent_segment"] == 0
            portable = await client.call_tool("get_revision_context", {"base": str(revised), "include_parent_shots": True})
            assert not portable.isError, portable.content
            handoff = json.loads(portable.content[0].text)
            assert "base" not in handoff["parent"] and handoff["segments"] == mapping["segments"]
            compared = await client.call_tool("compare_audio_protection", {"reference": str(first), "candidate": str(revised)})
            assert not compared.isError, compared.content
            assert json.loads(compared.content[0].text)["potential_exposures"] == []
            lineage = await client.call_tool("get_shot_history", {"base": str(revised), "segment": 0})
            assert not lineage.isError, lineage.content
            history = json.loads(lineage.content[0].text)["history"]
            assert [(step["base"], step["segment"], step["source_seconds"]) for step in history] == [
                (str(revised), 0, [.5, 2]), (str(first), 0, [0, 2])]
            audio = await client.call_tool("get_preview_audio", {"base": str(revised), "start_frame": 1,
                                                                "end_frame": 35})
            assert not audio.isError, audio.content
            label, block = audio.content
            assert json.loads(label.text) == {"start_frame": 1, "end_frame": 35, "fps": 24,
                                              "digital_silence": True, "rms_dbfs": None}
            levels = await client.call_tool("get_preview_audio", {"base": str(revised), "start_frame": 1,
                                                                 "end_frame": 35, "include_audio": False})
            assert not levels.isError and levels.content == [label]
            with wave.open(io.BytesIO(base64.b64decode(block.data)), "rb") as reader:
                assert (reader.getnchannels(), reader.getframerate(), reader.getnframes()) == (2, 48000, 68000)
                assert not any(reader.readframes(reader.getnframes()))
            outside_audio = await client.call_tool("get_preview_audio", {"base": str(revised), "start_frame": 1,
                                                                       "end_frame": 37})
            assert outside_audio.isError
            for index in (0, 1, 23, 35):
                result = await client.call_tool("get_preview_frame", {"base": str(revised), "frame": index})
                label, picture = result.content
                assert not result.isError and json.loads(label.text) == {
                    "frame": index, "fps": 24, "film_seconds": index / 24}
                reference = subprocess.check_output([
                    "ffmpeg", "-v", "error", "-i", str(revised / "preview.mp4"), "-map", "0:v:0",
                    "-vf", f"select=eq(n\\,{index}),scale=640:640:force_original_aspect_ratio=decrease:force_divisible_by=2",
                    "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "3", "-f", "image2pipe", "pipe:1"])
                assert picture.type == "image" and base64.b64decode(picture.data) == reference
            traced = await client.call_tool("get_preview_frame", {"base": str(revised), "frame": 0,
                                                                   "include_sources": True})
            assert not traced.isError, traced.content
            trace = json.loads(traced.content[0].text)["picture_sources"]
            assert trace["picture"] == "single" and trace["contributors"][0]["from"] == 0
            assert set(trace["contributors"][0]) == {"from", "piece_frame", "nominal_source_seconds"}
            outside = await client.call_tool("get_preview_frame", {"base": str(revised), "frame": 36})
            assert outside.isError
            prompt = await client.get_prompt("direction_editor")
            instructions = prompt.messages[0].content.text
            assert instructions.startswith("Local AI is disabled") and "Act as the editor" in instructions
            setting.unlink()
            portable = await client.get_prompt("direction_editor")
            assert not portable.messages[0].content.text.startswith("Local AI is disabled")
            unconfigured = await client.call_tool("revise_cut_from_voice", {
                "base": str(parent), "request_audio": str(root / "feedback.wav"),
                "local_model": "test", "output": str(voice_output)})
            assert unconfigured.isError and "IN_CAMERA_DIRECTION_TRANSCRIBE_PROVIDER" in unconfigured.content[0].text
            assert not voice_output.exists()
            result = await client.call_tool(
                "inspect_footage", {"source": str(root / "absent"), "output": str(root / "evidence")}
            )
            assert result.isError and not (root / "evidence").exists()


if __name__ == "__main__":
    asyncio.run(check())

# Render plan fields

This describes the version 1 local render plan fields currently consumed by `scripts/video_script_injection.py` and its audio and picture helpers. The renderer reads a JSON object with `version`, `clips`, and `segments`. `version` must be `1`; `segments` must be nonempty. Each segment names a clip in `clips`, and clip `file` paths are resolved relative to the plan file. Segment `start` and `end` are finite source seconds satisfying `0 <= start < end <= clip duration`; the rendered span must be at least one output frame. The output is a new MP4, with even dimensions and positive frame rate.

## Shipped optional fields

```json
{
  "version": 1,
  "clips": {
    "A": {
      "file": "media/interview-a.mp4",
      "mute": [[12.4, 14.1]],
      "ambience": [
        {"start": 12.4, "end": 14.1, "donor_start": 8.0, "fade": 0.2}
      ]
    }
  },
  "segments": [
    {
      "clip": "A",
      "start": 10.0,
      "end": 18.0,
      "effects": [
        {"type": "look", "preset": "warm"},
        {"type": "push_in", "zoom": 1.12, "x": 0.5, "y": 0.45}
      ],
      "audio": {"highpass_hz": 80, "lowpass_hz": 12000, "gain_db": 1.5}
    }
  ]
}
```

`mute` is a list of `[start, end]` source-time ranges on the clip. Those ranges are muted on each rendered use of that clip. An `ambience` replacement is also clip-level, and takes `start`, `end`, `donor_start`, plus optional `fade`, all in seconds. Set optional `donor_gain_db` (−30 to +12 dB, default 0) to adjust just the replacement and its contribution to both fades. This keeps the picture timing and surrounding original audio intact. The donor range is taken from the **same clip's first audio stream**, has the same duration as the removed interval, and is aligned by sample frames at 48 kHz. A fade is applied around the replacement and consumes source and donor audio on each side; those ranges must fit in the clip. Each destination including its fades must stay clear of every other destination and every donor, including their fades. Several replacements can read the same reviewed room tone with independent gains. A replacement needs source audio. If it fully covers a mute range, that mute is omitted for that interval; a partial overlap is rejected. This is audio repair in the source timeline, not a second clip or external donor source.

Segment `audio` is optional and accepts only `highpass_hz` (20–20,000), `lowpass_hz` (20–20,000), and `gain_db` (-30–12). If both cutoffs are set, high pass must be below low pass; also, high pass must remain below the default low-pass Nyquist cutoff when the low pass is omitted. Each rendered segment gets its own tone filters.

Segment `effects` is an optional ordered list of at most eight operations. Each operation has a `type` and only the fields listed here:

| Type | Fields and limits |
| --- | --- |
| `grade` | Any subset of `brightness` (-0.15–0.15), `contrast` (0.7–1.3), `saturation` (0–1.5), `lift` (-0.10–0.10) |
| `look` | `preset`: `warm` or `mono` |
| `crop` | Fixed framing from the first frame. `zoom` (1.02–1.25), optional `x` and `y` (0–1, default 0.5) anchor the point held in place. |
| `push_in` | `zoom` (1.02–1.25, required), `x` and `y` (each 0–1, default 0.5); at most one per segment |
| `blur` | `radius`: integer 1–8 |
| `directional_blur` | `radius`: integer 1–8; `direction`: `horizontal` or `vertical` |
| `flip` | `axis`: `horizontal` or `vertical` |
| `region_blur` | `rect`: normalized top-left x, y, width and height; `radius`: integer 1–32; `feather`: 0–0.45 of shorter side (default 0.12) |
| `vignette` | `strength`: 0–1 (default 0.4); `x` and `y`: normalized center from 0 to 1 (default 0.5) |

Unknown operation types, extra fields, and out-of-range values are rejected. Operations are applied in listed order. Effects operate on normalized square-pixel SDR video at the requested even output dimensions and constant frame rate; they do not declare or convert spherical projection.

A regional blur stays fixed at its position in the effects chain. Position it after a crop or virtual-camera move to operate on those output coordinates. It snaps outwards to even pixel boundaries. Review coverage throughout the shot when obscuring an identity or detail.

## Spherical shots and transitions

A segment can set `reframe` to an object with `projection: "equirectangular"` for a stitched mono panorama. It accepts `yaw` and `roll` from −180° to 180°, `pitch` from −85° to 85°, and horizontal `hfov` from 8° to 120°. The initial view defaults to yaw, pitch and roll of 0° and a horizontal field of view of 90°. Up to 16 `keyframes` can set those same angle fields at increasing segment-local `time` values on distinct output frames. Omitted values carry forward. The view eases into and out of each keyframe, traverses the shorter yaw arc and holds the last view. Motion is bounded to 240 output frames per segment. The rendered rectilinear view feeds the optional segment effects.

A segment can instead set `spherical_layout` to an object with `kind` set to `split`, `stacked` or `inset` and exactly two `views` in the same camera format as `reframe`. Both projections use the same normalized source frames and pass through the same downstream effects. A split places the listed views from left to right. A stacked layout places them from top to bottom and gives each view half the output height, rounded to even pixel dimensions. For an inset, also set `corner` to `top-left`, `top-right`, `bottom-left` or `bottom-right`. The two entries are the main view and the overlay, respectively. The segment still has one audio track.

See [Automatic 360 framing](auto-reframing.md) for automatic plans, decision diagnostics and reusable observations.

Set top-level `audio_joins` to entries such as `{"after_segment": 0, "fade": 0.02}` for short linear fades on both sides of hard picture cuts. Indexes are zero-based, and fade lengths are source-independent seconds per side up to 0.5. The fades dip to silence around that boundary and keep the output duration.

Set top-level `picture_joins` to entries such as `{"after_segment": 0, "type": "dissolve", "duration": 0.3}`. Supported types are `dissolve`, `wipe_left`, `wipe_right`, `wipe_up` and `wipe_down`. Adjacent segments overlap in whole output frames with a synchronized audio crossfade. Each overlap shortens the output. Unlisted joins are cuts. One plan can use audio edge fades at hard cuts and picture overlaps at other cuts. Leave enough room in each shot for the fades and overlaps on both ends.

## Inspection and review packet

`inspect` creates a local version 1 inventory for supported video extensions. It samples 3 frames per clip by default; `--frames-per-clip` accepts 0–12 (zero means metadata only), and `--hash` adds a full source SHA-256. Inventory rows include relative file name, size and modification time, stable clip ID, technical video/audio metadata, and frame evidence references. Native `.insv` and `.360` files are cataloged as `needs_stitching` with no frames; they are not ready render inputs. A wide aspect ratio is only a review clue, not a projection declaration.

`review-packet` accepts a ready inventory clip, a finite nonempty source range within that clip, and a task. It selects only frames whose seek times fall inside that range, caps frames by task, validates that evidence files stay inside the evidence directory, and includes their hashes. If a transcript is supplied for a task with a character budget, only overlapping word entries within the selected range are included, up to that character limit; excess text is marked with `candidate_transcript_truncated`. The packet carries source identity (size/mtime and optional hash), selected technical facts, budget, and a digest over its contents. It does not carry the local file name or unrelated speech.

| Task | Recommended tier | Max frames | Max transcript characters |
| --- | --- | ---: | ---: |
| `media-check` | deterministic | 0 | 0 |
| `describe-shot` | small-local | 3 | 1200 |
| `speech-boundary` | focused | 2 | 2400 |
| `ambiguous-direction` | focused | 5 | 2800 |
| `subject-choice` | focused | 5 | 1600 |
| `story-decision` | focused | 5 | 3600 |

Pass the packet to `review-model PACKET --evidence-root INVENTORY_FOLDER --output REPORT` to apply the selected tier. A deterministic check reports technical fields without an HTTP request. For the other tiers, select an installed model using `--small-model` or `--focused-model`. The client verifies frame digests and limits inputs, then sends the selected evidence to a locally installed Ollama model over loopback. With `--cache DIR`, identical model, evidence and settings reuse the local advisory without rerunning inference. Treat advisory observations as leads and confirm them with the picture and sound. See the [local model walkthrough](local-review.md).

## Folder drafts and export checks

Use `draft INVENTORY --source FOOTAGE --output PLAN` to put ready full clips into a version 1 technical draft. Repeat `--clip ID` to choose their order and add `--transcripts DIR` to read word-timed files named by clip ID. Repeat `--reframe ID PLAN` to import the virtual cameras from a matching single-source automatic plan at the same delivery size and frame rate. A supplied folder transcript takes precedence over the imported direction cues. Successive virtual views of the same continuous source keep a single audio decode in the default hard-cut render, including inside a mixed folder draft. Unsupported clips and incomplete direction cues are flagged for review. Review the story, cues and spherical settings before treating the plan as a finished edit.

Use `verify-export OUTPUT --size 480x270 --fps 24 --duration 5.5` after rendering. The check fully decodes the video and audio, reports technical mismatches and records observations such as very dark frames, a sustained still image, digital silence and sample levels. Intentional stillness and quiet can produce observations. Panorama previews and reviewed panorama exports also sample up to eight frames for a slanted near-black boundary along the top or bottom. For a standalone render, add `--check-borders`. A `slanted_black_border` warning lists the sample times to inspect. Straight letterbox bars do not trigger this check. A dark diagonal object can trigger it, and a brief framing fault can fall between samples. Review creative framing, intelligibility and ambience by watching the result.

## Review spoken direction before rendering

Run `render --check-direction-audio` to require explicit reviewed audio ranges for each used clip with sound. Declare the original source audio allowed to remain audible in `clips[clip_id].direction_review.approved` as a list of half-open timestamp pairs. Add a `notes` array to classify a detected note when its boundary or content needs review. Each entry has a zero-based `index` into `direction_notes` and a `decision`.

| Decision | Requirements |
| --- | --- |
| `remove` | Treat the full note as private. Give the reviewed `end` when the note was unclosed. |
| `mixed` | Supply `private` timestamp pairs for the production speech. The remainder of the note must be covered by approved ranges. Narrow the clip's original mute and repair ranges to match the private words. |
| `keep` | The entire note must be covered by approved ranges. Use `"approval": "creator"` after the creator has explicitly agreed to include the production speech. |

For MCP sound review, call `get_preview_review(include_direction_notes=true)` with the preview workspace. Its `direction_notes` map gives each used clip’s note indices, detection status and original source boundaries, including a null end for an unclosed note. Use the returned plan fingerprint and note indices for `export_reviewed_cut`. The boundary list omits the spoken words.

When a closing marker has no matching opening, the draft withholds audio from the preceding closing marker (or clip start) through the newly detected close. Review this uncertain interval before using it in a checked export. A mixed decision can restore public speech inside it. A closing marker alone does not satisfy an expected opening count.

For a private span, `suggest-ambience` can rank source windows you have already listened to and identified as speech-free location sound. Provide those ranges with repeatable `--room-tone START END`. They must be inside approved source audio, with space for the full replacement and crossfade handles.

```bash
python3 scripts/video_script_injection.py suggest-ambience work/edit.json \
  --clip CLIP_ID --replace 1.0 3.8 --room-tone 10.1 16.9 \
  --output work/location-sound-candidates.json
```

The report compares level, short-term texture and distance from the edit. Listen to the candidates before putting a suggested `replacement` in the clip's `ambience` list. Keep the existing approval and export checks.

An audible private span needs an ambience repair covering the complete private range. Its donor and crossfade handles must lie inside approved source audio. Unresolved open or inferred notes block intersecting output. You can cut around private material when you have no suitable donor. This check validates the plan's classifications and ranges. It cannot determine what the recording says or authenticate who approved it.

From an MCP client, call `export_reviewed_cut` with the verified workspace, a fresh output directory and the `parent_preview_sha256` returned by `get_revision_context(include_camera=true)`. In `sound_reviews`, map each audible clip ID to its reviewed `direction_review`, and supply `ambience` or adjusted `mute` intervals when needed. The export starts from the preview's picture and audio restrictions, verifies the sources against the inventory and applies the same direction-audio checks as the CLI. The response identifies the movie, editable plan, measured timeline and verification report. Use this export directory as the base for subsequent revisions to preserve the reviewed soundtrack. A new picture edit rechecks audio approval against the intervals it uses.

Use `render --timeline` for a companion `.timeline.json` with measured frame counts, source time ranges, overlap ownership and audio treatments. Output seconds use the nominal frame rate and source seconds follow the segment seek. The table excludes original paths and transcript words. The renderer monitors free disk space on the output filesystem, where it also stages temporary media. The default reserve is 1024 MiB and can be set with `--reserve-mib`.

## Privacy and limits

Inspection, evidence extraction, review packet creation, and rendering are local file workflows. Inventory JSON may contain relative file names and private creation metadata (size and modification time); keep the inventory local. `--hash` reads the whole source and adds its fingerprint. Review packets intentionally omit the source path/name and unrelated transcript words, but selected frame images and selected transcript words may still be sensitive. Store and share them accordingly. Rendering writes a new output and does not overwrite an existing destination.

Native 360° source files need stitching before local reframing. A technical export check cannot classify speech as viewer-facing or establish that a room or street sounds natural. Review the final picture and sound together.

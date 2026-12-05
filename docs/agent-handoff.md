# Editorial handoff

The active assistant examines the creator's evidence, writes the decisions in JSON and uses the bundled deterministic tools in an execution workspace. The same files can be moved to another compatible execution workspace with the matching originals. Use paths relative to the footage folder so the decisions survive that move.

## Create a first cut

When a shell is available, inventory sources and extract timecoded thumbnails with:

```bash
python3 scripts/video_script_injection.py inspect footage --hash --frames-per-clip 5 --output work/evidence
```

Read the available frames, video and timed words. Ask for the missing evidence that would change the edit if the environment cannot inspect the source directly. Treat filenames as identifiers and verify scene content against the material.

Write a UTF-8 `decisions.json` in the desired picture order. Timecodes are seconds from the start of each original file. Each reason records what the selection adds to the film.

```json
{
  "version": 1,
  "summary": "Establish the setting, then show the detail that demonstrates the technique.",
  "choices": [
    {"file": "bench-wide.mp4", "start": 2, "end": 6, "reason": "The whole work area establishes the setup."},
    {
      "file": "panorama.mp4",
      "start": 4,
      "end": 9,
      "reason": "A synchronized view of the hands keeps the contact point visible.",
      "reframe": {"yaw": 40, "pitch": -20, "hfov": 68}
    }
  ]
}
```

For a handoff between workspaces, copy the sampled file’s catalog `sha256` into the choice as `source_hash`. This binds the time range to those exact original bytes, even when another file has the same name and duration. First cuts made with an editorial plan also retain the measured hashes in the editable and preview plans. Subsequent renders check the selected footage against those hashes. Older plans without hashes remain usable.

Use optional `reframe` with `yaw`, `pitch`, `roll` or `hfov` only for confirmed stitched panoramas. It supplies a static view. For tracked framing, write [version 1 observations](auto-reframing.md#reuse-observations) and pass a repeatable pair such as `--observations panorama.mp4 work/panorama-observations.json`. Keep exact bounds when reusing an authored animated segment, or supply an expressly chosen static camera.

A first-cut choice can set `spherical_layout` to show two simultaneous static views of the selected panorama. Use the same `split`, `stacked` or `inset` arrangement as in a revision. Supply two `views` in display order with camera angles and horizontal fields of view. For an inset, also supply its `corner`. An explicit layout applies throughout that choice and replaces any tracked camera there.

For a client without shared file access, call `inspect_footage`, then pass the returned inventory path to `get_source_catalog`. Its pages list relative filenames, clip IDs, source durations and the available sample times in seconds. Use `get_source_sample` with that inventory path, clip ID and zero-based sample index to inspect an approved image before choosing a source interval. For an audio-capable editor authorized to hear original sound, call `get_source_audio` with the source folder, inventory, clip ID and approved source-time interval. It returns up to ten seconds of the original first audio track, including any speech in those seconds. Choose `get_preview_audio` to hear the protected film mix. A planning-only editor can instead use an approved timed transcript.

Pass approved timed transcripts directly to MCP `first_cut` as a `transcripts` object keyed by catalog clip ID. Each value has a `words` array with `word`, `start` and `end` in source seconds per entry. When timing words against an inventoried source, retain its catalog `sha256` in the transcript as `source_hash`. Carry that original digest through revisions. A mismatch stops the cut if someone later replaces the recording under the same name. Older transcripts without a digest require a source check by the editor. A server-side transcript directory is also accepted. Use `expect_direction` for takes known to contain private cues and supply the recorded opening and closing phrases. Check the withheld source intervals in the returned review.

For an ordinary shot, use `get_source_frame(source, inventory, clip, start_seconds, end_seconds)` to inspect a gesture or a reaction between catalog samples. Supply the inventoried footage directory and an approved half-open source interval. The response includes one JPEG, the decoded source time and the inventory hash when available. A range without a picture returns no image. Use `get_source_audio` separately when the matching sound is approved.

For a confirmed stitched panorama, call `get_panorama_sample` with the approved server-side source filename and a source time in seconds. For a review limited to a source interval, pass its exclusive upper bound as `end_seconds`. If the interval has no decoded picture, the tool returns an error without an image. Compare sheets from several times around a candidate action. The response labels the request with `seek_seconds` and the decoded source picture with `source_frame_seconds`. Count distinct source pictures when judging sustained contact. Several requests can return the same picture across a recording gap. Read tiles left to right across each row (yaw 0°, +90°, 180°, −90°). For small details such as a driver touching a screw head, repeat the call with `tile` (0–3) and optionally `bbox` ([left, top, right, bottom], normalized within the tile). This projects a 1024-pixel square tile directly from the original frame and returns the requested region. Its metadata gives the enclosing pixel bounds. Both sheets and crops report the encoded panorama width and height in `source_panorama_size_pixels`. A large preview can magnify a blurred contact point. Check that the tool tip and its target can be distinguished in successive frames before choosing a detail shot. To return a point from the cropped JPEG to normalized tile coordinates, add the crop's left and top to its pixel x and y and divide each sum by `tile_size_pixels`. Express target coordinates relative to the selected tile. Send the time windows to `first_cut` as inline observations. When the images cannot resolve the eyes or contact point, leave those measurements unspecified and keep the work area wide.


In an MCP client, pass the version 1 plan itself as the `editorial_plan` argument to `first_cut`, with the footage directory as `source` and a new workspace as `output`. A server-side plan file path also works. The equivalent CLI accepts the plan on standard input with `first-cut footage --editorial-plan-stdin --output work/first`. Both routes apply the source intervals and record each editorial reason in the resulting workspace.

Pass word-timed transcripts as `--transcripts DIR`. Name them by the clip ID from the source inventory with a `.json` extension. Each file has a `words` array of `{"word": "...", "start": 0.4, "end": 0.8}` source-time entries. Use empty words only for footage confirmed to have no speech. The protected preview withholds uncertain or private sound for review.

```bash
python3 scripts/video_script_injection.py first-cut footage \
  --editorial-plan decisions.json --transcripts work/transcripts \
  --stitched panorama.mp4 --opening "Regie an" --closing "Film ab" \
  --size 1920x1080 --fps 24 --output work/first
```

Use the files in [first cut and revisions](first-cut.md) for review. The handoff assigns picture selections and virtual camera choices. Use the [reviewed audio controls](render-plan.md#review-spoken-direction-before-rendering) to approve audience dialogue or prepare sound replacements on the editable plan.

## Revise an existing version

Interpret the creator's words against the scene and the verified timeline. Use the original segment index to identify each picture in the new sequence. The example moves segment 2 first and trims the next shot to source seconds 1–5.

```json
{
  "version": 1,
  "request": "Start with the panorama, then use seconds 1 to 5 from the opening.",
  "segments": [
    {"from": 2},
    {"from": 0, "start": 1, "end": 5}
  ]
}
```

Render it with `revise-cut work/first --changes revision.json --output work/second`. Retain the previous version and preview audio protections. When an existing pair of shots stays together, its transition follows the pair if the outgoing end and incoming start are unchanged. New or retimed boundaries use hard cuts. For a targeted change, read `revision-context --include-joins` (MCP `get_revision_context(include_joins=True)`). It returns the current transition lists, both parent fingerprints, the output fps and each shot’s half-open frame range. A picture overlap appears in both neighboring ranges. Supply both complete transition lists using the revised segment indices when editing transitions. Omitted lists are cleared when either list is supplied.

When a request refers to the first, second or fourth shot, inspect the camera context and preview before mapping those words to segment indices. Panorama trackers may divide one continuous view into several observation windows. With `include_camera`, `continues_static_view: true` indicates a contiguous source range with the same fixed virtual view as the preceding segment, free of picture effects or a transition at that boundary. A missing marker leaves the visual cut for the editor to check. A source recording can itself contain cuts.

For “show the screw half a second earlier,” locate the first detail view in the camera context. If the work area and the detail are fixed views of the same panorama, check the contact at the earlier source time. Split the preceding segment at the requested output frame, mapping it to the corresponding source time. Use the original camera for the first part and copy the following detail view into `reframe` for the second. Preserve both source intervals and the following segment. Verify that every source frame still plays once in its original position. In the eight-second screw test at 24 fps, advancing the cut from 5.0 to 4.5 seconds changed the virtual camera on frames 108–119 only.

For “switch to the front camera one second earlier,” keep the parent shot order in `segments` and add `"roll_cut": {"after_segment": 0, "seconds": -1}` at the top level. For “one frame earlier,” use `"frames": -1` in place of seconds. The sync context includes the output frame rate. When an inventory is available, each incoming shot lists `source_roll_range_frames` for its cut with the previous shot in the current order. The inclusive signed range accounts for available source footage and leaves at least one frame per shot. Animated crops and transition lengths may constrain the edit further. The index identifies the outgoing shot in the revised order. A negative shift takes time from that shot and adds the same time to the next one. Both source boundaries move by the same amount, preserving their camera-time offset. Use a whole number of output frames and enough source material on both sides. A roll may introduce previously unheard sound. Check the child review for newly withheld source intervals before sound approval.

For a request such as “make the second shot three decibels quieter,” use `{"from": 1, "gain_db_delta": -3}`. This adjusts the existing shot level, including reviewed room tone. The resulting gain must be between −30 and +12 dB. To change the level across a picture cut, apply the adjustment to each requested shot.

To lower only an existing room-tone replacement, keep the shot selections and add e.g. `"room_tone_gains": [{"from": 0, "source_seconds": 6, "gain_db_delta": -6}]` at the top level. Request `include_sound: true` from `get_revision_context` (CLI `--include-sound`) for the current shot and replacement levels. Pick a source time inside the returned replacement interval and copy both parent fingerprints. The adjustment follows that source repair wherever the clip is used and includes both fades.

To keep the subject and camera movement while tightening an existing panorama shot, include `{"from": 1, "hfov_delta": -10}` for that segment. This subtracts ten degrees from its horizontal field of view throughout the shot. Use a positive number to widen the view. A split or inset applies the same change to each view. With camera context enabled, each panorama shot reports `hfov_delta_range` in degrees. Its inclusive limits account for every view and lens keyframe. Choose a nonzero adjustment within the range, or leave the shot unchanged. Each resulting lens angle must stay within 8–120 degrees. Use `reframe` for a replacement camera. For a simultaneous split, supply e.g. `{"from": 1, "spherical_layout": {"kind": "split", "views": [{"yaw": -23, "pitch": 37, "hfov": 46}, {"yaw": 2, "pitch": -7, "hfov": 42}]}}`. Choose the angles from the shot evidence. Views appear left to right and share the original source time and audio.

For a portrait interview with a large unused area above and below the shared shot, you can request `"spherical_layout": {"kind": "stacked", "views": [{"yaw": -16, "pitch": 4, "hfov": 33}, {"yaw": 13, "pitch": 4, "hfov": 35}]}` on a panorama segment. The first view appears above the second. Choose angles from the actual source and check both panes where gestures reach furthest. The camera context of the new version preserves their order.

## Hand off from planning-only environments

When the editor can match an action across two cameras, record `match_action` on the incoming choice of the first-cut plan. Describe the visible event at the outgoing end and incoming start, such as the hands tilting a marked corner of the box. The editor stores those two source times as a sync point. For a revision, use `get_revision_context(include_sync=true)` or CLI `revision-context --include-sync` to retrieve them. The numeric handoff excludes the cue description. Check the action again near the proposed cut when camera clocks may have drifted.

Give the creator the decision JSON, any 360 observations, available timed transcripts and the exact list of source filenames needed to render. Use the same folder structure when the files enter an execution workspace. Mark unknown source times or audio boundaries for review instead of inventing exact values. A compatible assistant or a manual invocation of the bundled commands can render and check the plan there.

For a revision in a new workspace, create the initial cut with `first-cut --hash`. Copy the authorized originals and the first-cut workspace, keeping their paths relative to one another. For later revisions, preserve the relative layout of the parent workspaces, referenced inventory and transcript directory. The film path in a new workspace’s `export-check.json` resolves relative to that report. Older reports can still name the sender’s absolute path. In that case locate the transferred film through `review.json` and rerun `verify-export` on the received file. Keep its adjacent `omitted-source-plans.json` with it when present. This workspace file can contain private direction notes and belongs in an authorized transfer. The renderer verifies each selected original against the recorded size and SHA-256 even if the transfer changed its modification time. For separately generated panorama plans, use `auto-reframe --hash` before transfer. A hashed first cut also binds its panorama plans to the source content. The recipient can render those plans directly or reuse them with `draft --reframe` after unpacking an archive. Older inventories and framing plans without hashes require the original size and modification time.

If the received media have different filenames, run `python3 scripts/video_script_injection.py restore-sources checked/evidence/inventory.json received --output material` from the transferred project. An MCP client can call `restore_sources(inventory, candidates, output)` for the same operation. Supply the authorized search directory and the original relative media location as a fresh directory under an existing parent. This copies every inventoried source, including unused takes, after matching size and SHA-256. The recipient can then apply the original revision decision with its recorded fingerprints.

For an order or timing revision in a planning-only assistant, run
`python3 scripts/video_script_injection.py revision-context work/first` or call
the MCP tool `get_revision_context`. Give the planner the resulting JSON and
the authorized change request. Source numbers group shots from the same
original within this handoff. Film times locate shots in the preview, and
source times bound the trims. For a content-based choice, add only the scene
descriptions or samples approved for that assistant.

For a fixed crop or another picture effect, request `--include-effects` (MCP `include_effects=true`). Each shot returns its ordered effects list. To change one effect, copy that list and edit its parameters in place. Keep the order, including any blur masks. For an adjustment in place, send a top-level `segment_updates` list containing only the modified shot entries, such as `[{"from":1,"effects":[{"type":"crop","zoom":1.08}]}]`. The renderer expands these updates into the full shot sequence and records that sequence for the next editor. The alternative `segments` field specifies the entire new sequence: omitting a shot there removes it from the film.

For a framing revision, add `--include-camera` or pass `include_camera: true` to the MCP tool. Each panorama shot then describes its layout and starting camera angles in degrees. When a recognized planner decision is available, the sibling `camera_decision` gives the reason. Worksite observations can also include `contact`, `visibility` and `gaze_fit_bounds` (the low and high angular agreement over plausible depths). A held pointing or presentation decision can include its current `point` or `present` score. If the held object is hidden, the reason can persist without a new observation. These are relative evidence scores. Region names and free-form editor notes stay in the source workspace. Keyframe times are seconds from the start of the shot, and omitted angles carry forward.

Have the planner copy both `parent_timeline_sha256` and `parent_preview_sha256` from the context into its version 1 changes JSON
beside `request` and `segments`. Apply that file with `revise-cut` in the
workspace holding the originals. The renderer checks the supplied fingerprints before creating a revision. The preview-plan fingerprint distinguishes cuts with identical timing and different source hashes or camera and sound decisions. Legacy change files can still be applied.

For feedback referring to an earlier editorial decision, use `revision-context --include-request` or MCP `get_revision_context(include_request=true)` when the recipient may read that request. The optional `creator_revision` object contains the previous creator wording and any recorded interpretation. Combine with `include_sound` to inspect the resulting shot levels. The default context omits these texts.

When reviewing an exported movie, use `revision-context --include-film-hash` or MCP `get_revision_context(include_film_hash=true)`. Compare `parent_film_sha256` with the SHA-256 of the exact file screened by the creator. Carry the matching value into the changes alongside the two plan fingerprints. This catches swapped exports even when the timeline and preview plan in the workspace are identical. A separately re-encoded viewing copy needs its own link back to the reviewed export.

With MCP, pass the changes object itself as the `changes` argument to
`revise_cut`, alongside `base` and a fresh `output` workspace on the server.
This lets the planning client submit the decision without writing a file on
the editing machine. The CLI accepts the same object on standard input with
`revise-cut work/first --changes-stdin --output work/second`. Both entry points
store the applied decision in the new workspace's `changes.json`.


For a spoken revision in an audio-capable MCP client, call `get_revision_audio` with the approved feedback recording’s `request_audio` path. It returns the first audio track as a mono 16 kHz WAV audio block, with a two-minute limit per recording. A creator can provide a phone video or an M4A voice memo directly, including files whose playback index is at the end. Only the decoded sound is returned to the client. Combine the heard instruction with `get_revision_context` and submit the changes to `revise_cut`. The client needs permission to receive that recording and the ability to interpret audio content blocks. A text-only client can call `get_revision_transcript(request_audio, transcript)` with the original recording and an approved JSON transcript containing `text` and `audio_sha256`. The latter is the lowercase SHA-256 of the entire original file. The tool checks the recording identity and returns the saved wording. Transcript accuracy depends on the supplier. This route uses FFmpeg for decoding on the editing computer.


Call `get_preview_review` on a first-cut or revision workspace before selecting review excerpts. It returns export and edit warnings, suspected dialogue cuts with output frame positions, and each withheld audio interval in film and source seconds. A repeated use of a source can produce multiple film positions. A null dialogue report means that version has no recorded dialogue check. Use the reported times to review the rendered cut with the creator or an authorized audio-capable assistant.

For visual review in an image-capable client, call `get_preview_frame` with the verified workspace (`base`) and a zero-based output frame number (`frame`). Share only frames approved for this client. The response pairs a JPEG of the rendered cut with its frame number, frame rate and film time. Set `include_sources=true` to get the picture transition, the contributing segment indices (`from` in the revision context), each segment’s frame offset and its nominal source interval. A dissolve reports both segments. Use the nominal intervals to locate the action; for decoded source timestamps inspect the originals. Older timelines without picture ranges return `picture_sources: null`. Inspect adjacent frames across a disputed cut or compare matching moments in two revisions. A single frame can support a framing decision; sound and motion need separate evidence.

For an audio review, call `get_preview_audio` with the verified workspace and an approved interval of up to ten seconds. Give the first film frame and the exclusive end frame. The response includes the interval and a 48 kHz stereo WAV from the rendered preview. For a level revision, request matching intervals on both exports with `include_audio: false` to return only the stereo RMS level in dBFS and a digital-silence flag. Silence has a null RMS level. The value measures decoded sample energy across both channels. Listen across the cut for clipped speech, audible direction and changes in ambience. Record what you heard at that film time. A client without audio input can pass the excerpt to an authorized listener and leave the listening check open.

For a framing change during a single sentence, split the parent entries at the output frames covering the first and last words. Set the new camera only on the pieces covering that sentence. A retained prefix can reuse the full camera move when its last keyframe still fits. A retained tail starting after the move inherits the settled position and lens. When a boundary cuts through the movement, provide updated camera settings for the shortened shot.

For a request referring to quoted dialogue, call MCP `find_preview_phrase(base, phrase)` on the reviewed workspace. It matches consecutive transcript words ignoring case and punctuation, including across continuous camera cuts. Each occurrence has a clip ID, source times and film times. Muted and room-tone intervals are excluded. An empty list with a missing transcript means coverage is incomplete. Inspect or listen to the approved film interval before changing its framing.

When reviewing alternate takes for the first cut, `unused_takes` can record a source that was left out entirely. Each entry contains its inventory-relative `file` and a short editorial `reason`. The first cut writes this decision with the clip ID and available source hash to `editorial.json`. Use the source inventory to locate the alternate if the creator later asks about it.

Call MCP `get_unused_takes(base)` from the current review workspace to retrieve the first editor’s recorded omissions. Use the returned inventory and clip ID with `get_source_sample`, or the source folder and inventory with `get_source_audio`, when that material is approved for the reviewing assistant. An empty `unused_takes` list means the first editor recorded no omissions. Each recorded take’s `current_uses` lists all its appearances in the requested version, with the current segment index, original source seconds, and film frames and seconds (end exclusive). Check this list before inserting a take or moving an existing appearance.

To restore a take in a new revision, read its clip ID and SHA-256 from the inventory. In the revision’s ordered `segments`, place an entry like the following at the desired cut. Times are in seconds from the start of the original recording. Replace the placeholders with the inventory values.

```json
[
  {"from": 0},
  {"from": 1},
  {"inventory_clip": "<clip ID>", "source_hash": "<SHA-256>", "start": 0, "end": 2.25}
]
```

For example, if a false start ends at 2.19 seconds and a production remark begins at 2.39, an outtake ending at 2.25 preserves the pause before the remark. Inspect the child review’s withheld intervals and listen to the selected source before approving its sound through `export_reviewed_cut`. The parent reference preserves the previous version for comparison.

For a planning assistant authorized to receive the audience dialogue, call `get_reviewed_dialogue(base)` on a sound-reviewed cut. It maps complete transcript entries into film order using approved original audio and excludes intervals covered by mutes or ambience replacements. Supply these film-time words in the handoff. Check `missing_transcripts` and the reported timing method when interpreting gaps or estimated word boundaries.

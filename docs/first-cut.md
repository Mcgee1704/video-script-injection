# First cut and revisions

Give the editing assistant a folder of originals and tell it what viewers should get from the film. State the intended output format if it matters. The assistant prepares a local review workspace and returns a playable draft, plus source times for the decisions that need discussion. Describe changes in ordinary language and compare successive versions.

## Create the first review version

```bash
python3 scripts/video_script_injection.py first-cut footage \
  --transcripts work/transcripts --opening "Regie an" --closing "Film ab" \
  --stitched take-360.mp4 --size 1920x1080 --fps 24 --output work/first
```

With `--editorial-plan`, the current assistant's [source-time handoff](agent-handoff.md) selects and orders footage. A technical draft without choices follows inventory order. Both retain stable clip IDs, source times and the original source files. A recognized equirectangular panorama gets a virtual camera. Use repeatable `--stitched RELATIVE_FILE` for explicitly confirmed stitched 2:1 footage without panorama metadata. Supply agent-authored `--observations RELATIVE_FILE JSON` or a static view in the editorial plan. The preview lists any remaining forward-overview defaults. Native dual-lens footage needs stitching. The optional Ollama switches add a separate inference route where that runtime is already available.

Supply word-timed transcripts as `<clip-id>.json` files. Use the same letter case and paths as the source inventory. You can also supply `--transcribe-provider` with the [video-cut transcription provider](https://github.com/broomva/skills/tree/main/skills/video/video-cut) and `--language` when needed. A confirmed speech-free clip can use a transcript with an empty `words` array. The preview silences detected direction cues and withholds uncertain source audio. Its review report identifies those source intervals. Make an audience-ready soundtrack from approved dialogue and matched room tone after listening. See [reviewed audio controls](render-plan.md#review-spoken-direction-before-rendering).

Pass `--framing-plan take-360.mp4 camera.json` to `first-cut` to reuse the previously selected camera views. In MCP, supply `framing_plans={"take-360.mp4":"path/to/camera.json"}`. The preview inherits dimensions and frame rate from the plan. It withholds the entire source soundtrack when no transcript is supplied, even if the camera plan lists individual private cues. The editable plan retains those cue times for review.

When importing an existing camera plan with `draft --reframe`, a later transcript adds direction notes and mute intervals. The draft retains previously recorded protections even when the new transcript covers only part of the clip. Listen to any remaining unreviewed audio before approving it.

For clips known to contain spoken direction, pass one `--expect-direction RELATIVE_FILE` per source. If the transcript misses the opening cue entirely, the preview withholds that source's audio and records `expected_direction_not_found` in `review.json`. Check the recording and correct the timed transcript before restoring audio. If the creator recalls at least two instructions in a take, pass `--expect-direction-count interview.mp4 2` or set the MCP parameter `expect_direction_count={"interview.mp4": 2}`. The review records the expected minimum and detected count on a shortfall and withholds the full source soundtrack in the preview. Reaching the count still requires checking the actual words and boundaries.

| Artifact | Use |
| --- | --- |
| `preview.mp4` | Watch the first review version |
| `review.json` | See excluded sources, framing defaults and audio withheld in the preview |
| `preview.timeline.json` | Match playback frames and positions to source time |
| `edit.json` | Revise the editable plan and prepare the reviewed soundtrack |
| `preview-plan.json` and `export-check.json` | Reproduce and inspect the measured preview |

In `review.json`, `dialogue_review.possible_word_cuts` lists audible edit boundaries more than half an output frame inside a timed word. Use the output frame and the original word interval to listen to the cut and adjust its source time if needed. Continuous source audio across a hard picture cut is excluded. `missing_transcripts` identifies sources whose audible boundaries could not be checked. The `trailing_ellipsis` list flags a shot ending on a transcribed ellipsis before the next source word. Review whether the hesitation is an intentional ending or the start of an answer worth keeping. A transcript supplier can declare `word_timing_method` alongside `words`. Use `sentence_interpolation` for positions distributed within a sentence, `word_alignment` for word-level alignment to the audio, or `manual` for times marked by a person. Edge findings and MCP phrase matches carry this method when supplied. For an interpolated edge, listen around the reported time before moving the cut. An absent method leaves the origin of the timing unknown.

Timecoded JPEGs in a fresh source inventory record the requested position in `requested_seconds` and the decoded frame's source timestamp in `seek_seconds`. The picture samples cover the interval from `picture_start_seconds` to the end of the clip. Use the decoded time to associate a JPEG with dialogue or hand contact. Older inventories recorded the requested position alone. Run `inspect` into a new evidence directory when a frame-accurate decision depends on those samples.

## Ask for a revision

For a spoken handoff across assistants, give an audio-capable assistant the approved voice note through `get_revision_audio`. If it needs a separate speech service, provide the note to a service authorized for that recording. The film and the edit plan can stay in their existing workspace. Give the revising assistant the recognized wording and the current `get_revision_context` result. It interprets the change, copies both parent fingerprints into its decisions and submits them to `revise_cut`. Check the rendered result against the request, particularly ordinal words such as “fourth” and “second”. Keep the recording out of the film soundtrack.

The assistant can translate the request into source-time edits using the timeline and the source evidence. For simple clip order, trimming, basic looks or stated virtual-camera settings, the command can also interpret a request directly with an installed local Ollama model.

```bash
python3 scripts/video_script_injection.py revise-cut work/first \
  --request "Starte mit der Werkbank. Beim zweiten Clip schneide vorne eine Sekunde weg." \
  --local-model MODEL --output work/revision-02
```

For recorded feedback, give the voice note directly to the local revision workflow. Use a transcription provider compatible with the first-cut command and an installed revision model:

```bash
python3 scripts/video_script_injection.py revise-cut work/first \
  --request-audio feedback.wav --transcribe-provider /path/to/transcribe_local.py \
  --language de --local-model MODEL --output work/revision-02
```

Compare the recognized words in `request-transcript.json` with the recording, especially scene names, order and quantities. The recording stays separate from the film soundtrack. Assistants with their own speech tools can interpret the recording and supply the same source-time changes through `--changes`.

The direct model sees the request, clip names, recorded editorial reasons, current treatments and the corresponding source and film times. For decisions that need visible scene evidence or audio review, have the assistant inspect the relevant source moments and supply a deterministic `--changes` file:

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

List the requested output order, with `from` as a zero-based index into the existing edit segments. Omitted bounds retain the selected segment's original source times. Supply new virtual-camera settings or effects when trimming an authored camera move, so the new segment has its own deliberate timing. The new workspace retains the previous audio restrictions and records the applied changes in `changes.json`. Both versions remain playable. Once the creator approves the cut and sound, render the revised `edit.json` with `--check-direction-audio --timeline` and the approved source audio and ambience ranges.

When a revision moves a scene, find the shared moment in each `preview.timeline.json` by clip ID and source time. Use `changes.json` to distinguish repeated uses of the same take. Read the film frame separately for each version. For example, removing the opening explanation in the bridge scene moves the question at source second 9.25 from film frame 141 to frame 0 at 24 fps. Compare the picture and soundtrack from those two positions to check that the question and answer survived the trim. For the creator's viewing copies, include the old and new openings so the different entrances can be judged in context.

Both preview commands accept `--reserve-mib` (default 1024). They check the output filesystem before starting and monitor it while rendering. When working across machines, check space on each destination before copying sources. Reuse an existing authorized copy when available.

## Repair a clipped line

Use the reported segment index and source time to find the affected shot. Check the original recording and the surrounding timed words. Recover enough of the sentence for the intended meaning. The start of the flagged word alone may leave the viewer hearing only the second half of a question.

For a handoff to another provider, use `revision-context WORKSPACE --include-parent-shots` or MCP `get_revision_context` with `include_parent_shots: true`. The output maps each retained shot to its previous index and lists omitted shots. An inserted shot has a null parent index. The editor can compare these versions without sharing the local workspace path or inventory identifiers. Previous request text requires the separate `include_request` option.

To undo a lens change, combine `--include-camera` and `--include-parent-shots`. The current camera decision reports the signed `hfov_delta` in degrees. For retained shots, `parent_camera_decision` gives the preceding framing rationale when its plan checksum has been verified. Invert the signed adjustment to restore the previous field of view while preserving shot times and camera direction.

If the requested shot is entirely absent, call `get_revision_context` with `include_parent: true` or run `revision-context WORKSPACE --include-parent`. Each retained occurrence carries its recorded `parent_segment`. The `parent.omitted` list names whole omitted occurrences by their indices and source and film times in that parent. Two shots can use identical source seconds. Use the recorded indices to distinguish them. If the list is empty, follow `parent.base` back one version and repeat. A first cut reports `parent: null`. Check `fingerprints_checked` when traversing older versions. An empty list means the relationship was inferred from the recorded indices and clip IDs. New revisions record both parent fingerprints at render time.

Branch from the nearest version containing the missing shot. Compare intervening changes against the current cut and carry forward accepted trims, levels, transitions and private audio restrictions. Use the chosen ancestor’s fingerprints in the new revision. Compare retained shots against the current cut and the restored shot against its earlier preview. Run `compare-audio-protection CURRENT RESTORED` or call MCP `compare_audio_protection(reference, candidate)` before sharing a rebuilt cut. It checks whether previously muted or room-tone-replaced source intervals appear in the candidate as original sound or as room tone, including fade handles. Each finding gives the candidate segment and half-open source and film sample ranges at 48 kHz. Listen at those film positions. Resolve unmatched candidate sources separately. For older inventories without a stored digest, the tool checks the file’s recorded size and timestamp and hashes the available original. The comparison covers restrictions represented in the reference plan. A missing cue in both plans requires listening to the source.

In an MCP client, call `get_shot_history` with the current workspace and zero-based segment index. It follows each recorded `from` index across revisions and returns the source bounds and film position in each ancestor. Use the nearest version containing the complete phrase. Compare subsequent changes before rebuilding, especially trims on other shots or accepted picture treatments.

If the needed audio was trimmed away during a revision, open its `review.json` and resolve `parent` relative to that workspace. In the revision's `changes.json`, a retained shot refers to its parent through `from`. An inserted shot refers to its inventory source through `inventory_clip`. Copy those changes, adjust only the affected boundary, and render from the parent into a new workspace. Omitting `start` restores the parent shot's original beginning. If an earlier version introduced the trim, trace back to that version and reapply any subsequent accepted edits. For an original first cut, adjust the source-time editorial plan and rebuild a new version. Carry forward the approved audio restrictions and original framing choices.

For example, the bridge-dialogue test deliberately began a question at source second 11.50, inside a word timed at 11.22–11.86. Restoring the parent shot's start at 9.25 recovered the complete question while keeping the preceding explanation out. In the repaired preview, check the question, the join to the answer, and any previously accepted choices. Re-run the dialogue review and listen even when the report lists no possible word cuts.

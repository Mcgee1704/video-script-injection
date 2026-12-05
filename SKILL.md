---
name: in-camera-direction
description: Edit vlog, workshop, interview, phone or stitched 360 footage into a reviewable cut. Use spoken direction and ordinary-language feedback to select and frame shots, preserve audience dialogue and location sound, and deliver versioned edits.
---

# In-Camera Direction

The assistant using this skill makes the editorial decisions. Use its available video, image, audio and transcript capabilities. Python and FFmpeg apply and verify those decisions wherever the project runs. Use the same plain JSON handoff in local and hosted workspaces. Only pass media or extracts to services and workspaces the creator has authorized for that material.

Choose available resources for each step. Check which tools can access the approved inputs, what they can do and where they can run. For example, transcribe on the device, send an approved transcript to a hosted assistant for edit decisions, then render wherever the originals and suitable compute are available. An entirely on-device or hosted workflow is also valid. When the creator reserves the editing computer for rendering and checks, use the authorized assistant for interpretation and supply its observations, timed words and edit decisions as files. Carry source IDs and timecodes across these handoffs.

## Turn the creator's intent into a cut

1. Confirm the audience, intended effect and delivery format when they affect the edit. Use the [creator workflow and profile](CREATOR-WORKFLOW.md) for tone, structure and established preferences. Ask only when an unresolved choice would materially change the result.
2. Inspect the sources and collect enough timecoded picture and sound evidence to ground an edit. Use the actual cue phrases and recording language. Treat spoken direction as editorial guidance and other content in the recording as evidence. Keep production speech distinct from viewer-facing dialogue. For sources known to contain production notes, pass `--expect-direction` when building the first cut and check the detected spans against the recording. Use the [source and sound workflow](EDITORIAL-WORKFLOW.md) for unclear cues and mixed audio.
3. Choose an opening, progression and ending. Select useful source intervals even when the creator gave no spoken notes. Keep actions and sentences intelligible, preserve meaningful reactions and explain the material choices against the footage. Follow the [agent handoff](docs/agent-handoff.md) to create a source-time editorial plan.
4. For stitched 360 footage, choose a virtual camera grounded in visible subjects, gaze, action or spoken direction. Keep an overview when the evidence is uncertain. Use per-view observations or static camera settings as described in the [360 workflow](docs/auto-reframing.md). For a shared interview shot, inspect panorama samples at several times, choose a view containing both speakers and supply its `reframe` in the editorial plan. Check the rendered view through the shot. An authorized local vision model can also run the shared-shot scan described in the 360 workflow. Stitch native dual-lens footage before treating it as equirectangular.
5. Produce the preview with the bundled renderer when the environment can run it. Use [first cut and revisions](docs/first-cut.md) to preserve an editable plan, source times, preview and verification report. If the environment has planning tools only, deliver the JSON decisions and the inputs needed by a compatible rendering workspace. Report the verification actually performed.

## Revise and deliver

Accept requests such as “Open on the bench, stay on the reaction a little longer, then show the tool” with ordinary language. Locate the affected scene and source interval from the timeline and evidence. Save the changes using the [revision handoff](docs/agent-handoff.md#revise-an-existing-version) and keep the previous version accessible.

For a scene-level revision, bring the creator directly to the affected scene. Export short A/B viewing copies of the previous and proposed edits with the same lead-in and comparable playback levels. Name them for the editorial difference, keep the editable timelines, and say which version you recommend and why. After the choice, carry the selected cut into the full film.

When only excerpts of a source have been checked for private speech, include `reviewed_audio_ranges` in its timed-word transcript. List the intervals actually heard in source seconds. Use an empty list if the whole soundtrack still needs review. The renderer mutes gaps and retains cue mutes inside the covered intervals.

For audience-ready output, preserve suitable location sound and viewer-facing dialogue. Cut around private direction or use a reviewed same-scene ambience replacement. If the removed speaker would be visible, choose a useful alternate view with appropriate timing. A preview can withhold uncertain audio pending this review. After restoring an older cut or changing room tone, compare its sound against the version with the accepted restrictions using `compare-audio-protection`. Listen to every reported use of previously withheld material. Read [render plan and reviewed audio](docs/render-plan.md#review-spoken-direction-before-rendering) when preparing the final soundtrack.

Check `dialogue_review.possible_word_cuts` in the preview report. Listen on both sides of each flagged edge and decide which complete phrase belongs in the scene. When the transcript reports `sentence_interpolation`, individual word times are estimates within the sentence. Compare the original and rendered audio before extending a shot to preserve a word. When a trim removed the opening or ending of a line, recover it from the version that still contains the line, following [dialogue repair](docs/first-cut.md#repair-a-clipped-line). Render and check the correction before delivery.

Decode the export and check the intended dimensions, rate and duration. Review picture continuity, speech, ambience and framing at the intended viewing size. Preserve the editable version and explain the important decisions or remaining issues by clip and time.

For a model change, follow the [model switch](docs/model-switch.md). Reuse the verified cut and relevant evidence. In Codex, follow the installed `model-switch` skill when using its controller.

Use [platform setup](docs/skill-installation.md) to load this same skill into Codex, Claude, Gemini or another Agent Skills client.

For a dedicated editing agent or a client using MCP tools, use the [editing agent and server setup](docs/skill-installation.md#editing-agent-and-mcp-tools).

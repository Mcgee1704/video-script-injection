<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/in-camera-direction-logo-dark.png">
  <img src="assets/in-camera-direction-logo.png" alt="In-Camera Direction logo" width="640">
</picture>

# In-Camera Direction

**You direct while filming. AI edits the footage.**

*AI-assisted video editing guided by spoken direction and camera movement during filming.*

Concept by [Mcgee1704](https://github.com/Mcgee1704).

Before or during a take, you can say what you want the audience to see or hear and how a moment should feel. An editing agent uses your words and camera work to make a complete cut from phone, conventional camera or 360° footage. You can develop the cut and visual style with the assistant by describing revisions in everyday language.

## How it works

Say what you want the viewer to notice or feel in your own words. “Give me a moment to take this in” or “Make the ride feel faster” is enough to guide a first cut. Give the agent room to choose the framing, timing or treatment that best serves your wish. The agent can also find useful shots when you leave a take without notes.

1. **Film normally.** Say “Direction on,” speak freely, then say “Back to filming” to return to the vlog or ambient sound. Keep the camera rolling. Choose equivalent phrases when filming in another language.
2. **Get a first cut.** The agent uses your notes to guide the edit and keeps the sound of the scene flowing. A relevant fact or observation spoken during a note can stay in the film where it fits. The agent needs your approval to include spoken production instructions. Clips without notes still contribute to the story.
3. **Describe any changes.** Ask for a different shot, a tighter sequence or a quieter moment. The agent updates the edit plan and renders a new version from the source clips.

![A vlogger speaks while filming a waterfall on the left. The edited view of the waterfall is on the right.](assets/example-spoken-direction.webp)

**Spoken direction.** While filming, say “Direction on. Hold on the waterfall for a moment and bring up the sound of the water. Back to filming.” The editing agent can keep the shot and use clean sound from the scene over the spoken instruction so the water keeps flowing on the soundtrack. *Illustrative example.*

Direction can refer to an earlier shot or a moment still to come. A note can carry across clips if the subject or location clearly continues. The field test will check shortened cues, missing end cues, scene changes and how reliably spoken wishes match the intended shots.

Camera movement can also give the agent a clue. Lifting a 360° camera can suggest a wider view of a beach. Lowering it can draw attention to a cat in its surroundings. The agent considers what the images show before choosing a framing. You can choose optional music, scene-specific lower thirds and other finishing choices. Use a creator profile to carry confirmed preferences into future films.

![A broad riverbank view places a stone tower off to the right. A tighter view centers the tower.](assets/example-360-framing.webp)

**360° reframing.** Say “Keep the tower in the center” while walking past it. The editing agent can use that direction to plan where the virtual camera should point in the final shot. *Illustrative example.* [German workshop storyboard](assets/vom-blick-zum-bildausschnitt.png)

When a spoken instruction is removed, the agent can look towards another subject in the 360° take while keeping the scene sound. A conventional camera can cover the same edit with a cutaway or a deliberate cut. Check close-ups at the intended delivery size and widen the view if the source cannot hold the detail.

[Open the interactive 360° viewfinder](https://mcgee1704.github.io/in-camera-direction/) to point the virtual camera and see its footprint on the panorama.

See [How 360° reframing works](docs/360-framing.md) for diagrams, animated examples, the projection math, and a field test for choosing the intended subject.

## Use the prototype

Point an editing agent at [SKILL.md](SKILL.md) and give it a folder of clips. The skill describes the workflow and commands for a local first cut. The [creator workflow and copyable profile](CREATOR-WORKFLOW.md) show how to choose an audience and format, review visual samples and carry your own style forward. Python 3.11 or newer, FFmpeg and ffprobe are required for planning and rendering. Choose the optional tools for the footage you have.

| Tool | Role |
| --- | --- |
| [video-cut](https://github.com/broomva/skills/tree/main/skills/video/video-cut) | Local speech transcription with word timestamps. Its timeline view helps inspect uncertain boundaries. |
| [OpenMontage video-understand](https://github.com/OpenMontageInc/OpenMontage/tree/main/.agents/skills/video-understand) | Timestamped frames for checking subjects, locations and visual continuity. |
| [detection-skill](https://github.com/kajisho5/detection-skill) | Shot-boundary measurements and optional subject-following crops for flat video. |
| [Kinocut](https://github.com/kyanitelabs/kinocut/blob/master/docs/360_ASSEMBLY.md) | Virtual-camera planning and rendering from a stitched 360° MP4. |

The prototype detects complete spoken cue pairs and uses a nearby quiet pause to cover the end of the last word. It can also infer the end of an open note when a supported German or English viewer-facing phrase follows a complete sentence and a clear pause. It records the result in a versioned JSON edit plan. An editing agent interprets the notes, chooses and orders shots, and checks the first cut. Ambiguous note boundaries stay open for review. Scene association and camera-gesture interpretation still need validation on real recordings. See the [field test](FIELD-TEST.md) and the [editorial workflow](EDITORIAL-WORKFLOW.md) for source checks, dialogue review, finishing and delivery.

Replay the [German park vlog handoff](examples/parkvlog/README.md) to render a first cut from three takes, apply Gemini’s recorded response to a spoken revision request, and check both exports.

See the [reproducible first cut](docs/synthetic-example.md) for a side-by-side edit with spherical reframing and measurable ambience repair. The [mixed direction example](docs/mixed-direction-example.md) keeps a spoken fact between two removed production lines using one mixed track. The [render plan](docs/render-plan.md) documents the local fields and checks.

For stitched panoramas, [automatic 360 framing](docs/auto-reframing.md) can build a reviewable edit plan from perspective samples, timed speech and camera-relative scene evidence. It supports overview, detail, split screen and a reading inset.

Load the portable [In-Camera Direction skill](docs/skill-installation.md) in Codex, Claude, Gemini or another Agent Skills client. See [first cut and revisions](docs/first-cut.md) for the workflow. The assistant can start from a folder of originals, deliver an editable and technically checked preview, then render a new version from a spoken or written change request.

Run the included checks with `python3 -B -m unittest discover -s tests -v`.

## Contribute

See the [development roadmap](docs/development-roadmap.md) for the first-cut checkpoints and model-switching policy.

Customise the workflow with the creator profile and share improvements through GitHub issues or pull requests. Useful contributions include camera workflows, framing examples, audio checks and reusable graphics or editing treatments. For a proposed change, include the input type, the expected result and what someone else can check. The versioned JSON edit plan is a shared starting point for related tools and extensions.

## Inspiration

The author developed the concept independently before looking for related work.

- Spoken markers in footage can identify edit boundaries. [Eddie Smart Video Editor](https://github.com/ZoeDekraker/eddie-smart-video-editor#introduction)
- Editing can be divided into reusable stages and personalized styles. [FireRed OpenStoryline](https://github.com/FireRedTeam/FireRed-OpenStoryline)
- 360° footage can be turned into a guided view with smooth camera motion. [Pano2Vid](https://sammy-su.github.io/projects/Pano2Vid/)

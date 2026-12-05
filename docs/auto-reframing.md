# Automatic 360 framing

![Vom Blick zum Bildausschnitt. Der Blickkegel geht von den Augen zur Werkbank. Bei unklarem Ziel bleibt der Tisch im Bild. Bestätigter Werkzeugkontakt erlaubt die Detailaufnahme. Beim Erklären können Gesicht und Hände gleichzeitig zu sehen sein.](../assets/vom-blick-zum-bildausschnitt.png)

The German storyboard illustrates three possible outputs from the same workshop scene. The amber cone represents an estimated gaze region.

Use a stitched mono 2:1 equirectangular video. Start with a word-timed transcript when the clip has speech. Reuse an existing transcript or run the skill's `transcribe` command. Use the actual cue phrases from the recording. The example uses German cues and time-aligned observations from an approved assistant or tracker. The CLI turns the observations into a framing plan and renders it with FFmpeg.

```bash
python3 scripts/video_script_injection.py auto-reframe take.mp4 \
  --stitched --observations work/observations.json --transcript work/take-words.json \
  --opening "Regie an" --closing "Film ab" --size 1920x1080 \
  --output work/take-framing.json

python3 scripts/video_script_injection.py render work/take-framing.json \
  --output work/take-framed.mp4
python3 scripts/video_script_injection.py verify-export work/take-framed.mp4
```

Use the observation format below to hand estimates between assistants. An observation can describe the workspace, target location and extent, hand contact, tool motion, gaze, pointing and presentation. Inspect the evidence in `framing_analysis.windows` and the framing decisions in `segments`. Set the output size and frame rate on the planner so the renderer uses the same frame grid.

For a footage folder, pair the stitched file with its observations:

```bash
python3 scripts/video_script_injection.py first-cut footage --stitched workshop.mp4 \
  --observations workshop.mp4 work/observations.json --hash --output work/first
```

The verified workspace can pass directly to `get_revision_context` and `revise_cut`. A deployment with an explicitly enabled local vision model can alternatively use `--model` for single-clip analysis or `--vision-model` for folder analysis. Its optional `--interview-pair` scan checks overlapping crops for a shared shot of two people. On systems configured to disallow local AI, use supplied observations.

The planner back-projects target points to spherical rays. In the camera coordinate system, x points right, y up and z forward. It evaluates a target point as `depth * ray - eyes` across the supplied depth range and scores angular error using a Gaussian. The default `--gaze-sigma` is 20 degrees. When a visible host and a head direction are available, `--eye-distance` supplies the fallback camera-to-eyes distance, 1 metre by default. With a visible eye midpoint, supply `gaze.eye_position` as `{"tile": 0, "x": 0.4, "y": 0.3}`. The planner multiplies its camera ray by the assumed eye distance. An explicit metric `origin` takes precedence. Estimating the position of the eyes does not require resolving their direction. Eye direction supplements the head estimate when its evidence score is high. Sustained contact with the workpiece contributes more than motion alone. When the best target depends on depth or evidence is weak, the work area remains wide.

- Ordinary action needs sustained evidence before the camera tightens. It holds the current detail through a brief loss of support. During sustained uncertainty it can begin returning to the overview after 0.9 seconds, on the output frame grid, even inside a longer observation window. If both the workpiece and table disappear from the observations, a stationary shot can reuse the last reliably observed work area for up to three seconds. Evidence of camera rotation or forward motion clears that remembered direction. `--hold` sets the required persistence in seconds. `--margin` sets the gap required before choosing a leading candidate.
- A gesture selects its new view on the first output frame at or after the hold time. The previous view continues while the gesture is being confirmed. A held, unambiguous point locks on to the target after the hand lowers. A presentation needs both motion into view and a held display. A comparison can use the two most recent clear points when both targets are visible. A narrow delivery format shows the two details in pointing order. The second begins on the first output frame at or after 1.5 seconds of comparison, even when one observation spans the entire comparison. A reading inset requires a clear corner, a visible label and positive sharpness evidence. Check legibility in the rendered export.
- A compatible wide format can put an explaining face beside the working hands. Interviews begin with shared framing or fixed split-screen sides. The planner uses timed words and visible mouth movement to associate speech with a person and holds through short interjections. Diarized transcripts can add a `speaker` field per word for audio turn timing. The planner does not separate speakers from a raw mixed track. Check the actual speaker, overlap and reaction timing in the export.
- Estimated camera height can adjust the overview. Estimated forward movement can narrow its field of view slightly when separate rotation and vertical movement are low. This adjustment preserves playback speed and the source audio. It does not apply an edge speed effect.

When two or more worksite candidates compete, the camera decision includes the score difference between the two best candidates and the required lead. Both refer to the end of the observation window (`competition.source_end_seconds`, on the source clock). The planner also checks how long the lead held before cutting. An assistant can inspect these values with `revision-context --include-camera` or MCP `get_revision_context` with `include_camera`.

Each segment's `framing_diagnostics` records source start and end via the parent segment, selected regions, layout, reason, relative confidence and camera angles with horizontal and vertical fields of view. For a leading worksite with supplied gaze, `worksite_evidence` includes contact and visibility scores plus gaze agreement at the low, middle and high depth assumptions. The additional `gaze_fit_bounds` pair bounds agreement across the full interval. The planner checks interior angular extrema along each observed camera ray. With several visible points the lower bound can be conservative because different points can support the target at different distances. An uncertain depth that changes the target or substantially changes its gaze support keeps the view wide. The framing analysis records the fallback camera-to-eyes distance and gaze uncertainty used for the run. Keyframes document eased movements. A relative confidence is a decision score, not a calibrated probability. Split and inset views come from one source timestamp and use a single audio track. Resolved spoken direction cues retain the existing audio treatment.

## Combine flat and 360 clips

Inspect the original media folder, then pass the stitched clip's inventory ID and its automatic framing plan to the folder draft. Repeat `--reframe CLIP_ID PLAN` for additional panoramas, using matching delivery dimensions and frame rates. The draft keeps the requested shot order, stable clip IDs, source timestamps and framing diagnostics.

```bash
python3 scripts/video_script_injection.py inspect footage --output work/evidence
python3 scripts/video_script_injection.py draft work/evidence/inventory.json \
  --source footage --reframe CLIP_ID work/take-framing.json --output work/edit.json
python3 scripts/video_script_injection.py render work/edit.json --timeline --output work/first-cut.mp4
```

## Reuse observations

With `--cache DIR`, the planner can reuse identical model observations without decoding or sending sample frames again. The local key includes the source content digest, sample times, nearby speech, prior target evidence, projection settings, model digest and prompt. The plan reports `cache_hit` and `sample_frames_sent` for each window. Keep this cache alongside local work files.

Pass `--observations observations.json` in place of `--model` to use a different tracker or rerun the same measurements. Extract the `framing_analysis` object from an existing plan as a standalone JSON file to reuse its windows. Supply version 1 and consecutive `windows` covering the full source from 0 to its video duration. Each window has `start`, `end` and `targets`. An empty target list is valid.

A target has a stable `id`, a `kind` of `person`, `area`, `object` or `label`, a `tile` index, and `visibility` from 0 to 1. Specify its position with normalized `x` and `y` plus angular `span` in degrees, or with a tile-local `bbox` such as `[0.2, 0.1, 0.7, 0.9]` (left, top, right, bottom). Each bound ranges from 0 to 1. For a detector operating on a crop, add the crop offset to each pixel coordinate, then divide by the full tile width or height. The planner uses the box center and an angular span enclosing all four corners. The square 110° tiles face yaw 0°, +90°, 180° and −90°, with level pitch; x increases rightward and y downward. Optional scores on the same 0–1 scale are `contact`, `tool_motion`, `speech`, `point`, `present`, `sharp`, `reaction` and `mouth`. Optional `depth` spans two distances in metres, and `rays` holds additional visible points as camera-relative unit directions. Keep the hands and relevant tool inside the framing bounds. For a visible tool or hand junction, supply `contact_point` on the target using the same tile/x/y format. Gaze agreement then uses this point across the plausible depths while the virtual camera continues to frame the entire box. Omit the point when the junction is hidden. A window may include a `gaze` object with a `head` direction, Cartesian `origin` in metres, `eyes` direction and `eye_confidence`. Optional `pointing` supplies a 3D `direction` and `origin` for alignment. The result also uses `host`, `speaker` (target IDs), `explanation`, `interview`, `dialogue`, `overlap`, `backchannel`, `compare`, `inset_corner`, `height`, `forward`, `rotation` and `bob` when supplied.

## Acceptance checks

Check a fresh workshop recording with an unclear work area, known contact, a short side glance, an extended obstruction and spoken explanation. Compare the chosen source time with the rendered change and check hand and tool coverage. Repeat with two pointing targets, ordinary reaching, held presentation and ordinary rearrangement, then compare sharp and obscured labels. For interviews, include shared and opposite seating, a brief interjection, an actual reaction and overlap. Run the same evidence at wide and portrait dimensions. The included automated tests use controlled observations and generated panoramas to check the planning rules and real FFmpeg output.

The tangent-plane view and the scale ambiguity of spherical imagery are described in [Metric Rectification of Spherical Images](https://www.mdpi.com/2220-9964/11/4/248).

For local vision inference, check `observation_warnings` in each analysis window. The planner discards model-estimated gaze when the same window contains no accepted, sufficiently visible person. On a six-second negative control containing only geometric markers, Qwen 3.5 4B reported a head direction in all three windows. The filter removed all three estimates and the camera stayed wide. This check applies to model-generated observations. A separately supplied tracker can still provide head geometry.

An overview also needs a useful direction. In a separate controlled test, an existing two-person movie shot was projected into a side-facing region of a synthetic panorama. The model missed both people in one window and placed them inaccurately in the next. Inspect the exported view when there is no reliable work area, especially when people are far from forward. For a known subject position, supply a reviewed virtual camera or corrected observations before delivery.

In the same four-second synthetic interview, a local detector found one of the two people at each of two sample times on the full side-facing tile. Splitting that tile into overlapping crops yielded both people at each time and zero detections on the geometric control. A group box around the detections kept both people visible in the export. The source tile was chosen manually and the rendered view included empty panorama beyond the projected footage. This experiment tests coordinate handoff on a known tile.

With the full four-direction pair scan, the planner chose the −90° view in both two-second windows on this clip. Rotating the input panorama through 180° moved both choices to +90°. All eight crops on a geometric control frame yielded zero people. A further 45° rotation placed the same pair between two views. The original scan returned no target in both windows. One additional view at −135° recovered both people in both windows. Native 360° interviews and pairs with overlapping bodies still need field testing.

For a two-person interview, the planner waits for 0.9 seconds of continuous visible speaker evidence before choosing the speaker or a simultaneous listener reaction. The switch falls on the next available output frame, including within a long observation window. A brief marked interjection holds the current framing. Overlap or a gap in speaker evidence restarts confirmation.

## Correct a visible projection edge

When `get_preview_review` reports `slanted_black_border`, inspect the picture at the reported film time and the frames on either side. In a partial or simulated panorama, a wide view may reach the edge of the recorded picture. Use the film timeline to find the corresponding source time, then inspect the source with `get_panorama_sample`. Compare alternative camera angles at the start and end of the shot. Keep the speakers’ faces, gesture or tool contact visible.

Pass the selected `reframe` for each affected segment to `revise_cut`. For a camera move, also adjust its destination keyframe and check the view where the next segment begins. Render a separate version, compare the original source selections and decoded soundtrack, and inspect the corrected export during the motion. A dark object in the actual scene can also trigger the warning.

In the simulated bridge panorama, the wide view used during the hesitation reached 85 degrees horizontally. A shared view at yaw 0°, pitch 2.5° and horizontal field of view 64° kept both people visible. Narrower views of each speaker preserved the shot changes. Applying the border detector to all 199 frames flagged 76 frames in the prior cut and zero in the revision, with identical decoded audio. These angles describe this source.

For a contact-driven detail, sustained tool motion can establish a site when the head is out of view. When gaze is available, the planner excludes a contact site if even its best angular fit over the plausible depth interval is more than three configured gaze standard deviations off-axis. This is a framing heuristic. A brief glance away uses the existing hold time. The repository example `examples/workbench/replay.py` compares identical contact observations with two different gaze directions.

For a shared interview view, the planner fits the observed extent of both people inside the output frame using its actual width and height. When that would exceed the 120-degree horizontal lens limit, a wide-format delivery can show the two people in separate panes.

In an established interview, a continuously visible speaker can retain the detail shot when the listener leaves view. With an explicit interview observation and only one visible participant, the camera uses a wider view of that person until visible speech is confirmed. Overlapping speech or a missing mouth cue resets the speaker timer.

When an interview window supplies a tile-local bounding box for each of two people, the planner checks all four edges of the proposed shared view at two source times. If both samples show a near-black strip across the frame, it tries a tighter lens around the projected corners of both boxes, allowing 8% padding. It applies that lens when both new samples clear the strip. The decision is recorded as `shared interview inside sampled picture edges`. In portrait, tall person boxes can have bounding cones too large for the usual shared shot. The planner can use the eight observed corners to retain both people when that crop fits and clears both samples. Check moving gestures and partial or slanted borders in the export.

For portrait interviews, if the tighter shared view still shows a near-black strip at both samples, the planner also tries one simultaneous view per person, stacked vertically. Both individual crops must clear both samples. Each pane uses the marked person bounds and its own aspect ratio. Check moving hands near the pane edges.

### Follow an interview pair from a marked frame

For a continuous shot, the optional NumPy tracker follows the displacement of two marked upper bodies on one perspective tile. It uses FFmpeg and image patch correlation. Supply a JSON array with the two people marked on the first frame, using the same tile-local coordinates as the planner:

```json
[{"id":"left","kind":"person","tile":0,"bbox":[0.31,0.37,0.47,0.57]},
 {"id":"right","kind":"person","tile":0,"bbox":[0.52,0.38,0.69,0.56]}]
```

```bash
python scripts/track_interview.py footage/interview.mp4 seeds.json --output observations.json
python scripts/video_script_injection.py first-cut footage --stitched interview.mp4 \
  --observations interview.mp4 observations.json --output work/first
```

Use the same original in both commands. The tracker samples eight pictures per second and outputs standard observation windows. It omits a person when too few textured patches agree. For up to one second it compares the new image to the last accepted picture. After a longer gap the track expires. Review the identities at reappearance, especially when people cross. For a new shot, substantial scale change or a move onto another tile, provide fresh observations. Speech, gaze and hand-contact cues need separate evidence.

In an MCP client, call `get_panorama_sample` for the first frame of the approved source and choose a tile containing both people. Pass the two marked boxes as `seeds` to `track_interview_pair`, along with the source file and a new observations file path. Pass the returned server path to `first_cut` in the `observations` mapping keyed by the footage-relative filename. Include that filename in `stitched`. Set `size` to the delivery dimensions, such as `360x640`, and `fps` to the delivery frame rate.

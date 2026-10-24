# Animator design

Animator is an agent-operated animation studio. One person directs by conversation.
Claude (a *director* agent) builds the library, stages shots, rigs and animates a 3D
mannequin, plans drawings and reviews results. Codex, through the Codex `app-server`
and the person's ChatGPT plan, is the *image worker* that draws every picture. The
studio keeps approved images as immutable sources of truth and reuses them as
references, so characters, clothes, props and places stay consistent across frames.

```
 person ──chat──► director (Claude Code / Codex, via MCP tools) ──┐
   │                                                              ▼
   └──browser UI◄──SSE events──  studio server (Python, localhost) ──► job engine ──► Codex image workers
                                   │ SQLite docs + content-addressed PNG / mp3 / wav blobs      └────► audio workers ─ssh─► ElevenLabs
                                   └ guide renderer · compositor · ffmpeg export (picture + mixed sound)
```

The desktop app (`electron/`, README "Desktop app") is the same browser UI in an Electron window, started by or attached to
the same localhost studio. It adds menus (in the desktop's global menu bar when there is one), not behaviour: a menu item
sends `{name, args}` to `web/js/desktop.js`, which presses the interface's own button or calls its own function.

## Production model

| Thing | What it is |
|---|---|
| **Asset** | Library item: `character` (base body in neutral underwear), `outfit`, `accessory`, `prop`, `furniture`, `architecture`, `environment`, `style`, and `composite` (a character wearing outfits/accessories, e.g. *Bob in uniform A*). Each kind has a fixed set of reference-sheet views. A composite or variant lists its `parents`. |
| **View** | One approved image per view key (front, side, back, three_quarter_bust, …). Approving a new image keeps the old one in history and bumps the version. |
| **Project** | A film or episode: ordered shots, fps, output size, global look. |
| **Shot** | One continuous setup: action text, duration (frames), environment, *staging camera* (3D, used for pose guides), *camera move* (2D pans/zooms/roll over the layers), layout blocks, cast and layers. Its drawings are made in the project's style (the library style `style_id`) unless the shot names one of its own (`style_id` on the shot: an opening drawn unlike its episode). |
| **Cast member** | An asset placed in a shot, with mannequin pose keys and its own cel layer (which can be split into body, head, eyes and mouth cels, "Split cels and face layers") and the frames it `blinks`. |
| **Layer** | `background`, `cel` (generated drawings of one cast member, or of one `part` of it: body, head, eyes, mouth), `vector` (shapes and effects; a *title* is a vector layer made from words, see "Titles and credits"), `image` (a still), `guide`. Each has opacity, blend, parallax, cadence (`step`: ones/twos/threes), keyframed transform, effects and optional cycle. |
| **Drawing** | A generated image at one frame of one cel layer. `origin` is `key` or `inbetween`. It remembers what it was made from (`made_from`), so that it can be flagged when that changes ("Outdated drawings"). |
| **Job** | A frozen generation request: prompt + numbered images (references, pose guide, endpoints). Status: waiting → queued → running → review → approved / rejected / failed / cancelled. A job of type `audio` is a *take* of a sound cue; one of type `edit` changes one marked part of a drawing and leaves the rest of it as it was ("Reviewing in the shot"). |
| **Cue** | One sound written as text on a shot's (or scene's) timeline: `dialog`, `sfx`, `music` or `ambience`; made into audio by takes ("Audio"). |
| **Voice** | `asset.voice` of a character: an ElevenLabs voice with its settings; composites and variants speak with their parent's. |
| **Previs** | The staged, animated 3D animatic of a shot (its cast's pose keys, layout blocks, staging camera, lights and length) as the person last approved it: `previs` `{approved_at, by, signature, parts}` on the shot, or on its scene for a shot linked to one. While the setting `require_previs` is on (it is by default), no drawing of a shot is promoted or started until its previs is approved and current ("Previs" below). |
| **Plan** | What a shot is for and when it is done, written once so that it survives from one director session to the next: `plan` on the shot (purpose, beats, contacts, key poses, notes on composition, timing and layers, and acceptance criteria that the studio measures or the person ticks). Each drawing is told the story moment its frame falls in ("Shot plans" below). |
| **Note** | A review annotation pinned to a shot, frame (or range, `frame`…`frame_end`, with the `primary` frame it is mainly about), layer and optional point; verdict good / fix / idea / question; for a range an `intent` (conform / replace / add / retime / other); replies; open/resolved. |
| **Script** | The project's screenplay: Fountain text with a version, parsed into elements (scene headings, action, character cues, parentheticals, dialogue, transitions). Anything made from a line carries `source = {project_id, element_id, text}` and is stale when the line changes ("Script"). |

## Animation method

1. **Library first.** Describe a character → generate the hero view → approve → the other
   views are generated *from* the approved hero. Outfits and accessories have their own sheets.
   A composite (*Bob in uniform A*) is generated from the parents' approved views and then is
   itself a reference.
2. **Stage.** Place layout blocks, the staging camera and cast. The director poses the
   mannequin at key frames (presets, walk/run generator, per-joint rotations) and renders
   the guide to check it from the camera. The person then watches the shot's animatic and approves it (the **previs**,
   below): nothing is drawn before that, and a later change to the staging asks again.
3. **Keys.** For each cel layer, draw key drawings at the extremes. A drawing is never a whole
   frame: it is a cut-out of one character on its own canvas, fitted around the mannequin (tall for
   a standing figure, wide for a lying one) so the character gets the full resolution of the
   canvas. Inputs: model sheet, previous drawing, the pose guide rendered for that canvas, and the
   background behind the character cropped to it. The approved drawing stores its window and the
   compositor puts it back exactly there.
4. **Midpoint-first in-betweens.** Between two drawings the breakdown (middle slot on the
   layer's cadence) is drawn from both ends plus the onion-skinned pose guide; then each half
   is split again until every slot is filled. The in-between's canvas covers the mannequin and
   both end drawings, which are re-projected into it, so start, guide and end line up exactly.
   A drawing runs only when both of its endpoint drawings have approved pixels.
5. **Cheap motion before drawn motion.** Prefer layer transforms (slide, pan, zoom, skew,
   squash), camera moves with parallax, holds, cycles (blinks, walk loops), vector effects
   (speed lines, flashes, shakes) and limited animation on twos/threes. Generate drawings only
   for motion that needs them.
6. **Review.** The review policy decides who approves each class (`reference`, `key`,
   `inbetween`, `background`): `human`, `agent` or `auto`. Rejected images never become references
   or endpoints. Notes drive redraws.

## Gait (`gait.py`; `rig.walk_keys` and the walk/run tools use it)
Walks and runs are planned foot-first. **Steps** follow speed (Alexander: stride = 2.3 leg (v^2/g leg)^0.3, steps
between 0.25 and 1.0 leg lengths for a walk, 0.6-2.4 for a run); a walk faster than Froude 0.6 or longer-stepped than
the legs allow becomes a run, and the result carries a `note` saying how many more frames would keep it a walk. Each
walk starts from standing (a weight shift onto the first standing foot), accelerates over the first step (two for a
run), brakes into the last and closes with the feet together; a cut that catches someone mid-run asks for `moving_in` / `moving_out` instead (`gait.flying_keys`: the plan gets a run-up before the first frame and a run-out after the last, fitted so the staged points are still passed at those frames, and only the cut's frames are kept). **Footsteps**: each foot lands where the pelvis will be
`mid` steps later (0.44 walk; a run lands closer), the walk's feet 0.035 h from the line of travel and turned out 6°.
A **standing foot** lands heel first (toes up 18°, rolling flat), stays flat, then rises over its toe tip as far as the
knee's pre-swing bend (to 40° at toe-off) and the leg's reach need; a run's foot leaves once the body is its reach
behind it, and any foot leaves once even its toes are out of reach (a walk keeps it down until the other foot lands).
The **pelvis** dips as the heel lands (knee nearly straight) and takes the weight, rises over the standing leg and is
never higher than the leading leg reaches; a run compresses on each stance and flies a ballistic arc between. It
shifts over the standing foot, turns with the stepping leg, drops on the swing side; the chest counter-turns, the arms
swing against the legs 6-8 % of a stride behind (follow-through), the head stays level and faces the way of travel,
and the trunk leans into the start and carries past the stop. A **swinging leg** follows gait curves (the knee folds
to its peak a third of the way through, 62° walking, 105° running; the thigh swings past its landing angle) from its
push-off angles, then blends into an exact solve onto its footstep over the last 45 %, lifting and setting down
vertically, the toes kept clear. Legs are solved analytically (`solve_leg`: two bones, the knee turning about the
foot's left-right axis); angles take the branch with least twist. Keys come every frame and are thinned to twos where
the in-between stays within 1.5° and 4 mm of the soles (`thin`). **Paths**: `via` points make a route
(`FloorPath`) whose corners become arcs of 0.5 h (runs 0.75 h, scaled by leg length; tighter where segments are short);
the body faces along it, feet land along it, the head looks 0.8 h ahead into turns, the body leans into curves (half
what balance asks in a walk) and a standing foot pivots on its ball rather than twist the hip past 38°. **Styles** (`STYLES`: tired, sneak,
confident, happy, march, waddle) are small overrides on the gait (posture, arm swing, bounce, crouch, step length,
foot lift); bodies whose feet outsize their legs waddle on their own: feet under the hips, the body rocking over them.
Very short-legged bodies (the duck) still slide a little: a waddle that lifts each foot by rocking the whole body is to
come. **Turning on the spot** (`turn_keys`, pose_turn) steps around instead of spinning: a step per ~55°, the foot on
the turning side first, the head leading. **Sitting down and standing up** (`transitions.py`: pose_sit with `start`,
pose_stand) keep both feet planted and solve the legs every frame: the hips go back first while the trunk hinges forward
and the arms reach to balance, then the knees fold onto the seat with a small give; rising leans nose over toes, pushes up
and forward over the feet and straightens last. Feet much longer than the legs (penguin, duck) need a
flat-footed waddle (roadmap); until then they are only kept out of the floor.

### Previewing and pacing a motion (`gait.describe`, `gait.pace_frames`, `"preview": true`)
The walk, turn, jump, sit and stand routes (`POST /api/shots/{id}/cast/{cid}/walk|turn|jump|sit|stand`) take `"preview": true`
and answer with the plan, changing nothing: no key, no event, no recorded action, and the person is not asked why (the plan is
shown; applying it asks). Only a JSON `true` is a preview; any other value that is not `false` or absent is refused (400), so a
flag that was not understood can never apply a motion (`server._wants_preview`, which `server.is_preview` shares). Every
answer says `replaces` (how many pose keys already in those frames the motion would take the place of).
- **walk** answers `{start, end, frames, pace, capped, from, to, via, gait, style, steps, length, speed, path, footsteps, foot,
  end_yaw, note, became_run, walk_more_frames, more_frames, seated}`. `footsteps` is `[{side: l|r, f, x, z, yaw}]`: where each
  foot lands and when, exactly where the walk will put it (`describe` runs the plan's footsteps and none of the pose solve, a
  few milliseconds against seconds; `tests/test_motion.py` holds the solved ankles to them). `path` is the rounded route. A
  walk too fast for these legs becomes a run and says so in `note`: `became_run`, with `walk_more_frames`, the *least* number
  of frames that keeps it a walk, found with the planner itself by bisection (`gait._extra_frames`; the closed-form estimate
  is short for short legs); a run too fast to run says `more_frames` the same way. `seated`: the character sits or crouches at
  `start`, and a walk starts from standing.
- **pace**: without `end`, `pace` (`gait.PACES`: `stroll`, `walk`, `brisk`, `run`) sets it from the length of the path, the
  frame count whose plan cruises at the speed of that pace (Froude number v^2/(g leg) 0.10, 0.20, 0.36 and 1.20, so long legs
  walk faster; `pace_speed`, `pace_frames`). A walking pace these legs cannot walk at (a penguin's brisk walk) takes the fastest
  time they can still walk in rather than turn into a run: `capped`. With neither `end` nor `pace` the route says so.
- **turn** adds `turned` (degrees, positive to the character's own left), `from_yaw`, `to_yaw` and the footsteps it steps around
  on; **jump** the `arc` (`rig.jump_arc`: `[x, lift, z]` points, `height` above the floor at the top), the time in the air
  (`hang`) and the one gravity gives that height (`natural_hang`); **sit** where the hips land (`hips`, `back`: how far behind
  the feet), `over_block` and `gap` (meters from the block's footprint), `sunk` (how far the hips would sink into a seat too high
  for the legs) and `warnings` in words; **stand** `seated` and a warning when the character is not sitting at `start`. A
  sitting down over time needs a seat at least 0.1 m high (the feet stay planted, which the floor does not allow): on the floor
  the interface holds the pose and seats the character at the last frame.

### The Motion tools (`web/js/motion*.js`, Rig & staging)
The first section of Rig & staging's inspector, so that the person (not an animator) stages a character by clicking in the 3D
view: **Walk / Run** (click floor points to lay a path from where the character stands at the playhead; double-click or Enter
finishes, Backspace takes the last point away; a style; a time from a pace or in seconds), **Turn** (click a point, a block or
another character to face, or the dial), **Sit** (click a layout block or choose the floor; sit down over N frames or already
seated; *Put the character in front of it*; **Stand up**) and **Jump** (click the landing point, a height, a landing).
- A tool takes clicks only while it is active (the Motion tools button, or a tool in the section); Esc leaves it. Name tags,
  cameras, dragging the ring under the feet and every view control (orbit, fly, look through the camera) work as before; the joint
  dots are put away so that a click cannot pick one. The pointer is a crosshair, and the block under it lights up in Sit and Turn.
- Every change of a click or a setting asks the route for a preview (after 140 ms of quiet) and draws the plan on the floor:
  the path with arrowheads and numbered points, the footsteps in the left (blue) and right (red) colours of the joint dots, the
  arrow a turn will end in over the grey one it starts from, the seat and where the hips land, the arc of a jump with its height.
  The plan is also said in words (what will happen, what to know, a button giving the walk the time that keeps it a walk). Apply
  is only offered for a plan made for the very settings on screen, and it sends the preview's end frame, so what is applied is
  what was shown (`motion.js` `keyOf`, `walkApply`).
- Applying is the real route: the person's edit carries a reason (api.js asks on 428), the playhead jumps to the first frame and
  the motion plays once, stopping on its last frame (the timeline shows the new keys; the tool stays for the next motion, which
  starts from there). A refusal or an error is said in a sentence in the panel and as a toast; nothing is half applied.
- **Ask the director instead** on every tool puts the request, in words and with what has been set, in the Director tab's message
  box (`ctx.askDirector`); the director's walks, turns, jumps and sits are the same routes.
- `motion-math.js` (requests, words, lining up, floor picking: no DOM), `motion-draw.js` (the drawing), `motion.js` (the
  controller), `motion-panel.js` (the section); `tests/test_motion_ui.py` runs them under node against the studio's real plans.
  A development address opens a tool state: `#rig,orbit,tool=walk,pts=1:-1;3:1,style=tired` (also `face=2:2` or `face=90`,
  `land=2:-1`, `height`, `seat=floor|<block number>`, `pace`, `seconds`).

## Scenes and cameras (`scenes.py`)
A **scene** is one continuous piece of action: `cast` (pose keys in scene frames), `objects`, `lights`,
`environment_id`, `duration`, a list of `cameras` ({id, name, keys}: staging-camera keys in scene frames) and `cuts`
([{camera_id, start, end}] in scene frames). A **shot linked to a scene** carries `scene: {id, camera_id, start}`, its
own `duration`, `layers` and drawings, and `cast_layers` ({cast id: cel layer id}); it stores no cast, set, lights, look,
environment or staging camera of its own. A block's `keys` and `holds` (see "Props that move") are in scene frames in the
scene and in shot frames in a resolved shot (shifted by `-start` and back by `+start`, `scenes._shift_objects`).
- `scenes.resolve(store, shot)` is the shot as everything else sees it: the scene's cast with keys shifted by `-start`
  (each member's `layer_id` from `cast_layers`), objects, lights (keys shifted), environment, and `camera3d` = the linked
  camera's keys shifted by `-start`. `Studio.shot()` and every reader of shots use it.
- `scenes.split(store, view)` writes a resolved view back: the action to the scene (keys shifted by `+start`), the
  camera keys to the linked camera, the rest to the shot; `sync_layers` gives every other shot of the scene a cel layer
  for each new cast member and drops layers of removed members. A scene's `look` (sky, fog, bloom) is part of the action like its lights; a
  cut may carry a `look` and `lights` of its own over its range, which `resolve` puts over the scene's and `split` writes back to the cut ("Lit look").
- `set_cuts` makes one shot per cut (reusing a shot with the same camera and start), and the project's shot order follows
  the cuts. Editing the action from any shot of a scene edits it for all of them. The cuts must be inside the scene and
  must not overlap (they are put in order of time; gaps, frames no shot shows, are allowed). A shot's drawings were made
  for those exact scene frames, so **a shot is tied to its camera and its first frame**: a cut that starts elsewhere is a
  new shot (with a cel layer per cast member) and the old one is kept, with its drawings, but leaves the project's order;
  a cut with its camera and start brings it back. The answer lists `created` (new shot ids) and `aside` (shots of the
  scene no cut uses, each with its count of approved drawings), and `GET /api/scenes/{id}` (`scenes.view`) names the shot
  behind every cut (`cuts[].shot_id`) and lists the scene's `shots` in the order of the edit. A cut's shot is as long as
  its cut: `update_shot` refuses another `duration` for it (the cut list is the edit; move the cut point instead).
- A camera is `add_camera` (a name that no other camera has: "Camera A", "Camera B"... by default; placed at `pos`/`target`
  it is one key at scene frame 0, so it films from there all scene long; else a copy of another's keys or a default view),
  `update_camera` (rename), `set_scene_camera_key` (scene frames; `look_at`/`follow` as for a shot's staging camera) and
  `delete_scene_camera_key` (it keeps one). A shot's own staging-camera edits go through its linked camera, as before.
- The person's edits of cameras and cuts, and "make this a scene", need a reason like every edit of a shot's content, are
  recorded as actions and reach the director with it (`awareness` names the scene); an agent's own need none.
- **Production focus** (`project.focus_shot_id`, `POST /api/projects/{id}/focus`, only the person): the image queue only
  runs jobs of that shot; library jobs (no `shot_id`) always run, running jobs finish, and the other shots' jobs wait where
  they are. The focus is lifted when its shot is deleted or cut away from the edit (a queue waiting on a shot nobody can
  see would never run), and the director is told when it changes. The top bar's queue summary says how many waiting drawings
  of the project's other shots it holds back, so a queue that looks idle explains itself.

**In the interface** the scene is `ctx.state.scene` (`GET /api/scenes/{id}` of the open shot's scene, kept current by the
`scene.*` events), `selection.cameraId` is the camera being worked on (null: the open shot's own), and `scene-cams.js` holds
what decides things, with no DOM: the camera live at a scene frame (the cut list), the keys of any camera in the open shot's
frames (shifted by `-start`; the shot's own camera is read from the shot, whose `camera3d` is always the freshest copy), and
every edit a cut list can take (split, move a cut point, another camera for a cut, join, take a cut point away: they return the
list to send or a sentence saying why not). Frames stay the open shot's own everywhere in the interface; a **scene frame** is
`start + frame` and is what the timeline's ruler and the Cuts row count in.
- *Rig & staging* draws every camera of the scene (`viewport-camera.js` `shotCameras(shot, scene, {frame, selected})`) in the
  colour its place in the scene gives it (`--cam-0`… `--cam-7`, the same on the timeline): the live camera at full strength with
  a stronger wash on the floor it covers, the others dimmed, the picked one with a band under its lines; their paths cover the
  whole scene, keys labelled by scene frame. Clicking a camera picks it (clicking the picked one looks through it); Look
  through, Set camera from view, the lens and roll sliders, track/chase and the quick framings all act on the picked camera:
  the shot's own through `PUT /api/shots/{id}/camera3d/keys`, another through `PUT /api/scenes/{id}/cameras/{cid}/keys` at
  scene frame `start + f` (`viewport-actions.js`). **+ Camera** places a camera at the editor view (or, looking through one, where
  that camera is) with a name prompt; on a shot that is not in a scene it first asks to make it one.
- *Timeline*: `Geo` takes `origin` (the scene frame of the shot's frame 0) and `total` (the scene's length), so this shot's rows
  sit where the shot is in the scene, the other shots' stretches are dimmed, and the playhead can cross into them (the shot
  that holds the frame opens). The **Cuts** row (`timeline-cuts.js`) draws each cut as a stretch in its camera's colour (solid for
  the one under the playhead), with the cut points as grips: dragging one moves it (one request on release; Esc cancels), a click
  on a cut opens the menu of cameras for it, **Cut here** asks which camera takes over at the playhead, the camera row shows the
  keys of the camera being worked on. Every write goes through the routes above, so the reason prompt (HTTP 428) applies, and what
  it did to the shots is said in a toast (`scene-cams.js` `reportCuts`).
- **Play scene** (`scene-play.js`): loads every shot of the scene once, then the playback clock asks the player for the next
  frame; crossing a cut switches the open shot (and, with it, the composite and the cut's camera badge) and keeps the view,
  selection and zoom; the live camera is the one the cut list names at the scene frame. Gaps in the edit are skipped, the end
  of the scene loops or stops with the timeline's Loop button.
- The top bar's **focus chip** (`focus.js`) says *Drawing now: <shot>* or *All shots*; its menu sets the focus (with what the queue
  holds for each shot) or lifts it, and says in plain words that only that shot's drawings are made while library sheets still run.

## Previs: nothing is drawn until the person approves the animatic (`previs.py`, `studio_previs.py`)
A shot is staged and animated completely in 3D first (the cast's pose keys, layout blocks, staging camera, lights) and plays as an
animatic (the Composite tab in Animatic mode: mannequins acting on the set, seen through the shot's camera). Nothing is drawn for it
until the person has watched that and approved it.
- **The approval** is `previs = {approved_at, by, signature, parts}` on the shot. For a shot linked to a scene it is on the scene,
  `{approved_at, by, signature, shots: {shot_id: {signature, parts}}}`: one approval covers every cut of the scene as it stands then (the
  shots of its edit and the one it was made from). A cut added afterwards has no entry (`new_cut`: it needs the person's approval too), and
  `scene_from_shot` moves an existing approval to the new scene when the staging did not change (only where it lives did).
- **The signature** is `previs.fingerprint(shot document, scene document)`: a hash of what the drawings depend on, kept in five parts that are
  hashed on their own so a stale approval can say what changed. `poses`: each cast member's id, pose keys, body and markers (not its name, its layer
  or the library item that plays it, because staging is approved first and the character is recast as its composite before drawing; nor its `blinks`); `set`:
  the layout blocks (not their names); `lights`: the light rig, and with it the look (sky, fog, bloom) and the cast's palettes, the colour and mood of the lit
  animatic ("Lit look"; a shot with neither keeps the digest it had); `cameras`: the staging camera's keys (a linked shot: its linked camera's);
  `frames`: length, frame rate, size and where the shot starts in its scene. Numbers are rounded to 4 decimals first (5 and 5.0 are the same
  staging) and cast and blocks are ordered by id. Not covered: the action text, layers, the 2D camera move, transitions, sound and the
  environment, none of which moves the staged animation the person watched. It reads the stored documents without copying them (a heavy
  shot is hundreds of pose keys): a linked shot's action is read in the scene's own frames, where `scenes.resolve` would shift it by the
  shot's start, and the start is part of `frames`, so the two say the same thing (`tests/test_previs.py` keeps them in step). The hash is
  what the person's approval is, so changing what it covers or how it is made asks every approval again.
- **Kept answers.** Working out where a shot stands takes tens of milliseconds on a heavy shot (about 55 ms for two characters running ten
  seconds), and every job made, every pass of the engine and every refresh of the interface asks, so `Studio._previs_summary(shot_id)` keeps the
  answer under the revisions of the shot and of its scene (`Store.rev(collection, id)`: how many times this process has written or deleted the
  document, bumped by every `put` and `delete`; the `updated` timestamps are too coarse to tell two quick writes apart). A revision is read
  before the document, so a write in between can only make a kept answer newer than its key, never older, and it is worked out again exactly
  when the shot or its scene was written, never from a clock. Queuing 119 in-betweens of such a shot with the gate on took 20 s before this
  and 0.16 s after.
- **State** (`Studio.previs_state(shot_id)`): `required` (the setting), `status` (`none` | `approved` | `changed`), `ok` (drawings of the shot may
  start: not required, or approved and current), `approved_at`, `by`, `changed` (the parts that differ from what was approved, in the order
  poses, set, lights, cameras, frames), `signature` (of the staging now), `scope` (`shot` | `scene`, with `scene_id` and `cuts`), `new_cut`,
  `held` (drawings waiting for it) and `text` (all of it in plain words, for the director to relay). It travels as `previs_state` in
  `GET /api/shots/{id}`, every `shot_docs` entry of `GET /api/projects/{id}` and `GET /api/shots/{id}/summary` (the MCP `shot_get`), and as
  `previs` in `GET /api/state` (`{required, held, shots: {shot_id: n}}`, for the queue summary).
- **The gate.** Setting `require_previs` (default true, person only). `previs.GATED` job types (`key`, `inbetween`, `background` (plates too),
  `prop`) of a shot are not promoted (frozen) by the engine while the shot's previs is not `approved`; a job that was already frozen (queued) or
  is running is left alone, whatever happens to the approval afterwards, and goes on to be drawn. Reference sheets (no shot) and takes of sound
  are never held. A retry or a redraw puts a job back in `waiting`, so it waits too. The check is `Studio.previs_gate()` (one lookup per shot per
  pass, from the kept answers), applied after the production focus in `JobEngine._tick`. A held job is in `waiting` as ever; its first event and the `job.created` message
  say so, `frame_states` shows `previs` instead of `waiting` for its frame, `job_inputs.waiting_on` lists "the shot's previs" first (so the
  panel says what it waits for), and `GET /api/state` counts it in `previs.held`.
- **Only the person decides.** `POST /api/shots/{id}/previs` `{signature?}` approves, `DELETE` takes it back; both are refused for an agent
  (403, "Only the person can approve a shot's previs ... ask them to watch it (Play) and press Approve"), `GET` is open to agents. `signature` is the
  staging the person was shown: if the director changed it meanwhile nothing is approved (400, "watch the animatic again"). `require_previs` is
  changed with the other person-only settings; `previs` cannot be written through `update_shot`, `update_scene` or any other route. No reason
  (`X-Animator-Why`) is needed, like the production focus; both are recorded as actions (the director reads "Approved the previs of ..." at the
  start of its next turn, and its context also says when the shot in view is held) and published as `shot.updated` (a scene: `scene.updated`) with
  `previs: "approved" | "revoked"`. Previews of the watch page ignore the record (`preview.Previews.signature`).
- **In the interface** (`web/js/previs.js`): the **previs banner** at the top of the Shot tab (full words) and as one line above the timeline's
  transport. Not approved: "Watch the animatic, then approve it to start drawing", how many drawings wait, **Play animatic** (the Composite tab in
  Animatic mode from frame 0; for a scene, Play scene through its cuts) and **Approve previs** (a scene: "Approve all N cuts"); if this staging was not
  played in this session Approve asks first, and it always sends the signature it showed. Approved: "Previs approved <time>", Watch again and Take back.
  Changed: "Previs changed since you approved it" with what changed (cameras, poses, set, lights, length or size) and Approve again. With the setting off the
  Shot tab says so and the timeline line is hidden. The frame strip has the state **Waiting for previs** (dashed amber cell, in the legend and the cell's
  tooltip), the top bar says "N waiting for previs approval", the focus menu marks shots whose previs is not approved, the "queued" toasts say a drawing
  waits, and Settings has the toggle with its explanation.

## Shot plans: what a shot is for and when it is done (`shotplan.py`, `studio_plan.py`, `web/js/shotpanel-plan.js`, `plan-model.js`, `timeline-beats.js`)
A shot's intent has to survive from one director session to the next, and "done" has to be something that can be checked. The **plan** is a
small document on the shot, `shot["plan"]` (a shot of a scene keeps its own: two cuts of one moment are planned apart, because they are drawn
apart), every field optional and in plain words. The director writes it before it stages or draws and keeps it current; the person reads and
edits it in the Shot tab. Nothing in it is a previs fingerprint: changing the plan never un-approves the animatic.

| Field | What it is |
|---|---|
| `purpose`, `composition`, `screen_direction`, `timing`, `layer_strategy` | text (at most 300 to 600 characters each): what the shot is for, how it is framed, which way things move across it, its pace, what is drawn and what is cheap motion |
| `beats` | `[{start, end, text}]`, the story moments by frame (the shot's own, `end` inclusive; `end` left out is one frame), kept in the order of time |
| `contacts` | `[{who, part, start, end, note, tolerance?}]`: what must stay planted or touching. `who` is a cast member's name or id, `part` is `left foot`, `right foot`, `both feet`, `left hand`, `right hand` or `both hands` (the words people use are understood: `l_foot`, `feet`, `r wrist`), `end` left out is the end of the shot |
| `key_poses` | `[{frame, text}]`, the poses the acting turns on |
| `acceptance` | `[{id, text, kind, check?, status, note?, note_by?, by?, ts?}]`, the checklist that says the shot is done |

- **Writing** (`Studio.update_shot` with `plan`, `shotplan.merge`): *merged by field*: a field given replaces that field (empty text, an empty list or null takes it
  away), the others stay; `plan: null` clears it. Mistakes come back in plain words that say what was expected (`beats[2] ends (frame 10) before it starts (frame
  30)`, `check.type 'vibes' ... cannot measure. coverage: every frame shows ...`), so the manual in the tool list stays small: the details are taught by the answers.
  `acceptance` is merged *by id* instead, because the person owns part of it: an entry with an `id` changes only the fields it names, one without adds a criterion (the
  same words again are the same criterion, so resending a list never doubles it), `{id, remove: true}` takes one away, criteria it does not mention stay. The studio gives
  every criterion an id (`acc_1a2b`); `shot_update`'s answer carries the plan with them.
- **Who ticks.** A criterion is `measured` (it has a `check`, and the studio decides) or `judged` ("Hana reads as surprised": only the person decides). A judged one has
  `status` `open`, `pass` or `fail`, set by the person alone, with `by` and `ts` recorded by the studio. An agent may write the criterion and add a `note` (a criterion has one: whoever writes it last replaces it, and `note_by` says who), and is refused with 403 (`Forbidden`, "Only the person can tick a judged criterion ... Add a note to it") when it sends a different `status`, removes or
  clears one the person ticked, or clears the plan; rewording a ticked criterion (text, kind or check) by anyone clears its tick, which was for the old words. Sending the
  tick it already has changes nothing, so an agent that sends a list back as it read it is not refused. A measured criterion has nothing to tick (400).
- **Measured checks** (`shotplan.evaluate`; no pixels, no model turn). Each answers `pass`, `fail` or `unknown` with one plain sentence `why` (and `at`, a frame worth going to);
  `unknown` means it cannot be measured (nobody called that is cast, no contacts listed, no drawing layer yet, nothing registered for the kind). A check may name `who` (a
  cast member's name, first name or id; without it, the only cast member, or everyone where that makes sense) and a stretch `start`..`end` (the shot's frames, default all).
  Long stretches are sampled at 240 frames at most.

  | `check.type` | Parameters | Passes when |
  |---|---|---|
  | `coverage` | `who?` | every frame of the cast's visible cel layers shows an approved drawing that still fits the pose: `Studio.frame_states` says `drawn` or `held`. A frame with no drawing, with one on its way (review, running, queued, waiting, previs, failed) or with a held drawing the pose has left behind (`stale`) is a gap; the sentence counts them per layer with their frames |
  | `direction` | `who?`, `dir` = `right`, `left`, `toward`, `away` (also "left to right", "to the camera"...) | the character's travel across the stretch, in the camera's own axes, goes the way asked by at least max(0.2 m, 0.15 of their height): the pelvis' world movement along the camera's right and forward axis at each sampled frame, summed (a camera that tracks, pans or orbits is followed, and a dolly past someone standing still is no travel). It says how far they went and, if the other axis matters, how far that way |
  | `contacts` | none (the plan's `contacts`, or those of `who`), or `who` + `part` + `start` + `end` | every contact holds. A foot: the floor under it is its lowest sole corner (`rig.sole_corners`) at `start`; a corner within 12 mm of it is touching; the planted spot drifts by how the touching corners that two frames in a row share move, added up (so a slow glide counts where a frame-to-frame test would not see it; a foot rolling heel to toe, lifting its heel or pivoting does not slide); a frame where no corner touches is a lift. It fails over 3 cm of drift or lift. A hand: the wrist (`rig.solve`) stays within 4 cm of where it was at `start`. Tolerances scale with the character's height over 1.7 m and a contact's own `tolerance` (metres) replaces them. The sentence says how far it moved and by which frame |
  | `framing` | `who?` (everyone), `area` = `frame`, `action_safe` (5 % in), `title_safe` (10 % in, `titles.TITLE_SAFE`) | the mannequin's screen box (`rig.screen_bounds`) stays inside the area at every sampled frame (0.4 % of the width of slack); behind the camera is out. It says on which side and by how much |
  | `duration` | `min?`, `max?` (seconds) | the shot's length is within them (half a frame of slack) |
  | `sequence` | any | **the hook for pixel review**: `shotplan.register_check("sequence", fn)` with `fn(ctx, check) -> {status, why, at?}` (`ctx` is a `shotplan.Ctx`: the shot, the store, the studio, `find(who)`, `span(check)`, `sample(a, b)`, `states()`); until something registers it the answer is `unknown` |

  The answers of the checks that only read the shot (direction, contacts, framing, duration) are kept under the revisions of the shot and its scene (`Store.rev`, as the previs's are:
  `studio_plan.PlanMixin.acceptance`), because the interface asks again after every change. Coverage reads the drawings and jobs, whose frame states (`Studio.frame_states`: seconds on a long shot)
  the timeline's strip has just asked for: `frame_states` keeps its answer under the revisions of the shot, its scene and the settings and `Store.coll_rev` of the drawings and the jobs (any write to
  those collections, whichever document, makes it out of date: never wrong, only sometimes early), and the checklist reuses it while that key holds instead of working it out a second time.
- **The answer** is `{done, summary, counts: {pass, fail, unknown, open}, criteria: [{id, text, kind, status, why, at?, note?, by?, ts?}]}`: `done` when there is at least one criterion
  and every one passes (a judged one is `open` until the person ticks it). Routes: `GET /api/shots/{id}/acceptance`, and `GET /api/shots/{id}/qa` carries it as `acceptance` beside the
  per-layer numbers (the MCP `shot_qa`); `GET /api/shots/{id}` and `/summary` (`shot_get`) carry the plan; `PATCH /api/shots/{id}` `{plan}` writes it (`shot_update`).
  A change to nothing but `plan` by the person needs no reason (`server.is_plan_edit`: the plan is their own words) and is recorded as an action for the director's next turn
  (`Updated the plan of “Letter”: noted “...”; ticked “Hana reads as surprised” as passing`), without the reason of some earlier edit; the event carries `plan: true`, so the
  interface does not refresh the frame states for it.
- **What the drawings are told.** `prompts.cel_drawing` adds one line after the shot's action, `This moment: <text>`, for the beat that covers the frame (the narrowest, then the one
  that starts later, then the first listed; `shotplan.moment_at`, repeated by `plan-model.js beatAt`), and says nothing where no beat does. `sees.PROMPT_PARTS` names the paragraph
  "The moment of the story" for the panel "What the model sees".
- **In the interface.** The Shot tab's **Plan** section (`shotpanel-plan.js`; open when the shot has a plan, with "3 beats · 2 of 4 pass" in its header): every field has a one-line hint saying
  what it is for (`plan-model.js HINTS`). Beats and key poses are cards with a chip of their frames (`f40–59`: it jumps the playhead, and lights while the playhead is inside) and the words in
  a box that grows; **Set frames** sets a beat's or a contact's frames to the frames selected on the timeline (shift-drag), or moves it to the playhead keeping its length; the add forms use the
  selection or the playhead and say so on their buttons. The checklist ("Done when") shows each point with a mark (✓ passes, ✕ fails, ? cannot tell yet, an open circle for a judged point
  waiting for the person), "Measured: ..." or "Judged by you", the sentence the studio gave and **Go to frame N**; a judged point has **Passes** and **Not yet** (pressing the lit one takes the tick back)
  and a note; a note an agent wrote is shown with its name. The results are fetched from `/acceptance` (debounced, after the shot, its drawings or its frames change) and painted in place, so the
  panel does not jump. **Add a point to the checklist** asks "The studio measures it" (pick what, who, which way, how long: `plan-model.js CHECK_KINDS`) or "I judge it" (a sentence).
  **Draft the plan from the script** (when the shot, its scene, its cast, their movements or its sound cues carry a script `source`) and **Ask the director to draft it** (from "What happens")
  send one request through the Director conversation (`sendToDirector`, never started by drawing the panel) asking for the plan to be written with `shot_update`, without staging or drawing.
  On the timeline's ruler the beats are numbered coloured stretches just above the frame ticks (`timeline-beats.js`, two colours in turn, stronger where the playhead is); hovering one says
  the moment and its frames; the Legend explains them.
- Tests: `tests/test_shot_plans.py` (merging and validation, who may tick, every check passing and failing on synthetic rigs: a walk that slides fails its contact and a real walk's stance holds,
  a walk left to right passes its direction and a following camera changes nothing, framing, coverage, length, the beat in the frozen prompt, routes, the MCP tools) and `tests/test_plan_ui.py`
  (hints, words, the beats on the ruler, and the Plan section driven on a stand-in for the DOM, in step with the studio's own validation).
- Not built: ticking a measured criterion yourself (a measured one is the studio's call: change or remove it), checks of the drawn pictures (the `sequence` hook), a plan per scene, and plan
  templates.

## Props that move (`rig.object_at`, `carry.py`, `web/js/props.js`)
A layout block stands where its `pos` and `rot_y` say until it is given `keys` or `holds`; then it is somewhere at every
frame, and `rig.object_at(shot, block, f)` (browser: `rig3d.objectAt`) says where: a copy of the block with its `pos`,
`rot` ([x, y, z] degrees) and `rot_y` (= rot[1]) of that frame, and `held` ({cast_id, joint, from, to}) while a character
holds it. A block that never moves is returned as it is, so everything made before props could move is unchanged.
`rig.objects_at(shot, f)` is the shot's blocks at f. **Everything that draws or uses blocks asks it**: the pose, layout,
motion-strip, turnaround and labeled guides, the mannequin stand-ins (`guide._render`), `guide.block_bounds`, the
holdout matte (`compose.block_grid` / `block_matte`), the depth sort (`compose.depth_keys`, `Studio.depth_order`), the
layout stand-in of a background without a picture (`compose._layout_image`), `breakdown`, `Studio._target_point` (reach,
look, sit at a block's place at that frame), and in the browser the viewport, the holdouts and depth sort of the
compositor (`compositor-matte.js` takes a block's whole rotation), `stage-layout.js` and the stand-ins
(`compositor-held.js`).
- **keys** `[{f, pos [x, y, z], rot [x, y, z] (or rot_y), ease}]` are evaluated like the staging camera's (`timing.segment`
  and `ease`: before the first key the first holds, after the last the last; the ease of the earlier key shapes its
  segment, `hold` keeps its value until the next key). A key without `pos` keeps the block's own, one without `rot` its own
  `rot_y`. A block with several keys that stood still before gets a key at frame 0 where it stood (`set_object_key`).
- **`rot`** is `Ry(y)·Rx(x)·Rz(z)` (the order of a joint's local rotation); with only y it is the turn about the vertical
  that `rot_y` has always meant, so a block that is not tilted is drawn exactly as before. `rig.matrix_euler` inverts
  it (x within ±90, z = 0 at x = ±90). The guides and mattes take the whole rotation (`guide._Block`, `meshes.fit`).
- **holds** `[{cast_id, joint, from, to, offset [x, y, z], rot [x, y, z], carry?, land?}]`: for from ≤ f ≤ to (`to` null: until
  it is let go) the block's origin is the joint's world position plus `offset` turned by the joint's world rotation, and its
  rotation is the joint's times `euler(rot)`. It goes where the hand (or head, chest, pelvis) goes, whatever the character
  does, so walks and turns carry it. The latest hold that covers f wins; a hold whose holder or joint is gone is ignored.
- **After a hold** the block stays where it was let go: its pose at `to` (or `land` {pos, rot}, the exact pose a put-down
  means, so a cup rests exactly on the table and upright; the hand only brings it there) holds until the next key,
  towards which it then moves (turning the short way round, `rig._short`). Keys inside a hold are ignored, and a block
  does not move *towards* the place a hold takes it: until it is picked up it stays at its last key.
- `tests/test_props.py` keeps the two sides together: `objectAt` and the matte's ray grid are run under node against
  random blocks, holds, keys, tilts and bodies and must agree with Python to 1e-9 (the matte's grid in all but 0.05 % of
  its pixels).

### Picking up and putting down (`carry.py`; `Studio.pick_up`, `put_down`, `object_key`, `release_object`)
- **pick_up(cast, block, f)**: the hand nearer the block (or `side`) takes it at frame f. The hand is turned level toward
  the block (its palm toward it, fingers wrapping its side: `carry.grasp`), the wrist is where that puts it and the arm is
  solved with `rig.reach` (the elbow natural, the wrist within its range). If the arm does not get there standing, the body
  bends over as little as it takes (`carry.STOOPS`: a hinge at the hips with the spine and head following, arms hanging
  from the shoulders, then knees folding with the feet planted: `transitions._legs`); a block out of reach even then is
  refused with how far it is and the advice to walk them closer. The reach starts 8 frames before (`frames`), the hold
  begins at f with the relation the hand and block have there (no jump), and a carry pose follows 6 frames later (forearm
  level in front of the chest, the block turned with the body). The hold stores that pose (`carry`): `Studio._carrying`
  puts the arm back in it on every key of a later walk or turn while the block is held (the other arm swings), so the block
  rides along and never drifts off the hand. Pick up standing: a walk or turn that overlaps the reach replaces its keys.
- **put_down(cast, f, onto/at)**: onto the floor in front of them (or `at` [x, z] / [x, y, z]) or the top of block `onto`
  (the nearest point of it that is within reach and clear of its edge). The same reach brings the block there upright over
  the frames before f (at most `frames`, 8), the hold ends at f with `land` = that exact place, and the arm goes back to
  rest 6 frames later. Another character's `pick_up` of a block takes it from the first one's hand: that hold ends where
  the new one begins.
- **object_key(block, f, pos?, rot?)** keys a block that is not held; **release** lets go of a held block where the hand is
  (the interface's *Let go here*; `land` is dropped); removing a cast member removes the holds it had.
- A person's changes to keys and holds, and to pick up and put down, need a reason like other edits of a shot's content.
  `update_object` refuses `pos` and `rot_y` for a block with keys, and `fit_object` for a block that moves.

### What props that move do to drawings
- **Background plates never contain a block that moves or is held** (`Studio.freeze`, `background`): it is left out of the
  layout guide, the prompt gets a paragraph naming it and saying not to paint it anywhere (`prompts.background`
  `moving`), and `GET /api/jobs/{id}/inputs` says so in plain words (`left_out`, and the note: "Left out of the layout
  guide and the words, because a background is one still picture: “Cup” is held by Mara (right hand) from frame 90 to
  204. They are drawn with the character that holds them, or as their own layer (draw_prop)"). `paint_plates` and the
  mapped plates leave them out the same way.
- **The character that holds a block draws it**: its pose guide (and the motion strip, labeled copy and turnaround) shows
  the block in the hand, a gray solid that hides the parts of the hand behind it and is hidden by the fingers in front
  (`guide._render`: `hiding`), the cut-out canvas grows to hold it (`cel_window`), the registration target includes it, the
  prompt has a `HELD:` paragraph ("the Cup (a cylinder) in the right hand … never draw the gray block itself") and, when the
  block is linked to a library item with an approved hero view, that design is attached ("Design of the held Cup … draw it in
  the hand exactly like this"). In `sees.py` these are the kind `held_design` and the paragraph "What the character holds".
- A moving block that must be drawn on its own layer (a door that swings, a barrel that rolls) is asked for with `draw_prop`
  at the frame wanted (the guide shows it where it is then) and moved with layer keys.
- The animatic shows the held block with the mannequin stand-in (`guide.render_mannequins` `show`, `compositor-held.js`), and
  the layout stand-in of a background with no picture shows every block where it is at the frame.

### In the interface
- The timeline gives a block that moves a **row** after the cameras: a diamond at each key (Alt-click deletes it, a
  tooltip says where it is then), a bar for each hold ("held by Mara"; dashed to the end of the shot while it is not let
  go), a right-click menu (**Key it here**, **Let go of it here**); clicking the row picks the block (`selection.objectId`,
  shared with the viewport's picked block).
- Rig & staging draws the blocks at the playhead (`objectsAt`), the path each takes (dashed in the block's colour, a diamond
  at each key; the picked one stronger) and, in the **Layout blocks** section, the picked block's **Movement** box: what it
  does in plain words ("Held by Mara (right hand) from 90 until it is put down", "Moves between frame 0 and frame 40"), its
  keys and holds as lists with a remove button each, **Key it here** and **Let go here**. A block's position fields key it at
  the playhead when it moves, and are locked while it is in a hand. The cast member's **Pick up & put down** section has the
  two actions at the playhead with their plain-words hints.

## Workspaces and floor plans (`model.WORKSPACES`, `plans.py`)
Each kind of thing is made in its workspace (character, outfit, accessory, prop, environment, style). Items record
`workspace`; a director conversation created with a `workspace` gets a scoped system prompt and the studio refuses its
`library_create` for kinds outside it. The `script` workspace is a desk, not a place where items live (`model.DESKS`): its
conversation may create every kind, and what it makes belongs to the workspace of its kind ("Script"). An environment carries a **floor plan** (`plans.py` docstring: walls, platforms,
blocks, trees, rocks, asteroids, ground surfaces, named cameras); `stage_plan` turns its solid elements into the shot's
layout blocks (`from_plan` marks them, so staging again replaces rather than duplicates; hand-placed blocks stay),
carrying linked library items and their 3D models, and `plan_camera` keys the staging camera from a plan camera.

**In the interface** (`web/js/workspaces.js`) the top bar's switcher (Studio, Script, Characters, Outfits, Accessories, Props,
Environments; Script has its own screen, see "Script") swaps the shot view for one screen per workspace: the Library list narrowed to the workspace's kinds (left), the
open item (centre: name and description, tabs for its reference sheet, and for characters **Body & rig** with **Markers** and
**Voice** (`voices.js`, "Audio"), for environments **Floor plan**) and a director conversation scoped to the workspace and item (right: `createChat` of
`director.js`, the same view as the Studio's Director tab). The URL hash keeps the place, `#ws=character&asset=ast_…&tab=body`
(`#ws=character&new=1` while a new item is being described); Studio has no `ws` in it.
- Conversations are filed by `workspace` and `asset_id` (`GET /api/directors` rows carry both). One that created an item
  (`asset.created_by` is the director's agent id) also belongs to it, so the conversation in which a character was described
  stays beside it; when an `asset.created` event from the open conversation arrives, the new item opens.
- The body editor (`ws-bodymodel.js`, checked against `rig.body_shape` by `tests/test_workspaces.py`) shows the resolved value
  of every key (preset first, explicit keys over it) and saves only what differs from it. Its previews are
  `GET /api/assets/{id}/mannequin.png?body=…&markers=…` with the unsaved body and markers: the route merges `body` into the
  saved one, so a key the draft dropped is sent empty (`proportions: {}`, `preset: ""`), never left out. The camera backs off
  for a body taller than `height_m` (a chibi's head), so nothing is cut at the top.
- **Floor-plan hook:** for an environment `ws-center.js` imports `./plan-editor.js` if it exists and calls
  `mount(host, {asset, api, ctx})` with the empty `#plan-editor-host` element; it may return `{update(asset), destroy()}`
  (`update` runs whenever the library refreshes the asset, `destroy` before another environment is mounted). Without the
  module, or if it throws, the host shows a placeholder with a summary of the saved plan.

## Coordinates and math (Python `compose.py` and the browser compositor must match)

### World and rig
See `animator/rig.py` docstring: meters, +Y up, camera default at +Z looking −Z, screen right
is +X. `rig.solve(pose, body)` is forward kinematics: for each joint in `JOINTS` order,
`R_world = R_parent · R_local`, `P = P_parent + R_parent · (offset · scale)` where
offset scale is `(h·build·sx, h·sy, h·sz)` with `(sx, sy, sz)` the joint's proportions (all 1 for the human, see
"Character proportions") and `h` = height for the human. The pelvis world rotation is
`Ry(yaw) · R_local(pelvis)` and its position is `root.pos + (0, pelvis·h, 0)`, pelvis = 0.53 for the human.
`R_local = Ry(sy·y) · Rx(sx·x) · Rz(sz·z)` with sign table `_signs(name)`:
center joints `(+1, +1, −1)`; left joints `(sx, +1, +1)`; right joints `(sx, −1, −1)`;
`sx = −1` for shoulder, elbow, wrist, hip, otherwise `+1`.
Pose interpolation: per-component linear interpolation of joint Euler angles, root position and
yaw, shaped by the ease of the earlier key (`timing.ease`). Expression switches at t = 0.5.

### Character proportions (`rig.body_shape`, `rig3d.js bodyShape`)
A character's `body` may give it its own skeleton, so the guides the image model copies match a chibi, a penguin or a duck
rather than a human. All keys are optional; without them (or with every multiplier 1) the rig is the human above, bit for
bit (`tests/test_proportions.py` keeps a frozen copy of the old solve).
```
body = {height_m, head_scale, build, preset, proportions, girth, ears}
proportions: torso (spine, chest and neck offsets; shoulder height), neck (head offset), upper_arm, forearm, hand,
             thigh, shin, foot (whole toe offset), shoulder_width, hip_width (offset x)          — length multipliers
girth:       torso (one number, or [pelvis, waist, chest, neck] levels; a bone takes its ends' levels), depth (torso
             front-to-back, guide mannequin only), arm, leg, foot (default: leg), head_radii [x, y, z]
preset:      "chibi" | "penguin" | "duck" (rig.BODY_PRESETS) expands first; explicit keys override it
ears:        guide mannequin ear pucks (default true; the penguin and duck presets turn them off)
```
- Offsets: `rig.JOINT_LENGTH` names the proportion per axis of each joint; radii: `rig.JOINT_GIRTH` (an arm/leg/foot
  girth, or a pair of torso levels: the diamond rig and `rig.bones` use their mean, the guide mannequin's segment ends use
  each level). The proportion is multiplied last, so `x·1 = x` keeps the human exact.
- **Feet on the floor**: with `y_j` the rest height of each leg joint below the pelvis (units of h, from the scaled
  offsets) and `L = min over the thigh, shin and foot bones of (min(y_parent, y_joint) − radius·girth)`, the pelvis sits
  at `pelvis = REST_LOWEST − L`, `REST_LOWEST = 0.53 + L_human = −0.015`: every body's legs reach exactly as low at rest
  as the human's toe bone does (build left out).
- **height_m stays the standing height**: `h = height_m · STAND_TOP / top`, where `top` is the rest head top in units of
  h (pelvis + torso and neck offsets + head center y + (g_y − 1)·0.075 + 0.075·g_y) and `STAND_TOP` the human's (1.01).
  head_scale is left out, as before.
- Head: center `(0, 0.055·h + (head_scale·g_y − 1)·0.075·h, 0.008·h)`, radii `HEAD_RADII · h · head_scale · g`: a bigger
  head grows upward from the human chin and never swallows the neck.
- Poses: `rig.stand_y` puts a pose preset's root where the reshaped body's lowest point matches the human's (same joints,
  human of the same h), so crouches, kneels and landings touch the floor on any legs; `walk_keys` (body=) plants the
  lowest foot and shortens the default stride by `leg_scale` (rest pelvis height / the human's at the same height_m);
  `jump_keys` (body=) grounds its crouch, push-off and landing the same way; `flat_feet` levels the sole at the body's
  toe drop; `sit` scales its foot placement by the legs and hips.
- `/api/rig` serves `JOINT_LENGTH`/`JOINT_GIRTH` per joint, `body_presets`, `stand_top` and `rest_lowest`; the browser
  repeats `body_shape` step for step (`tests/test_proportions.py` BrowserRigParityTest runs it under node).
- Reference sheets of a reshaped character say its proportions in words (`rig.describe_body`) and ask the image model
  not to draw realistic human proportions.

### Staging camera projection
`rig.project(cam, p, W, H)`: basis `fwd = normalize(target − pos)`, `right = normalize(fwd × up0)`
with `up0 = (0,1,0)`, `up = right × fwd`; `focal = (H/2)/tan(fov/2)` (vertical fov);
`sx = W/2 + x/z·focal`, `sy = H/2 − y/z·focal`. The field of view describes the **shot frame**
(`shot.width × shot.height`): project with the shot's W and H to get frame pixels.

The Rig & staging tab draws the camera in its Orbit and Fly views as a cone through the frame's corners: the point `d` ahead
of the lens at `(sx, sy)` in −1..1 across the frame is `pos + fwd·d + right·sx·d·tan(fov/2)·W/H + up·sy·d·tan(fov/2)`,
which `project` puts exactly at the frame corner `(W/2·(1+sx), H/2·(1−sy))` (`tests/test_viewport.py` keeps the two in step).
The cone ends at the frame `|target − pos|` ahead (3–24 m). Looking through the camera is the same projection, masked to
the frame. *Set camera from view* keys `pos` and `target` from the editor view at the current frame and keeps the key's
lens and roll; a key that tracked (`look_at`) or chased (`follow`) a character is freed, or the camera would still aim
where that character is.

### Windows (`framing.py`)
Every generated piece is drawn for a *window* `[x, y, w, h]` of the shot frame (frame pixels,
may reach outside it) on a canvas of the same aspect. Rendering a window of size `w` onto a
canvas `cw` wide uses `k = cw / w`, `focal = (H/2)/tan(fov/2) · k`, principal point
`((W/2 − x)·k, (H/2 − y)·k)`.
- Character drawings: `fit_window(bounds)` around the mannequin's screen bounds (for in-betweens,
  also the end drawings' windows), plus an 8 % margin, shaped like the closest canvas of
  1024×1536, 1024×1024 or 1536×1024.
- Backgrounds: the frame expanded to the canvas aspect (overscan), or extended by
  `[left, top, right, bottom]` fractions of the frame for camera moves.
- Approved pieces keep their window as `placement` (drawings) or `layer.placement`
  (background/image layers). Pieces without one (imports) use the layer's `fit`.

### Layer placement (composition W×H, image w×h)
```
fit  = cover: max(W/w, H/h) | contain: min(W/w, H/h) | none: 1
M_layer = T(W/2 + x, H/2 + y) · R(rotation) · K(skew_x, skew_y) · S(scale_x·fit, scale_y·fit) · T(−ax·w, −ay·h)
R(a) = [[cos a, −sin a], [sin a, cos a]]  (degrees; positive = clockwise on screen, y down)
K(kx, ky) = [[1, tan kx], [tan ky, 1]]
```
`x, y` are pixel offsets from the frame center. `anchor = [ax, ay]` in 0..1 of the image.
Vector layers, placed pieces and full-frame helpers (layout, mannequin stand-ins) have an implicit
image the size of the frame with fit `none`; a placed piece is drawn at its window inside it, so
layer transforms and camera moves apply to it exactly as to any full-frame layer.

### Camera move (2D, multiplane)
For a layer with parallax `p`:
```
zoom_p = 1 + (zoom − 1)·p ;  pan_p = (pan_x·p, pan_y·p) ;  roll_p = rotation if p > 0 else 0
M_cam = T(W/2, H/2) · R(−roll_p) · S(zoom_p) · T(−W/2 − pan_p.x, −H/2 − pan_p.y)
final = T(shake) · M_cam · M_layer
```
Positive `pan_x` moves the view right (content slides left).

### Direct manipulation (browser only: `compositor-hit.js`, `gizmo-math.js`, `stage-gizmo.js`)
The composite's gizmo has no Python twin: it reads the layer math above and writes ordinary layer keys.
- `render()` reports, for every layer it drew, `M` (the final matrix, carry included), `outer = T(shake)·M_cam`, the picture's box
  (a placed piece's window, a mannequin stand-in's figures, a vector layer's shapes, else the image), its corners through `M`, and
  a hit test. A composition point is on the layer when the picture's alpha there (read by painting the layer's own source into a
  few-pixel canvas) is at least 24/255 within a 3 screen-pixel tolerance; on a vector layer, when it is on a shape (fills by the
  even-odd rule, strokes widened, rain and speed lines never); on a re-projected plate or a holdout, when it is in the box. A click
  selects the topmost visible, unlocked layer with such a pixel, so a layer under 2 % opacity cannot be picked.
- With `u` a point of the picture after the carry and `a = (ax·w, ay·h)`, layer space is `p = (W/2 + x, H/2 + y) + A·(u − a)`,
  `A = R(rotation)·K(skew_x, skew_y)·S(scale_x·fit, scale_y·fit)`. The pointer is taken into layer space by `outer⁻¹`, so the camera's
  zoom, roll and pan, shake and parallax need no case of their own: handles sit where the picture is drawn.
- A drag changes the values and moves `x, y` so that one pivot point of the picture keeps its place in layer space: the opposite
  corner or edge for scale and skew (Alt: the center), the center for rotate; a move adds the pointer's travel to `x, y`.
  Corner (both axes by one factor `k = m·t / m·m`, `m` the old offset of the corner from the pivot and `t` the wanted one; Shift: each
  axis alone) and edge (one axis, `(R·K)⁻¹t / (fit·d)`) scaling never flip or shrink a layer below 2 %; rotate sums the pointer's angle
  about the center in small steps (Shift: 15° steps); skew solves `R·K·S·d = t` for `skew_x` (top and bottom edges) or `skew_y`
  (left and right), within ±80°. `tests/test_gizmo.py` checks each of these against `finalMatrix` under random cameras.
- On release each changed property is written as a key at the playhead (`PUT /api/shots/{id}/layers/{lid}/keys`, one call per
  property; this is what asks the person for a reason). A property with no keys yet that is changed after frame 0 first gets a key at
  frame 0 with its old value, as the Shot tab's Key button does, so the frames before the playhead do not change. Layer locks are only
  a convenience of the browser (localStorage, per shot and layer): nothing about them reaches the studio.

### Effects
- `shake {amplitude, frequency, start, end}` active for start ≤ f < end, with `t = f/fps`:
  `dx = A·sin(2π·freq·t)`, `dy = A·sin(2π·freq·1.37·t + 1.7)`.
- `flash {f, frames, color}`: overlays `color` over the layer's pixels with opacity
  `1 − (f − f0)/frames` for f0 ≤ f < f0+frames.

Three layer fields work on the layer's picture where it lands in the output, in this order: its motion blur, then its blur and its glow
(after placement and a face part's cut; before flash, opacity and blend). Blur and glow are `animator/fx.py`, and in the browser
`web/js/compositor-fx.js`, a port of every step, so the two agree to the byte on the same pixels (`tests/test_layer_fx.py` runs the
functions, the motion blur's sample times and moves for every kind of motion, and whole frames of `compositor.js` under node against Python).
- **blur** `σ` (frame pixels: a number, or keys `[{f, v, ease}]`, which `layer_key` with prop `blur` edits; 0 to 200): a Gaussian of
  standard deviation `s = σ·ow/W` output pixels. The frame's edge pixels repeat outward, so a plate that ends at the frame edge does not
  darken there and a figure the frame cuts stays cut, while a picture inside the frame softens into transparency. It is worked out on
  cells of `d × d` output pixels, `d = clamp(⌊s/2⌋, 1, 6)`:
  ```
  region  the picture's box grown by R = ⌈3s⌉ + 4d + 2, its corners on multiples of d counted from the output's top-left corner, cut at the
          top and left edges and at ⌈ow/d⌉·d, ⌈oh/d⌉·d (the pixels past the right and bottom edges repeat the last column and row)
  cells   the mean of each d × d cell (Pillow's Image.reduce: (Σ + ⌊d²/2⌋)·⌊2³²/(256·d²)⌋ >> 24)
  blur    Pillow's GaussianBlur(s/d) of the cells: an extended box of radius r = l + a (Pillow's _gaussian_blur_radius, in float32:
          v = (s/d)²/3, L = √(12v + 1), l = ⌊(L − 1)/2⌋, a = (2l + 1)(l(l + 1) − 3v) / (6(v − (l + 1)²))), three passes along the rows,
          then three along the columns; a pass weighs the 2⌊r⌋ + 1 pixels of the box ww = ⌊2²⁴/(2r + 1)⌋ each and the two beyond it
          fw = ⌊(2²⁴ − (2⌊r⌋ + 1)·ww)/2⌋, edge pixels repeated, and rounds to bytes ((Σ + 2²³) >> 24)
  back    Pillow's bilinear resize of the cells to the region (pixel centres, weights in 22-bit fixed point; the rows, then the columns,
          each rounded to bytes)
  ```
  Inside a picture that is within a few levels of a full-resolution Gaussian (a thin bright line, the hardest case, within 8 of 255) for
  up to 36 times less work.
- **glow** `{threshold t, radius ρ, strength g, tint}` (defaults 0.6, 24 frame pixels, 1, none; each number may be keys; a glow given is
  merged by field into the one the layer has, `null` removes it): light added over the layer. Its bright parts: for a premultiplied pixel
  `(R, G, B, A)`, `Y = 13933·R + 46871·G + 4732·B` (Rec. 709 in 16-bit fixed point) and the straight luminance `L = Y / (65536·A)`; where
  `L > t` the pixel is `⌊w·(R, G, B) + ½⌋`, `w = min(1, (L − t)/(1 − t))`, or with a tint `⌊w·Y/65536·tint + ½⌋`; elsewhere nothing. They are
  blurred as above by `ρ·ow/W` output pixels, and after the layer is blended `out += min(255, g·light) · opacity` (the layer's opacity
  times its keyed opacity), clipped at white, whatever the layer's blend: a white disc glows and a grey one below the threshold does not,
  an anti-aliased edge glows as faintly as it covers, and the bright parts themselves grow brighter. The browser adds it with `lighter`.
- **motion_blur** `σ` (the shutter in frames, 0 to 2; 0.5 is a film camera's; `compose.smear_plan`, `compositor.js` `smearPlan`): what the
  layer shows at f is drawn where it is at times across `[f − σ/2, f + σ/2]` and averaged, whatever the kind of layer. Where it is at time t:
  ```
  M(t) = T(shake(t)) · M_cam(t) · M_layer(t) · R(t) · C          (shot-frame pixels; the output's scale in front)
  ```
  its shake, the 2D camera move and its own transform at t, the carry C of a held drawing as it is at f, and for a character's cel layer
  showing a drawing or its stand-in the rig's motion `R(t)` = `carry_matrix` of its torso from f to t (so a whip of the staging camera, or a
  dash, smears the character along its path on the screen, held or not; a full-frame picture of another layer has `R = I`). Samples: the
  picture's box (a piece's window; the frame for vector layers and full-frame pictures; else the image) has its corners and centre travel
  `m = max over them of |p(f) − p(a)| + |p(b) − p(f)|` frame pixels, a = f − σ/2, b = f + σ/2; no smear when m < 1, else
  `n = clamp(⌈m/4⌉, 2, 16)` times evenly from a to b inclusive (the browser at most 8 while playing). The picture is placed at f with room
  round the output as far as any of those times reaches outside the frame for what it shows (`pad`), a face part is cut to its head there,
  and the copies moved by `Δᵢ = M(tᵢ)·M(f)⁻¹` (bicubic; the browser draws its canvas through each with `lighter` at 1/n) are averaged,
  premultiplied, a copy that falls outside the frame counting as nothing. Blur and glow then work on the smeared picture. A camera-mapped
  plate keeps its own average over the staging camera's turn ("Camera-mapped plates") and gets this one for its 2D moves; a vector
  layer's shapes are smeared by the layer's transform and the camera, not by their own keys.
- A **mouth or eyes cel** takes the blur and the motion blur of the drawing it is cut from (`compose.effect_layer`, `compositor.js`
  `effectLayer`: its base layer), so a face is never sharper than its head; its glow is its own.
- **What is kept, and speed.** A picture that holds still (the same blob through the same matrix: a static camera) is blurred once: the
  answer is kept (`fx._FX`, up to 192 MB, by the picture, its matrix, the effect and the output size), and the browser keeps each layer's
  last answer. At 1920×1080 a full-frame blur takes about 65 ms (s ≥ 5) to 140 ms (s < 4, cells of one pixel) and a moon's glow 7 ms; Pillow
  lets go of the interpreter while it blurs, so an export's render threads blur side by side. The browser reads the layer back from a
  canvas of its own and works on a copy of at most 2.4 megapixels (250 000 while playing), stretched back: a blur has little detail to lose.
- The lit animatic's one picture of the scene cannot blur, glow or smear one character: a cel layer with any of them is drawn as a layer
  of its own (`lit_plan`'s `plain`, `compositor-lit.js`).

### Exposure
A cel layer shows the latest drawing with approved pixels at or before frame f (an x-sheet hold).
`cycle {start, end, until, from}` re-exposes frames `[start, end)` repeatedly from `end` until `until`, and
with `from` also from `from` up to `start` (frame `start + ((f − start) mod (end − start))`), so a cycle drawn
up close can run back through a whole approach (with carry scaling it by perspective). `cycle` may also be a
list of such cycles; the first whose ranges contain f applies. `after` delays a cycle's repetition to
[after, until), so a cycle can resume after specially drawn frames.
Opacity = `layer.opacity × keyed opacity`. Blend modes: normal, multiply, screen, add.

### Carry (`layer.carry`, cel layers)
When frame f shows a drawing made for frame d ≠ f (a hold on twos/threes, or a cycle), the drawing
is moved by a similarity `C` built from the cast member's torso at d and at f (staging camera at
each frame, `rig.project` with the shot's W×H):
```
c      = projection of the torso center (midpoint of pelvis and neck, world)        frame pixels
p      = pixels_per_meter(cam, depth of the torso center) = (H/2)/tan(fov/2)/depth
spine  = atan2 of the projected neck − pelvis, only if its length ≥ ½ · |neck − pelvis| · p
         (else unknown: the spine points at the lens and its angle means little)
k      = clamp(p_f / p_d, 0.25, 4) ;  θ = spine_f − spine_d if both are known, else 0
C      = T(c_f) · [[k·cos θ, −k·sin θ], [k·sin θ, k·cos θ]] · T(−c_d)
final  = T(shake) · M_cam · M_layer · C · (placed piece)
```
No carry (C = identity) when the torso center is behind the camera at d or f, or the drawing has
no placement. So a held drawing travels, zooms with distance and lens, and turns with the spine
until the next drawing is exposed; the next drawing then replaces it with the true pose. (A mouth or eyes cel is carried as the
head (or whole-figure) layer it is cut from is, whatever its own `carry` says: "Split cels and face layers".)

### Holdouts (`layer.matte`, image layers)
`matte = {layer_id, objects, grow, invert}` shows another layer's picture (its mapped or placed plate,
rendered for frame f) multiplied by a mask of the listed layout blocks seen through the staging camera at
f: per output pixel, the ray through its center hits any block (each enlarged by `grow` meters) → 1, else 0,
computed at half resolution and bilinearly upscaled (so edges are antialiased). `invert` uses 1 − mask. Put a
holdout above the cel layers so set pieces painted in the plate stand in front of characters (fit the blocks to
the painting with `fit_object`), or invert it to cut a vehicle's windows out of its interior. The blocks are as they are
at f ("Props that move"; `grow` lowers a tilted block's base along its own up axis).

### Camera-mapped plates (`layer.projection`, background and image layers)
`projection = {camera: {pos, target, fov, roll}, depth, feather}` pins an approved plate in the 3D
world: it was painted through `camera` for the window `layer.placement = [x, y, w, h]` (frame
pixels of that camera, image `iw × ih`). At frame f it is re-projected through the staging camera
`cam = camera_at(shot, f)`. With `B(c)` = rows `(right, up, fwd)` of `camera_basis(c)` and
`K(c) = [[F, 0, W/2], [0, −F, H/2], [0, 0, 1]]`, `F = (H/2)/tan(fov/2)`:
```
M   = B(p) · B(f)ᵀ                                           depth null: plate at infinity
M   = B(p) · [ d·fwd_pᵀ / D + (1 − e/D)·I ] · B(f)ᵀ          depth D; d = pos_f − pos_p, e = d·fwd_p
                                                            (nothing is seen when D − e ≤ 0)
A   = [[iw/w, 0, −x·iw/w], [0, ih/h, −y·ih/h], [0, 0, 1]]
H_f = A · K(p) · M · K(f)⁻¹          homogeneous frame pixel (x, y, 1) -> plate pixel
```
A frame pixel q shows the plate at `(H_f q)₀,₁ / (H_f q)₂` only where `(H_f q)₂ > 0` (else
transparent), sampled at pixel centers (q = pixel + 0.5) with bilinear/bicubic filtering, outside the
plate transparent. The result is a full-frame picture (fit `none`) that then goes through the layer
transform, 2D camera move, shake, flash and blend like any full-frame layer.
- **feather** `φ` (a number for every edge, or `[left, top, right, bottom]`): before mapping, the plate's
  alpha (premultiplied, so all four channels) is multiplied by `s_x(u)·s_y(v)`, where for each axis
  `s = smoothstep(clamp(min(d_lo/(φ_lo·min(iw, ih)), d_hi/(φ_hi·min(iw, ih))), 0, 1))`, `d_lo`/`d_hi`
  are the distances from the pixel center to the low/high edge, and an edge with `φ = 0` does not fade.
  Overlapping plates then blend; stack the sharpest, longest-held plates on top and feather only the
  edges that overlap other plates, so no frame sees through to black.
- **motion_blur** `σ` (layer field, fraction of a frame): average `H` over n evenly spaced times in
  `[f − σ/2, f + σ/2]` (inclusive). n: map the frame corners and center from time a = f − σ/2 to the
  pixel showing the same plate point at b = f + σ/2 (`H_b⁻¹ · H_a`); with the largest move m in frame
  pixels, n = 1 if m < 1, else clamp(⌈m/4⌉, 2, 16); n = 16 if any mapped point has w ≤ 0. The
  browser may cap n lower for speed. The same `motion_blur` also smears the layer's 2D moves (its keys, the 2D camera, shake), as on
  any layer: "Effects".
- **Order**: within the run of background layers at the bottom of the stack, plates whose
  `projection.cover = [a, b]` contains f are drawn after the others (stable order otherwise), so the plate
  painted for the current moment is on top where neighboring plates overlap.
- Plates are painted with roll 0 (level horizon); the mapping re-applies the staging camera's roll.
  `paint_background(mapped, frame, cover=[a, b], view)` sizes the window so every frame in [a, b]
  is inside it with a 6 % margin (the feather band stays outside the covered frames); a sweep wider
  than 4 frames' width or height, or one that turns more than 90° from the plate's camera, is refused.
  Each new mapped plate is painted as a continuation of the already approved ones (they are
  rendered through its camera and attached as a reference).

### Vector shapes (layer.shapes)
Each shape: `{type, …geometry, fill, stroke, stroke_width, opacity, from, to, keys}` in frame
pixel coordinates. Types: `rect {x,y,w,h,radius}`, `ellipse {cx,cy,rx,ry}`, `line {points}`,
`polyline {points}`, `polygon {points}`, `path {commands: [["M",x,y],["L",x,y],["Q",x1,y1,x,y],
["C",x1,y1,x2,y2,x,y],["Z"]]}`, `text {x,y,text,font_size,align,font,weight,shadow,reveal,baseline}` (below), and
`speedlines {cx,cy,count,inner,outer,width,color,seed}` (radial focus lines re-randomized on each
cadence step of the layer), `rain {x,y,w,h,count,angle,length,length_jitter,width,speed,speed_jitter,color,seed}`
and `glow {cx,cy,r,ry,color,falloff}` (both below). `keys` animates numeric fields:
`{field: [{f, v, ease}]}`. `from`/`to` limit the frames where the shape is visible. Colors are
`#rrggbb`; `fill`/`stroke` may be null. Shapes paint in list order.

**text** — one line of text anchored at `(x, y)` (horizontally by `align`, vertically at the middle between the font's ascender and
descender), filled with `fill` (white by default) and outlined `stroke_width` pixels outside the letters with `stroke`. Optional:
`font` (an installed family; anything else falls back to DejaVu Sans / Liberation Sans, see `fonts.py`), `weight` (CSS 100–900),
`shadow {dx, dy, blur, color, opacity}`, `reveal` and `baseline`. With `baseline` true `y` is the alphabetic baseline: the middle
between ascender and descender depends on what a font's tables say and on who reads them (Pillow and Firefox disagreed by 13 px
for one title font), so titles place every line by its baseline and it stands in the same place in any font and renderer. The
shadow is the outlined text again, moved by `(dx, dy)`, blurred by a
Gaussian of standard deviation `blur` frame pixels and drawn at `opacity` under the text (a shape with opacity below 1 is still
flattened as one piece, shadow included). `reveal` (usually keyed) is how many characters show, rounded down: the prefix is drawn
left-aligned at `x − k·w`, `w` the whole line's advance width and `k` = 0, ½, 1 for left, center, right, so a typewriter's
letters never move as it types. A multi-line `text` (`\n`) is a legacy: titles draw one shape per line.

Text is **set plain** on both sides: glyph advances only, no kerning and no optional ligatures. Pillow built without libraqm (both of
this studio's machines) cannot shape, so the browser twin switches kerning and ligatures off (`ctx.fontKerning = 'none'`, and a
letter spacing of 0.0001 px, which is how a canvas turns ligatures off; `plainText` in `stage-vector.js`) and a Pillow with libraqm is
asked for the same (`vector.PLAIN` = `-kern -liga -clig`). Measured in Firefox against Pillow, the width of a line then agrees to
0.1 %, where a kerned browser line was up to 1.7 % narrower and Inter 6 % wider. What still differs is how Pillow places glyphs on
whole pixels of its supersampled canvas (up to about 0.6 % of a line at caption sizes) and the anti-aliasing of the letters.

**rain** — falling streaks that wrap around an area, so the density never changes. Defaults: area
`x, y, w, h` = the whole frame, `count` 260 (streaks in the area, 0..2000), `angle` 12 (degrees from
vertical, positive = falling toward screen right), `length` 70 px, `length_jitter` 0.5 (0..1),
`width` 1.6 px, `speed` 60 px per frame, `speed_jitter` 0.3 (0..1), `color` `#cfe3ff`, `seed` 0.
`opacity` (and its keys) scales the alpha. With `a = angle·π/180`, fall direction `dir = (sin a, cos a)`,
lane direction `lat = (cos a, −sin a)`, area center `C = (x + w/2, y + h/2)`:
```
Uh = (w·|cos a| + h·|sin a|)/2      Vh = (w·|sin a| + h·|cos a|)/2     half extents of the area across / along dir
P  = 2·Vh + length·(1 + length_jitter) + 2                              fall distance of one wrap
N  = min(8000, ⌊count · 2·Uh·P / (w·h) + ½⌋)                            simulated streaks (so ≈ count lie in the area)
per streak i < N, five draws of Random(crc32("seed:rain")).random(): lane, phase, rl, rw, rs   (seed 7.0 is "7", null "0")
F  = ⌊trunc(f) / step⌋·step                                             the layer's cadence step holds the picture
T  = Σ speed(t) for 0 ≤ t < F  (= speed·F without keys; the sum keeps an animated speed smooth)
q  = phase·P + (1 + speed_jitter·(2·rs − 1))·T ;   v = q − ⌊q/P⌋·P − Vh − 1
head = C + (2·lane − 1)·Uh·lat + v·dir ;   length_i = length·(1 + length_jitter·(2·rl − 1)) ;   tail = head − length_i·dir
half width = ½·width·(0.7 + 0.6·rw)
```
A streak can only be in the area while `−Vh < v < Vh + length_i`, a range shorter than the period `P`, so at most
one copy of it is ever there: when `v` wraps by `P` nothing pops, and the picture is that of an endless fall.
Streak `i` does not depend on `count`, so changing `count` adds or removes streaks and keeps the rest. Turning
`angle` turns the whole field about `C`. Only `T` uses `F`: keyed numbers are sampled at `f`. A streak is 12
equal segments from tail to head, segment `i` with alpha `opacity·(0.3 + 0.7·i/11)`, its width growing linearly
from 0.35 of the head width at the tail to the full width at the head; everything is clipped to the area. Give
shapes in one layer different `seed`s (the same seed repeats the same lanes), and stack a slow, short, faint one
behind a fast, long, bright one for depth.

**glow** — a soft light pool. Defaults: `cx, cy` = the frame center, `r` = min(W, H)/4, `ry` = `r` (so a
circle; set `ry` for an ellipse), `color` `#ffffff`, `falloff` 2 (≥ 0), `opacity` 1. For the center
(X, Y) of an output pixel in frame pixels, `d = √(((X − cx)/r)² + ((Y − cy)/ry)²)` and
```
alpha = clamp(opacity · (1 − d)^falloff, 0, 1)   for d < 1;   alpha = 0 for d ≥ 1
```
with the one constant `color` (straight alpha): `falloff` 1 fades linearly, 2 is soft, larger values leave a
hot core, 0 is a flat disc. Put lights in a layer with blend `screen` or `add` to make them sum. Python
computes the formula per pixel on the glow's bounding box; the browser fills a radial gradient with enough
color stops to match it to within one alpha level of 255.

Python (`animator/vector.py`) and the browser (`web/js/stage-vector.js`) share the streak arithmetic
(`rain_streaks`/`rainStreaks`, `rain_travel`/`rainTravel`) number for number; only the anti-aliasing of
streak edges differs. Rain and glow are drawn on the output pixel grid, not on the supersampled pen.

## Titles and credits (`titles.py`, `fonts.py`, `web/js/titles.js`)
A person who is not an animator gets good-looking text from a template and a few words; the director does the same through
`title_add` (docs/agents.md). **Design: a layer made of ordinary text shapes, not a new renderer.** A title is a vector layer
(`parallax` 0, so the 2D camera leaves it alone) whose `layer.title` holds its editable source and whose `layer.shapes` are *built
from it* (`titles.build`) after every change; a shape-level edit of a title layer is refused. So `compose.py` and `compositor.js`
are untouched, `vector.py` and `stage-vector.js` gained the same optional text fields together ("Vector shapes"), and **all
animation is shape keys** interpolated by the code that already interpolates every key (`timing.track` / `track`), so the browser
cannot disagree about timing. Every line stands on a `baseline` at `BASELINE` = 0.35 em below the middle of its line box (where capitals look centered).
Wrapping, line widths and the block height are measured once, in Python, with Pillow at 8× size (a
hinted face rounds advances to whole pixels) and stored as explicit lines; the browser never wraps. What can differ between the
exported frame and the picture in the browser is the anti-aliasing of the letters themselves, never their text, place, size, font
or opacity (`tests/test_titles.py` BrowserTwinTest draws every title shape under node on a recording canvas and compares it with
`vector._ops`, shape by shape and frame by frame).

```
title = {template, text, style, start, end, in, in_frames, out, out_frames, side, motion, parts, info}
style = {font, weight, size, color, accent, outline, shadow, box, line_spacing, align, anchor, dx, dy, width, caps}
```
- **Fonts.** Only fonts that `fc-list` lists are used (upright, normal width, TrueType or CFF: the browser cannot open Type 1), because
  Pillow opens the face file and the browser asks for the family by name. A *look* (`sans`, `display`, `serif`, `elegant`, `comic`,
  `mono`) is an ordered wish list; the first installed family wins, then the default look, then DejaVu Sans / Liberation Sans, so a
  title always draws. `style.font` stores the installed family a look resolved to; `style.weight` is snapped to a weight the family has
  (a variable font counts as its named instances, loaded by fontconfig's index: the instance keeps every axis it has, an optical size
  included, which is the face the browser takes for that family and weight too; setting an optical size in the export alone made Inter
  6 % narrower than in the preview), so a bold is never faked. `GET /api/fonts` lists the looks and every installed English-capable family.
- **Units follow the frame.** `size` is a percentage of the shorter side of the frame (the main line's font size; a part's own `scale`
  multiplies it); outline, shadow and padding are in em (fractions of the line's font size); `dx`, `dy` and `width` are percentages of
  the frame's width and height. `outline` is none, thin (0.04 em), thick (0.09) or {color, width}; `shadow` none, soft
  (dx 0.03, dy 0.05, blur 0.10, 65 %), hard, glow or {dx, dy, blur, color, opacity}; `box` none, plate (a rounded rectangle around the
  block, with an optional accent bar), band (the full width of the frame at the block's height) or dim (the whole frame darkened).
- **Templates** (`GET /api/title-templates`): *opening title* (display look, caps, soft shadow, fade; title and subtitle lines), *title card*
  (serif, fade), *lower third* (bottom left on a plate with an accent bar, slides in from the left; name and role), *caption* (bottom
  center, outline and shadow, fades in 0.2 s; its length follows the words, 15 characters a second, 1.5–7 s), *chapter card* (elegant, a
  darkened picture, a small accent label over the heading) and *end credits* (a roll). A part (one line of the text) takes its look from
  the template's role for that line: scale, weight, accent or main color, caps and the gap before it (in main sizes).
- **Safe area.** Placement is relative to the title-safe area, inset `TITLE_SAFE` = 10 % on each side (the dashed line of the Safe areas
  overlay): `anchor` (tl tc tr ml mc mr bl bc br) makes the block's outer box (the text plus a plate's padding) touch that corner or
  edge, then `dx`, `dy` move it. Text wraps at `width` percent of the frame width (80 by default, inside the safe area).
- **Animation presets** (`start`/`end` are shot frames; `n_in`, `n_out` the frames of the in and out, fitted inside the title):
  *fade* — opacity keys `0 → base` over `[start, start + n_in]` and `base → 0` over `[end − n_out, end]`, smooth-stepped;
  *slide* — the same, plus `x` (left, right) or `y` (top, bottom) from `v ∓ d` to `v` (ease out) and back at the end (ease in), with
  `d` = 0.10 W or 0.12 H; backing bands and the dim fade only; *type* — keyed `reveal`: with `rate` = all characters / `n_in`, line i
  starts at `before_i / rate` and reaches its length at `(before_i + len_i) / rate` (one steady speed, line after line; a plate fades in
  first); *roll* — a credits roll: with `bh` the block's height, every line's middle is at `y = H + rel − v·(f − start)`,
  `v = (H + bh) / (end − start)` pixels a frame, a constant speed, so the block's top is on the frame's bottom edge at `start` and its
  bottom on the top edge at `end`; a line fades over the outer 12 % of the frame height and is a shape only while within 0.75 of its
  font size of the picture, so a long roll draws a few dozen lines a frame; *crawl* — one line (the parts joined by •) on a band,
  `x = W − (W + bw)·(f − start)/(end − start)`. A comfortable roll runs `ROLL_SPEED` = 0.10 frame heights a second: that is the length
  `credits_generate` gives its shot; a roll that cannot run that slowly in its shot, or that is too fast, comes back with `info.warning`.
- **End credits** are text: `# Heading` lines, blank lines for gaps, every other line an entry (`titles.parse`). `Studio.credits_text`
  makes them from the project: the person (`settings.credits_name` and `credits_roles`, only the person can change them), the characters
  cast in its shots (a composite counts as its base character; `asset.voice.name` adds "— voiced by …"), `project.music`, the sound the
  studio made (a cue in `shot.audio` with an approved take: music gets a line under *Music*), and "Made with Animator" (Codex image
  generation, Claude direction, and ElevenLabs when voices, music or other sound exist). The list stays editable;
  `generate_credits` refuses to replace a shot's credits unless told to. Without a chosen shot they get a new final shot with no
  background, as long as the roll needs.
- **In the interface** the Shot tab's *Titles* section previews what is typed on the picture at the playhead before it is saved
  (`POST /api/titles/preview` returns the shapes; nothing is stored), adds it (`POST /api/shots/{id}/titles`) and edits titles in the shot
  (`PATCH …/titles/{layer}`); a title's bar on the timeline shows when it is on screen and is dragged to retime it (its ends and its
  middle); "Ask the director" sends the request in words. The person's edits carry the usual reason (HTTP 428, api.js).
  `web/frame-test.html?shot=<id>&f=<frame>&w=960` draws one frame with the browser compositor and nothing else, for comparing a
  headless screenshot with `compose.render_frame` (an exported credits frame and its browser twin differ by 0.8 of 255 on average,
  at the edges of the letters). Pillow's basic text layout does not shape complex scripts (Arabic, Indic) and has no GPOS kerning;
  a Pillow built with raqm (`dev-python/pillow` USE `raqm`) shapes the scripts, but kerning and ligatures stay off in both renderers.

## Registration (drift correction)
The image model drifts in size and placement between drawings even with a pose guide. When a cel
drawing arrives, the studio conforms it to the mannequin it was drawn from (frozen with the job as
`register = {target, mask, visible}`; `imaging.register` / `register_best`). The unregistered pixels
are kept as `result.raw_blob`; layers can turn this off with `register: false`.
- **Silhouettes** are measured on the alpha mask after a morphological opening of width
  `max(9, 1.5 % of the canvas)` px (`imaging.solid`), on both the drawing and the rig, so cables,
  strands and streaks do not count as the figure.
- **Scale** `s = register_k × rig height / drawing height`. Corrections over 35 % are trusted only when
  the scaled drawing then overlaps the rig squarely (overlap ratio ≥ 0.6, 0.4 ≤ s ≤ 2.5).
- **Position**: the shift that maximizes the overlap of the scaled drawing with the rig mask (FFT
  cross-correlation at ¼ resolution, `_best_shift`); vertically, while the rig touches the floor
  (`target.grounded`: its lowest point within 8 cm of y = 0) the lowest points are aligned instead, so
  feet stay planted. Without a mask, the feet (center of the lowest 12 %) are aligned.
- **Visible part**: when layout blocks hide part of the rig, a second candidate is the rig as the
  pose guide shows it with blocks in front. The candidate with the best `IoU − 0.5·|ln s|` wins (a whole
  drawn figure is not fitted to a smaller visible part, nor the reverse).
- **Cut-off rigs** (the rig runs off the canvas top or bottom, so its height cannot be measured): if the
  drawing is cut at the same edge, the scale about that edge (so the cut stays on it) and the sideways
  shift with the best IoU are searched over `s ∈ [0.55, 1.8]` (`_edge_fit`, accepted at IoU ≥ 0.25);
  otherwise (cut at both ends, or the drawing ends inside the canvas) scale and 2-D shift are searched
  freely (`_free_fit`, IoU ≥ 0.3, not at the ends of the range). Failing both, the drawing is left as
  drawn and the reason is reported.
- **Canvas growth**: where the moved drawing would leave its canvas, the canvas grows (`info.pad`) and
  the drawing's window (`placement`) grows with it, instead of clipping.
- **Re-registration** (`reregister`): conforms every approved drawing of a layer again from its raw
  image; `refit` first re-frames each one on a fresh window around where the rig is now (after
  re-staging), and remembers that window (`drawing.fit`) for later passes.
- A mouth or eyes cel is not registered to a silhouette (`register: false`): its drawing is cut from the head drawing, in that drawing's pixels
  and with its placement ("Split cels and face layers").

## Mannequin look (shared by `guide.py` and `web/js/rig3d.js`)
The mannequin is drawn with **octahedral ("diamond") bones** so the shape itself shows direction and depth, plus the head
ellipsoid with its face disc and nose cone.
- A bone runs from its parent joint P to its joint C (every entry of `rig.JOINTS` with a parent and radius > 0).
  `L = |C − P|`, `d = (C − P)/L`. The square cross-section sits **closer to the parent**: center `S = P + 0.22·L·d`.
  Half-width `w = min(r, 0.35·L + r·(1 − 1/g))` with `r = radius·h·build·g` the bone radius in meters (as in
  `rig.bones`) and `g` the bone's girth ("Character proportions"; 1 for the human, and the extra term only for g > 1),
  so a thick reshaped body stays thick in the interface too.
- Square axes: `a` = the parent joint's world x axis (`R_parent·[1,0,0]`) made perpendicular to `d` and normalized
  (if that degenerates, use `R_parent·[0,0,1]`); `b = d × a`. Corners `Q0..Q3 = S + w·a, S + w·b, S − w·a, S − w·b`.
  Because `a` follows the parent's rotation, the square also shows twist.
- Eight triangles: `(P, Qi, Qi+1)` and `(C, Qi+1, Qi)` for i = 0..3.
- Color per vertex: side color (center `#8a8f98`, character-left `#3b7bd9`, character-right `#d9483b`) × face light ×
  depth factor. Face light = `0.55 + 0.45·max(0, n·l)` with `n` the face normal and `l` the unit vector toward a light
  above-left of the camera, `l = normalize(−fwd + 0.6·up − 0.35·right)`. Depth factor per vertex
  `k = 1.18 − 0.5·clamp((z − z_min)/max(z_max − z_min, 0.6 m), 0, 1)` where z is camera depth and z_min/z_max span the
  figure being drawn: near parts brighter, far parts darker, so a limb reaching at the lens shades from bright to dark
  along its length.
- The face: the disc and two eyes, a nose cone, and a **mouth** below the nose (`guide_mesh._mouth_mask`, `rig3d.js` MOUTH): a short
  dark line while nobody speaks, and while a line is spoken the lip-sync shape of the frame (`lipsync.SHAPES`: a pressed line for
  `closed`, a small oval, a wide oval, a round O, a slit with a row of teeth for `teeth`, a wide flat slit for `ee`). The shapes
  are sizes in units of the head's radius with the resting line's center 0.47 below the middle of the disc; the browser draws them
  on its face disc (a circle of the head's mean radius, as it draws the disc itself), so they have the guide image's proportions
  and place on a round head, and on a head that is not round they are not stretched with it as the guide image's are.
  `tests/test_sound_ui.py` compares the sizes of all seven with `guide_mesh._mouth_mask`. A head turned away, and the onion-skin
  figures, have no mouth. During one of the member's blinks (`cast.blinks`) each eye is a short dark bar, as wide as the open eye and
  0.017 of the head's radius half-high (`guide_mesh.Figure(eyes="blink")`; the browser's `drawMannequins` opts `eyes`, a bar along the
  face's horizontal), so the pose guide of an eyes drawing shows what is to be drawn.
- Thin darker edges (≈ 0.55 × the face color) outline each facet. Occluded parts (other bones, layout blocks) are hidden
  (the guide uses a depth buffer; the browser sorts faces far to near).
- Joint markers in the interface are drawn on top; the image sent to the model has no markers or text.
- This is the *grey* mannequin. The animatic can also show the scene in colour and light, with round limbs and painted faces ("Lit look"); the pose guide the
  image model is given is always the grey one.

## Lit look: colour, light and mood judged in 3D (`lit.py`, `lit_geom.py`, `lit_render.py`; browser `web/js/lit-*.js`, `compositor-lit.js`)
The 3D animatic can be drawn in colour, lit by the shot's lights, so the colour script is judged on the staged scene before anything is drawn.
Without a look, colours or lights the animatic is the grey guide of "Mannequin look" and "Pose guide image" exactly as it always was.

**Data** (the format a production writes into its scene files, `bible/06-formats.md` "Look: colour and light in the 3D"; `lit.py` checks and reads it)
- `look` on a shot or a scene: `{sky: ["#top", "#horizon"], fog: {color, near, far}, bloom: 0..1}` (each key optional; `fog.color` is the horizon's
  unless given; `near` 4 and `far` 60 m unless given; fog needs `far` > `near`). A shot of a scene has its scene's look: edit it from any shot,
  the scene is what changes. `shot_update` / `PATCH /api/shots/{id}` and `PATCH /api/scenes/{id}` take it **merged by key** (a key given replaces
  that whole key; `null` takes a key off, `look: null` the whole look).
- A **cut** may have a `look` and `lights` of its own for its range (spotlights, flashes): `scene_cuts` /
  `PUT /api/scenes/{id}/cuts` takes `[{camera_id, start, end, look?, lights?}]`. The cut's look goes over the scene's by key (`null`
  takes that key off for this cut), its lights *stand in for* the scene's (keys in scene frames). A cut that leaves them out keeps those of the cut
  that had its camera and first frame; `null` takes them off. `scenes.resolve` hands the shot of the cut the merged result; `split` writes what
  a shot of such a cut is edited to to the cut, and to the scene when the cut has none of its own. The Cuts row of the timeline
  (`scene-cams.js`) carries them along when it moves, splits or joins cuts.
- A **block** (`shot.objects[i]`, also one that moves) has `color: "#rrggbb"`, `emissive: 0..1` (it glows: unlit, at full colour, and it blooms) and
  `opacity: 0..1` (glass: blended over what is behind it). `object_add` / `object_update` (`POST`/`PATCH /api/shots/{id}/objects`) take them;
  `null` is the default (`#9aa0a6`, 0, 1). Block colours alone never make an animatic lit.
- A **cast member** has `palette: {skin, hair, body, accent}`, merged by key (`null` puts a key back to its default). Head and hands are `skin`,
  torso and limbs `body`, the hair cap on the head `hair`, `accent` the neck (the scarf area) and the shoes; with no accent the neck is skin and the
  shoes are the body colour darkened. Markers (`cast.markers`, a prosthetic) keep their own colour. Without a palette the body and hair
  colours go round with the member's place in the cast (`lit.BODY_CYCLE`, `HAIR_CYCLE`), so two unpainted characters are told apart.
- `shot.lights` is the light rig of `lights.py` (`key`, `fill`, `rim`, `practical`, `ambient`; colour, intensity, `dir` toward the light or
  `pos`, linear `keys`), now also lighting the whole scene. A practical light reaches `radius` m (default 3·√intensity). At most 8 lights are used
  (`lit.MAX_LIGHTS`). A shot **without lights** is lit by a default rig from the camera's side (`lit.default_lights`): a warm key from the
  upper left, a cool fill from the right (tinted by the sky), a rim from behind and above in the colour of the horizon; and with no ambient
  light the shadows take a colour mixed from the sky.
- **Lit or plain** (`lit.is_lit`): the call's flag `look` = `lit` | `plain` | `auto` (`GET /api/shots/{id}/frame.png?look=`, the `look` of
  `POST .../export`) over the studio setting `animatic_look` (`auto` | `lit` | `plain`, the Settings dialog), and `auto` means **lit when the shot
  has a look or lights**. Only the animatic's stand-ins are lit; Final mode never has them. The rig overlay stays grey. The lit look is part of what
  the person approves in the previs (`previs.parts`: the `lights` digest also covers `look` and the palettes, and keeps its old value for a shot
  with none of them; a palette is not part of `poses`; the shot of a cut with a look or lights of its own is approved with those).

**Shading** (`lit_render.py`; the numbers are repeated in `lit-shade.js` `C` and `lit-data.js`, and `lit-gl.js` writes `C` into its shaders)
- Lighting is done in a **linear space that squares the stored colours** (gamma 2) and the picture is square-rooted again, so lights mix as light does.
- Per surface point with normal N, view vector V, albedo A: the irradiance starts at the ambient colour × `expo`, where
  `expo = 1 / max(1, max channel of (ambient + every key and fill))` keeps the sum from burning out. Every **key** adds
  `colour·intensity·expo` where `smoothstep(KEY_EDGE, N·L)` (a hard terminator, ±0.02), every **fill** the same with the wider `FILL_EDGE`
  (it wraps past the terminator), every **practical** `colour·intensity·smoothstep(KEY_EDGE, N·L) / (1 + d²/radius²)` with L the direction to its position.
  That is the cel look: two tones per light, nothing in between. `rgb = A·irradiance + specular`.
- **Rim** lights add `(A·0.6 + 0.4)·colour·m` with `m = smoothstep(RIM_FRES, 1 − N·V)·smoothstep(RIM_FACE, N·L)`: a crisp band along the edge that turns
  from the eye toward the light, on characters and round blocks only (and visible on any colour). Key and practical lights give a hard **highlight disc**
  where N·H passes `SPEC_EDGE`, scaled by the material (hair 0.75, accent 0.6, skin 0.24, shoes 0.3, round blocks 0.28, flat blocks none).
  Characters also take a little of the horizon's light on their edges (`SKY_RIM`) and are outlined by a dark line just inside their silhouette
  (`OUTLINE`, one pixel per 540 of picture height), so they stand out of any background.
- **Emissive**: `rgb = mix(lit, A, emissive)`, so a sign at 1 is its colour in any light.
- **Fog**: `mix(rgb, fog.color, smoothstep(near, far, distance from the eye))` for everything, the floor and the lowest part of the sky included.
  Without fog the far floor still hazes into the horizon colour (`1 − exp(−d/HAZE)`).
- **Sky**: a gradient from the horizon colour to the top colour over the first 0.7 of the sine of the elevation (`SKY_LIFT`), smoothstepped. It is unlit.
- **Floor** (a camera above y = 0 sees one): a plane in the tinted ground colour (`lit.DEFAULT_GROUND` mixed with the horizon), lit like a surface, with a soft
  **sheen** under every key and practical light (a wet street: `FLOOR_SPEC`, `FLOOR_SPEC_EDGE`), a faint 1 m grid (`GRID_ALPHA`, fading over `GRID_FADE` m, filtered
  over `GRID_SOFT` pixels) and a dark pool under each character (`CONTACT`, radius 0.3·height/1.7 m).
- **Glass** (opacity < 1) is blended over the picture far to near, after everything opaque, hiding nothing; it is shaded like any block.
- **Bloom**: what is brighter than `BLOOM_FROM` (linear) and what is emissive glows: that part of the picture is reduced to a quarter of the size, blurred
  (three box passes at two radii, 0.017 and 0.06 of the reduced height, weighted 0.55 / 0.45), brought back bilinearly and added, × bloom × `BLOOM_GAIN`.
- Geometry (`lit_geom.py`): the guide mannequin's body with a normal for every vertex (round limbs), eight-sided prisms, a sphere-mesh head whose face
  (two eyes, a mouth with the lip-sync shape of the frame, a blink bar) and hair are painted per pixel from the vertex's sphere direction, hands as a
  palm, a block of fingers and a thumb. A block is a box, a 40-sided cylinder or an ellipsoid. A held block is drawn with its holder's stand-in; a block with
  a 3D model (`asset.model`) is drawn as its box, the models being a guide-image feature.

**Pipeline** (`render(shot, f, size, cast_ids, scene, window, camera, mouths, eyes)`, RGBA)
- Opaque blocks are painted far to near as polygons into an id picture at twice the resolution by Pillow (a topological order, since a comparison sort
  loses a lamp behind a wall; blocks that cut through each other are resolved by a z-buffer where they meet). Characters are triangle meshes rasterized into a
  z-buffer at the same resolution (an entry per pixel: a pixel whose four samples agree is shaded once, an edge pixel per sample). The floor and the sky are
  worked out at half the resolution and brought up bilinearly; glass, the outline and the bloom follow. Arrays are worked on in chunks that stay in the cache,
  and what does not depend on the rest runs on threads (numpy and Pillow let go of the interpreter lock in their loops): the floor and the sky and the characters'
  z-buffer while the blocks are painted, the characters' shading while the blocks are shaded. The picture is the same on one thread and on several
  (`lit_render.THREADS`, tested); on a machine with free cores the threads take about a fifth off the time.
- `scene=False` draws the characters alone on transparency (blocks in front of them hide them, what they hold is drawn): the stand-in over a painted background.
- **In a composite** (`compose.lit_plan`, `_layout_image`, `_stand_in`; the browser's `compositor-lit.js` `litPlan` and `compositor.js`): the cast members
  whose cel layer shows a mannequin (no drawing is exposed for them, or the held one is stale) are *standing*. When every cast member in view is standing, none of their
  layers is moved, faded, blended, given effects or a parallax of its own, and a background layer without a picture carries them with no layer having
  a painted one, the layout stand-in is **one lit picture of the whole scene with the characters in it** (`unified`: fog, glow, pools and glass then work across
  them) and their layers add nothing; otherwise the layout is lit without characters and each standing character is a lit RGBA layer of its own
  (moved and faded like any layer). In the browser a character's layer in the unified case still has its hit box (it can be clicked and moved).
- **Speed**: a lit 1280×720 frame of 6 mannequins and 60 blocks (a back wall, a lamp, a glass pane, 56 boxes; fog, glow, a rim and a practical light) takes
  **0.42 s at best and 0.50 s as a rule on the laptop this was built on** (a Ryzen 7 5825U, 8 cores at 2 GHz, best and median of 10 runs while the studio, a browser and other
  builds kept about 8 of its 16 threads busy; it reaches 0.65 s when the machine is saturated, and on one thread the best is 0.58 s and the median 0.67). With 2 mannequins and
  the same blocks it takes 0.36 s, with none 0.29 s: a mannequin costs about 30 to 40 ms (mesh 7, z-buffer 15, shading 13, the rest in what it adds to the pixels), the floor
  and sky 80, the blocks 150, the glow 45.
  `tests/test_lit.py` asserts the frame (below 0.6 s when the machine is quiet, 1 s when it is busy) and prints the time either way. A frame in the browser takes about
  30 ms at that size on the software GL of a headless Firefox, and a few milliseconds on a GPU.

**In the browser** (the same picture, by WebGL2)
- `lit-gl.js` draws a frame on the GPU: one full-screen pass for the sky and the floor (it writes their depth), the opaque meshes (blocks, characters; per-pixel
  material rows in a texture) into a 4× multisampled RGBA16F target with a second output (character coverage, emissive amount), the glass blended over it, a
  resolve, the outline from the coverage, the bloom (source, two blurs, composite) and the square root to the canvas. It needs WebGL2 with
  `EXT_color_buffer_float`. A picture is at most 2.4 million pixels and 4096 on a side (a bigger one is drawn smaller and stretched), the dark pools under characters are
  drawn for the first 12 of them, and a shot's first 8 lights are used. `lit-cpu.js` is the same arithmetic in plain loops, at twice the resolution per sample; it is what runs without WebGL (at about 60 000
  pixels, a bit over half a second, never while playing) and what `tests/test_lit.py` compares Python with. `lit-geom.js`, `lit-shade.js` and `lit-data.js` follow
  `lit_geom.py`, `lit_render.py` and `lit.py` step for step (the figures' triangles agree with Python's to 1e-9).
- `lit-view.js` keeps the pictures (a signature of the view, look, lights, blocks and characters at the frame: a hover or a selection draws nothing again), and the
  person's choice **Lit / Plain**, remembered in `localStorage` (`animator.look`: `auto`, `lit` or `plain`). Clicking the one the studio would choose anyway puts it
  back to `auto`, so a shot given a look later follows it. The choice is the same in both views; the Composite's buttons are next to Animatic / Final (and
  dimmed in Final), the Rig & staging view's next to Guides, and the studio setting is the default under them (`#lit=plain` in the address is a hook for screenshots).
- **Composite**: with `opts.lit` the compositor draws the layout stand-in and the mannequin stand-ins lit as above; chips on the picture say "lit layout
  stand-in" and "lit mannequin stand-in", and the top right says `ANIMATIC · LIT`. Playing, a picture is drawn at the draft size like a camera-mapped plate.
- **Rig & staging**: the scene is the lit picture of the view being looked through (the shot camera's, or the editor's, lit from the shot camera's side), under the
  overlays; the floor tone, grid, shadows, blocks and mannequins are walked through on a canvas nothing shows of, to know where they are for picking. The selected
  character's halo is the ring outside its silhouette; ghosts, paths, cones and tags are as before.
- Measured by hand in headless Firefox (software GL) against `lit_render.py` on the night scene of the tests: mean difference 0.9 of 255 over 640×360
  (the share of pixels more than 16 levels off 1.3 %, more than 40 levels 0.3 %); the characters alone at 641×363 0.4 (alpha along their edges differs by sample pattern);
  the Composite's whole path (`web/frame-test.html?lit=1`, the layout and the characters in one picture) against `compose.render_frame(look="lit")` on a street of 50 blocks
  at 960×540: 0.7. The edges differ because the GPU's multisampling and the CPU's 2×2 samples are laid out differently; colors, light, fog, glow and glass agree.
  Drawing and reading it back takes about 30 ms a frame at that size in software GL.

**Tests**: `tests/test_lit.py`: the data and its checks, the studio and tool routes, cut overrides, the previs digest, each ingredient of the picture (colours, lights,
emissive, fog, bloom, sky, glass, outline, mouth and blink, held blocks) changing the pixels it should and not the others, the unchanged default (a shot with no
look or lights is the grey guide, pixel for pixel; the setting and the flag), the speed, and under node the data, the characters' triangles, the lit plan, the choice of Lit
or Plain and the cut edits against their Python twins, and the whole picture of `lit-cpu.js` against `lit_render.py` (mean difference under 2.5 of 255).

## Stale drawings in the animatic (`compose._stale`, `compositor-plate.js` isStale)
In animatic mode a cel drawing held from frame d is not shown at frame f when it no longer stands for the rig: with J the
head, wrists, elbows, knees and ankles projected at d (carried to f by `carry_matrix` when the layer carries) and at f,
error = max |J_d − J_f| / (vertical span of J_f); above `STALE_POSE` = 0.12 the moving mannequin stands in instead.
Final renders always show the drawings. (A *held* drawing the rig has moved away from is "stale"; a drawing made for its own frame
from something that has since changed is "outdated", below. The two are different cells on the timeline.)

## Outdated drawings (`outdated.py`, `studio_outdated.py`, `web/js/outdated.js`)
An approved drawing was made from things that can change afterwards: the pose and body of its character and the camera at its
frame, the two drawings an in-between was drawn between, and the model sheet views the image model was given. When one of them
changes the drawing is not wrong, but it was made for something that is no longer so. The studio says so and offers to redraw it;
it never redraws on its own, and the person can leave a drawing as it is.
- **What a drawing is made from** is `frozen.made_from`, written by `Studio.freeze` for a `key` or `inbetween` job (`outdated.made_from`)
  and copied to the drawing by `approve`: `pose`, `body` and `camera` (short hashes of the character's evaluated pose at the drawing's
  frame, of its body and markers, and of the staging camera there; numbers are rounded to 4 decimals as the previs fingerprint
  rounds them and a joint at rest is a joint nobody mentioned, so saving the same keys again changes nothing), `ends` (an in-between's
  two drawings: id, frame, blob, the job that approved each, key or in-between), `views` (the character's reference views the model
  was given: library item, view, blob; a view the `MAX_IMAGES` cap left out is not named), `asset` (the library item that played the
  character), `frame` and `v` (the record's version). The record is kept on the drawing (and so not sent with `GET
  /api/shots/{id}/drawings`). **A drawing approved before this existed has none and is never flagged**, nor is one whose job was frozen
  before; a record that does not say something is not compared on it.
- **When a drawing is outdated** (`Studio.outdated(shot_id)`: `{layer_id: {frame: {drawing, job, origin, level, why, reasons, text}}}`):
  `pose` ("The pose at frame 34 changed after this was drawn."), `body`, `camera`, `endpoint` (a drawing it was drawn between was
  redrawn, replaced or cleared: "Drawn from Hana's key at 34 before that key was redrawn."; what is compared is the job that approved
  the end drawing, so one registered to the rig again, which keeps its job, is still the same drawing) and `design` (an approved view it
  was given was replaced: "The approved front view of Hana was replaced after this was drawn."; or the member was recast as another
  library item). A drawing can have several reasons and all are told. It is right again, and the mark goes, when the cause is undone
  (the pose put back, the same picture approved again: the hashes and blobs match) or when it is redrawn. Not covered: the 2D camera
  move, layout blocks, lights and sound; a change to those that matters is asked for with a redraw or a note.
- **Computed on read, cheaply.** Nothing is stored about the answer. The signatures of a shot's poses, bodies and cameras and what each
  frame of a cel layer shows (drawn, held, stale, empty: the stale check projects the rig twice per frame, about 3 ms) are kept under
  `(shot, Store.rev(shot), scene, Store.rev(scene))`, revisions read before the documents as the previs summary does (`_shot_key`,
  `_kept`), and a library item's approved views under the item's revision. A shot with no drawing that has a record costs one query.
  `frame_states` uses the same kept classification, so a long shot's timeline no longer works its stale frames out on every refresh
  (0.7 s a layer for 240 frames, once per edit now).
- **What shows.** `frame_states` (`GET /api/shots/{id}/frames`) gives the frame of an outdated drawing the state `outdated` (a pending
  job for the frame still shows its own state) and each layer an `outdated` map `{frame: {why, text, redrawing}}`;
  `GET /api/shots/{id}/outdated` says it in full; `shot_qa` (`Studio.qa_report`) adds `outdated` to each cast layer: `{count, frames,
  reasons: [{why, text, frames, job_ids}]}`, the job ids being what `job_redraw` takes. The timeline: a violet cell with a green foot in
  the frame strip, a violet dot on the drawing's cell, the reason on hover, **a line above the transport** ("3 drawings are out of date:
  the pose changed (2) and the camera changed (1)", *Show*, *Redraw outdated drawings*), the same action in the selected layer's toolbar
  and menu and, for a range of selected frames, a *Redraw outdated (N)* button beside *Note on frames*. The Review card of a redraw says
  why it was drawn again.
- **Redrawing** (`POST /api/shots/{id}/redraw-outdated {layer_id?, frames?}`, `Studio.redraw_outdated`) asks for a new attempt of each
  outdated drawing through `Studio.redraw`, the existing path: the reasons are the job's note ("The pose at frame 34 changed after this
  was drawn. Draw it again for the pose guide and references as they are now."; it reaches the image model as the correction of the last
  attempt), the job is a second attempt of the one that drew it (`previous`, `request.flag = "outdated"`), review applies as to any
  drawing of its class, and the previs gate holds it like any other (`held` says how many wait). A drawing already being redrawn is left
  alone. Keys are asked for first, and **an in-between is drawn from the new version of a drawing it is drawn between**: its `deps` entry
  for that drawing carries `after: <the redraw's job>` and the engine does not freeze it until that job is decided (`deps_state`;
  `_waiting_on` and the Review tab say what it waits for; a second try of the redraw takes over what waited for the first,
  `_follow_redraw`). When the redraw of a key is approved, the in-betweens that were drawn from the old one become outdated in their turn
  (`endpoint`) unless they were redrawn in the same batch. The person's request is recorded as an action for the director.
- **Interface and director.** The director sees the same list in `shot_qa`; it is told to say which drawings an edit left behind and to
  redraw (`job_redraw`, the reason as the note, keys before the in-betweens drawn from them) only when the person wants the drawings to
  follow the change. No tool was added.

## Throughput (`studio_metrics.py`, `web/js/progress.js`)
How fast does the studio turn requests for drawings into accepted animation? `Studio.metrics(project_id=None, since=None)` answers from the
jobs' own histories (`events`, `review.ts`, `created`) and from what the shots show now; `GET /api/metrics?project=…&hours=24` (or
`&since=<epoch>`; neither: the whole history) returns it, the interface's **Progress** tab (right-hand panel, beside Review) shows it, and
`studio_overview` carries a one-line `throughput` (the last 24 hours, worked out at most every 5 s).
- **Counted**: the drawings of characters (`key` and `inbetween` jobs). Reference sheets, backgrounds, set pieces and sound have their own
  cost and their own review. A job is in the window by when things happened to it: *asked* when it was made (a second try is asked for too),
  *approved* or *rejected* when it was decided.
- **Numbers**: `drawings.asked / approved / rejected` (and per class, `by_class`); `redraws`: the asked jobs that were a second try (`previous`,
  which `redraw` and a rejection with a new attempt set; `attempt` also rises when a failed job is retried, which is not a second try of a
  picture) and `redone_for_changes`: those made because what the drawing was made from changed (`request.flag = "outdated"`: not a failure, so
  `redraws_per_approved` = redraws ÷ approved leaves them out); `first_pass`: of the first attempts decided in the window, the share
  approved (`rate`, with `decided` and `approved`); `time.machine_s`: the median of *ready for review − the last start before it* (the
  image worker's time on a drawing, `n` samples); `time.review_wait_s`: the median of *decided − ready for review* (automatic approvals wait
  for nobody and are left out); `waiting`: drawings in review now and how long the oldest has waited.
- **Accepted screen-seconds** (`screen`): the frames of every cel layer of every shot (of the project) that approved drawings cover now:
  the layer's own drawing for a frame ("drawn", outdated ones included: they are approved), or an earlier drawing the rig still fits
  ("held"); a held drawing the rig has moved away from ("stale") does not count, so one key does not accept the rest of the shot. Over the
  shot's frame rate. A frame counts once for each character on it (two characters for one second are two). `per_hour` is what the drawings
  approved in the window cover (`in_window_seconds`), over the hours of the window (`hours`: the window, or since the first job when it is the
  whole history, at least a minute). The frames come from the same kept classification as the timeline.
- **Kept** under `Store.changes(collection)` of jobs, drawings, shots and scenes (a write to any document of the collection changes it) and the
  half minute; the jobs are read with `Store.rows`, which takes the named fields and the `updated` column's window without parsing the
  prompts and image lists a job carries. `line` is the sentence: "Last 24 hours: 12 drawings approved of 18 asked for, 83% right the first
  time, 2 rejected. 4.3 s of animation accepted in all, 0.9 s for each hour of the window. Typically a drawing takes 70 s to draw and waits 14
  min for review."
- **The Progress tab** has seven cards in plain words, each with its number and a line on what it means: *Drawings accepted*, *Right the
  first time*, *Extra tries per drawing*, *Time to draw one*, *Wait for a decision*, *Animation accepted*, *Accepted per hour*; when a
  number is poor (`POOR` in `progress.js`: at least 6 asked and under half accepted; at least 5 decided and under 60 % first time; more
  than one redraw per drawing; a drawing taking over 4 min; waiting over 15 min; under 0.5 s an hour) the card is marked and the line adds
  what to do (improve the model sheet, check the pose in Rig & staging, add image workers, open Review or let a director approve in-betweens,
  use cheaper motion). A line on top says what is waiting for review and for how long. The window is the day, the week or all time, for the
  open project or every project.
The review of a run of drawn frames, which reads their pixels, is "Sequence review" below.

## Sequence review: a run of frames judged from the drawn pixels (`sequence.py`, `web/js/sequence*.js`)
`shot_qa` (`qa.py`) compares the mannequin's poses and the drawings' bounding boxes; it never reads a drawing's pixels. An outside review
found that a stable red rectangle and an identical one that alternates red and blue reported the same: zero pops, zero error. The sequence
review reads the pixels of the drawings a cel layer actually shows over a range of frames and judges them together, against each other and
against the rig. **Numbers cannot certify good acting, appeal or timing**: a flag is a place to look, an empty list means only that these
checks found nothing, and the person (or the director, looking at the sheet) decides.
- **What it reads.** For each frame of the range, the drawing shown is the one `compose.render_frame` shows (`timing.exposure`: the latest
  approved drawing, cycles re-exposing others), placed in frame space exactly as the compositor places it: `compose.layer_rgba` runs the
  compositor's own placement (`compose._place`, now shared with `render_frame`) for the one layer, with carry, layer transform, camera move
  and shake, on a working canvas where the figure is about 220 px tall (scale 0.25-0.75 of the frame). `compose.frame_matrix` is the same
  placement for a point (shot-frame pixels to composition pixels, carry aside), so the rig is measured in the same space: its silhouette
  is its bones drawn as capsules and the head as an ellipse (`rig.bones`, radii by focal length over depth), its soles are
  `rig.sole_corners`. A drawing's silhouette is its alpha above one half with thin features opened away (`imaging.solid`, width 1.2 % of
  the figure, at least 3 px).
- **A figure the frame cuts off, or that something stands in front of** is the normal case of a close shot (a counter, a pot, the edge of
  the picture), and is judged by what shows of it. The part of the working canvas the layer is seen in is the picture less the layers
  above it that hide it as the compositor stacks them (`occluding_layers`: pictures of their own, in the normal blend, at full strength:
  cut-outs, holdouts, other characters; not glows, shadows or vector shapes); the drawing and its guide are cut by it the same way
  (`_Review.look`), so a part nobody sees counts for neither. A layer is measured this way when the figure touches the edge or a
  holdout covers part of it in any frame of the run, whole otherwise. Then: *size* is the square root of the areas in view (drawn over
  guide), *place* the offset of their centroids, over the height of the guide in view; a pop is the change of those between the two rows
  at a cut beyond the guide's own, plus the change of the outline (the overlap of the two drawn silhouettes lined up by their centroids,
  both cut by what shows in both frames, against the guide's); the limits for a change of size are looser here, 8 % between two
  drawings (`POP_SIZE_CUT`), 12 % off the run's median and 15 % across it (`SCALE_OFF_CUT`, `SCALE_TREND_CUT`), as the area in view
  is a rougher measure than a height (a raised arm moves it by a few per cent); *pose* is the overlap of the guide laid on the drawing at the size and place that
  fit best, in the part in view (`_fit`: a cross-correlation over scales, so what fits is searched, not assumed). A drawing that
  overlaps its guide by less than a quarter as it stands is not measured for size and place (`LIE_MIN`: the pose check says it is off),
  and less than 5 % of the guide in view is too little to compare at all (`SEEN_MIN`).
- **What a check could not look at is said.** Every check that cannot run, on some frames or all of them, leaves an entry in the answer's
  `unchecked` ([{check (pop, size, pose, feet), reason, frames [first, last], count, layer_id, layer, cast}]) and in its `summary`
  ("Nothing flagged in frames 0–5, though not everything could be checked: pose: Bob is out of the picture, or hidden by what stands in
  front"; with flags, "Not checked, and why: ..."): the figure is out of the picture or hidden, only a few per cent of it is in view,
  fewer than three drawings to tell a typical one by, no foot planted on the floor (or out of view). The dialog and the director's
  words carry the same sentence.
- **Silhouette continuity (a pop).** At every change of drawing: the drawn silhouette's centroid and bottom move, its height changes, and
  its outline overlaps the last one's, each *beyond what the rig's silhouette does between the same two frames*. Limits: centroid or bottom
  5 % of the figure's height (the bound `shot_qa`'s `jump_bound` has always used), height 5 %, and 20 % of overlap lost (IoU measured with the
  two outlines lined up by their centroids, so a shift is not counted twice: a thin figure's IoU falls to 0.6 with a shift of 2 % of its
  height). The drawing that is the odd one is the one that strays most from what the run does (its place against the rig and its height over
  the rig's, against the run's medians), so a glitch between two good drawings is named once, not as two pops. A held drawing that has
  wandered off the rig and jumps back when the next is drawn is said so, and the answer is a new drawing in the hold, not a redraw of the
  good one.
- **Palette flicker.** The figure's dominant colours per distinct drawing: nearly opaque pixels only, dark line art left out (a dark pixel
  that is not part of a fill three pixels wide), in CIE Lab, grouped by a cheap leader clustering (within delta E 10 is one colour; colours
  under 1.5 % dropped), with their weight and mean height on the figure (head and hair, upper body, legs and feet, for the words).
  Between consecutive distinct drawings it is a flicker when a colour has no colour of the other drawing within 20 delta E, in each
  direction, and covers 4 % or more (one colour *swapped* for another: a jacket that turns blue); or when the weighted mean distance from
  each colour to the nearest of the other is at least 12 (a whole figure visibly another shade), or at least 5 and at least 4 times the
  run's median change (floored at 1.2), so a step that is small in itself but sudden in a steady run counts. The drawing the others are
  judged by is the one nearest the approved front sheet, else the one most like all the rest; the drawings that depart from it, and the
  stretch they run for (an alternation, one glitch, a change that stays), are named. No ML models: delta E 2.3 is a just noticeable
  difference, so 12 over a whole figure is plainly another colour.
- **Design drift.** The same palette of the approved front sheet (the cast member's asset; an opaque sheet has its border colour keyed out).
  A drawing colour covering 6 % or more with no sheet colour within 26 delta E is off-model (more tolerant than flicker: the sheet and the
  scene are lit differently); a sheet colour covering 25 % or more that is gone from the drawing is said too. Without an approved front sheet
  the check is skipped.
- **Contact slips.** A foot is *planted* where all four corners of `rig.sole_corners` are within 1 cm of the floor under it (the sole is flat
  on it) and its centre moves less than 1.5 cm a frame, for three frames or more (a heel strike and a toe-off are not counted: the rig itself
  rolls then). The floor under a foot (`sequence.floor_under`) is the top of the highest layout block under the middle of its sole that the
  sole is on or above (within 5 cm: a roof, a stage, a step; a block someone holds is no floor), or the level the character's soles come
  down to within 12 frames either side of it (a floor with no block for it: a rooftop painted only in the plate, the street), whichever is
  higher; so a character on a roof 300 m up is planted on the roof, and one who steps up onto a block is planted on its top. For each planted frame the lowest drawn pixels in a window around the foot (the mean x of the lowest rows, and the bottom edge) are
  compared with the sole polygon's, projected through the same camera, in the same window, and the *difference* is followed from the first
  drawing made for that planting (a drawing held and carried from another frame is not evidence of where the foot was), so camera motion is
  the rig's projection and a drawn shoe's own shape cancels. The slip is the largest drift in frame pixels, flagged from 3 % of the figure's
  height (about 5 cm of a 1.7 m figure; two good drawings of one planted foot differ by under 1 % once registered). A slip on a held frame
  (a carry dragging the foot along while the body moves) is answered with a new drawing there; when both feet slide together it is one flag.
- **Scale drift.** Each drawing's drawn height over the mannequin's projected height, against the run's median: 8 % off, or a log-linear
  trend of 10 % over the run (registration, `imaging.register`, holds the ratio within about 3 %, so these are what it skipped). A size pop
  and a size fault on the same drawing are one flag.
- **Pose.** Each drawing's outline against the guide's, at the frame the drawing was made for: the drawn outline is brought to the height
  of the rig's and lined up with it by their centroids (the size and the place have their own checks and are not counted twice), and the
  overlap (IoU) is compared with the run's median over its drawings. A drawing whose overlap is 10 points (`POSE_IOU`) or more below the
  median is a pose that does not follow the guide (an arm that stayed down where the guide raised it). Calibration on the synthetic drawings:
  correct drawings of a walk, a stand and a wave (flat colours with an outline) are within 0.07 of their median; the wrong poses tried (a
  wave, a T pose, hands on hips, a crouch, a point) are 0.10 to 0.45 below it, the subtlest, a point, only just over the limit. Real
  drawings will vary more (hair, clothes, a style that does not follow the mannequin's capsules), so the reference is the run's own median
  and the flag is advisory; it needs three drawings at their own frames with the figure inside the frame. A drawing flagged as off the guide
  explains the change of shape (and a small change of size) it makes next to its neighbours, which is not said again.
- **Holds.** A drawing held over frames while the rig moves on from the pose it was made for is flagged (`hold`, from the rig alone, so
  a figure the frame cuts off is as measurable as any): for each held frame, `qa.pose_error` of the drawing's frame against that frame
  (the rig's joints at the drawing's frame, carried to the frame as the compositor carries it, against the joints there, over the
  figure's height: shot_qa's own function, taken over the joints that are in the picture and not hidden at that frame, `pose_gap`: the same
  number where the whole figure shows, and a shin that swings below the picture, which shot_qa counts, is no slideshow and is said
  in `unchecked` instead), flagged from `HOLD_POSE` = 0.06, shot_qa's default `pose_bound`, over the frames from the first
  one past it to the end of the hold; `compose._stale` (the animatic's own test) names the frame from which the animatic stops showing
  the drawing. Severity is how far the rig moved: the worst error over 0.06, and at least medium once the animatic gives the drawing
  up. The answer says it plainly ("frames 1–24 hold the drawing of frame 0 while Hana's pose moves on: by frame 24 the rig is 0.31 of
  the figure's height from it ...; at frame 25 it jumps to the next drawing. Draw in-betweens between 0 and 25") and is `inbetween` (the
  studio's `plan_inbetweens` between the two drawings) when a drawing follows, else `draw` (the next key). A pop at the cut that ends a
  hold, and a foot slid by the hold's carry, are the same cause and are not said again. A figure that stands still is not a hold, however
  long: "held" is a fault only while the rig moves away.
- **Frames with no drawing** are flagged too (medium at least, high from twelve frames).
- **A flag** is `{id, kind (silhouette, palette, contact, scale, design, pose, hold, missing), label, severity (high, medium, low: its score, the measure
  over its limit, is at least 2.6, 1.6, 1), score, layer_id, layer, cast, frames [first, last], frame (where to look), text (a plain
  sentence: "The colour of Bob's legs and feet is blue instead of orange from frame 7 to 9"), action {do: redraw | draw | inbetween,
  frame (the drawing's own frame), between ([a, b]: the two drawings an `inbetween` goes between), also (the other drawings with the same fault), layer_id, job_id (the job whose approval made it, when there is
  one), pending ({job_id, status} of a newer attempt at that drawing still waiting, queued, running or in review), under_review (the
  drawing is a candidate, see below: reject it with the note, regenerating), note (what to tell the image worker, in plain words)}, numbers}`. A redraw goes through `job_redraw` of that job, else `draw_key` with the note as its direction;
  the review never changes a drawing.
- **The answer** (`sequence.review(store, shot, layer_id, start, end)`, at most 240 frames; every character layer when none is named):
  `{start, end, frames, layers: [{id, name, cast, carry, sheet (there was a front sheet), window (the part of the frame to show), checked
  (what the checks had to look at), rows [{f, shown, held, cycle, blob, candidate (the job, when the row shows a candidate), box (the
  figure in frame pixels)}], drawings {frame: {id, blob, job_id, placement, candidate, overlap (with the guide), candidates [{kind
  earlier|redraw|approved, label, blob, job_id, placement, note}]}}, unchecked}], flags, counts, summary, limits, thresholds, candidates,
  unchecked}`. A drawing's candidates are its earlier approved versions
  (`drawing.history`) and the redraws waiting for review (jobs in `review` for that drawing), with the window each was drawn for. Answers
  are kept (six, under a digest of the shot, its drawings with their windows, front sheets, waiting redraws and the candidates' pictures and
  the windows they will have: a placement fixed while a drawing is in review is judged again), so the interface's and the director's
  requests share one run.
- **Pictures.** `sequence.cell` is one frame of the layers over the shot's backgrounds (or a plain ground), cut to the figure's window, with
  the mannequins over it when asked (`render_frame`'s rig overlay), or with a candidate in place of a drawing; `sequence.sheet` is the contact
  sheet: the frames side by side in order (at most 48), each numbered ("f12", and "d9" when it shows the drawing of frame 9, held), flagged
  frames outlined in the colour of their worst flag and tagged with its kind. Neither changes anything. Every tile of a sheet is the
  same crop of the picture, so a pop is a pop on the page: the run's `window` (per layer, merged over layers) is the union of the
  boxes of the guide's figure and of every drawing shown over the range (drawn ones that stick out of the guide included), with some air,
  and the whole picture when that is most of it (four fifths each way); a tile that differs from its neighbour differs because the
  picture does (a camera that pushes in shows it), never because it was cut another way.
- **A drawing under review is a frame of its shot** (`candidate_jobs`, `context`, `strip`). A *candidate* is a key, in-between or edit job (a part
  of a drawing changed, its colours matched, a part taken from another frame: "Reviewing in the shot") in `review` with a picture; of
  several for one frame the newest is the one that shows, as in the compositor's own `candidates`. `review`, `sheet` and `cell` take candidates and show each at its frame as if it were approved, in place of the
  drawing there, held over its exposure like any drawing (to the next drawing, or through a cycle). `sequence.drawings_of` is the one place
  that choice is made and it leaves the answer where the compositor reads it (`compose._drawings`' cache entry), so the compositor is not
  touched and nothing is written: the drawing keeps its approved pixels until the job is approved. The review judges a candidate like any
  drawing (its flags have `action.under_review` and the job as `job_id`: the answer is `job_reject` with the note and `regenerate`, not a
  redraw of itself), the sheet outlines it in blue and tags it *under review* (thick in its own frame, thin where it is held), and the
  approved drawing it would replace is the first of the drawing's candidates (kind `approved`) for the A/B.
- **Context** (`context(store, shot, job_id)`) is what the director reads before approving one: the drawing with three frames either side,
  as the layer exposes them (when the next drawing is further off, the last frame before it and its first frame too, so the cut is seen),
  placed in the composite. The checks look at up to three drawings either side of it, within 24 frames, so there is a typical drawing to
  compare it with. The other drawings of its layer waiting for review count as its neighbours (a batch drawn at once is judged among its own
  drawings, not as "fewer than three"): they stand in their frames as if approved, are listed in `waiting` ([{frame, job_id}], and in the
  summary), and the strip outlines them thin in grey, tagged *waiting*; a fault of one of them is named as also waiting for review, to be
  rejected with the note. `neighbours=False` (route: `neighbours=approved`) judges it among approved drawings only. The answer is `{job_id,
  frame, frames, shown, before, after, checks, flags, gaps, fits, summary, limits, overlap, overlap_median, neighbours, waiting}`; `checks`
  has an entry for each question, *pop*, *colour*, *slip*, *size* and *pose* (does the outline follow the guide
  at its frame), with a status and a sentence: `flag` (a fault; the drawing to fix is named when it is a neighbour's), `ok`, `unchecked`
  (it could not be checked: no other drawing next to it, no planted foot, fewer than three drawings around it) or `note` (not a fault of
  this drawing: a drawing held for long has wandered from the guide, which wants drawings between, `gaps`: flags whose answer is to draw,
  not to redraw). `fits` means nothing is flagged. `strip` is its picture, 1600 px wide: two rows of the same frames, as drawn and with the
  guide's mannequins over them (the motion it is meant to make), the drawing under review outlined in blue, flagged frames in the colour
  of their flag. Judge a drawing against its neighbours and the guide's motion; approve only when it fits in sequence.
- **Routes** (all read-only): `GET /api/shots/{id}/sequence?layer&start&end` (the answer), `GET .../sequence.png?layer&start&end&overlay=1&backdrop=plain&w`
  (the sheet), `GET .../sequence/frame.png?layer&f&w&win=x,y,w,h&overlay=1&backdrop=plain&use=<blob>&at=<drawing frame>` (one frame; `use` only
  takes the drawing's own pictures: an earlier version, or a redraw waiting); each takes `candidates=<job id>,<job id>` (or `all`).
  `GET /api/jobs/{id}/context?around&neighbours` (1-6 frames either side, default 3; `neighbours=approved` leaves the drawings waiting for
  review out) and `.../context.png?w&neighbours` are the context and its strip. The MCP tool
  `review_sequence` (at most 48 frames) returns the sheet as image content and the flags in words, each with the `job_redraw`, `job_reject`
  (a candidate) or `draw_key` that answers it; `job_get` of a key, in-between or edit in review returns the job as before, then the strip as image
  content and the checks in words (any other job is only the job).
- **In the interface** (`web/js/sequence.js`, arithmetic in `sequence-math.js`, tested by `tests/test_sequence_ui.py`): the dialog *Sequence
  review* opens from the timeline's selected frames (**Review**, beside *Note on frames*; a layer's right-click menu has *Review a sequence
  around frame N*) and from the Review tab (**Review a sequence** in its head, **In sequence** on a drawing's card). It has the player (the
  frames as the sheet draws them, play and loop at a quarter, a half or full speed, step, a slider, the switches *Guide over the drawing* and
  *Plain ground*), the strip of every frame (flagged ones outlined by severity, held ones in italics, the one on screen marked), the flags (a
  sentence; its frames as a button that jumps there; **Note on these frames**, the timeline's range note started with the flag's words and an
  intent that fits it; **Redraw frame N with this note**, which shows the note to change, then sends it to `job_redraw` or the key-drawing
  route, the old drawing staying until the new one is approved) and, for the drawing on screen, its candidates: click one to see it in place
  of the drawing in the player and the strip, click the picture or press B to flip A/B, and open a waiting redraw in Review. **In sequence** on a drawing waiting for review
  opens it with `candidates` (its job): that drawing stands in its frame as if approved, outlined in the strip and tagged *under review*,
  judged among its neighbours and the guide as the director's `job_get` judges it, and a flag on it offers **Reject it, redraw frame N with
  this note** (`reject` with `regenerate`) instead of a redraw of itself; it falls back to the drawings as they are when the job is
  approved or rejected meanwhile. The studio's own playhead follows the review. A review takes at most 96 frames here; a longer selection is cut around its primary frame.
- **What was measured.** These limits were set with synthetic drawings (renders of the mannequin itself, put in the store as approved
  drawings; flat colours, an outline and random placement jitter added): a clean 24-frame walk gives no flags up to a jitter of 0.9 % of the
  figure's height, and low ones from 1.3 %. They have not been measured on real image-model drawings yet: expect to move them once a library
  of approved runs exists, and read `thresholds` in the answer for the values in use. The first real shot it was tried on (a close shot of
  an old woman at a counter, frames 0-47, a drawing held 25 frames and then another with a different size, pose and place) was rebuilt
  locally from the shot's own rig, camera and blocks and the layer's pictures over a plain ground: the figure runs off the bottom of the
  picture and a counter hides her lower body, so the checks that need the whole figure ran on none of the frames and the answer was
  "nothing flagged". By what shows, the cut at frame 25 is the one outline change of the run that stands out (the two drawings overlap by
  74 %, once lined up, where the guide's outline overlaps by 99 %; the other changes from one drawing to the next are 87-91 %), and the
  rig stands still until frame 22 (shot_qa's pose error is 0.003 at frame 24), so it is not a hold.

## Depth sort (`compose.plate_order`, `web/js/compositor-plate.js` plateOrder)
With `shot.depth_sort`, the cast's cel layers and the set pieces' cut-out layers (image layers with `object_id`) are
re-stacked on every frame, farthest first, in the slots those layers occupy (other layers keep their places). A cel's
depth is its pelvis's camera depth minus 0.25 m (its head, eyes and mouth cels right after its body, in that order); a set piece's is the camera depth of
its block's nearest corner. Use it when the camera turns around set pieces or characters pass in front of and behind them.

## Split cels and face layers (`rig.py` face_*, `faces.py`, `studio_edit.py` `_freeze_face` / `finish_part`, `regions.py`, `compose.face_stand`, `web/js/faces.js`)
A cast member's cel layer can be split into cels the way animators do (`part_layer`; in the interface the layer's *Body, head, eyes and
mouth* section). `layer.part` is `body` (the member's own layer, now without the head), `head` (head, hair, face and neck, right above it)
and, over the head, the two **face parts**: `eyes` (with the brows) and `mouth`. They stack body < head < eyes < mouth (`rig.PART_ORDER`; the
depth sort breaks its ties the same way, `depth_order` keeps one character's cels together, and a face layer, unlike the others of a cast
member, can be deleted: `delete_layer` takes its drawings with it). A talking or emoting shot then holds one body drawing and one head
drawing and changes only mouth and eyes drawings on top, as limited animation flaps a mouth and blinks, instead of redrawing the whole
character every few frames: *the body and head hold; only the mouth and eyes are redrawn.* Face parts also work over a whole-figure layer
(no head split).
- **A face part is a region edit of the base drawing it sits on.** The base is the character's head layer, else its whole-figure layer
  (`faces.base_layer`); the drawing a part is cut from, H, is the approved drawing of the base that shows at the part's frame (`faces.head_of`:
  the layer's hold and cycle). The model is not asked to draw a mouth or eyes and have them found a place: the image model draws a head with its
  features at other heights than the mannequin's (anime proportions put the eyes well below it), so a drawing placed by the mannequin's face
  lands beside the drawing's own features (four eyes, a second mouth). The part is instead H's own pixels inside a **mask** that the studio
  makes from the rig, redrawn by the model, with nothing else kept: the same edit as "Reviewing in the shot" makes of a marked part, reusing
  `regions.py`. The part's drawing is a picture as large as H's, **in H's picture coordinates**, transparent but under the feathered mask,
  and its placement is H's. So it is glued to H by construction: wherever H is shown, the part is shown as H is.
- **The part's record** is a drawing record like any other (`frame`, `blob`, `placement`: H's) and also carries `face` `{part, key, label, frame,
  on, cut}` (what it shows, the frame `on` of H it is cut from, and `cut`: it is H's own pixels and goes by H's placement; a drawing made before
  parts were cut from the head drawing has no `cut`, is a patch on a canvas of its own and is not shown, and the timeline's strip says it is not in line: clear the layer's drawings and plan it again), `made_for` (the
  frame it was made for: its own frame unless it is a reuse), `made_from` (H, as an in-between records the drawings it is drawn between: when H is
  drawn again the part is in `outdated` and `redraw_outdated` asks for it again) and, when it shares a picture, `reuse_of`. The layer is made
  with `register: false` and `step` 2.
- **What a part shows** (`faces.state`): the mouth, the lip-sync shape of the frame (`audio.mouth_at`; `rest` while nobody speaks); the eyes,
  `open` or `blink`; each with the pose's expression when it is not neutral. Its `key` (`wide`, `blink|smiling`) is what two frames share
  when one drawing serves both. A layer on a cadence asks at its slots (`faces.slot`: on twos, 7 shows what 6 shows).

### The mask, the crop and where a part is shown (`rig.face_view`, `regions.region_mask`, `compose.face_stand`; browser: `rig3d.js` `faceAt`, `compositor-plate.js` `faceStand`)
**The mask** is the part's region of the face at *H's own frame* (the frame the head drawing was made for, whatever the rig does now), laid
on H through H's placement (`regions.region_mask`: a frame pixel (X, Y) is the picture pixel ((X - x) iw / w, (Y - y) ih / h) for the placement
[x, y, w, h]). `rig.FACE_SPEC` gives each region as a box [x0, y0, x1, y1] in the unit-sphere coordinates the mannequin's face is drawn in (x across,
y up, the face out along z; the mannequin's eyes are at (±0.33, 0.14), its resting mouth line 0.48 wide at y = -0.47, its nose tip near y = -0.15 and
its chin near y = -0.8); the outline's points lie on the head ellipsoid, `head.pos + R (c + (rx x, ry y, rz z))` with
`z = sqrt(1 - x² - y²)`, and are projected by the staging camera at H's frame (`rig.face_view`'s `region`, in frame pixels). The regions are
generous on purpose, because a generated face puts its features at slightly different heights than the mannequin's (measured on Mara's real
drawing: her eyes 0.25 of the head's half height lower than the mannequin's, her nose 0.2 and her mouth 0.04 lower, her chin higher):
- **Eyes:** one band, [-0.65, -0.40, 0.65, 0.40]: from above the brows to below the lower lids, across both eyes and a little beyond.
- **Mouth:** the ellipse inscribed in [-0.36, -0.72, 0.36, -0.28]: from under the nose to above the chin, 1.5 times as wide as the mannequin's
  resting mouth.
A head turned from the camera turns the region with it (it lies on the surface of the head). **It also reaches toward the head's center
line** (`rig.FACE_FLAT` = 1: all the way): the image model draws a turned face less turned than the mannequin's (measured on Mara's real
drawings, made for a turn of 15°: her mouth 24 and 62 pixels from the head's center line where the mannequin's is 66), and a region laid on the
mannequin's face alone cut the end of one mouth and the far eye of another. On a turned head the region is the hull of the outline on the
mannequin's face and the same moved to the face that looks at the lens (`rig._toward_center_line`: along the head's own horizontal axis as the
screen sees it, from the projected middle of the region to the projected center of the head); a head that faces the lens has no move, and its
region is the outline as it is. A synthetic head drawing whose mouth is 20 pixels below the mannequin's, or whose eyes are as low as a real
drawing's, or whose face looks at the lens on a head the rig turns 15°, is covered whole (`tests/test_face_layers.py` `FaceMaskTest`).

**The crop** is `regions.crop_window` of the mask's box, as for an edit: the box with `MARGIN` of its larger side round it, shaped like the
nearest of `framing.CANVASES`, at least `MIN_CROP` of H's larger side. **The result**: the model's answer is scaled to the crop, aligned to H's crop
(`regions.align`: a small whole-pixel shift judged on the unmarked pixels round the mask) and only the pixels inside the feathered mask are kept,
their alpha the feather's weight times the answer's alpha (`regions.cutout`, `Studio.finish_part`). The feather's sigma is `regions.FACE_FEATHER` =
1.6 % of the crop's larger side (at most 12 pixels): the mask is generous, its features are well inside it, so its edge can be soft enough that a shade
a little off does not end in a line. That is the part's picture, in H's coordinates;
laid over H it gives what an edit of H would give, and **everything farther than the feather reaches (`regions.radius`) from the mask is H's own
bytes**. The picture as the model drew it is kept as `result.edit.raw_blob`.

**Where a part is shown.** A part is shown on H only: the one it was cut from (`face.on`). With
```
h(x)      the frame of the base drawing shown at x (the layer's hold and cycle: `timing.exposure` over its drawings with pixels)
C(h -> x) the transform that drawing gets at x: `carry_matrix` when the base layer carries (and h != x), else the identity
```
the part drawn at frame f with `face.on == h(f)` is placed at H's own window, whatever its own `placement` says now (so a head drawing the
person moved or resized takes its parts with it), and
```
final = T(shake) · M_cam · M_layer · C(h(f) -> f) · (the picture placed at H's window)
```
(`compose.face_stand`; the same chain, whatever a base layer does, in the browser). Where the base layer shows another drawing, a part cut from
another is **not shown**, however alike the two drawings are: the head drawing's own face shows until the parts for it are drawn, and planning
asks for them. It is also hidden while the face points away from the lens in H (`seen` of H's frame under `FACE_SEEN` = 0.2: the face points about
78° or more away), where nothing is asked for either, and, in the animatic, where a mannequin stands in for the head drawing (held too far
from the rig, `compose._stale`).
**It is cut to the base.** The part is multiplied by the alpha of the base drawing as it is shown at f, placed through the base layer's own
matrices (its carry, transform and camera): a part never paints outside the head's outline. `compose.render_frame` warps the base picture and
multiplies the part's premultiplied pixels by its alpha (`_clipped`); the browser paints the part on an offscreen canvas and keeps it only where
the base picture, painted on another, is (`destination-in`, `clipOf`). The layer's opacity does not enter. There is no cut when the base layer is
hidden. A flat drawing cannot follow a head *turning*: the head layer is drawn again when the head has turned more than `FACE_YAW` = 15° or
`FACE_PITCH` = 12° from the drawing it shows (`rig.face_turned`, `qa.needed_frames`), and the parts for that drawing are then asked for.
`tests/test_face_layers.py` runs `faceAt` and `faceStand` (the head drawing that shows, the carry, the layer the part is cut to) under node against
Python for random heads, bodies, cameras, base layers (carry, cycle, hidden), animatic or final, and frames to 1e-6, and runs the browser
compositor on a canvas that writes down what it is asked to draw against `compose.render_frame`'s trace (where each picture lands, which is where
the head drawing lands, and the cut).

### Which frames need a drawing (`qa.needed_frames`, `faces.needed`)
- **A mouth layer** needs a drawing at the first frame its face is seen, then at each slot where the key of what it shows changes from the
  drawing in force (another lip-sync shape, or a new expression) or where the head layer shows a drawing that is not the one the part in force
  was cut from (`faces.fits`: the same drawing; a part is for one head drawing). A new head drawing therefore asks for parts of its own, one for
  each shape and expression that is wanted on it (below), and the part starts on the very frame the head drawing starts to show, on the layer's
  cadence or not (`faces.starts_of`: on twos a part that began a frame after a head drawing at 33 would leave that drawing's own mouth showing for
  one frame). The head layer turning in the rig while it holds one drawing asks for nothing: the
  part stays on that drawing, and it is the head layer that asks for a new drawing there. Where the layer already has a drawing at the frame,
  nothing more is asked. **An eyes layer** the same, with `open` / `blink` for the shape: a blink is each frame of the member's `blinks` for
  `max(2, step)` frames (so a blink always lands on a slot); and at an expression change. The mannequin has no eyeballs, so the gaze is where
  the head faces: a glance is a head turn (`pose_look`), which the head layer draws as another head drawing. Frames a cycle re-exposes, a face
  turned away (as the head drawing shows it) and a figure off the frame are not asked for. Planning looks at the head layer's drawings that have
  pixels or are on their way; with none, the parts are planned for the one that is to come (`faces.head_of` is 0).
- **The head and whole-figure layers then hold when only the face changes.** An expression change is theirs only while the member has no eyes
  layer, a mouth shape only while it has no mouth layer (without face layers nothing changes: `tests/test_face_frames.py`). They are redrawn
  for the pose as ever, and where the head has turned past the limit above from the drawing shown. The body layer has no face. Such a drawing
  is told its face is elsewhere (`prompts.cel_drawing(layered=)`: eyes open and calm, the mouth a plain closed line, in every drawing; no
  expression sheet, no lip-sync shape).

### Reuse: a mouth shape is drawn once for a head drawing (`Studio._fill_face`, `_reuse_drawing`, `_sync_reuse`)
`fill_motion` on a mouth or eyes layer plans one frame at a time (`faces.needed(limit=1)`, because what is drawn on the way is what the next
frame can show). For each frame it looks for a drawing of the layer that can be shown there (`faces.reusable`): one that has pixels or is being
drawn, of the same key, **cut from the head drawing that is under the frame** (one with pixels first, then the nearer frame; a reuse gives its
source). Found: a drawing record at the frame shares its picture (`origin: "reuse"`, `reuse_of`, `made_for` and `face` copied, status the
source's): **no job**. Not found: a **key** job (a face layer has no in-betweens: the face snaps from one drawing to the next;
`plan_inbetweens` on one plans the frames between its `start` and `end` the same way). `_sync_reuse` gives a reuse the pixels, place and
progress of its source as it is approved, drawn again or fails, so a ten-second line costs a handful of mouths for a head that holds: one
picture per shape and expression for each head drawing. The answer lists `frames` (drawn), `jobs` and `reused` (frames that show a picture
made for another). Planning again asks for nothing more. `request_key` asks for one drawing at any frame; it refuses until the head (or
whole-figure) layer has a drawing or one on its way ("draw the head first"), waits for the one shown at that frame to be approved, and records it
as `face.on`. Clearing a drawing, or its layer, clears the reuses waiting for it.

### What a face job is given (`Studio._freeze_face`)
A mouth or eyes job is an edit of H in H's own pixels: nothing of the mannequin, because the drawing's own features are the truth. It is
given, in this order: the **edit crop** (H cut to the crop window, on the flat key colour, the picture the model returns the same canvas of
with only the white area changed; the `edit_crop` picture kind), the **mask** over the same crop (white is the only area to change; for reading
only), and the character's **mouth shapes sheet** (mouth) or **expressions sheet** (eyes, or a mouth under an expression), when it is approved
and the project's strategy gives detail sheets (`context.py`). The frozen job carries `edit {base: H's blob, placement, mask: the mask's blob in
H's pixels, window: the crop, canvas, sigma, image_size}`, `placement` (H's), `face` (with the `on` it is cut from) and `made_from` (H). The
prompt is `prompts.face_edit`: "Edit only inside the marked area: the mouth in the shape “wide” (wide open, jaw dropped …). Keep everything
else exactly as it is." (or "the eyes closed for a blink …", "the eyes and brows showing smiling", "the eyes and brows open, looking the way the
head faces"), then the local-edit rule (everything outside the white area stays exactly as in Image 1: the canvas, framing and position
identical, because the studio pastes back only what is inside), the character's design and the style. There is no silhouette registration (H's
pixels are the registration). On approval the drawing takes the job's `face` and `made_for`. `GET /api/jobs/{id}/inputs` explains every picture
and paragraph (`sees.py`: `edit_crop`, `edit_mask`, `mouths`, `expressions`), and the review shows the part on its head drawing in place
("Reviewing in the shot": a part is reviewed like any drawing).

### Blinks (`member.blinks`, `faces.blink_schedule`)
`cast_update blinks=[frames]` sets them (the shot's frames; a scene member's are scene frames, shifted with its keys), and `auto_blinks` schedules
natural ones: the first after 0.8 to 2.5 seconds (sooner in a very short shot, so a shot of any length has one), then one every 2 to 5 seconds
(random but fixed by the member's id, so asking twice gives the same) and one in the middle of every head turn of 25° or more within half a second. Asking again replaces the blinks of the shot's frames and keeps a scene's others. A blink shuts the
mannequin's eyes (in the animatic) and is the eyes layer's `blink` shape.

### In the interface (`web/js/faces.js`, `shotpanel*.js`, `timeline*.js`)
- **Layers palettes**: each cel of a split character is tagged BODY, HEAD, EYES or MOUTH (the Shot tab's list, with a hint under it in plain words, "The
  body and head hold; only the mouth and eyes are redrawn", and a trash button on a face layer; the composite's palette names the part).
- **Layer inspector, "Body, head, eyes and mouth"**: buttons that split off the head and add the eyes and mouth cels, the character's blinks as
  chips (go to, remove), *Natural blinks*, *Blink here* and *Clear*, each with a hint.
- **Timeline**: the row of a face cel is named by its part. Each hold is a bar that says what it shows ("wide", "blink", "open · smiling"; "↺" in front when it is
  a picture shown again, and on the cell), and the frame-state strip carries what each frame wants and shows: `GET /api/shots/{id}/frames` adds `want` and
  `shows` to a face layer, `[[frame, label]]` at each change, and `stale` marks a frame whose drawing shows another shape (or eyes) than the frame wants or
  was cut from another head drawing than the one under it now (decided at the layer's slot). The strip's tooltip says "Mouth wanted: round" and "Mouth shown: wide (the drawing from
  frame 10) — not the one wanted". Tooltips of cells and holds name the mouth or eyes; a reuse says "the picture drawn for frame 10, shown again here".
- **Planning**: on a face row the timeline's *Fill in-betweens* becomes *Plan the mouth* / *Plan the eyes* (the toolbar and the row's menu: `fill_motion`; its
  toast says how many drawings were asked for and how many more frames show one already drawn). `shot_qa` has an entry for each face layer
  (`faces.report`: `drawings`, `pictures` (distinct), `frames` with a face seen, `missing_frames`, `wrong_frames` and the first and last of each stretch of
  them, `hidden_frames`), and the legend explains the bars.
- **Composite**: `compositor.js` `faceSource` shows each face drawing on the head drawing it was cut from only (`faceStand`), at that drawing's window, carried as
  that drawing is, and cuts it to that drawing's outline (`clipOf`), hides it while the face points away, and never stands a mannequin in for a missing one (the
  cels under it do); the mannequin shuts its eyes at the member's blinks.

## Guide mannequin (`guide_mesh.py`, images sent to the image model)
The interface keeps the diamond bones above; the pose guides, layout figures and registration targets the image model
sees use the **body** mannequin, which reads as a figure in 3D at a glance:
- Every bone is a tapered 8-sided prism (`segment_mesh`) with an elliptical cross-section: lateral × front-to-back
  half-widths per part in `SEGMENTS` (units of h, lateral ones times build, each end times its girth, the torso's
  front-to-back also times `girth.depth`), from the parent's x axis. Feet lengthen with `proportions.foot`, hands scale
  with `proportions.hand` (thickness with the arm girth).
- Torso (abdomen, rib cage, upper chest) gray with a light **front panel** (`FRONT`) and a darker back facet; the hip
  segments form the pelvis with a light buckle on the front.
- Feet have a flat **sole** (dark) `rig.foot_sole` describes: level at rest, `depth` below the ankle (the rest pose
  stands on it with the root at 0), from `heel` behind the ankle to `tip` in front, a lighter toe cap; hands are flat
  paddles. `rig.lowest_point` measures the soles' corners and the other bones as flat-ended prisms, so planting puts
  the drawn soles on the floor.
- The head keeps its face disc, eyes and nose and gets dark **hair** over the back and crown, so facing reads from any
  angle; ear pucks on its sides unless `body.ears` is false.
- Joints are clamped to the human range (`rig.LIMITS`) before anything is drawn.

## Pose guide image (`guide.py`, `guide_mesh.py`)
Light neutral background (#f2f1ee); floor grid every 0.5 m (thin, light gray) to ±12 m with a
slightly darker horizon-facing fade; layout blocks (as they are at that frame) as flat-shaded light-gray solids with darker
edges. The mannequin follows "Guide mannequin" above, rasterized with a z-buffer
(per-pixel depth shading, facet edges from a face-id buffer so hidden edges never show), the head
ellipsoid ray-cast into the same buffer with a lighter face disc, eyes and a nose cone toward
`facing`. Onion ghosts (other frames) are drawn first at ~30 % opacity in desaturated tones. No
text in the pose guide itself (the labeled copy and the motion strip carry words, for reading only).

## What a drawing job is given (`Studio.freeze`, at most `MAX_IMAGES` = 16)
Since the 2026-10-22 review: the model sheet's views come in the order of how near each is to the angle the camera sees the
character from (`_views_for_angle`, the hero view always first); a deep in-between (a neighbour that is itself an in-between)
also gets the run's original approved keys as **anchors** for the design (`_anchor_keys`), with one sheet view fewer; and a
character's **detail sheets** (`model.DETAIL_SPECS`: expressions, mouth shapes, hands, asked for on their own and drawn from
the front view) come only when the frame needs one (`_detail_sheets`: an expression, a spoken line, a hand shape other than
relaxed). Drawing selection (`qa.needed_frames`) also asks for a drawing where the expression or the lip-sync mouth changes, unless
the face is split off onto cels of its own, which are drawn small and only where the face changes ("Split cels and face layers": a mouth or
eyes job is an edit of the head drawing it sits on, given a crop of it, the mask and the character's mouths or expressions sheet, and nothing of the body).
A key or an in-between also records what it is made from (`frozen.made_from`: the pose, body and camera at its frame, the
drawings it is drawn between and the model sheet views it is given), which is how a drawing is later found to be out of date
("Outdated drawings").

In this order, most important first, each with a label that says what it is for: the neighbouring drawings placed on
this canvas (an in-between's start and end; a key's nearest approved drawings before and after), the model sheet views,
the **pose guide**, the **motion strip** (`guide.render_motion_strip`: the mannequin at f-3 ... f+3 inside the shot,
one panel per frame on one shared window, this frame outlined, so the model sees where every limb comes from and goes),
each neighbour drawing with its own mannequin drawn over it, the labeled copy, the light study, the **turnaround**
(`guide.render_pose_turnaround`: the same pose three-quarter, side and from above, relative to the shot camera, in one
image), the backdrop, the design of what the character holds, the style sample and a split cel's other part. Extra viewpoints share one image so they cost no
attachment slot; whether more views help or crowd the model is to be measured on real frames (draw the same frames
with and without them and compare). Before 2026-10-22 the cap was 10 and the light study, side
view and backdrop were dropped from most in-betweens. A picture that does not fit under the cap is not attached; its
label is kept in `frozen.dropped` so it can be shown.

### Context strategies (`animator/context.py`, the project setting `context`)
Whether each of those extra pictures helps or crowds the model is measured, not assumed ("Quality reel"), so what a character's drawing
is given beyond its pose guide is named by a *strategy* that the project's `context` setting chooses (only the person sets it: `update_project`,
`create_project`; an agent is refused). `Studio.freeze` makes one test, `ctx.uses(input)`, at each optional input (and `ctx.views(...)` for how
many model-sheet views), for key, in-between and face drawings, and records the name in the job it freezes (`frozen["context"]`). Nothing else
changes: a project that names nothing is `full`, today's behaviour, bit for bit (`tests/test_reel.py FreezeCase` freezes the same job both
ways). The optional inputs are `detail_sheets`, `anchors`, `held_design`, `motion_strip`, `overlays` (each neighbour with its own mannequin),
`labeled`, `light_study`, `turnaround`, `backdrop` and `style`, and the number of model-sheet views. Never optional: the pose guide, the
drawings an in-between is drawn between (a key's nearest drawings, the endpoints), the hero view, and what a split cel joins or is laid on.

| strategy | gives |
|---|---|
| `full` (default) | everything above |
| `lean` | the hero view, the pose guide and the endpoints only |
| `no_motion_strip`, `no_turnaround`, `no_anchors`, `no_detail_sheets` | everything but that one input (without anchors a deep in-between gets all four sheet views again: the one fewer only made room for them) |
| `one_view` | everything, with the hero view as the only model-sheet view |

A mouth or eyes drawing follows the same table where it has the input (its mouth shapes and expressions sheet are the detail sheets); it is given
no model-sheet view, strip, mannequin or style sample, because the head drawing's own features are the truth. The crop of that drawing and the mask
its words name are not optional.

### Seeing it (`Studio.job_inputs`, `GET /api/jobs/{id}/inputs`, `animator/sees.py`, `web/js/model-sees.js`)
The route is read-only and answers for any job. A job that was queued returns its frozen prompt and images exactly as
stored (`preview: false`, `frozen_at`). A job that was not (waiting, or failed before it was frozen) returns a **preview**
(`preview: true`): `freeze` run on a copy, with no status change, nothing stored and no event (the blobs it renders are
content-addressed, so a repeated preview adds nothing). It may differ from what the job is finally given, because the engine
chooses at the moment the job becomes ready, and the answer says so (`note`). Dependencies that are not approved yet are
listed in plain words (`waiting_on`: what, its status, a sentence; the same test as `deps_state`), and the preview shows
what exists now, without the pictures that come from them; a preview that cannot be worked out (a layer or shot deleted
meanwhile) gives `error` instead of failing. Every picture has `n` (the number the prompt uses, "Image N: label"), `blob`,
`url`, `label` as stored, `width`, `height`, and what `sees.describe_image` makes of its label prefix: `kind`, `name`, a
one-line `why` and `reading_only` (the words tell the model not to draw it). `parts` cuts the prompt into its paragraphs
with plain titles (joined with a blank line they are the prompt again), `dropped` lists what the cap left out, `result` the
picture it drew and the model's own rewrite of the words, and `about` the heading ("frame 12 of Mara"). When `freeze` gets a
new kind of attachment or `prompts.py` a new paragraph, add a row to the tables in `sees.py`; `tests/test_sees.py` freezes
every kind of job and fails for a label or paragraph the tables do not recognise.

The panel opens from the timeline (the selected frame's job: toolbar button and right-click menu), from every Review
item and from reference-sheet views (`ctx.showModelSees(jobId)`; `#job=job_…` in the address opens it at start, and closing
it takes the job out of the address again). It shows the
numbered pictures as a grid (click to enlarge, Previous and Next walk through them), each with its plain name, why it is
given and the label as the prompt words it; the words below with every "Image N:" line tied to its picture by number (hover
or click either side); the result beside them; and a header in plain words ("Everything the image model was given to draw
frame 12 of Mara"). It refreshes itself when its job moves on, for instance from preview to fixed.

## Reviewing in the shot (`studio_edit.py`, `regions.py`, `server_review.py`, `web/js/stage-review.js`, `stage-region.js`, `stage-place.js`, `stage-live.js`, `review-model.js`, `live-model.js`)
The person is not an animator: the only way they can tell whether a frame is right is to see how it sits in the shot, from the timeline or the viewport, and then say
what is wrong. So a drawing waiting for review is shown *in the shot*, and what they say about it has somewhere to go: approve, edit only a part, redraw, move it, or
ask the director. The studio decides nothing new here: every button is an existing or new studio route, so the review policy and the person's role (`can_review`) are
exactly those of `approve`.

### Candidates in place
- A **candidate** is a drawing job (`key`, `inbetween` or `edit`) in `review` with a result. Its window is what `approve` would store (`compose.job_placement`: the
  registered result's window, else the one the job was frozen with, else the legacy whole-canvas window). `Studio.candidates(shot_id)`, `GET /api/shots/{id}/candidates`,
  lists them in frame order: `{job_id, type, mode, drawing_id, layer_id, frame, origin, blob, placement, title, who, attempt, review_class, since, base, note, feedback,
  by}`; `base` is the picture the candidate would replace (`{blob, placement, label}`: the approved drawing, or the picture an edit was made from), `null` for a first
  drawing.
- **`compose.render_frame(..., candidates=False)`**, `GET /api/shots/{id}/frame.png?candidates=1` and the MCP `render_frame`'s `candidates`: each cel layer is given its
  candidates as drawings at their frames (the newest job wins a frame), so exposure holds, `cycle` and carry treat them like approved drawings; each is outlined (where its
  pixels are, through the matrix that placed them) and marked IN REVIEW. `compose.export` and `export_project` never pass it: a finished render never holds an unapproved drawing.
- **In the browser** `review-model.js withCandidates(drawings, candidates, {show, before, moved})` hands the candidates to the compositor as drawings of their layers
  (`candidate` = the job id, which `compositor.js` copies to the layer's report entry), memoized so playback pays nothing: they show while playing, and in Animatic and Final
  alike (the *In review (n)* toggle in the toolbar, on by default, turns them off; with it off the picture is approved drawings only). `shownAt` says which candidate a frame
  shows (a held one too: *held from frame 30*). The outline is drawn from the report (`entry.M`, the window's box and the fractions of it the picture fills: a drawing is
  outlined where it draws, not where its canvas ends) in an SVG layer over the picture with an *In review* chip, and a chip is a button that picks that candidate.
- **Background plates** waiting for review (a `background` job in `review` with a picture; the newest of a layer) are candidates too: `Studio.candidates` lists them with
  `type: "background"`, no drawing, the job's frozen `placement` and `projection`, `who` = the layer's name and `base` = the layer's picture now. `render_frame(candidates=True)`
  (`compose.plate_candidates`, `with_plates`) and the browser (`review-model.js withPlates`, handed to the compositor as the shot it draws) put each on its layer exactly as
  `approve` would (its picture, window and projection), so a camera-mapped plate is re-projected through the staging camera at every frame, a holdout cut from that layer shows
  it, and the layout stand-in gives way as for any painted background; it is outlined (the picture's box through its matrix, cut to the frame, with the label inside the frame
  when the box reaches past its top) and marked IN REVIEW, and the browser's entry for the layer carries the job (`candidate`). The review bar offers Approve, Needs changes
  (paint it again or ask the director), Redraw, Reject, Compare (the layer's picture now) and What the model sees; part edits and moving are for drawings.
- **Mouth and eyes drawings** ("Face layers") wait in review like any drawing and are shown in place the same way, on the head drawing they are cut from: the candidate carries `face`
  and `made_for` (its job's, or the approved drawing's it is an edit of), so the compositor shows it on that head drawing only (`face.on`), where that drawing is, and cuts it to that
  drawing's outline (`_candidates`, `withCandidates`). An approved edit of one reaches the frames that show the same picture (`_sync_reuse`). "What the model sees" shows the crop, the
  marked area and the detail sheet.
- **A/B in place** (`before`): *Compare* swaps the candidate for what it would replace (its `base`, or nothing where it replaces nothing, i.e. what the layer showed there
  before) at the very same spot, chip and outline marked *Before*.
- **Live:** a `job.*` event of the shot (and `drawings.*`) refreshes the list at once (one small GET, 40 ms debounce), the timeline's frame strip flips to *In review* through
  the frame states, and the candidate appears in place if the playhead is on it (or held through it). Nothing moves the playhead unless *Follow along* is on.

### The review bar and "Needs changes"
A row of fixed height above the picture (it never changes the picture's size when it appears), `stage-review.js`. With a candidate on screen it says *In review*, who, key or
in-between, the frame, the attempt, who asked and the policy, what the person asked for (an edit's words) or said was wrong, and has **Approve (A)**, **Needs changes… (N)**,
**Redraw**, **Reject** (the Review tab's reject, with no words and no new attempt), **Edit a part (E)**, **Move or resize**, **Compare (C)**, **What the model sees**, and *◀ 2 of 5 ▶* (`[` `]`: the previous and next drawing waiting in this shot, in
frame order). Without one it says how many wait and has the same stepper. A, E, N, C, [ and ] work while the Composite tab shows and nobody is typing; the A of the Review tab
never also fires (the capture-phase handler stops it). The Review tab's cards have **See it in the shot** (`ctx.seeInShot`: the shot, the frame, the Composite tab, the
candidate picked and outlined for a moment), and a click on an *In review* cell of the timeline's frame strip does the same (`review-cell`).
- **Needs changes…** takes the person's words and one of four choices (`review-model.js NEEDS`): *Edit only a part* (the region tool opens with the words as its sentence),
  *Redraw it* (`POST /api/jobs/{id}/reject {note, regenerate: true}`: the words are the new attempt's correction), *Move or resize it* (the placement tool) or *Ask the
  director* (a `fix` note on that frame, with `job_id`, through the usual notes, and the request sent to the open director conversation, which decides). Whatever is chosen, the
  words are first kept on the job (`POST /api/jobs/{id}/feedback {text, action}`, `Studio.note_job`: `job.feedback = [{ts, by, text, action}]`, in `candidates` and in
  `job_get`); an edit also keeps its sentence on the job it was made from.

### Region edits (job type `edit`)
The image model gets text and attached pictures and returns one picture; there is no mask parameter, so the studio enforces "leave the rest alone" itself.
- **Asking** (`Studio.request_edit`, `redraw(job_id, note, region=…)`, `POST /api/jobs/{id}/redraw {note, region}`, the MCP `job_redraw` with `region`): the job is any drawing
  job in review (the edit starts from its result) or an approved one (from the drawing's current picture). `region` is `{x, y, w, h}` or a polygon `[[x, y], …]` (or
  `{points}`), in frame pixels, mapped through the drawing's window; or `{mask: <blob>}`, a picture in the drawing's own pixels (what the interface paints, uploaded with
  `POST /api/blobs`; its alpha, else its brightness). The mark is stored as a blob, thresholded, at least 16 pixels. The job is `type: "edit"`, `review_class` of the drawing's
  origin (`key` / `inbetween`), `priority` -1 (someone is waiting), `request {note, mode: "model", region, mask, base: {blob, placement, job_id, made_by, origin}}`; `base.blob` pins the
  exact picture when it is asked for. An edit job never touches its drawing's `status` or `job_id` (`_new_job` and `set_job` leave them alone), and `frame_states` shows the
  frame as *review* / *running* / … like any drawing job, `previs.GATED` does not hold it (the drawing exists already), the production focus does.
- **What it is given** (`freeze_edit`; `GET /api/jobs/{id}/inputs` shows it, `sees.py` knows every picture and paragraph): the crop window is `regions.crop_window`: the mark's
  box with `MARGIN` = 0.45 of its larger side around it, shaped like the nearest of `framing.CANVASES`, at least `MIN_CROP` = 0.22 of the drawing's larger side, slid inside the
  drawing where it fits (and reaching past its edge, transparent there, where it does not); the mark is always inside it. Pictures, in order: **1** `EDIT CROP` (the crop on the
  character's flat key colour, at the canvas' size), **2** `MASK of the edit` (white inside), **3** `WHOLE DRAWING with the area to change outlined` (key colour, the area faintly
  tinted and outlined in magenta, at most 1536 px), then the model-sheet views nearest the camera's angle (3), the detail sheets the frame needs (`_detail_sheets`) and the
  style sample; the words are `prompts.cel_edit`: the person's sentence, the shot's action and moment, the design, *change ONLY what the white area covers … everything else
  identical*, *match line weight and colours*, the canvas, the key-colour rule, the style, one image. `frozen.edit = {base, placement, mask, window, canvas, sigma, image_size}`.
- **What comes back** (`finish_edit`, called by `JobEngine._run` for `frozen.edit`; no registration, no `raw_blob`, so `reregister` leaves an edited drawing alone): the keyed picture
  is scaled to the crop (`LANCZOS`), **aligned** (`regions.align`: the unmarked pixels within `ring` = 0.6 of the mark's larger side around it, minus 2 px at the mark's edge, are
  the evidence; brightness over mid-gray and alpha of both pictures are compared for every whole-pixel shift within `reach` = 4 % of the crop by FFT cross-correlation, the way
  registration finds where a drawing sits, and a shift is taken only if it cuts the error to 85 % or less), and **composited** (`regions.composite`).
- **The paste** (`regions.weights`, `composite`): the mark's weights are its binary mask blurred by a truncated Gaussian of σ = `sigma_for(window)` (`FEATHER` = 0.006 of the crop's
  larger side, 1.5 to 6 px) cut at `radius(σ)` = ⌈3σ⌉ pixels: ≈1 inside, a soft edge across the mark's own edge, and *exactly 0* farther than that. Inside the band the result is
  `base·(1−w) + new·w` in premultiplied RGBA (so a part the model made transparent erases, and colour is never smeared with a transparent pixel's); everywhere else, and wherever
  the weight is 0, the result is **the base's own bytes** (`tests/test_review_in_place.py` MaskCompositingTest checks every pixel outside the band, for three feathers). `result =
  {blob (the whole drawing), placement (the base's), edit: {raw_blob, align: {dx, dy, error_before, error_after, reach}, band, window, sigma, base, mask}}`.
- **Approving** (`approve` → `_approve_edit`): the drawing gets the picture as a new version (`history` keeps the old blob, job and placement; `approved_job` and `job_id` are the
  edit's). It is refused, in words, if the drawing's picture is not the one the edit started from (something else was approved meanwhile: approving would undo it), unless the edit
  was made from a candidate still in review, which is then rejected as *Replaced by its edited version*. Rejecting leaves the drawing untouched. Redrawing an edit repeats it with new words.
  The review policy of the drawing's class decides who may approve it, `auto` approves it on arrival, exactly as for a key or an in-between. An edit does not change what the drawing was
  drawn for: the drawing keeps its `made_from` (one made from a candidate takes the candidate's), so "Outdated drawings" stays true to it; and when it is out of date, drawing it again
  is asked of the job that drew it before any edit (`Studio.drawn_by`, through `request.base.made_by`), never the edit repeated.

### Fixes that need no model (`Studio.fix_region`, `POST /api/jobs/{id}/fix {kind, region, from_frame?, note?}`)
Same mark, same paste, same review (the job is made in `review` with `worker: "studio"`, `frozen.note` saying no image model was used, and approved at once under `auto`).
- **`colors`**: `regions.palette` quantizes the solid, non-line-art pixels (luma ≥ 0.30) of the character's approved hero view into ≤ 14 colours (the rare ones dropped);
  `match_colors` finds ≤ 6 colours in the marked part's own non-line pixels, sends each to the nearest palette colour (redmean distance) and shifts every pixel of that cluster by
  the same amount, so edges and shading keep their shape; line art (dark pixels) is left alone. *The colours of that part already match the character sheet* if nothing moves.
- **`take`** (`from_frame`): the approved drawing of the same layer at that frame is placed on this drawing's canvas through the two windows (`framing.place_into`, so *by where both
  sit in the shot*), aligned by the same search (reach 6 %), and pasted under the mark.

### Placement fix (`Studio.set_placement`)
A drawing is placed by its window `[x, y, w, h]` of the shot frame. `POST /api/jobs/{id}/placement {placement}` stores one on a candidate's result (used by `approve`);
`POST /api/shots/{id}/drawings/{did}/placement` moves an approved drawing (its old `{blob, job, placement}` goes to `history`, and the person's edit needs a reason like every
other edit of a shot: `server.EDIT_SUFFIX`, 428 without `X-Animator-Why`; it is recorded as an action for the director). Both are refused unless the caller may approve that class
(the same `review_policy` test), and a scale beyond 20× either way is refused. The browser's tool (`stage-place.js`) draws a box on what the drawing draws with four corner
handles: drag inside to move (Shift: straight), a corner to resize (uniform, Shift: free, Alt: about the middle), arrow keys nudge (Shift: 10); the compositor is handed the
dragged window (`withCandidates` `moved`), so the preview goes through the layer's own transform, camera move and carry, and the pointer is taken into the window's space through
the inverse of the matrix the compositor drew the layer with. Enter keeps, Esc leaves it.

### The region tool in the browser (`stage-region.js`)
Opens on a candidate (*Edit a part*, `E`, or *Needs changes*) or, for an approved drawing, from the toolbar's **Fix a drawing ▾**, on the selected character's drawing at the
playhead: the view zooms to the drawing (and goes back when the tool closes), a panel docks at the side (drag its first line to move it). A **brush** (size slider, a circle shows its
size), an **eraser** and a **lasso** (Alt takes an area out) paint a mark on a canvas the size of the drawing's own picture, so it stays on the drawing when the view moves; Undo
(Ctrl+Z) and Clear. *Redraw this part* needs a sentence; *Match colours to the character sheet* and *Take it from [frame]* need none. The mark is uploaded (`POST /api/blobs`) and
named as `{mask}`; the result is a candidate in place, with A/B against the picture it edited.

### What is happening (`stage-live.js`, `live-model.js`)
A line over the picture, from the state the app keeps and the studio's events (`happening()`, pure): *Drawing Hana f34 and f36 (2 of 5 painters busy)* (`image_workers` + the
remote workers' counts), *3 more in line*, *2 drawings wait for earlier ones*, *the queue is paused*, *N wait for you to approve the animatic*, *1 drawing waits for you at f30*
(*for approval* when the class is left to the director), *1 drawing failed at f12* (for 15 minutes), and the director: its last `say` (two minutes) or *The director is working*.
Each part is a button to its frame or tab. A frame being drawn pulses (a dashed box on the layer's window through the layer's matrix, `run-quad`) when the playhead is on it,
labelled *Hana · Drawing… 1:12 · usually about 2:30* (the median of the last twelve finished drawings of that kind, two at least); a drawing in line or waiting gets the same box, still and
fainter, labelled *Next in line*, *In line · 2 drawings ahead* or *Waiting for earlier drawings* (`pendingMarks`). A change of the shot by the director
(`shot.updated` from an agent, not the plan or a cue) shows as a chip that fades after about seven seconds (*the director · Moved the camera key at frame 40*, a click goes to
the frame). **Follow along** (a toggle, off by default, remembered): on `job.review` / `job.approved` of a drawing of this shot the playhead goes to its frame, never while playing.
The views already refresh from `shot.updated` (120 ms debounce, `app.js`); nothing here asks the studio for anything but the candidates.

### Measured on the real image model
2026-10-23, a throwaway studio, one character drawn by Codex (a 1024 x 1536 cut-out), three edits of one of its hands: *make it a closed fist*, *a red leather glove, same pose* and
*spread the fingers wide* (a mark that cut across the palm). Each took 93 to 96 s, the model gave the crop back on exactly its own canvas (the alignment search found a shift of
0 px every time: it is a safeguard, which the offline fake exercises with a drift), the crops were 338 to 370 px (so σ = 2.0 to 2.2 px, band ±7 px) and every pixel outside the band was
the drawing's own. Looked at 7 to 8 times enlarged, nothing showed at the wrist, at the cuff or across the flat skin of the palm where the mark's edge ran: the lines carried on and the
colours matched, which is why the defaults were kept. What does show is a limit that is the point of the tool: new pixels can only appear inside the mark, so a finger that now reaches
past it is cut where the mark ends (with the soft fade). The panel says *leave room for the change*.

### Tests
`tests/test_review_in_place.py` (no model turn: the fake Codex answers an edit crop with the same picture drifted and the marked area painted red): candidates in `render_frame`
only with the flag, held, outlined, never in an export; background plates the same (placed and camera-mapped, re-projected as the camera turns, and in a
holdout cut from their layer), listed with the layer's picture as `base`, approved as shown; `candidates` with `base` and placement; the edit's frozen pictures and words, mask, crop, `sees` tables; rect, polygon and
painted regions and their refusals; the whole run (aligned, pasted, every byte outside the feather the drawing's own); approve (new version, history), reject (untouched), the stale
refusal, an edit of a candidate replacing it; policy refusals through `approve`, `reject` and the placement routes; `auto`; colour match and take-from-frame; placement fixes and
the reason; `job_redraw` with a region over HTTP and MCP. `tests/test_review_ui.py` (node): the candidate drawings, exposure, A/B, the pointer's pixels, moving and resizing, the
words of the live line and the chip.

## Quality reel (`reel.py`, `reel_shots.py`, `reel_report.py`, `context.py`; `python3 -m animator reel ...`)
A repeatable reel of the hard cases, to compare how well different context strategies hold up: the same six shots drawn once for each
strategy, measured by the studio's own checks and judged by the person side by side. Nothing here is the person's studio: a run is a sandbox
in a data directory of its own (`~/.local/share/animator-reel/<name>`; the commands refuse the person's own data directory, and a run
refuses a tmpfs, a disk with under 2 GB free, and a directory drawn with another strategy).
- **What it is** (`reel_shots.py`). A library of two characters (Mara, Otis, each with a distinctive design: Otis's glasses, beard and
  cardigan; Mara's bob and yellow jacket; both `dressed`, drawn in the costume the description gives rather than as the neutral base body an
  outfit would go over), one environment (a courtyard), a mug (`prop`) and a stone pillar (`furniture`), and six shots of 96
  frames at 24 fps on a 1280 x 720 project, each staged with the studio's own motion tools and given a plan with acceptance criteria:

  | | shot | the hard case | staged with |
  |---|---|---|---|
  | 1 | dialogue close-up | lip sync, blinks, split cels | one fixed line (a take), two blinks, body, head, eyes and mouth cels; the head turns 20 degrees halfway, so the second half needs a head, mouths and eyes of its own |
  | 2 | planted walk | feet that stay planted (contacts) | `walk` of 3.6 m at a pace these legs hold without slipping, static camera; the plan lists every planted stretch of both feet |
  | 3 | head turn | the design across angles | head from three-quarters left to three-quarters right in close-up (pose keys) |
  | 4 | mug | hand and prop in contact | `pick_up` of the mug from a counter at frame 36, then a reach to lift it; the mug on the counter is a cut-out layer that goes at frame 36 |
  | 5 | jump | fast action | `jump` with a crouch before and after |
  | 6 | pillar | occlusion | `walk` while the 3D staging camera pans; a pillar cut-out layer in front, `depth_sort`, a camera-mapped plate behind |

  Each plan has a purpose, composition, beats (every drawing is told its moment), key poses and 5 to 7 criteria: the studio measures coverage,
  length, direction, contacts and framing from the rig, and **sequence** (below); the person judges the rest.
- **Deterministic.** `reel build` makes the same documents every time. Ids are made from the scope they are made in (`asset:mara`, `shot:walk`,
  ...) and a counter (`reel.deterministic_ids` stands in for `secrets.token_hex` while it builds, so a shot built alone has the ids it has in the
  whole reel), and nothing random is chosen. `reel.snapshot` is every document without its timestamps; `project["reel"]["fingerprint"]` is its hash.
  `build` does no model turn and writes no picture.
- **Fixed designs: the bundle.** `reel bundle --data D --out B` saves the approved library (each asset document and its approved pictures, details
  included), the approved dialogue take (its audio, alignment and lip sync) and the approved backgrounds, each with the staging it was painted for.
  A bundle is never overwritten (it is what keeps the designs fixed) and its files are checked against their own hashes. `build --bundle B` and
  `run --bundle B` start from it: the same ids and pictures for every design, the same voice and take (no ElevenLabs call), the same sets (a
  background whose shot was staged differently since is painted again, with a warning). The first bundle is made by drawing the sheets once:
  `reel run --data D --strategy full --sheets-only` draws and approves the library (and the take; it needs `--voice ID` or picks the first female
  voice of the account), then `reel bundle`. Look at the sheets before you bundle them; redo any in a studio served on that directory.
- **Running** (`reel run --data D --strategy NAME [--bundle B] [--shots 2,5] [--workers N] [--remote host:N]`). Builds the reel (or carries on in
  the one there), sets the sandbox's review policy to `auto` for every class, `image_workers` and `remote_workers`, the project's `context`, and
  approves each shot's previs as the sandbox's own person; asks for the library's missing sheets, a background per shot (camera-mapped plates for
  the pillar shot, drawn without the pillar), the cut-outs of the props, then for each character layer a **chain of key drawings** (each waits
  for the one before, so it is drawn from it; a head waits for the body) at the frames the shot names, and `fill_motion` for the in-betweens
  and, on a split character, the mouths and eyes by their own plan. The in-betweens are timed on twos (`reel_shots.FILL`: bound 0.05, every 2: a held
  drawing never strays from the rig by more than 5% of the figure's height, under the 6% (`sequence.HOLD_POSE`) at which the sequence review
  flags a hold, so a complete run is not flagged for its own timing; a bound of 0.15 draws an eighth fewer pictures and leaves the walk, the jump
  and the pillar shot flagged; the dialogue's body and head, which hold, have a timing of their own; `--fill-bound 0.03` is the studio's own
  finer default, about a fifth more pictures, the walk on ones where the legs fly). The engine draws everything; a failed picture is asked for
  again `--retries` times (default 1) after the queue has settled; `--max-minutes` stops and reports what is there; Ctrl-C does the same. It
  then exports the reel as `reel.mp4` (the project export, with the sound) and writes `report.json` and `report.md`. A full run draws about
  215 pictures per strategy (the walk 65, the pillar shot 56, the jump 44, the head turn 21, the mug 19 and the dialogue 9) besides the library
  (17 sheets) and 8 backgrounds and cut-outs: plan on an hour or two with 4 or 5 workers, and on about 0.7 GB of disk for one strategy (measured in a live run: a drawing keeps about 2.5 MB under `lean`, the model's picture
  1.4 MB, the cut-out 0.5 MB and the guide and neighbours it was shown 0.6 MB, and about 3 MB under `full`, whose strip, overlays, labeled copy,
  light study and turnaround add half a megabyte or so; a library sheet is about 2 MB; and a local worker's own copy of each picture, another
  1.4 MB, stays in Codex's `~/.codex/generated_images`, which the reel never touches). `run` refuses to start with under 2 GB free, stops
  with its report when 0.6 GB is left and, when it ends, removes what remote workers fetched into `work/` (every picture is kept in the blobs).
  `--shots 2` and `--fill-bound` make a cheaper run: keep them the same for every strategy that is compared.
- **The sequence criterion.** The plan's `sequence` check ("the drawn frames read well in a row") was a hook that read "cannot measure yet".
  The reel registers it while it measures (`reel_report.checks_registered`; the check is put back afterwards): the sequence review of the shot's character layers (the body, head and
  whole-figure cels; the mouth and eyes drawings cut from the head drawing have their own report, `faces.report`) passes with no high flag and at most two medium
  ones, and says "cannot tell" while frames have no drawing. A plain studio opened on a reel's data directory still reads it as not measurable.
- **The report** (`reel_report.measure`): per shot the sequence review's flags by kind (pop, colour flicker, foot slip, size drift, off-model
  colours, pose off the guide, a drawing held while the pose moves on, no drawing) and severity with their sentences; the acceptance criteria as measured, each with its sentence;
  **pose agreement**, how much each drawing's outline overlaps its pose guide's (1 is perfect; `sequence`'s `overlap`, the median of the shot);
  **design drift**, how far the colours of each drawing are from the approved front sheet (`sequence.compare`'s shift in delta E, averaged over the
  shot's drawings; 2 is a just noticeable difference, 12 plainly another colour); drawings made, shown again, never drawn and failed (every job
  of the reel, by type), the pictures each drawing was given (`frozen.images`, which is where the strategies differ), and wall times from the
  jobs' own events; the face cels' own numbers. The report says in plain words, at its head and its foot, that **the numbers find faults but
  cannot judge acting, appeal or timing, and that a run with fewer flags is not therefore better: the person's eyes decide.**
- **Comparing** (`reel compare DIR... [--out O]`): a table of the runs (totals and, per shot, flags, criteria passing, pose agreement, design
  drift), a warning for runs that did not start from the same build and bundle, and `compare.mp4`: one tile for each run labelled with its
  strategy and a caption that names the shot on screen (the reels have the same shots in the same order, so the same times), with the first
  run's sound. Watch it: that is the judgement.
- **Looking at it.** A reel is an ordinary project: `python3 -m animator serve --data D --paused` (another port than your own studio's) shows its
  shots, plans, timelines, drawings and the pictures each drawing was given ("What the model sees": the job's `context` is in its frozen record).
  The reel adds no tab and no tool of the director's: it is a command line for the person, and `context` is not in the director's tool list.
- **What is not known.** The thresholds of the sequence review were set with synthetic drawings ("What was measured"); how real image-model
  drawings fare, and which strategy wins, is what the reel is for. Tests: `tests/test_reel.py` (the strategies against the frozen inputs, the
  build twice, the bundle round trip, a run on the offline fakes, the report and comparison on synthetic drawings with a fault put in, the
  command line); no model turn is ever started.

## Audio (`audio.py`, `lipsync.py`, `elevenlabs.py`, `audio_worker.py`, `studio_audio.py`)
Sound is made like drawings: written as text, made by a service, reviewed by the person, and then it is a source of truth
that the export mixes. Characters get voices, shots get cues, cues become takes.

### Model
- **Cue**, in `shot.audio` (or `scene.audio` for a shot cut from a scene: `audio` is in `scenes.SCENE_FIELDS`, so every camera
  shot of a scene shares its sound; cue frames are scene frames and `scenes.resolve` shifts `start` by `-start` of the shot like
  pose keys, `split` shifts it back, and a cue may start before or after the shot it is seen from):
  `{id, kind: dialog|sfx|music|ambience, start (frame), text (the line, the effect, the music prompt), cast_id (the speaker),
  direction (delivery: short phrases such as "whispering, urgent"; for sfx and music it is added to the prompt), length (frames:
  what sfx and music are asked for, where a loop ends, else the take's own), volume_db, fade_in, fade_out (frames), loop, take,
  takes: [job ids], lipsync, history}`. Defaults:
  dialog 0 dB; sfx −3; music −14; ambience −16 and looped; music, ambience and loops default to the rest of the scene.
- **Take** = a job of type `audio` (`review_class "audio"`; the policy defaults to `human`: the person listens, a director
  cannot). `frozen` is what ElevenLabs is asked: `{kind, api: speech|sound|music, text, voice, model, voice_settings | seconds,
  loop | length_ms, instrumental, format, chars, fps, cue: {text, direction, length}}`. `result.audio` is `{blob, ext, seconds,
  channels, alignment, lipsync}`. Approving stores it on the cue: `cue.take = {job, blob, ext, seconds, channels, alignment, text,
  direction, length, voice_id, model, by, ts}` and `cue.lipsync`; the take it replaces goes to `cue.history` and can come back
  (`use_take`). A take is *stale* when the cue's words changed since it was made. Rejected takes never become the cue's take.
- **Voice**, `asset.voice = {voice_id, name, model, settings: {stability, similarity_boost, style, speed}, description}`. Empty
  `model` means the studio's `tts_model` (default `eleven_v3`). Eleven v3 reads `stability` as one of three presets (0 creative,
  0.5 natural, 1 robust), so other values snap to the nearest; it also reads audio tags, so a dialogue cue's `direction` is sent as
  `[whispering] [urgent] text` (models before v3 get the plain text). A designed voice comes as three previews
  (`voice_designs` collection, each an audio blob to audition); keeping one creates it in the account (one voice slot). A voice can
  also be cast from ElevenLabs' public Voice Library ("The Voice Library" below), which adds it to the account first.
  `Studio.voice_of` finds a character's voice, else its parents' (composites and variants speak with their character's).
- **Blobs**: audio keeps its real extension, content-addressed: `/blobs/<sha256>.mp3` or `.wav` (`audio/mpeg`, `audio/wav`,
  `Range` requests answered, immutable); images are `.png` as before. `Store.put_audio` sniffs the bytes.
- **Settings** (the person's, like the others): `audio_enabled`, `audio_workers` (parallel requests, default 2), `elevenlabs_host`
  (default `qinda`; `local` = this machine), `elevenlabs_keyfile`, `elevenlabs_url`, `tts_model`, `sfx_model`, `music_model`
  (empty = ElevenLabs' default), `audio_format` (`mp3_44100_128` or a `wav_*`; music is always mp3), `elevenlabs_month_chars`,
  and `review_policy.audio`. `queue_paused` holds takes too: they are prepared and wait, nothing reaches ElevenLabs.

### ElevenLabs through a proxy on the key's host (`elevenlabs.py`)
The API key exists only on the desktop host (`~/Adulting/api-keys.env`, a line `export ELEVENLABS_API_KEY=...`); the studio never
reads it. Every request is made on `elevenlabs_host` by `ssh -T -o BatchMode=yes <host> python3 -` (the `ssh_command` setting
applies): its stdin is `PROXY_SCRIPT`, a fixed text, followed by one line that calls it with the request as base64 JSON (method,
URL, headers, body, timeout and the key file's path: nothing secret). The script takes the last exact `ELEVENLABS_API_KEY=`
assignment of the key file, calls the API with urllib (redirects are not followed, so the key goes nowhere else) and writes one
JSON line `{status, type, headers, length}` and then the body. The key is in no argv, request, answer, event, log or error message
(the script removes it from anything it says). `elevenlabs_url` points the proxy at `tests/fake_elevenlabs.py`. Used endpoints:
text-to-speech with timestamps (`POST /v1/text-to-speech/{voice_id}/with-timestamps`: `audio_base64` and a character `alignment`;
a model without timestamps falls back to the plain endpoint and the lip sync is estimated from the text), voices
(`GET /v2/voices`), the public Voice Library (`GET /v1/shared-voices`, `POST /v1/voices/add/{public_owner_id}/{voice_id}`),
voice design (`POST /v1/text-to-voice/design`, `POST /v1/text-to-voice`), sound effects
(`POST /v1/sound-generation`: `duration_seconds` 0.5-30, `loop`), music (`POST /v1/music`: `prompt`, `music_length_ms` 3000-600000,
`force_instrumental`) and `GET /v1/user/subscription`. Transient failures (429, 5xx, a dropped ssh) are retried twice by the engine.
Measured 2026-10-22 on the real service: eleven_v3 answers with timestamps (mono mp3, 44.1 kHz) and bills one credit per character
(the `character-cost` header); a 2 s effect was billed 20 and arrived as 2.000 s of stereo mp3; 10 s of music arrived as 10.03 s
with no cost header (the account's counter, which lags a call behind, moved by 382).

### The Voice Library (`elevenlabs.library_query`, `Client.shared_voices`, `Client.add_shared_voice`, `Studio.voice_library`, `Studio.assign_voice`)
ElevenLabs' public library of voices made by real voice actors (20,189 of them are `professional`; the account's own list shows only
what it already holds). Casting from it is search, hear, use:
- **Search** (`GET /api/voices/library?search&gender&age&accent&language&use_case&category&limit&page_token`; `voices_list` with
  `library: true`): one page `{voices, has_more, next_page_token, total}`. `page_token` is the number of the next page (`next_page_token`
  of the last answer); `limit` 1-100. A voice is `{voice_id, public_owner_id, name, description (200 characters), gender, age, accent,
  language, use_case, category, preview_url, cloned_by_count (how many accounts hold it), descriptive (its mood: "cute", "raspy"),
  in_account}`: what to pick it by, how to hear it, and the two ids that add it. The filters are the library's own words (`gender`
  male|female|neutral, `age` young|middle_aged|old, `use_case` characters_animation|narrative_story|conversational|advertisement|
  entertainment_tv|informative_educational|social_media, `category` professional|high_quality|famous, `language` a code such as `en`,
  `accent` such as american, british, australian, `search` a name or mood); `elevenlabs.library_query` folds what people say into them
  ("Characters & Animation", woman, Middle-aged, English, an `en_US`) and answers a word the library does not have in plain words,
  because the library itself answers one with an empty page and no error. Measured read-only 2026-10-23: the use case is the query
  parameter `use_cases` (a `use_case` is ignored without a word: young female professional voices were 3,344 with it, as with no
  use case, and 200 with `use_cases=characters_animation`); `category` and `page_size` are refused when wrong (400 with the allowed
  values; a `professional` search still let one `high_quality` voice through, so a voice's own `category` is shown); without a
  `language` the results are in every language (an English film asks for `en`); `sort=cloned_by_count` would rank by popularity
  but is not used. A search is free and a trip over ssh, so the interface keeps answers for five minutes.
- **Use** (`POST /api/assets/{id}/voice {voice_id, public_owner_id, name?, ...}`; `voice_save` with `public_owner_id`): `Studio.assign_voice`
  looks for the voice in the account (`GET /v2/voices?voice_ids=`); when it is not there it is added (`POST /v1/voices/add/{public_owner_id}/
  {voice_id}` `{new_name}`: `name`, else the character's name) and read back, then it is the character's voice like any other
  (`settings` start from the account's, the preview is the account's `preview_url`). The answer has `added` (the account gained a voice)
  and `voice.assigned` carries it. ElevenLabs gives the copy the library's own voice id (read on 96 copies in the person's account), so a
  voice added before, here or on elevenlabs.io, is found by its id and never added twice, and the studio does not need to remember which
  library voice became which. Library copies are not counted in the subscription's `voice_slots_used` (30 used of 660 beside 96
  copies), so there is no slot check as there is for a designed voice; a refusal (a plan without library voices, a voice that left the
  library) is ElevenLabs' own sentence, behind "That voice could not be added to the ElevenLabs account", as a 502. Not tried live
  (a check adds nothing to the account): the add call's own answer is read from the API reference and the fake, `tests/fake_elevenlabs.py`,
  which refuses a second add of the same voice so that a test shows the studio asks first.
- **The director** casts from the library by role (age, gender, accent, language, use case `characters_animation`), prefers
  professional voices, asks for a handful of results, and gives the person one pick per role with a reason and its `preview_url`
  (`director_prompt.md`, "Sound"); it cannot hear, so the person decides. Both tools are the ones that were there: the manual
  of `tests/test_mcp.py` stays under its 60,000 characters (what the new arguments cost came out of descriptions that the guide
  or `rig_info` already repeat).
- **The interface** (`voice-library.js`, `voice-library-model.js`): see "In the interface" below.

### Songs: composition plans (`audio.clean_plan`, `Client.music(plan=...)`)
A music cue may carry `plan`, ElevenLabs Music's composition plan: `{positive_global_styles, negative_global_styles,
sections: [{section_name, positive_local_styles, negative_local_styles, duration_ms, lines}]}` (each section 3–120 s, the
whole 10 s – 5 min; `lines` are the lyrics, in any language). With a plan the take sends `composition_plan` alone (no
prompt), lasts the sum of its sections and is a vocal piece when any section has lines; without one, music is made from
the cue's prompt as before. Openings and endings are made this way, so their picture can be cut to known sections.

### Takes in the engine (`jobs.py`)
Audio jobs run on their own pool (`audio-1` … `audio-N`, kind `audio` in the agents list) next to the Codex image workers: they
wait for no drawing and hold up none, ignore the production focus, and are promoted (frozen) and started on every tick. Requests
(`Studio.queue_take`) are refused when sound is off, the cue cannot be made (a line with no speaker or no voice) or the month's
allowance would be passed. The review policy decides who approves a take like any image (`auto` approves on arrival); redo
(`job_redraw`, reject with `regenerate`) asks again with a note: for dialogue the note is read as delivery tags (short phrases),
for effects and music it is added to the prompt. Take jobs publish the usual `job.*` events with `job_type: "audio"`, `cue_id` and,
once there is audio, `audio_blob`; a cue edit publishes `shot.updated` with `cue_id`; `voice.designed` and `voice.assigned` for voices.

### Allowance
`elevenlabs_month_chars` (0 = no cap) is the studio's own monthly spending in ElevenLabs characters (credits), counted from the
month's takes and voice designs (the billed `character-cost` when ElevenLabs says, else an estimate made high: dialogue 1 per
character (half for flash models), effects 20 per second (100 with no length), music 40 per second, a voice design its text or 100).
A request that would pass it is refused with a message saying what is spent. `GET /api/audio/quota` also asks ElevenLabs for the
account's `character_count`, `character_limit`, reset time and voice slots.

### Lip sync (`lipsync.py`)
A dialogue take's character alignment becomes a mouth shape for every frame of the cue: `rest`, `closed` (M B P), `small` (most
consonants, small vowels), `wide` (A), `round` (O U W), `teeth` (F V), `ee` (E I). The alignment is loose (ElevenLabs books a pause
to the characters after it: on the real service "Nice" owned 0.78-1.36 s though it sounded from 1.16 s), so the take's own
loudness decides where there is sound: `envelope` (ffmpeg, RMS every 10 ms) gives the voiced runs, each word goes to the run
nearest its alignment time (never to an earlier run than the word before) and shares it with the letters weighted vowel 2,
labial 1.2, other 1, a small rest between words; characters in [audio tags] are not sounds. A frame takes the letter filling most
of it, except that M B P or F V filling a third of it win; a frame that is mostly silent is `rest`, a voiced frame no letter reaches
`small`. Without ffmpeg the alignment's own times are used, without alignment the text is spread over the take. Stored on the cue
(and on `result.audio`) as `{fps, frames: [shape per frame from cue.start], estimated}`; `lipsync.shape_at` resamples it when the
frame rate changed. `audio.mouth_at(shot, cast_id, f)` finds the shape at a shot frame. It reaches pictures in two places: the guide
mannequin's mouth (`guide_mesh._mouth_mask`: the resting line, a pressed line, a small oval, a wide oval, a round O, a slit with a
row of teeth, a wide grin; study and ghost figures are unchanged) in the pose guide, the stand-ins of the animatic and the
registration masks (the silhouette does not change); and the prompt of a key or in-between drawing, which says the frame's mouth
shape (`prompts.cel_drawing(mouth=)`, never for a body-only cel, nor for a drawing whose mouth has a layer of its own); and the mouth layer
("Split cels and face layers": one drawing per shape, shown wherever the voice makes that shape). Previews are signed with the mouths, not the
whole sound.

### The mix (`audio.mix_tracks`, `audio.mix_graph`, `compose._add_sound`)
`compose.export` of a shot (and `export_project` over the joined shots) adds the sound of every cue with an approved take to the
finished mp4; a shot with none keeps no audio stream. The picture is encoded as before and copied; the sound is one ffmpeg graph:
each cue is a slice of its shot (a cue that spans a cut is cut into slices that join exactly; in a project each shot's slice sits
at the shot's start in the cut), looped when `loop` (`-stream_loop`), trimmed (`atrim`) to `min(take, length)` or `length`, a mono
take sent to both sides at its own level (`pan`; ffmpeg's own upmix would take 3 dB off), faded (`afade` in and out, in frames),
set to `volume_db`, delayed to its start in samples (`adelay=<n>S`), then all summed with `amix=normalize=0` (levels stay as set),
padded and cut to the picture's length, limited at 0.95 (`alimiter`, only to stop overlapping cues clipping) and encoded as AAC
192 kb/s at 48 kHz. The export's status reports `audio: {cues, mixed, silent: [{cue_id, shot_id, why}]}`: cues still without an
approved take. A PNG sequence has no sound.

### Routes
`GET /api/audio/quota[?live=0]`; `GET /api/voices?search&category&limit&page_token`; `GET /api/voices/library?search&gender&age&accent&
language&use_case&category&limit&page_token` (the public Voice Library); `POST /api/voices/design`
`{description, text?, asset_id?}`; `GET /api/voices/designs[?asset=]`, `GET /api/voices/designs/{id}`;
`POST /api/assets/{id}/voice` `{voice_id | voice_id + public_owner_id | design_id + index, name?, description?, settings?, model?}`
(answer: `{voice, asset, added}`), `DELETE` the same;
`GET /api/shots/{id}/audio` (cues with `takes_info`, `end`, `stale`, `label`, speaker and voice, plus `voices` of the cast and the
`usage`); `POST /api/shots/{id}/audio` `{kind, text, start, cast_id?, direction?, length?, volume_db?, fade_in?, fade_out?, loop?, source?}` (`source`: the script line it comes from, "Script");
`PATCH` / `DELETE /api/shots/{id}/audio/{cue}`; `POST …/{cue}/take` `{count?, note?}`; `POST …/{cue}/use` `{job_id}`; takes are
approved, rejected, redone, cancelled with the job routes (`/api/jobs/{id}/…`), listed with `GET /api/jobs?type=audio` and
`/api/review`. The person's edits of cues (add, change, delete) need `X-Animator-Why` like other shot edits; asking for takes does not.

## Script (`script.py`, `studio_script.py`, `web/js/script.js`, `script-model.js`)
The screenplay is the source of the production: the person writes or dictates it, the director breaks it down with the tools it
already has, and everything it makes records the line it came from, so a change to the script says what is out of date.

### Storage
One script per project, collection `scripts` (document id = the project id): `{text, version, by, chars, summary}`, plain Fountain.
`version` counts saves (a save that changes nothing is no save); every saved version is also kept in `script_versions` (the last 40;
`script_get` with `version` reads one), so a script is never lost to an edit. Text is at most 1 MB, with one kind of line end.

### Elements and ids (`script.parse`)
Fountain (fountain.io): title page (`Title:`, `Author:`…), scene headings (`INT.`, `EXT.`, `EST.`, `INT./EXT.`, `I/E`, forced with `.`,
numbered with `#12A#`), action (forced with `!`), character cues (capitals followed by words; `@` forces one, `(V.O.)` is an
extension, `^` marks dual dialogue), parentheticals, dialogue, transitions (capitals ending `TO:`, `FADE IN:`, or `> `), centered
text, lyrics, sections, synopses, `[[notes]]` (inline ones are taken out of the text and kept in `notes`) and `/* boneyard */`. A heading
typed straight above its action still opens a scene. An **element** is `{id, kind, text, scene, line, end_line}` plus `character`
(cue, parenthetical and dialogue), `delivery` (dialogue: the parentheticals just before it), `ext`, `dual`, `notes`, `depth`.
- **Ids are `s<scene>.<k>.<hash>`** (`.<n>` when the same words stand twice in one scene): the scene's number (the ordinal of its
  heading, or the one typed), a letter for the kind (h a c p d t e l s y n) and 8 hex digits of the kind and the words (whitespace
  collapsed). Editing a line gives that line a new id and leaves every other line's alone; inserting, deleting and moving lines (or
  re-wrapping them) change nothing else either. A scene inserted before the others renumbers them, which `resolve` sees through.
- **Scenes** `{number, heading, id, line, end_line, int_ext, location, time, elements, lines (spoken), characters}` (an opening before the
  first heading is scene `0`, `preamble`). **Summary**: scenes, spoken lines, speaking roles `{name, lines, scenes, first}` (extensions
  merged), places `{name, int_ext, times, scenes}` and words; the studio adds to each role and place the library item of that name
  (`asset_id`) and whether the character has a voice.

### Sources and staleness
Items made from a line carry `source` themselves, so deleting the item deletes its link: assets, scenes, shots, cast members (their
`source`, and `motions: [{id, what, start, end, source}]`, ranges of their pose keys in the frames of the scene or shot that holds
them) and sound cues. It is set with the optional `source` argument of `library_create`, `scene_create`, `shot_create`, `cast_add` and
`audio_cue_add` (a line id, or `project_id/line id` when the project is not obvious: the calling conversation's project, else the only
project with a script) or afterwards by `script_link` (`POST /api/script/link {element_id, items, remove?}`; linking again moves an item
to a new line). `Store.containing` finds the documents that hold a source with SQLite's `instr`, so reading the links parses nothing
else. `script.resolve(index, source)` says where a source stands now:
**ok** (the line is there with the same words), **moved** (the same kind and words stand in another scene: scenes were renumbered; the
item is current), **changed** (the line is gone and a similar one of the same kind, preferably in the same scene, stands in its place:
`now`) or **removed**. The view lists the last two as `stale: [{element_id, was, now, items}]`, puts a changed line's old items on the new
line (`element.stale`), and gives each scene a `status`: **none** (nothing made), **partly**, **done** (its heading made a scene or a shot
and every spoken line has a sound cue) or **stale** (something made from one of its lines is out of date). A cue's `take` state (none,
making, review, approved, stale, failed) comes with its link.

### Writing the script
`update_script` takes `text` (all), `append` (at the end) or `find` + `replace` (one exact passage, which must stand once);
`base_version` makes a save refuse (409) when the script was saved since. The person's edit of lines that things were made from (a line
changes or disappears) needs `X-Animator-Why` (428 names the lines); any other save of theirs (drafting scenes, fixing lines nothing
came from) and every save by an agent does not. A person's edit that made things stale is recorded as an action
`{where: "the script", why, message}` for the director's next message, and published as `script.updated`; plain saves publish it with
`quiet: true`, which the Activity feed leaves out. The decision is the studio's, so the interface cannot get it wrong: it saves plainly
and asks for the reason when the studio answers 428.

### Routes
`GET /api/script?project_id=&version=` (the view: `text`, `elements` with their `links` and `stale`, `scenes`, `summary`, `stale`;
`project_id` may be left out by an agent), `PUT /api/script` `{project_id?, text | append | find + replace, base_version?}`,
`POST /api/script/link` `{project_id?, element_id, items: [{asset_id} | {scene_id} | {shot_id} | {cast_id, shot_id | scene_id} |
{cue_id, shot_id | scene_id} | {cast_id, shot_id | scene_id, start, end, what}], remove?}`. A project's entry in `GET /api/state` carries
`script: {version, scenes, lines, characters}`. Tools: `script_get` (compact: summary, scenes, stale lines; with `scene` that scene's
lines with ids, delivery and `made`), `script_update`, `script_link`.

### The director's desk
A conversation created with `workspace: "script"` (`model.WORKSPACES["script"]` holds every kind; `model.DESKS` marks it as a desk, so
items made there still belong to the workspace of their kind) may create every kind of library item, and its system prompt
(`director.SCRIPT_DESK`) tells it how to break a scene down: characters and voices first (from what the action lines say), the
location and its floor plan, the scene and its cameras (coverage), staging from the action lines (walks, turns, sits, reaches),
dialogue cues with delivery from parentheticals, effects for audible actions, ambience and music for the place and mood; always record
the source; say what was made and what waits for the person. Asked to update what changed, it brings the stale things in line, queues
new takes only where the words changed and links the result to the new line. Each message from the interface names the open scene
(`script_scene`) in its studio context.

### In the interface
`#ws=script&scene=2` (`workspaces.js` mounts `script.js` beside the design workspaces' columns). **Left**: the project, the scenes with
their status (not started, partly made, made, needs update), the speaking roles (in the library? a voice?) and the places. **Centre**:
the script as a page (headings numbered; cues, parentheticals and dialogue laid out as in a screenplay) where each line shows a tag
for everything it made (character, voice, place, prop, scene, shot, cast, movement, spoken take with a dot for where its recording
stands, effect, music), orange and dashed with `!` and the old words struck through when the line changed afterwards; in a scene
the director has started, a spoken line with no sound cue and a heading with no scene show a faint dashed *no sound yet* / *no scene
yet*. A tag opens that thing (a library item in its workspace; a scene, shot, movement or cue in the Studio at its frame). Clicking the text (or *Edit
the script*) shows the plain Fountain text in a box that saves 0.9 s after the last key. A bar above it asks *Why this change?* only
when the studio answers 428, and offers *Keep what I typed* or *Use the new version* when the director saved meanwhile.
**Right**: the scoped conversation with the shortcuts *Write the opening scene from my idea*, *Break down this scene* and *Update what
changed*. Every control has a hint.

### In the interface (`web/js/sound*.js`, `timeline-sound.js`, `review-sound.js`, `voices.js`, `voice-library.js`, `voice-library-model.js`)
Everything the person does with sound is in the browser, through the routes above; `ctx.state.audio` is the shot's
`GET /api/shots/{id}/audio`, refreshed by `app.js` on `job.*` events with `job_type: "audio"`, on `shot.updated` carrying `cue_id`
(the picture's own refreshes, which are costly, are not repeated for sound) and on `voice.*`.
- **Sound lanes** (`timeline-sound.js`): three rows under the layers, Dialogue, Effects and Music & ambience. A cue is a block from
  its `start` to its `end` (the studio's: the length, else the take's; a guess of 0.06 s a letter, or a second for an effect,
  until there is a take), packed into sub-rows where blocks overlap. The state is `none` (written, not recorded), `queued` (a take is
  waiting or being made), `review` (a take waits for approval), `approved`, or `stale` (the studio's `stale`: the words, the
  delivery or the length changed after the approved take was made; hatched), with a mark when a newer take waits beside an approved
  one and a red ring when the speaker has no voice or the last take failed. The approved take's waveform (`sound.js`: each take is
  fetched and decoded once with an `OfflineAudioContext`, so no sound card is needed; peaks at 50 a second) is drawn in the block.
  Dragging a block sends `PATCH …/audio/{cue}` `{start}`; dragging the right end of an effect, music or ambience sends `{length}`
  (frames; Esc cancels): the cue changes on screen at once and the studio's answer replaces it. Both are the person's edits, so the
  studio asks for their reason (HTTP 428, `api.js`). Double-click edits; a double-click on empty lane adds a cue of that lane's kind.
- **The editor** (`sound-editor.js`) writes a cue in words, per kind, and shows for dialogue exactly what the voice will be given
  (`sound-math.spokenText` repeats `audio.delivery_tags` and `supports_tags`: tags only for an Eleven v3 voice) and for every kind what
  a take costs (`estimateChars` repeats `audio.estimate_chars`). Its takes list is `takes_info`: play, approve, reject, redo with a
  note (a rejected take is redone with `reject {regenerate}`; an approved one with `redraw`), bring an earlier approved take back
  (`…/use`), and an **A/B** that starts the take in use and the new one together and switches which is heard (`sound.abPlayer`).
  "Ask the director" sends the request as a sentence to the Studio's own conversation (`director.sendToDirector`; a design
  workspace's conversation is reached through its own `send`, so opening a workspace never takes the Studio's place).
- **Voices** (`voices.js`, the Voice tab of a character): the voice in use with a sample (the design preview it was kept from, else
  the voice's `preview_url`); the **Voice Library** card (`voice-library.js`, first below the voice in use): a search box and filters
  (gender, age, accent with suggestions, language, what it is made for, kind) that start as English, professional, made for characters
  and animation, a row per voice with a play button for its `preview_url`, its name and description, small labels (female, young,
  American accent, characters & animation, cute, high quality) and how many people added it, **Use for this character** (it says it
  adds the voice to the ElevenLabs account; the voice in use says **In use**) and **Show more voices**; a new character starts the
  search again with its own gender, age and accent open and the language, kind and use kept. `voice-library-model.js` holds the words
  the filters offer, the query they make and how a voice is told, so node can run it (`tests/test_sound_ui.py` checks every word
  against `elevenlabs.library_query`). Below it, the account's own voices: `GET /api/voices` searched by words and kind (a trip to
  ElevenLabs over ssh, so results are kept for five minutes; asked again when a library voice joined the account),
  `POST /api/assets/{id}/voice` to use one, and `POST /api/voices/design` then `{design_id, index, name}` to keep one of the three
  previews (which takes a voice slot).
- **Playing** (`sound-player.js`): when playback starts, every cue with an approved take is scheduled on the audio clock from the
  playhead with `sound-math.playPlan`, which makes the same slice as `audio.mix_tracks` (start, the part of the take, its length
  or the rest of the shot when it loops, level, fade in and out; a cue that runs past the end of the shot is not faded out) and
  `tests/test_sound_ui.py` checks the two against each other. The first frame after Play starts the sound (0.03 s of lead for
  scheduling); each frame the audio clock is compared with the picture's and the sound starts again where the picture is when they
  are three frames apart (a stall, the shot looping; at most every 0.4 s); pausing, stepping or scrubbing (also while it plays), the end
  of the shot, hiding the page and mute stop it, and stepping and scrubbing never play it.
- **Mouths**: `sound-math.mouthsAt(shot, f)` is `audio.mouth_at` for every speaker; the compositor and the rig view pass it to
  `rig3d.drawMannequins({mouths})`, and the composite names who is speaking and the mouth in a chip over the picture.
- **Settings**: Sound has `audio_enabled`, `audio_workers`, `elevenlabs_month_chars` and `tts_model` with the month's use (the studio's own
  count at once, the ElevenLabs account's after its answer: `GET /api/audio/quota`). The review policy rows are the `CLASS_LABEL`
  of `review.js`, which now includes `audio`, so saving the dialog keeps the sound policy.

## API
`animator/server.py` lists every route; the MCP server wraps the same routes as tools. Mutations
publish events (`type`, `agent`, `message`, `data`) on `/api/events` (SSE) for the interface.

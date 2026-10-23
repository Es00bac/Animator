# Roadmap: the interface is the only interface

Goal (the person, 2026-10-22): work with the director entirely in the studio interface — no terminal. Design every
kind of thing in its own place, stage and animate everything in 3D before a single image is drawn, see exactly what the
image model is given and what it is doing, and collaborate on frames directly in the timeline. The director knows
everything the person does; what it does never makes the person's work irrelevant.

## Phase 1 — Collaboration core (the person and the director share one workspace)
- **Every person action is annotated.** Layer transforms, pose edits, camera keys, block moves, deletes made in the
  interface require a short "why" (the change is refused without it). Each becomes an *action* record
  {who, what changed, why, shot, frame, before/after} shown in Activity.
- **The director sees it.** Each director turn starts with the person's actions and open notes since its last turn
  (plus the current selection), so it builds on them and never silently reverts them.
- **One shot in production at a time.** A project has a focus shot; the image queue only runs that shot's jobs
  (library sheets excepted). Switching focus is explicit. *Built: the top bar's chip says "Drawing now: <shot>" or "All
  shots", its menu sets or lifts the focus and says in plain words what that does; the focus lifts itself when its shot is
  deleted or cut away, and the director is told (docs/design.md "Scenes and cameras").*
- **Review in the shot.** A frame can only be judged where it sits, so a drawing awaiting review is shown in place in the Composite view (and in playback), exactly where
  it will be once approved, with a review bar: approve, say what is wrong and what to do about it (edit only a part, redraw, move or resize, ask the director), compare with the
  current drawing, step through the drawings waiting. *Built (docs/design.md "Reviewing in the shot")*: a brush or lasso marks one part of a drawing and only that part is redrawn (the
  studio pastes the image model's answer back under a feathered mark, so nothing outside it changes), two fixes need no model (match the part's colours to the character sheet, take it
  from another frame), a drawing is moved or resized by hand, the director's `job_redraw` takes a `region` and `render_frame` can show candidates, and a live line says what is happening
  (with Follow along). Still to come: region edits of backgrounds and set pieces.
- **Frame states on the timeline.** Each cel layer row shows per frame: approved drawing, held, in review, drawing now,
  queued, waiting, missing; click a frame to see its drawing, guide and job. *Built, with one more state: **out of date**, a
  drawing made from something that has since changed (its pose, the camera, a key it was drawn between, the model sheet), with the
  reason and a "Redraw outdated drawings" that goes through review; docs/design.md "Outdated drawings".*
- **Progress, in plain words.** How fast drawings become accepted animation: drawings accepted, the share right the first time, extra
  tries, time to draw one, wait for a decision, seconds of animation accepted and per hour, each with what to do when it is poor.
  *Built: the Progress tab and `GET /api/metrics`; docs/design.md "Throughput".*
- **Frame notes on ranges.** Select a range on the timeline and a primary frame; write what is wrong and pick an
  intent — *conform* (redraw the primary to fit its neighbours), *replace*, *add frames between*, *retime*, *other* —
  which becomes a note and a director request with the frames attached.
- **Sequence review.** *Built* (docs/design.md "Sequence review"): a run of frames judged from the drawn pixels, which `shot_qa` never reads: flags for pops, colour flicker, sliding feet, size drift and off-model colours, each with a sentence and a redraw note, a contact sheet for the director's eyes (`review_sequence`) and a dialog for the person (play, flags, note or redraw from a flag, A/B of a drawing's versions). A drawing waiting for review is judged as a frame of its shot, placed as if approved among its neighbours with the guide over it: `job_get` carries its strip and its checks (pop, colour, feet, size, pose). A figure cut off by the frame or hidden by a holdout is judged by what shows of it, a drawing held while the rig moves on is a flag of its own, and what could not be checked is said with why. Still to measure: its limits on more real image-model drawings.

## Phase 2 — Direct manipulation
- **Layers palette** with thumbnails, visibility, lock, order; **click on the canvas selects** the layer (or cast
  member / block) under the pointer. *Built for layers and the cast* (docked or floating palette; a click picks the topmost
  unlocked layer with pixels there, a cast member's drawing or mannequin included, Ctrl-click the one under it); picking layout
  blocks on the picture is still to do.
- **Transform gizmo** (move, scale, rotate, skew handles) on the selected layer at the current frame, keyed, with the
  required "why" prompt on release. *Built* (docs/design.md "Direct manipulation").

## Phase 3 — Scenes with several cameras
- **A scene is one continuous piece of action**: its cast animation, set (layout blocks, props), lights and duration,
  staged once. **Shots are stretches of a scene seen through one of its cameras** (camera, scene frame range); several
  shots can cover the same moment from different cameras.
- **Multiple shot cameras per scene**, each keyed over the whole scene; a **cut list** row on the scene timeline picks
  which camera is live when (drag cut points); the scene plays as edited, with the live camera highlighted. *Built: the
  timeline's Cuts row (coloured stretches, drag a cut point, click a cut for its camera, Cut here), Play scene across the
  scene's shots, and "Make this a scene" in the Shot tab.*
- **Free-flying viewport**: move freely in the 3D scene (fly / orbit / pan, WASD + mouse), see every shot camera as a
  frustum with its framing, look through any camera, place a camera from the current view. *Built (Rig & staging: Orbit,
  Fly, Look through camera, Set camera from view; in a scene every camera is drawn in its own colour with the live one by
  the cut list highlighted, click to pick one, + Camera places one from the view).*
- Each shot keeps its own layers and drawings (they depend on the camera); editing the action in the scene updates
  every shot of it.

## Phase 4 — Design workspaces (each thing made where it belongs)
Character, Outfit, Accessory, Prop / object, Environment. Each workspace has its own conversation with the director
(scoped: it can only create that kind there), its reference views, its 3D stand-in and its history; items remember the
workspace they came from.
- **Character:** described into existence; **its own rig** — height, proportions, girth presets and sliders (stick,
  broad, rotund, chibi…), markers (implants, accessories), hand and face shapes — previewed as the exact guide
  mannequin the image model will see, next to the approved sheet.
- **Environment:** a **floor-plan editor** (top-down grid: walls, rooms, streets, terrain patches, trees, open space or
  an asteroid field) that builds the 3D layout blocks, linked to library props; camera positions placed on the plan.
- **Prop / object / outfit / accessory:** sheet, optional cheap 3D reference model (Hi3D), size on a human-scale grid.
- *Interface status:* the switcher and a screen per workspace exist (list, item header, reference sheet, scoped director
  conversation); characters have Body & rig and Markers with the live mannequin preview; environments have the Floor plan
  area (`#plan-editor-host`) waiting for the editor module. The 3D reference model and the size grid are not in the interface yet.

## Phase 5 — Previs before generation
- A shot is staged and animated completely in 3D (cast, props, cameras, lights) and plays as a full animatic; nothing
  is drawn until the person approves the previs. *Built (docs/design.md "Previs"): the person-owned setting `require_previs` (on by
  default); an approval of a shot, or of a scene's cuts, that records a fingerprint of the staging (poses, set, lights, cameras,
  length and size) and reads "changed since you approved it", with what changed, when any of it moves; the engine promotes no key,
  in-between, background, plate or set-piece cut-out of a shot until its previs is approved and current (work already frozen or
  running is left alone, reference sheets and sound are never held); the state in `shot_get`, the shot API and the queue summary;
  the previs banner on the Shot tab and above the timeline (Play, Approve, what changed), "Waiting for previs" in the frame strip's
  legend, and the toggle in Settings. Still to come: lights shown in the animatic itself, the animatic with its sound, and
  approving or sending notes on a stretch of the animatic rather than the whole.*
- **Natural motion tools in the interface:** walk/run with weight shift, pelvis bob and rotation, heel–toe roll, arm
  swing with follow-through, overlapping action on head and markers, jumps with anticipation, squash and landing;
  reach/sit/lean/plant-feet as pose tools (today they exist only as scripts). *Built for walk, run, turn, sit, stand and jump:* the Motion tools in Rig & staging (docs/design.md "The Motion tools"): click the floor, a block or a character in the 3D view, see the plan (footsteps, arc, seat) before applying, apply with a reason, watch it play once; every tool can ask the director instead. Still to come in the interface: reach, lean and plant-feet, stairs and slopes, carrying weight.
- **Walk and run (done, `gait.py`):** footsteps first, heel strike, roll and toe-off, pelvis bob, sway, turn and drop,
  counter-turning chest, lagging arm swing, start and stop. Still to come: a flat-footed **waddle** for bodies whose
  feet outsize their legs (penguin, duck), curved paths and turns, stairs and slopes, the heft of a heavy load.
- **Props that move (built, docs/design.md "Props that move"):** every layout block can have keys and holds, so pots, cups,
  garbage, chairs and doors are animated in the 3D scene before any picture is made. A character picks one up (the arm
  reaches, bending over when it is low), carries it through walks and turns and puts it down on the floor or another block;
  a block that moves is kept out of background plates and drawn in the hand that holds it. Interface: a row on the timeline,
  paths in Rig & staging, the block's movement in plain words with *Let go here*, and *Pick up & put down* for a character.
  Still to come: props that need both hands, a door that swings on its hinge from one key (today its position and turn are
  keyed together), and a hand-over as one move (today the second character's pick up takes it from the first one's hand).
- **Shot plans (built, docs/design.md "Shot plans"):** each shot has a plan (purpose, beats, contacts, key poses, notes, and a "done when" checklist) that the director writes
  before it stages or draws, the person reads and edits in the Shot tab, and every drawing is told its story moment from. Acceptance points are measured by the studio from the rig
  (every frame drawn, direction, planted feet and hands, framing, length) or judged and ticked by the person alone; beats show on the timeline's ruler. Still to come: the pixel
  review of a drawn sequence as one more kind of check (a hook is in place), plans per scene.
- **What the model should see, measured: the quality reel (built, docs/design.md "Quality reel").** A repeatable 24-second reel of the hard cases
  (dialogue on split cels, a planted walk, a head turn in close-up, a hand and a mug, a jump, a camera move behind a pillar) is built the same
  way every time (`python3 -m animator reel build`), its library, voice and backgrounds fixed by a bundle, and drawn once for each **context
  strategy** (`context.py`, the project setting `context`: `full`, `lean`, and one ablation each for the motion strip, the turnaround, the
  anchors, the model-sheet views and the detail sheets) in a sandbox (`reel run`). The report counts what the studio's own checks find (the
  sequence review's flags by kind and severity, the plan's measured criteria, pose agreement, design drift, drawings made and failed, wall time)
  and `reel compare` puts the runs side by side in a table and one labelled video; the numbers find faults, the person's eyes decide. Still to
  come: the first real runs (which strategy holds up, and whether the sequence review's limits, set with synthetic drawings, are right for real
  drawings), strategies for region edits and for the lighting and style inputs, and a bundle per project.
- **What the model sees, visible:** for any frame, the exact attachments (guide, side view, labeled copy, light study,
  neighbours with overlays) and the prompt, in the interface. *Built* (docs/design.md "Seeing it"): a panel opened from the
  timeline's selected frame (and a background row's menu), Review items and reference-sheet views, with a preview for a
  drawing that has not started; reaching it from the director (an MCP tool) and from layout blocks on the stage is still to do.

## Phase 6 — Articulated cut-outs ("stamp" pieces)
- A character can be drawn once as parts (head, torso, upper/lower arms, hands, legs) from its sheet; the rig poses the
  parts directly for small motions, and only frames that need real drawing are generated. Split head layers and face layers
  (done: eyes and mouth patches glued to the head drawing that shows and cut to its outline, a mouth shape drawn once; docs/design.md "Split cels and face layers")
  generalize to any part.

## Principles (the person, 2026-10-22)
- **Text and assets drive everything.** A script, descriptions and library items are the source; the director turns them
  into scenes, shots, staging, animation, sound and titles. Manual edits are optional, quick corrections that the
  director learns from (every edit carries its reason).
- **Lean heavily on AI.** Every tool has an "ask the director" path; the person approves rather than operates.
- **Tools explain themselves.** The person is not an animator: every control says in plain words what it does and why
  it matters, with sensible defaults, so nothing needs a manual.

## Phase 7 — Sound
- **Backend built** (docs/design.md "Audio"): ElevenLabs character voices, dialogue, sound effects, music and ambience as
  text cues on the shot or scene timeline that become takes, reviewed like drawings; lip sync from each dialogue take (the
  mannequin's mouth and the drawing prompts follow it); the approved sound mixed into shot and project exports; HTTP routes,
  events, MCP tools and a short section in the director's guide.
- **Interface built** (docs/design.md "Audio", "In the interface"): sound lanes on the timeline (cue blocks with waveforms of the
  approved take, drag to move or to change a length, status words on hover, "+ Sound" and a double-click to add or edit), the cue
  editor (a form per kind with a one-line hint, delivery tags explained, the cost of a take, "Ask the director"), takes with play,
  approve, reject, redo and A/B against the one in use (in the editor and in Review), the Voice tab of a character (the voice with a
  sample, a search of the account's voices with previews, a voice designed from a description and auditioned), the sound playing in
  step with the composite (mute switch; stepping and scrubbing silent), the speaker named over the picture and the mouth shapes on
  the mannequin, and the Sound settings with the month's use. Not built: voice settings (stability, speed) per character, a
  Playback menu entry for mute in the desktop app, waveforms for takes still in review on the timeline.
- Later: sung lines with music, voice cloning from a recording, pronunciation dictionaries, ducking music under dialogue.

## Phase 8 — Script-driven production
- A **Script workspace**: write or dictate a screenplay (scenes, action, dialogue, parentheticals); the director breaks
  it down into scenes, shots and cameras, cast, sets, props, dialogue cues, effects and music, and keeps them linked to
  the lines they came from, so changing the script updates the production. *Built (docs/design.md "Script")*: one
  Fountain script per project with versions, elements with ids that survive edits, a summary of scenes, speaking roles and
  places; things made from a line carry its `source` (assets, scenes, shots, cast members, motions, sound cues) and are
  reported stale when the line changes (the person gives a reason for such an edit, which the director reads); the
  `script_get`, `script_update` and `script_link` tools; a director conversation that is the breakdown desk; and the
  screen: scenes with status, the script as a page with a tag for everything each line made, plain-text editing that saves
  by itself. *Still to come*: breaking down a whole script in one pass with a plan the person approves first, a diff
  of what changed (the stale list is by line today), importing a script from a file, and pagination and print.
- Titles and credits from text: title cards, lower thirds, captions and end credits generated from the project.

## Phase 9 — A desktop application
- Animator as an Electron app installed through Portage (`media-gfx/animator`, `dev-util/electron-bin` in the qindaqt
  overlay), its menus in QindaQt's global menu bar (XWayland, `com.canonical.dbusmenu`), the studio started or found
  automatically.

## Order
Phase 1 first (it changes how we work every day), then 2 and 3 (direct manipulation, scenes and cameras), 4 (character + environment workspaces first), 5, 6. Phases 7-9 started 2026-10-22 alongside: sound (backend and interface built), the Script workspace (built), titles and the desktop app.

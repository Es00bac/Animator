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
  (library sheets excepted). Switching focus is explicit.
- **Frame states on the timeline.** Each cel layer row shows per frame: approved drawing, held, in review, drawing now,
  queued, waiting, missing; click a frame to see its drawing, guide and job.
- **Frame notes on ranges.** Select a range on the timeline and a primary frame; write what is wrong and pick an
  intent — *conform* (redraw the primary to fit its neighbours), *replace*, *add frames between*, *retime*, *other* —
  which becomes a note and a director request with the frames attached.

## Phase 2 — Direct manipulation
- **Layers palette** with thumbnails, visibility, lock, order; **click on the canvas selects** the layer (or cast
  member / block) under the pointer.
- **Transform gizmo** (move, scale, rotate, skew handles) on the selected layer at the current frame, keyed, with the
  required "why" prompt on release.

## Phase 3 — Scenes with several cameras
- **A scene is one continuous piece of action**: its cast animation, set (layout blocks, props), lights and duration,
  staged once. **Shots are stretches of a scene seen through one of its cameras** (camera, scene frame range); several
  shots can cover the same moment from different cameras.
- **Multiple shot cameras per scene**, each keyed over the whole scene; a **cut list** row on the scene timeline picks
  which camera is live when (drag cut points); the scene plays as edited, with the live camera highlighted.
- **Free-flying viewport**: move freely in the 3D scene (fly / orbit / pan, WASD + mouse), see every shot camera as a
  frustum with its framing, look through any camera, place a camera from the current view.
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
  is drawn until the person approves the previs.
- **Natural motion tools in the interface:** walk/run with weight shift, pelvis bob and rotation, heel–toe roll, arm
  swing with follow-through, overlapping action on head and markers, jumps with anticipation, squash and landing;
  reach/sit/lean/plant-feet as pose tools (today they exist only as scripts).
- **What the model sees, visible:** for any frame, the exact attachments (guide, side view, labeled copy, light study,
  neighbours with overlays) and the prompt, in the interface.

## Phase 6 — Articulated cut-outs ("stamp" pieces)
- A character can be drawn once as parts (head, torso, upper/lower arms, hands, legs) from its sheet; the rig poses the
  parts directly for small motions, and only frames that need real drawing are generated. Split head layers (done)
  generalize to any part.

## Order
Phase 1 first (it changes how we work every day), then 2 and 3 (direct manipulation, scenes and cameras), 4 (character + environment workspaces first), 5, 6.

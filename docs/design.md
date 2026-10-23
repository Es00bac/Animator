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
                                   │ SQLite docs + content-addressed PNG blobs
                                   └ guide renderer · compositor · ffmpeg export
```

## Production model

| Thing | What it is |
|---|---|
| **Asset** | Library item: `character` (base body in neutral underwear), `outfit`, `accessory`, `prop`, `furniture`, `architecture`, `environment`, `style`, and `composite` (a character wearing outfits/accessories, e.g. *Bob in uniform A*). Each kind has a fixed set of reference-sheet views. A composite or variant lists its `parents`. |
| **View** | One approved image per view key (front, side, back, three_quarter_bust, …). Approving a new image keeps the old one in history and bumps the version. |
| **Project** | A film or episode: ordered shots, fps, output size, global look. |
| **Shot** | One continuous setup: action text, duration (frames), environment, *staging camera* (3D, used for pose guides), *camera move* (2D pans/zooms/roll over the layers), layout blocks, cast and layers. |
| **Cast member** | An asset placed in a shot, with mannequin pose keys and its own cel layer. |
| **Layer** | `background`, `cel` (generated drawings of one cast member), `vector` (shapes and effects; a *title* is a vector layer made from words, see "Titles and credits"), `image` (a still), `guide`. Each has opacity, blend, parallax, cadence (`step`: ones/twos/threes), keyframed transform, effects and optional cycle. |
| **Drawing** | A generated image at one frame of one cel layer. `origin` is `key` or `inbetween`. |
| **Job** | A frozen generation request: prompt + numbered images (references, pose guide, endpoints). Status: waiting → queued → running → review → approved / rejected / failed / cancelled. |
| **Note** | A review annotation pinned to a shot, frame (or range, `frame`…`frame_end`, with the `primary` frame it is mainly about), layer and optional point; verdict good / fix / idea / question; for a range an `intent` (conform / replace / add / retime / other); replies; open/resolved. |

## Animation method

1. **Library first.** Describe a character → generate the hero view → approve → the other
   views are generated *from* the approved hero. Outfits and accessories have their own sheets.
   A composite (*Bob in uniform A*) is generated from the parents' approved views and then is
   itself a reference.
2. **Stage.** Place layout blocks, the staging camera and cast. The director poses the
   mannequin at key frames (presets, walk/run generator, per-joint rotations) and renders
   the guide to check it from the camera.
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
run), brakes into the last and closes with the feet together. **Footsteps**: each foot lands where the pelvis will be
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
the in-between stays within 1.5° and 4 mm of the soles (`thin`). Feet much longer than the legs (penguin, duck) need a
flat-footed waddle (roadmap); until then they are only kept out of the floor.

## Scenes and cameras (`scenes.py`)
A **scene** is one continuous piece of action: `cast` (pose keys in scene frames), `objects`, `lights`,
`environment_id`, `duration`, a list of `cameras` ({id, name, keys}: staging-camera keys in scene frames) and `cuts`
([{camera_id, start, end}] in scene frames). A **shot linked to a scene** carries `scene: {id, camera_id, start}`, its
own `duration`, `layers` and drawings, and `cast_layers` ({cast id: cel layer id}); it stores no cast, set, lights,
environment or staging camera of its own.
- `scenes.resolve(store, shot)` is the shot as everything else sees it: the scene's cast with keys shifted by `-start`
  (each member's `layer_id` from `cast_layers`), objects, lights (keys shifted), environment, and `camera3d` = the linked
  camera's keys shifted by `-start`. `Studio.shot()` and every reader of shots use it.
- `scenes.split(store, view)` writes a resolved view back: the action to the scene (keys shifted by `+start`), the
  camera keys to the linked camera, the rest to the shot; `sync_layers` gives every other shot of the scene a cel layer
  for each new cast member and drops layers of removed members.
- `set_cuts` makes one shot per cut (reusing a shot with the same camera and start), and the project's shot order follows
  the cuts. Editing the action from any shot of a scene edits it for all of them.

## Workspaces and floor plans (`model.WORKSPACES`, `plans.py`)
Each kind of thing is made in its workspace (character, outfit, accessory, prop, environment, style). Items record
`workspace`; a director conversation created with a `workspace` gets a scoped system prompt and the studio refuses its
`library_create` for kinds outside it. An environment carries a **floor plan** (`plans.py` docstring: walls, platforms,
blocks, trees, rocks, asteroids, ground surfaces, named cameras); `stage_plan` turns its solid elements into the shot's
layout blocks (`from_plan` marks them, so staging again replaces rather than duplicates; hand-placed blocks stay),
carrying linked library items and their 3D models, and `plan_camera` keys the staging camera from a plan camera.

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
until the next drawing is exposed; the next drawing then replaces it with the true pose.

### Holdouts (`layer.matte`, image layers)
`matte = {layer_id, objects, grow, invert}` shows another layer's picture (its mapped or placed plate,
rendered for frame f) multiplied by a mask of the listed layout blocks seen through the staging camera at
f: per output pixel, the ray through its center hits any block (each enlarged by `grow` meters) → 1, else 0,
computed at half resolution and bilinearly upscaled (so edges are antialiased). `invert` uses 1 − mask. Put a
holdout above the cel layers so set pieces painted in the plate stand in front of characters (fit the blocks to
the painting with `fit_object`), or invert it to cut a vehicle's windows out of its interior.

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
  browser may cap n lower for speed.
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
- Thin darker edges (≈ 0.55 × the face color) outline each facet. Occluded parts (other bones, layout blocks) are hidden
  (the guide uses a depth buffer; the browser sorts faces far to near).
- Joint markers in the interface are drawn on top; the image sent to the model has no markers or text.

## Stale drawings in the animatic (`compose._stale`, `compositor-plate.js` isStale)
In animatic mode a cel drawing held from frame d is not shown at frame f when it no longer stands for the rig: with J the
head, wrists, elbows, knees and ankles projected at d (carried to f by `carry_matrix` when the layer carries) and at f,
error = max |J_d − J_f| / (vertical span of J_f); above `STALE_POSE` = 0.12 the moving mannequin stands in instead.
Final renders always show the drawings.

## Depth sort (`compose.plate_order`, `web/js/compositor-plate.js` plateOrder)
With `shot.depth_sort`, the cast's cel layers and the set pieces' cut-out layers (image layers with `object_id`) are
re-stacked on every frame, farthest first, in the slots those layers occupy (other layers keep their places). A cel's
depth is its pelvis's camera depth minus 0.25 m (a head part right after its body); a set piece's is the camera depth of
its block's nearest corner. Use it when the camera turns around set pieces or characters pass in front of and behind them.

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
slightly darker horizon-facing fade; layout blocks as flat-shaded light-gray solids with darker
edges. The mannequin follows "Guide mannequin" above, rasterized with a z-buffer
(per-pixel depth shading, facet edges from a face-id buffer so hidden edges never show), the head
ellipsoid ray-cast into the same buffer with a lighter face disc, eyes and a nose cone toward
`facing`. Onion ghosts (other frames) are drawn first at ~30 % opacity in desaturated tones. No
text in the pose guide itself (the labeled copy and the motion strip carry words, for reading only).

## What a drawing job is given (`Studio.freeze`, at most `MAX_IMAGES` = 16)
In this order, most important first, each with a label that says what it is for: the neighbouring drawings placed on
this canvas (an in-between's start and end; a key's nearest approved drawings before and after), the model sheet views,
the **pose guide**, the **motion strip** (`guide.render_motion_strip`: the mannequin at f-3 ... f+3 inside the shot,
one panel per frame on one shared window, this frame outlined, so the model sees where every limb comes from and goes),
each neighbour drawing with its own mannequin drawn over it, the labeled copy, the light study, the **turnaround**
(`guide.render_pose_turnaround`: the same pose three-quarter, side and from above, relative to the shot camera, in one
image), the backdrop, the style sample and a split cel's other part. Extra viewpoints share one image so they cost no
attachment slot; whether more views help or crowd the model is to be measured on real frames (draw the same frames
with and without them and compare). Before 2026-10-22 the cap was 10 and the light study, side
view and backdrop were dropped from most in-betweens.

## API
`animator/server.py` lists every route; the MCP server wraps the same routes as tools. Mutations
publish events (`type`, `agent`, `message`, `data`) on `/api/events` (SSE) for the interface.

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
| **Layer** | `background`, `cel` (generated drawings of one cast member), `vector` (shapes and effects), `image` (a still), `guide`. Each has opacity, blend, parallax, cadence (`step`: ones/twos/threes), keyframed transform, effects and optional cycle. |
| **Drawing** | A generated image at one frame of one cel layer. `origin` is `key` or `inbetween`. |
| **Job** | A frozen generation request: prompt + numbered images (references, pose guide, endpoints). Status: waiting → queued → running → review → approved / rejected / failed / cancelled. |
| **Note** | A review annotation pinned to a shot, frame (or range), layer and optional point; verdict good / fix / idea / question; replies; open/resolved. |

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

## Coordinates and math (Python `compose.py` and the browser compositor must match)

### World and rig
See `animator/rig.py` docstring: meters, +Y up, camera default at +Z looking −Z, screen right
is +X. `rig.solve(pose, body)` is forward kinematics: for each joint in `JOINTS` order,
`R_world = R_parent · R_local`, `P = P_parent + R_parent · (offset · scale)` where
offset scale is `(height·build, height, height)`. The pelvis world rotation is
`Ry(yaw) · R_local(pelvis)` and its position is `root.pos + (0, 0.53·height, 0)`.
`R_local = Ry(sy·y) · Rx(sx·x) · Rz(sz·z)` with sign table `_signs(name)`:
center joints `(+1, +1, −1)`; left joints `(sx, +1, +1)`; right joints `(sx, −1, −1)`;
`sx = −1` for shoulder, elbow, wrist, hip, otherwise `+1`.
Pose interpolation: per-component linear interpolation of joint Euler angles, root position and
yaw, shaped by the ease of the earlier key (`timing.ease`). Expression switches at t = 0.5.

### Staging camera projection
`rig.project(cam, p, W, H)`: basis `fwd = normalize(target − pos)`, `right = normalize(fwd × up0)`
with `up0 = (0,1,0)`, `up = right × fwd`; `focal = (H/2)/tan(fov/2)` (vertical fov);
`sx = W/2 + x/z·focal`, `sy = H/2 − y/z·focal`. The field of view describes the **shot frame**
(`shot.width × shot.height`): project with the shot's W and H to get frame pixels.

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

### Effects
- `shake {amplitude, frequency, start, end}` active for start ≤ f < end, with `t = f/fps`:
  `dx = A·sin(2π·freq·t)`, `dy = A·sin(2π·freq·1.37·t + 1.7)`.
- `flash {f, frames, color}`: overlays `color` over the layer's pixels with opacity
  `1 − (f − f0)/frames` for f0 ≤ f < f0+frames.

### Exposure
A cel layer shows the latest drawing with approved pixels at or before frame f (an x-sheet hold).
`cycle {start, end, until}` re-exposes frames `[start, end)` repeatedly from `end` until `until`.
Opacity = `layer.opacity × keyed opacity`. Blend modes: normal, multiply, screen, add.

### Vector shapes (layer.shapes)
Each shape: `{type, …geometry, fill, stroke, stroke_width, opacity, from, to, keys}` in frame
pixel coordinates. Types: `rect {x,y,w,h,radius}`, `ellipse {cx,cy,rx,ry}`, `line {points}`,
`polyline {points}`, `polygon {points}`, `path {commands: [["M",x,y],["L",x,y],["Q",x1,y1,x,y],
["C",x1,y1,x2,y2,x,y],["Z"]]}`, `text {x,y,text,font_size,align}`, and
`speedlines {cx,cy,count,inner,outer,width,color,seed}` (radial focus lines re-randomized on each
cadence step of the layer). `keys` animates numeric fields: `{field: [{f, v, ease}]}`. `from`/`to`
limit the frames where the shape is visible. Colors are `#rrggbb`; `fill`/`stroke` may be null.

## Registration (drift correction)
The image model drifts in size and placement between drawings even with a pose guide. When a cel
drawing arrives, the studio measures its alpha silhouette (height, lowest point, horizontal center
of the lowest 12 %, the feet) and the mannequin silhouette it was drawn from (frozen with the job),
then scales and moves the drawing so its height equals `register_k ×` the rig's and its feet stand
where the rig's feet are. Corrections over 35 % or silhouettes touching the frame edge are skipped
and reported. The unregistered pixels are kept as `result.raw_blob`. Layers can turn this off with
`register: false`.

## Mannequin look (shared by `guide.py` and `web/js/rig3d.js`)
The mannequin is drawn with **octahedral ("diamond") bones** so the shape itself shows direction and depth, plus the head
ellipsoid with its face disc and nose cone.
- A bone runs from its parent joint P to its joint C (every entry of `rig.JOINTS` with a parent and radius > 0).
  `L = |C − P|`, `d = (C − P)/L`. The square cross-section sits **closer to the parent**: center `S = P + 0.22·L·d`.
  Half-width `w = min(radius·height·build, 0.35·L)` (the bone radius in meters, as in `rig.bones`).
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

## Pose guide image (`guide.py`, `guide_mesh.py`)
Light neutral background (#f2f1ee); floor grid every 0.5 m (thin, light gray) to ±12 m with a
slightly darker horizon-facing fade; layout blocks as flat-shaded light-gray solids with darker
edges. The mannequin follows "Mannequin look" above: octahedral bones rasterized with a z-buffer
(per-pixel depth shading, facet edges from a face-id buffer so hidden edges never show), the head
ellipsoid ray-cast into the same buffer with a lighter face disc, eyes and a nose cone toward
`facing`. Onion ghosts (other frames) are drawn first at ~30 % opacity in desaturated tones. No
text in images sent to the model.

## API
`animator/server.py` lists every route; the MCP server wraps the same routes as tools. Mutations
publish events (`type`, `agent`, `message`, `data`) on `/api/events` (SSE) for the interface.

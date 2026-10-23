# Animator

An agent-operated animation studio. You direct by conversation. **Claude** builds the library,
stages each shot, rigs and animates a 3D mannequin, plans the drawings and reviews them.
**Codex** (GPT-6.1 Sol through your ChatGPT plan) draws every picture. Approved pictures become
the source of truth that every later drawing must follow, which keeps characters, clothes and
places consistent from frame to frame.

```sh
python3 -m animator serve            # then open http://127.0.0.1:8765
```

Talk to the director in the **Director** tab, or open Claude Code in this folder (the project
`.mcp.json` connects it to the studio) and talk to it there. Either way you watch the work happen
live in the browser.

## How a shot gets made

1. **Library.** Describe a character. Codex draws the front view of their base body in a plain
   gray base layer. Once you approve it, the side, back and ¾ bust are drawn *from* that approved
   front. Outfits, accessories, props, furniture, architecture, environments and art styles get
   their own sheets. **Dress** a character to make a composite such as *Bob in Uniform A*: it is
   drawn from Bob's sheet plus the uniform's sheet, and becomes a reference itself. Make a
   **variant** of an environment to return to a place with changes.
2. **Staging.** Each shot has layout blocks (stand-ins for furniture and buildings), a staging
   camera and a cast. Claude poses the mannequin at key frames using presets, a walk/run
   generator and per-joint rotations. The **pose guide**, a render of that mannequin from the
   shot camera, tells Codex exactly where every limb goes. To film one action from several
   directions, make the shot a **scene**: the action is staged once, each camera films all of it,
   and a cut list says which camera is live when (each cut is a shot with its own drawings).
3. **Keys, then in-betweens midpoint first.** Key drawings are made at the extremes. Between two
   approved drawings the studio draws the middle frame first from both ends, plus the
   onion-skinned guide, then splits each half again until the layer's cadence is filled (on ones,
   twos or threes). A drawing never starts before both of its end drawings are approved. Every
   new drawing is then registered to the rig (scaled and placed to match the mannequin's height
   and feet), so the character doesn't pulse in size or slide between frames.
4. **Layers and cheap motion.** Background, character cels, vector effects and stills each have
   their own frame rate, keyframed position/scale/rotation/skew/opacity, blend mode, shake and
   flash effects, and cycles (blinks, walk loops). A 2D camera pans, zooms and rolls over them
   with parallax (multiplane). When the 3D staging camera itself turns (tracking a leap, whip
   pans), backgrounds are **camera-mapped plates**: painted once per direction the camera faces,
   each continuing the ones already approved, pinned in the 3D world and re-projected on every
   frame with feathered seams and motion blur. A cel layer can **carry** its held drawings with
   the rig, so drawings on twos still travel, scale and spin smoothly. The director uses these
   before asking for more drawings.
5. **Review and notes.** New pictures wait in **Review** next to everything the model was given
   (references, guide, end frames), with an A/B flip against the pose guide. Pin notes on the
   frame (*good*, *fix*, *idea*, *question*); the director reads them and redraws.
6. **Export** an MP4 or a PNG sequence, either as the finished frames or as an animatic in which
   mannequins stand in for drawings that don't exist yet.

## The interface

| Area | What it shows |
|---|---|
| Top bar | Workspace switcher (Studio, Characters, Outfits, Accessories, Props, Environments), project and shot, the **production-focus chip** (*Drawing now: <shot>* or *All shots*: pick the one shot the image queue works on; only its drawings are made while library sheets still run and the other shots wait), live agent chips, queue summary, pause/resume, settings |
| Design workspaces | Each kind of thing is designed in its own place: its items (left), the open item's description and reference sheet (centre; for characters also **Body & rig** with a live mannequin preview, and **Markers**; for environments the **Floor plan** area), and a director conversation scoped to that workspace and item (right). `#ws=character&asset=…` in the URL returns to one |
| Library / Shot (left) | Asset cards with sheet progress and lineage; the shot, cast, layer and camera inspector. The **Scene** section is the way into scenes: *Make this a scene* (one action, several cameras: stage it once, each shot becomes a stretch of it seen through one camera; nothing is redrawn), then which cut of the scene the shot is and the scene's shots to go between |
| Composite (centre) | Live layered playback, animatic/final, onion skin, safe areas, click-to-pin notes; a **layers palette** (thumbnails, visibility, lock, drag to reorder) and **click to select** a layer on the picture, then move, scale, rotate or skew it with handles: letting go keys the change at the playhead |
| Rig & staging (centre) | The scene in your own Orbit or Fly view (the shot camera is drawn as a camera with its view cone and path), a look through the shot camera, Set camera from view, onion skin, joint and preset editing, layout blocks. In a **scene** every camera is drawn in its own colour, the one the cut list has live at the playhead at full strength and the others dimmed; click a camera to pick it (Look through, Set camera from view, the lens sliders and the timeline's camera row then act on it), **+ Camera** adds one where you are looking, and the *Cameras* section lists them (live, rename) |
| Reference sheet (centre) | Every view of the selected asset, version history and *what was sent to the model* |
| Director / Activity / Review / Notes / Agents (right) | The conversation; a live feed of every action by every agent; the review queue; notes; agent and queue management |
| Timeline (bottom) | Transport and a dope sheet: one row per layer, each frame coloured by its drawing's status, pose and transform keys, note markers. A strip under each drawing layer shows what every frame shows now (drawn, held, stale, in review, drawing, queued, waiting, failed). Shift-drag selects a range of frames with a primary frame, and **Note on frames…** turns it into a note (with an intent) that can go straight to the director. For a shot in a scene the axis is the scene's and a **Cuts** row sits above the layers: one coloured stretch per cut, named for its camera. Drag the edge between two cuts to move the cut point, click a cut to choose its camera, **Cut here** cuts to another camera at the playhead, **Play scene** plays every cut in turn (the picture, the camera badge and the viewport follow into each shot); hovering says what each thing is and does |

## Who may approve what

**Settings → Review policy** sets, for each class (references, key drawings, in-betweens,
backgrounds), whether approval needs **you**, can come from an **agent**, or is **automatic**.
By default only in-betweens may be agent-approved. Agents cannot change limits, models or the
policy.

## Watching the director work

Open http://127.0.0.1:8765/watch for a non-interactive live view: what the director is doing (its watch
feed, `POST /api/watch`), the shot in focus playing, what each Codex worker is drawing, drawings as they arrive, and
a screening room playing every shot as it currently stands (previews re-rendered whenever a shot changes).

## Agents and accounts

- Image workers run `codex app-server` with your ChatGPT sign-in, the model `gpt-6.1-sol` at
  `max` effort (changeable in Settings) and no shell or sub-agents; your Codex plugins, apps,
  browser and computer use, hooks, web search and MCP servers are switched off for them. API-key variables are removed
  from every child process, so nothing is ever billed to an API account. Each worker is a process
  of about 1 GB: set `image_workers` to what the machine can hold. No extra worker starts while
  less than `min_free_memory_mb` (default 3000) is available, and idle workers above a lowered
  limit are closed.
- Directors run `claude -p` (or `codex exec`) on your subscription. They can use only the studio's
  MCP tools: no shell, no file access, no web.
- See [docs/agents.md](docs/agents.md) to direct from Claude Code or Codex in a terminal, and
  [docs/design.md](docs/design.md) for the production model and the compositing math.

## Data

Everything lives in `~/.local/share/animator/` (or `$ANIMATOR_HOME`): `studio.db` (SQLite
documents), `blobs/` (immutable, content-addressed PNGs), `exports/`, and `events.jsonl` (the
activity log). Start with `--paused` to inspect a studio without starting any queued drawings.

## Command line

```sh
python3 -m animator serve [--port N] [--data DIR] [--paused]
python3 -m animator status | assets [kind] | jobs [status]
python3 -m animator approve JOB | reject JOB [note]
python3 -m animator export SHOT [--format mp4|png] [--mode final|animatic]
python3 -m unittest discover -s tests -v      # offline: fake Codex and Claude, no model turns
```

Requirements, all from Portage: Python 3 with numpy and Pillow, ffmpeg, the Codex CLI and Claude
Code. The browser code is plain ES modules with no external libraries.

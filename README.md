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
live in the browser, or in the [desktop app](#desktop-app) that wraps it.

## How a shot gets made

It can all start from a **script**: write or dictate a screenplay in the Script workspace and the director breaks each scene down into
characters with voices, places, scenes with cameras, staging, dialogue, effects and music, keeping every item linked to the line it came
from, so when you change a line it shows what is out of date and what to update. The steps below are what it does for you.

1. **Library.** Describe a character. Codex draws the front view of their base body in a plain
   gray base layer. Once you approve it, the side, back and ¾ bust are drawn *from* that approved
   front. Outfits, accessories, props, furniture, architecture, environments and art styles get
   their own sheets. **Dress** a character to make a composite such as *Bob in Uniform A*: it is
   drawn from Bob's sheet plus the uniform's sheet, and becomes a reference itself. Make a
   **variant** of an environment to return to a place with changes.
2. **Staging.** Each shot starts with a short **plan**: what it is for, its story moments (every drawing is told the one its frame falls in), what must
   stay planted, and a checklist that says when it is done (the studio measures part of it from the rig, you tick the rest). Each shot has layout blocks
   (stand-ins for furniture and buildings), a staging
   camera and a cast. Claude poses the mannequin at key frames using presets, a walk/run
   generator and per-joint rotations. The **pose guide**, a render of that mannequin from the
   shot camera, tells Codex exactly where every limb goes. To film one action from several
   directions, make the shot a **scene**: the action is staged once, each camera films all of it,
   and a cut list says which camera is live when (each cut is a shot with its own drawings). Props move
   in 3D too: key a cup or a door at frames, or have a character **pick it up**, carry it and **put it
   down**. The hand reaches for it (bending over if it is low), the block follows the hand through walks
   and turns, and it ends up exactly on the floor or the table. A block that moves is left out of
   background pictures and drawn in the hand that holds it, so everything is animated before any
   picture is made.
3. **Previs: you approve the animatic first.** The staged, animated shot plays as a 3D animatic (the mannequins acting on
   the set, seen through the shot camera). **Nothing is drawn for a shot until you have watched its animatic and approved it**
   (*Watch the animatic, then approve it to start drawing*: Play and Approve on the shot's previs banner). The approval covers the
   poses, set, cameras, lights and length; if any of them changes later the banner says what changed and asks again. Only you can
   approve (the director cannot), drawings already queued or being drawn carry on, and library sheets and sound are never held. It
   is a setting (**Settings, Before anything is drawn**) and on by default. The animatic can be **lit**: give a shot a look (sky, fog,
   glow), blocks colours (signs and windows that glow, glass), characters palettes and the shot its lights, and the layout and the mannequins are
   drawn in colour and cel-shaded by them (hard key and fill, an ambient shadow colour, rim highlights, practical lights by position), so the
   colour script, the temperature of the light and what makes a character leave the background are judged in 3D before anything is drawn.
   **Lit / Plain** buttons in the Composite and in Rig & staging choose (a shot with a look or lights is lit by default); exports follow the setting.
4. **Keys, then in-betweens midpoint first.** Key drawings are made at the extremes. Between two
   approved drawings the studio draws the middle frame first from both ends, plus the
   onion-skinned guide, then splits each half again until the layer's cadence is filled (on ones,
   twos or threes). A drawing never starts before both of its end drawings are approved. Every
   new drawing is then registered to the rig (scaled and placed to match the mannequin's height
   and feet), so the character doesn't pulse in size or slide between frames.
5. **Layers and cheap motion.** Background, character cels, vector effects and stills each have
   their own frame rate, keyframed position/scale/rotation/skew/opacity, blend mode, shake and
   flash effects, and cycles (walk loops). Any layer can be **blurred** (depth of field, keyed for a rack focus), **glow** (soft
   light from its bright parts: effects, rims, lamps, moons) and be **smeared by motion blur** as it moves (its keys, the camera, a
   character's path through the staging camera), the same in the preview and the export. A talking character is **split into cels** (body, head, eyes, mouth): the body and
   head hold, and only small mouth and eye drawings are redrawn, each drawn once and shown again wherever the voice makes that
   shape or the eyes blink. A 2D camera pans, zooms and rolls over them
   with parallax (multiplane). When the 3D staging camera itself turns (tracking a leap, whip
   pans), backgrounds are **camera-mapped plates**: painted once per direction the camera faces,
   each continuing the ones already approved, pinned in the 3D world and re-projected on every
   frame with feathered seams and motion blur. A cel layer can **carry** its held drawings with
   the rig, so drawings on twos still travel, scale and spin smoothly. The director uses these
   before asking for more drawings.
6. **Review and notes.** New pictures wait in **Review** next to the pictures the model was given
   (references, guide, end frames), with an A/B flip against the pose guide, and a **What the model sees**
   panel that shows all of it, and the words, in plain language. A drawing is only right if it fits the shot, so every one
   waiting for review (and every background plate) is also shown **in the shot**, exactly where it will sit once approved (*See it in the shot*): approve it
   there, say what is wrong and what to do about it, mark just the part that needs to change (only that part is redrawn; the
   rest stays exactly as it is), or move and resize it. Pin notes on the
   frame (*good*, *fix*, *idea*, *question*); the director reads them and redraws. Every approved drawing remembers what it was made
   from (the pose and camera at its frame, the drawings on either side of an in-between, the model sheet), and when one of those changes
   afterwards the drawing is marked **out of date** with the reason; nothing is redrawn until you press **Redraw outdated drawings**,
   and the new attempts go through review like any other.
7. **Sound.** Characters get voices (ElevenLabs), and a shot or scene gets dialogue, effects, music
   and ambience written as text cues. Each cue becomes takes that wait in Review like drawings (you
   listen and approve); a dialogue take's lip sync moves the mannequin's mouth and tells the drawing
   prompts which mouth shape each frame needs.
7. **Titles and credits.** Words on the picture from templates: opening titles, title cards, lower
   thirds, captions, chapter cards and end credits. Pick a kind, type the words and see them at the
   playhead (Shot tab, **Titles**), or ask the director to add them; the studio chooses a good
   typeface from the fonts installed on your computer and keeps the text inside the title-safe
   area. They fade, slide or type in, and a credits roll climbs at one steady speed. End credits
   are made from the project: your name and roles (Settings), the characters and their voices,
   music and the tools used. Titles are ordinary layers: they are in every export.
8. **Export** an MP4 or a PNG sequence, either as the finished frames or as an animatic in which
   mannequins stand in for drawings that don't exist yet. MP4 exports carry the approved sound mixed
   in, per shot or for the whole project.

## The interface

| Area | What it shows |
|---|---|
| Top bar | Workspace switcher (Studio, Script, Characters, Outfits, Accessories, Props, Environments), project and shot, the **production-focus chip** (*Drawing now: <shot>* or *All shots*: pick the one shot the image queue works on; only its drawings are made while library sheets still run and the other shots wait), live agent chips, queue summary, pause/resume, settings |
| Script workspace | The project's screenplay. Scenes with their breakdown status (not started, partly made, made, needs update), speaking roles and places (left); the script read as a page, where each line carries small tags for what the director made from it (character, voice, place, scene, shot, movement, spoken take, effect, music) and a mark when you changed the line afterwards, or edited as plain Fountain text that saves by itself (centre); a director conversation scoped to the project with the shortcuts *Write the opening scene from my idea*, *Break down this scene* and *Update what changed* (right). `#ws=script&scene=2` in the URL returns to a scene |
| Design workspaces | Each kind of thing is designed in its own place: its items (left), the open item's description and reference sheet (centre; for characters also **Body & rig** with a live mannequin preview, and **Markers**; for environments the **Floor plan** area), and a director conversation scoped to that workspace and item (right). `#ws=character&asset=…` in the URL returns to one |
| Library / Shot (left) | Asset cards with sheet progress and lineage; the shot, cast, layer, **titles** and camera inspector, with the **previs banner** on top (*Watch the animatic, then approve it to start drawing*: **Play animatic** and **Approve previs**; once approved, when, and if the staging changed since, what). The **Scene** section is the way into scenes: *Make this a scene* (one action, several cameras: stage it once, each shot becomes a stretch of it seen through one camera; nothing is redrawn), then which cut of the scene the shot is and the scene's shots to go between |
| Plan (Shot tab) | What a shot is for and when it is done, written once so that it outlasts any one conversation: the purpose, **beats** (its story moments by frame; each is a chip that jumps the playhead, a numbered stretch on the timeline's ruler, and the line “This moment: …” in the prompt of every drawing that falls inside it), **contacts** (which foot or hand must stay planted), key poses, notes on composition, screen direction, timing and layers, and a **Done when** checklist. The studio measures some points itself, live, from the rig (every frame drawn, travels left to right or toward the camera, planted feet do not slide, stays inside the picture or the title-safe area, the length of the shot) and shows a mark and a sentence for each; the rest you judge and tick (*Passes*, *Not yet*, with a note). The director writes and updates the plan and may add notes to what you judge, but never ticks it; a shot is done when every point passes. *Draft the plan from the script* (or *Ask the director to draft it*) sends the request. Every field says what it is for |
| Composite (centre) | Live layered playback, animatic/final, **Lit / Plain** (the 3D stand-ins in colour and light, or the grey guide), onion skin, safe areas, click-to-pin notes; a **layers palette** (thumbnails, visibility, lock, drag to reorder) and **click to select** a layer on the picture, then move, scale, rotate or skew it with handles: letting go keys the change at the playhead |
| Reviewing in the shot (Composite) | **What's happening** (a line over the picture, live: *Drawing Hana f34 and f36 (2 of 5 painters busy) · 1 drawing waits for you at f30 · the director is posing Bob*; each part goes to its frame or tab) and **Follow along** (the playhead jumps to each new drawing as it lands; off by default). A frame being drawn pulses on its layer with its time (*Drawing… 1:12 · usually about 2:30*). **In review** (on by default) shows each drawing waiting for review where it will sit once approved, held and carried like an approved one, with a thin outline and an *In review* chip, also while playing; a **review bar** speaks for the one on screen: **Approve (A)**, **Needs changes… (N)**, **Redraw**, **Reject**, **Edit a part (E)**, **Move or resize**, **Compare (C)** (A/B in place against the current drawing), **What the model sees**, and the previous and next drawing waiting (`[` and `]`). *Needs changes* takes your words and what should happen: edit only a part, redraw it, move or resize it, or ask the director; the words stay with the drawing. **Edit a part** (also for an approved drawing, via *Fix a drawing*) marks it with a brush (eraser, size) or a lasso over the picture and asks for only that part to change: the image model gets a crop, and the studio pastes its answer back under the mark, so nothing outside it can change, to the pixel. The same tool can **match the part's colours to the character sheet** or **take it from another frame**, with no image model. Whatever it makes waits in review, as an A/B against the drawing, and the drawing changes only when you approve (the old version is kept). The director does the same with `job_redraw` and a `region`; its `render_frame` can show candidates |
| Rig & staging (centre) | The scene in your own Orbit or Fly view (the shot camera is drawn as a camera with its view cone and path), a look through the shot camera, Set camera from view, onion skin, joint and preset editing, layout blocks (a block that moves shows its path, and says in plain words who holds it and when, with **Let go here**; a character's **Pick up & put down** section takes a block in a hand and sets it down). In a **scene** every camera is drawn in its own colour, the one the cut list has live at the playhead at full strength and the others dimmed; click a camera to pick it (Look through, Set camera from view, the lens sliders and the timeline's camera row then act on it), **+ Camera** adds one where you are looking, and the *Cameras* section lists them (live, rename). **Motion tools** (the first section of the inspector) stage a character by clicking in the 3D view: *Walk / Run* (click floor points to lay a path, choose a style and a pace or a time), *Turn* (click a point, a block or a character to face), *Sit* (click a block or the floor; *Stand up*) and *Jump* (click where it lands). Each shows its plan on the floor before anything is applied, the footsteps in the left and right colours, says in plain words what is wrong (too fast to walk, a seat too far or too high), applies as an edit with its reason, plays the new motion once, and has an *Ask the director instead* link. Esc leaves a tool; the view works as usual when none is active |
| Reference sheet (centre) | Every view of the selected asset, version history and, for each view's drawing, a **What the model sees** button |
| What the model sees (a panel) | Everything the image model is given for one drawing, in plain words: the numbered pictures (pose guide, motion strip, model sheet views, neighbouring drawings with their mannequins, light study, backdrop, style…), each with why it is given; the exact words, every “Image N” line tied to its picture; and the picture it drew. A drawing that has not started shows a clearly marked **preview** and says what it still waits for. Open it from the timeline (select a frame that has a drawing, then **What the model sees**, or right-click it), from every Review item and from reference-sheet views; `#job=job_…` in the address opens one |
| Sequence review (a dialog) | A run of drawn frames judged together from their pixels, which `shot_qa` never reads: play them (loop, a quarter, a half or full speed, step, slider, the guide over the drawings, a plain ground), see every frame in a strip with flagged ones outlined, and read what the numbers found in plain words: a pop (the figure jumps or changes size or shape by more than its guide), colours that flicker or change, a planted foot that slides, a figure that drifts in size, colours the approved front sheet does not have, a drawing held while the pose moves on, frames with no drawing. A figure the frame cuts off, or that a counter hides, is judged by what shows of it, and what could not be checked is said, with why. Each flag says which frames and how bad, and offers **Note on these frames** (the timeline's range note, started for you) or **Redraw frame N with this note** (the note is yours to change; the old drawing stays until the new one is approved). A drawing's earlier approved versions and redraws waiting for review can be flipped against the one in use, in place (A/B, key B). Open it with **Review** beside *Note on frames…* on a selected range of the timeline, from a layer's right-click menu, or from the Review tab (**Review a sequence**, **In sequence** on a drawing; on a drawing waiting for review it is shown in place, as if approved, among its neighbours and the guide, and a flag on it offers **Reject it, redraw frame N with this note**). The numbers cannot judge acting, appeal or timing; the director gets the same as a contact sheet and flags with `review_sequence`, and a drawing waiting for review comes to it (`job_get`) in its shot: a strip with its neighbours and the guide over them, and checks of whether it pops, flickers, slips, drifts or leaves the guide's pose |
| Director / Activity / Review / Progress / Notes / Agents (right) | The conversation; a live feed of every action by every agent; the review queue; **Progress**: how fast drawings become finished animation (drawings accepted, how many were right the first time, extra tries, time to draw one, wait for a decision, seconds of animation accepted and per hour), each in plain words with what it means and, when it is poor, what to do, for the last day, the last week or all time, for this project or every one; notes; agent and queue management |
| Timeline (bottom) | Transport and a dope sheet: one row per layer, each frame coloured by its drawing's status, pose and transform keys, note markers; a layout block that moves has a row with its keys and a bar for each stretch a character holds it. A one-line previs banner sits above the transport (Play and Approve; one approval covers every cut of a scene). A strip under each drawing layer shows what every frame shows now (drawn, **out of date**, held, stale, in review, drawing, queued, waiting, waiting for previs, failed); a drawing made from something that has since changed (its pose, the camera, a key it was drawn between, the model sheet) is a violet cell with a violet dot on the drawing, says why on hover, and a line above the transport counts them and offers **Redraw outdated drawings** (also on the selected layer, and for a selected range of frames). Shift-drag selects a range of frames with a primary frame, and **Note on frames…** turns it into a note (with an intent) that can go straight to the director. For a shot in a scene the axis is the scene's and a **Cuts** row sits above the layers: one coloured stretch per cut, named for its camera. Drag the edge between two cuts to move the cut point, click a cut to choose its camera, **Cut here** cuts to another camera at the playhead, **Play scene** plays every cut in turn (the picture, the camera badge and the viewport follow into each shot); hovering says what each thing is and does |

### Sound in the interface

- **Writing a sound.** **+ Sound** (or a double-click in a lane) opens the editor for a line of dialogue (who says it, the words, how
  they say it: short phrases such as “whispering” become Eleven v3 audio tags like `[whispers]`, and the editor shows exactly what
  the voice is given), an effect (what you hear, how long), music (the mood) or an ambience (the place, repeating). Each form has a
  one-line hint, says what a take costs, and has **Ask the director**, which sends the same request in words.
- **Takes.** In the editor a cue lists its takes with play buttons and waveforms: approve, reject, redo with a note, bring an
  earlier one back, or **A/B** a new take against the one in use (both play together and one button switches which you hear). The
  same cards, with the same A/B, wait in the Review tab.
- **Voices.** A character's **Voice** tab (Characters workspace) explains what a voice is for and sets it: search ElevenLabs'
  public **Voice Library** (thousands of voices made by real voice actors; filter by gender, age, accent, language and what it is
  for, hear each one, and use it, which adds it to your ElevenLabs account), or search the account's own voices, or describe a
  voice, hear the three ElevenLabs makes, and keep the one you like. The director can cast from the library too and gives you one
  pick per role, with the reason.
- **Playing it.** Approved takes play with the picture from the playhead, with the levels, fades and cuts the export will mix.
  Exports list any sound that has no approved take and will be silent.

`web/js/sound-math.js` holds the arithmetic (what plays when, what a take costs, tags, mouths) and is tested against the
studio's own (`tests/test_sound_ui.py`).

## Desktop app

`electron/` turns the studio into a desktop application: an Electron window around the same localhost studio, with
**File, Edit, View, Playback, Window** and **Help** menus. It has no logic of its own. Each menu command does what the
matching button or control of the interface does (`web/js/desktop.js`), so the app and the browser cannot disagree.

```sh
electron/run.sh        # from a checkout; needs Electron from Portage (dev-util/electron-bin: `electron-44`)
animator               # installed: the launcher that goes with animator.desktop
```

- **The studio.** The app uses `$ANIMATOR_URL` (default `http://127.0.0.1:8765`). If a studio answers there it attaches
  to it and leaves it running when you quit. If none does it starts `python3 -m animator serve --port N` (working
  directory and `PYTHONPATH` are `$ANIMATOR_ROOT`, default the folder above `electron/`; the API-key variables are
  dropped, `ANIMATOR_HOME` passes through), shows a loading window until it answers (30 seconds at most, then an error
  with the end of the log), and stops that studio when you quit (SIGTERM, then SIGKILL after 5 seconds). The studio's
  output goes to `server.log` in the app's folder under `~/.config`. If a studio the app started stops by itself it
  offers to restart it.
- **The global menu bar.** Under a desktop with a global menu bar (Plasma's, QindaQt's) the menus appear there, not in
  the window. Chromium hands its menu to that bar (the `com.canonical.AppMenu.Registrar` and `dbusmenu` D-Bus
  interfaces, through `libdbusmenu-glib`, `dev-libs/libdbusmenu`) only when it runs on X11 (XWayland under a Wayland
  session), so `main.cjs` asks for `--ozone-platform=x11` before anything else. Since Electron 38, though, Electron picks
  its backend itself before any script of the app runs, and takes Wayland whenever a Wayland session is around; only
  the flag on the command line is read in time. A launcher should pass `--ozone-platform=x11` (`electron/run.sh` does);
  when it does not, `main.cjs` starts the app over once with the flag, which costs about a second. Without a global menu
  bar the same menus show in the window. `ANIMATOR_OZONE=wayland` runs natively on Wayland (menus in the window);
  `auto` leaves the choice to Electron.
- **The window.** Its size, place and zoom are remembered (`window.json` beside the log), links to other sites open in
  your browser, and **View, Watch Window** opens the `/watch` page as a second window. The View menu's workspaces
  (Studio, Characters, Outfits, Accessories, Props, Environments) set `#ws=<studio|character|outfit|accessory|prop|environment>`
  in the page's URL hash, which is how the interface's workspace switcher is driven; **File, Open Project** lists the
  studio's projects.
- **Environment.** `ANIMATOR_URL`, `ANIMATOR_ROOT`, `ANIMATOR_HOME` (the studio's data), `ANIMATOR_PYTHON` (default
  `python3`), `ANIMATOR_OZONE`, and for `run.sh` `ELECTRON` (default `electron-44`).
- **Tests.** `python3 -m unittest discover -s tests` also runs `tests/desktop/*.test.cjs` under Node (when `node` is
  installed) with a fake `electron`, a fake page and a real paused studio; no window is ever opened.

## Who may approve what

**Settings → Who approves what** sets, for each class (references, key drawings, in-betweens,
backgrounds, sound takes), whether approval needs **you**, can come from an **agent**, or is **automatic**.
By default only in-betweens may be agent-approved; a director cannot hear a take, so sound is yours to
approve. Agents cannot change limits, models or the policy.

**Previs approval** is yours alone too: with **Settings → Before anything is drawn** on (the default) the engine holds every
drawing of a shot (keys, in-betweens, backgrounds and plates, set-piece cut-outs) until you have approved the shot's previs and the
staging has not changed since. Held drawings show as *waiting for previs approval* (the frame strip, the queue summary); drawings
already queued or being drawn are left alone, and reference sheets and sound are never held.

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
- Sound is made by ElevenLabs. Its API key stays on the desktop host (`elevenlabs_host`, default
  `qinda`; `local` for a machine that has the key itself): every request runs there through a small
  proxy over ssh, so the key never reaches the studio, its logs or the agents. `elevenlabs_month_chars`
  caps what the studio may spend a month (0 = no cap); only you change these settings.
- See [docs/agents.md](docs/agents.md) to direct from Claude Code or Codex in a terminal, and
  [docs/design.md](docs/design.md) for the production model and the compositing math.

## Data

Everything lives in `~/.local/share/animator/` (or `$ANIMATOR_HOME`): `studio.db` (SQLite
documents), `blobs/` (immutable, content-addressed PNGs and mp3/wav takes), `exports/`, and `events.jsonl` (the
activity log). Start with `--paused` to inspect a studio without starting any queued drawings. A quality-reel run keeps its own studio data,
in the same layout, under `~/.local/share/animator-reel/<name>` (open one with `serve --data` on another port, `--paused`).

## Command line

```sh
python3 -m animator serve [--port N] [--data DIR] [--paused]
python3 -m animator status | assets [kind] | jobs [status]
python3 -m animator approve JOB | reject JOB [note]
python3 -m animator export SHOT [--format mp4|png] [--mode final|animatic]
python3 -m animator reel build|bundle|run|report|compare ...   # the quality reel, below
python3 -m unittest discover -s tests -v      # offline: fake Codex, Claude and ElevenLabs, no model turns
```

### The quality reel

Which of the pictures a drawing is given (the model sheet's views, the motion strip, the turnaround, the anchors, the detail sheets...) help the
image model and which only crowd it? The **quality reel** is a repeatable 24-second reel of the hard cases (a line of dialogue on split cels, a
planted walk, a head turn in close-up, a hand lifting a mug, a jump, a camera move behind a pillar) that is drawn once for each **context
strategy**, measured by the studio's own checks and judged by you side by side. It runs in a sandbox data directory of its own, never in your
studio (real runs go under `~/.local/share/animator-reel/NAME`, never `/tmp`).

| Command | What it does |
|---|---|
| `reel build --data DIR [--bundle B] [--shots 2,5]` | the library, the project and the six shots, staged with the studio's motion tools and planned with acceptance criteria; no picture, the same documents every time |
| `reel run --data DIR --strategy NAME [--bundle B] [--shots ..] [--workers N] [--remote host:N] [--sheets-only]` | builds the reel, sets the sandbox's review policy to auto, plans every drawing (`fill_motion`, face plans), lets the engine draw it all, waits, exports `reel.mp4` and writes `report.json` and `report.md` |
| `reel bundle --data DIR --out B` | saves the approved library, the dialogue take and the backgrounds, so that every run has the same designs, voice and sets (make the first one with `reel run --sheets-only`, then bundle) |
| `reel report --data DIR` | measures what a data directory holds again and rewrites the report |
| `reel compare DIR... [--out O]` | a table of the runs and one video with a labelled tile for each strategy |

The project setting `context` (yours alone to set) names the strategy: `full` (everything: today's behaviour and the default), `lean` (the hero
view, the pose guide and the endpoints only), and one ablation each: `no_motion_strip`, `no_turnaround`, `no_anchors`, `one_view`,
`no_detail_sheets`. The report counts the sequence review's flags by kind and severity, the plan's criteria as measured, how well each drawing
follows its pose guide and how far its colours stray from the approved sheet, what was drawn and what failed, and the time. **These numbers
find faults; they cannot judge acting, appeal or timing, and a run with fewer flags is not therefore better. Your eyes decide.** See
[docs/design.md](docs/design.md) "Quality reel".

Requirements, all from Portage: Python 3 with numpy and Pillow, ffmpeg (with ffprobe), the Codex CLI
and Claude Code, ssh to the desktop for sound, and for the desktop app Electron 44 (`dev-util/electron-bin:44`).
The browser code is plain ES modules with no external libraries.

## License

SPDX-License-Identifier: GPL-3.0-or-later. Licensed under the GNU General Public License, version 3 or later; see [COPYING](COPYING).

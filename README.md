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

1. **Library.** Describe a character. Codex draws the front view of their base body in a plain
   gray base layer. Once you approve it, the side, back and ¾ bust are drawn *from* that approved
   front. Outfits, accessories, props, furniture, architecture, environments and art styles get
   their own sheets. **Dress** a character to make a composite such as *Bob in Uniform A*: it is
   drawn from Bob's sheet plus the uniform's sheet, and becomes a reference itself. Make a
   **variant** of an environment to return to a place with changes.
2. **Staging.** Each shot has layout blocks (stand-ins for furniture and buildings), a staging
   camera and a cast. Claude poses the mannequin at key frames using presets, a walk/run
   generator and per-joint rotations. The **pose guide**, a render of that mannequin from the
   shot camera, tells Codex exactly where every limb goes.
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
6. **Sound.** Characters get voices (ElevenLabs), and a shot or scene gets dialogue, effects, music
   and ambience written as text cues. Each cue becomes takes that wait in Review like drawings (you
   listen and approve); a dialogue take's lip sync moves the mannequin's mouth and tells the drawing
   prompts which mouth shape each frame needs.
7. **Export** an MP4 or a PNG sequence, either as the finished frames or as an animatic in which
   mannequins stand in for drawings that don't exist yet. MP4 exports carry the approved sound mixed
   in, per shot or for the whole project.

## The interface

| Area | What it shows |
|---|---|
| Top bar | Workspace switcher (Studio, Characters, Outfits, Accessories, Props, Environments), project and shot, live agent chips, queue summary, pause/resume, settings (including **Sound**: on or off, recordings at once, the monthly allowance, the voice model, and what has been spent) |
| Design workspaces | Each kind of thing is designed in its own place: its items (left), the open item's description and reference sheet (centre; for characters also **Body & rig** with a live mannequin preview, **Markers**, and **Voice**: the voice they have with a sample to play, a search through the ElevenLabs account's voices with previews, and a voice designed from a description, auditioned and kept; for environments the **Floor plan** area), and a director conversation scoped to that workspace and item (right). `#ws=character&asset=…` in the URL returns to one |
| Library / Shot (left) | Asset cards with sheet progress and lineage; the shot, cast, layer and camera inspector |
| Composite (centre) | Live layered playback, animatic/final, onion skin, safe areas, click-to-pin notes; a **layers palette** (thumbnails, visibility, lock, drag to reorder) and **click to select** a layer on the picture, then move, scale, rotate or skew it with handles: letting go keys the change at the playhead. Play also plays the shot's approved **sound** in step with the picture (the speaker button next to Loop mutes it; stepping and scrubbing stay silent); a chip names who is speaking, and the mannequin's mouth follows the recording |
| Rig & staging (centre) | The scene in your own Orbit or Fly view (the shot camera is drawn as a camera with its view cone and path), a look through the shot camera, Set camera from view, onion skin, joint and preset editing, layout blocks |
| Reference sheet (centre) | Every view of the selected asset, version history and *what was sent to the model* |
| Director / Activity / Review / Notes / Agents (right) | The conversation; a live feed of every action by every agent; the review queue (pictures to look at, and sound takes to **listen** to: waveform, play, A/B against the take in use); notes; agent and queue management (drawings and sound have separate queues) |
| Timeline (bottom) | Transport and a dope sheet: one row per layer, each frame coloured by its drawing's status, pose and transform keys, note markers. A strip under each drawing layer shows what every frame shows now (drawn, held, stale, in review, drawing, queued, waiting, failed). Shift-drag selects a range of frames with a primary frame, and **Note on frames…** turns it into a note (with an intent) that can go straight to the director. Under the layers, three **sound lanes** (dialogue, effects, music and ambience) hold the shot's sounds as blocks at their start frames, with the approved take's waveform and its state (no take yet, being recorded, ready to review, approved, out of date): drag a block to move it, drag the end of an effect or a piece of music to change its length, double-click to edit, **+ Sound** to add one |

### Sound in the interface

- **Writing a sound.** **+ Sound** (or a double-click in a lane) opens the editor for a line of dialogue (who says it, the words, how
  they say it: short phrases such as “whispering” become Eleven v3 audio tags like `[whispers]`, and the editor shows exactly what
  the voice is given), an effect (what you hear, how long), music (the mood) or an ambience (the place, repeating). Each form has a
  one-line hint, says what a take costs, and has **Ask the director**, which sends the same request in words.
- **Takes.** In the editor a cue lists its takes with play buttons and waveforms: approve, reject, redo with a note, bring an
  earlier one back, or **A/B** a new take against the one in use (both play together and one button switches which you hear). The
  same cards, with the same A/B, wait in the Review tab.
- **Voices.** A character's **Voice** tab (Characters workspace) explains what a voice is for and sets it: search the account's
  voices and hear each one, or describe a voice, hear the three ElevenLabs makes, and keep the one you like.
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
activity log). Start with `--paused` to inspect a studio without starting any queued drawings.

## Command line

```sh
python3 -m animator serve [--port N] [--data DIR] [--paused]
python3 -m animator status | assets [kind] | jobs [status]
python3 -m animator approve JOB | reject JOB [note]
python3 -m animator export SHOT [--format mp4|png] [--mode final|animatic]
python3 -m unittest discover -s tests -v      # offline: fake Codex, Claude and ElevenLabs, no model turns
```

Requirements, all from Portage: Python 3 with numpy and Pillow, ffmpeg (with ffprobe), the Codex CLI
and Claude Code, ssh to the desktop for sound, and for the desktop app Electron 44 (`dev-util/electron-bin:44`).
The browser code is plain ES modules with no external libraries.

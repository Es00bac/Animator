# Animator — agent and contributor rules

Animator is an agent-operated animation studio: a localhost Python server (`animator/`),
a browser interface (`web/`), an MCP server that lets Claude Code or Codex direct it, and Codex
`app-server` image workers. Read `docs/design.md` (model and math contract) and `docs/agents.md`
(directing the studio) before changing anything.

## Source of truth
- Hub: `qinda:~/git/Animator.git`. Fetch and fast-forward before laptop work; keep uncommitted
  work; push finished work to the hub.
- Software is installed only through Portage. Runtime needs: Python 3 with numpy and Pillow,
  ffmpeg (with ffprobe), Codex CLI, Claude Code CLI, and ssh to the desktop for ElevenLabs sound. No pip/npm, no CDN scripts,
  no vendored binaries; the browser code is vanilla ES modules.

## Quota and safety
- Codex image generation is included in the person's plan; director turns use their Claude or
  ChatGPT plan. Tests must never start a model turn (speed, determinism): use
  `tests/fake_codex.py` and `tests/fake_claude.py`. Start inspection servers with `--paused`.
- Never read, copy or log credentials. Child processes drop `OPENAI_API_KEY`, `CODEX_API_KEY`,
  `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` so subscriptions, never API billing, are used.
- Sound uses ElevenLabs credits, and its API key exists only on the desktop host `qinda` (`~/Adulting/api-keys.env`): the
  studio reaches it only through the small ssh proxy of `animator/elevenlabs.py` (docs/design.md "Audio"). Never read the key
  file on the laptop, never print or log it. Tests use `tests/fake_elevenlabs.py` and never touch the network; a live check goes
  on a throwaway studio (`serve --port N --data "$(mktemp -d)" --paused`), never on the person's data, and spends little.
- Codex image workers get no shell, no sub-agents and refuse every approval request.
- The quality reel (`animator/reel.py`, docs/design.md "Quality reel") is a sandbox: it runs only in a data directory of its own
  (`~/.local/share/animator-reel/<name>`), never in the person's studio and never on /tmp (a small shared tmpfs); `context` (what a drawing
  is given) is the person's setting like the review policy. Its tests use the fakes.
- The person owns limits, models and the review policy; agents cannot change them via the API.

## Production invariants
- Approved images are immutable content-addressed PNG blobs. A job freezes its prompt and the
  exact blob hashes when it is queued. Rejected images never become references or endpoints.
- A drawing whose endpoints lack approved pixels must not run. Hero views precede other views;
  composites wait for their parts.
- Do not claim the model's consistency is guaranteed; references and guides improve it.
- `animator/rig.py` and `web/js/rig3d.js` implement the same math, as do `animator/compose.py`
  and `web/js/compositor.js`. Change both sides together and follow `docs/design.md`. That includes the face
  frame and the glue that place a mouth or eyes drawing on the head drawing that shows (`rig.face_view`, `face_similarity`,
  `compose.face_glue`, `face_stand` and `rig3d.js` `faceAt`, `compositor-plate.js` `faceGlue`, `faceStand`; `tests/test_face_layers.py`
  runs both under node).
- The lit animatic has three renderers that draw one picture: `animator/lit_render.py` (with `lit.py`, `lit_geom.py`), `web/js/lit-cpu.js` (with
  `lit-data.js`, `lit-geom.js`, `lit-shade.js`) and `web/js/lit-gl.js` (WebGL2, which writes `lit-shade.js`'s constants into its shaders), and
  `compose.lit_plan` has its twin in `compositor-lit.js`. Change them together and follow `docs/design.md` "Lit look"; `tests/test_lit.py` runs the
  data, the characters' triangles, the plan and the whole picture of `lit-cpu.js` against Python under node. The GPU one is looked at in headless
  Firefox (`web/frame-test.html?lit=1` against `compose.render_frame(look="lit")`). The grey guides stay as they are: a shot with no look and no
  lights must render exactly as before.

## Verify
```sh
python3 -m unittest discover -s tests -v
python3 -m animator serve --port 8765        # then open http://127.0.0.1:8765
```
Before reporting interface work, look at a headless screenshot:
`/opt/qindafox/firefox --headless --new-instance --profile "$(mktemp -d)" --window-size 1600,1000 --screenshot out.png http://127.0.0.1:8765/`.

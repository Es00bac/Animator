# Directing the studio with agents

The studio is operated by a *director* agent: Claude Code (default; it is the better animator and rigger) or Codex.
The director never draws pixels. It calls the studio's **MCP tools** to build the library, stage shots, pose the
mannequin, plan drawings and review; Codex image workers draw the pictures from the jobs it queues. Both agents run on
the person's own subscriptions: nothing here uses an API key.

```
 person ─ Director tab ─► studio server ─► claude -p / codex exec ─► python3 -m animator mcp ─► studio HTTP API
 person ─ Claude Code or Codex in a terminal ─────────────────────► python3 -m animator mcp ─► studio HTTP API
```

`python3 -m animator mcp` is a thin MCP server (JSON-RPC over stdio) that wraps the studio's HTTP API. Every request it
sends carries `X-Animator-Agent: $ANIMATOR_AGENT`, so the Activity feed shows who did what. If the studio is not running
it is started in the background (`python3 -m animator serve`, detached, logging to `<data>/server.log`) and the tool call
waits up to 10 s for it. Environment: `ANIMATOR_URL` (default `http://127.0.0.1:8765`), `ANIMATOR_AGENT` (default
`claude`), `ANIMATOR_HOME` (data directory), `ANIMATOR_INSTRUCTIONS=0` (omit the built-in usage hints).

## From Claude Code in a terminal

`.mcp.json` at the repo root registers the server, so any Claude Code session opened in this repo can direct the studio:

```sh
cd ~/work_space/Animator
claude                      # approve the project MCP server "animator" the first time
```

Allow the tools once with `/permissions` (add `mcp__animator`) so it does not ask before every call, then talk to it:
"Create Bob, a tall man in his thirties with short brown hair, and make his reference sheet." The server's usage hints
load automatically; `studio_guide` returns the full director's guide. Start `claude` from the repository root: the server runs as
`python3 -m animator mcp` from there, so the same file works in any checkout (laptop or qinda).

## From Codex in a terminal

Add this to `~/.codex/config.toml` (or print it for the current checkout with `python3 -m animator mcp-config --codex`):

```toml
[mcp_servers.animator]
command = "python3"
args = ["-m", "animator", "mcp"]
startup_timeout_sec = 30
tool_timeout_sec = 180
default_tools_approval_mode = "approve"

[mcp_servers.animator.env]
PYTHONPATH = "~/work_space/Animator"
ANIMATOR_AGENT = "codex"
```

Check it with `codex mcp get animator`. Codex is a fine director for library work, review and planning; Claude is better
at posing the rig, so prefer Claude for pose and animation passes.

## From the Director tab

The tab keeps conversations ("director sessions"). Each message you send runs one headless turn of the chosen CLI and
resumes the same conversation next time. The studio stores sessions in the `directors` collection and publishes
`director.message` / `director.state` events; the agent's chip shows idle / working / error / stopped. Messages carry a
`[Studio context: ...]` line (open project, shot, frame, selection). **Stop** terminates the turn. At most `max_directors`
(Settings, default 2) turns run at once; a session handles one message at a time.

Settings used: `director_backend` (`claude` | `codex`), `director_model` (empty = the CLI's default; a lighter model such
as `sonnet` saves plan quota), `claude_command`, `codex_command` (a string split like a shell would, or a list),
`max_directors`, `director_host`, `director_root`. Only the person can change them.

**Running the director on another machine** (`director_host`): `"local"` (the default) runs each turn here. An ssh host
name runs it there instead, with that machine's Claude Code or Codex login: the studio and its data stay where they are,
each turn is `ssh -T <host> 'mkdir -p ~/.cache/animator-director/<id> && cd … && exec env -u <API keys> … claude -p …'`
(stdin and stdout pass through, so it streams like a local turn), and its MCP server is the Animator code on that host
(`director_root`, default `/usr/share/animator`) talking to this studio by its URL. Use it when the studio runs on a
server whose CLI is not signed in but the person's own machine is; the studio must listen on an address that machine can
reach. A host that names this machine counts as local.

### What is run

Claude Code, per turn (`--session-id <uuid>` on the first turn, `--resume <uuid>` after):

```
claude -p --output-format stream-json --verbose --mcp-config <data>/work/director-<id>/mcp.json --strict-mcp-config
       --allowedTools mcp__animator --disallowedTools Bash,Edit,MultiEdit,Write,NotebookEdit,Read,Glob,Grep,WebFetch,WebSearch,Task,Agent
       --permission-mode dontAsk --disable-slash-commands --append-system-prompt "<director_prompt.md + agent id>"
       (--session-id <uuid> | --resume <uuid>) [--model <director_model>]        # prompt on stdin
```

`-p` with `stream-json` (which requires `--verbose`) gives one JSON event per line. `--mcp-config` plus
`--strict-mcp-config` expose only the animator server, never the person's other servers. `--allowedTools mcp__animator`
pre-approves every studio tool; `--permission-mode dontAsk` denies anything else without prompting (nobody can answer a
prompt), and `--disallowedTools` takes shell, file, web and sub-agent tools out of the director's reach.
`--disable-slash-commands` skips the skill catalogue (fewer tokens per turn). The working directory is `<data>/work/director-<id>`; the
environment loses `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` (and OpenAI keys, cloud-provider switches and the parent
Claude Code session's variables) and gains `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1` / `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`.

Codex, per turn (`exec resume <thread_id>` after the first; the prompt is read from stdin through `-`):

```
codex exec [resume <thread_id>] --json --skip-git-repo-check --ignore-user-config
      -c sandbox_mode="read-only" -c approval_policy="never" -c web_search="disabled"
      -c features.<multi_agent|shell_tool|unified_exec|apps|plugins|browser_use|computer_use|image_generation|view_image|in_app_browser>=false
      -c developer_instructions="<director_prompt.md + agent id>"
      -c mcp_servers.animator.command=... -c mcp_servers.animator.args=[...] -c mcp_servers.animator.env={...}
      -c mcp_servers.animator.default_tools_approval_mode="approve" [-m <director_model>] -
```

`--json` prints events as JSONL (`thread.started`, `item.completed` agent messages, `mcp_tool_call` items, `turn.completed`
/ `turn.failed`). `--ignore-user-config` keeps the person's own Codex plugins, MCP servers and model preference out of the
director (set `director_model` to choose a model); with the shell, sub-agent, browser and image features off, the
only things the director can do are the studio's MCP tools. `default_tools_approval_mode="approve"` stops Codex from
waiting for approvals nobody can give. `OPENAI_API_KEY` / `CODEX_API_KEY` are removed from the environment.

### When something goes wrong

The session shows a system message with the CLI's own error. "Not logged in": run `claude` (or `codex login`) once in a
terminal and sign in with the subscription account. "The studio tools did not connect": see `<data>/server.log` and run
`python3 -m animator mcp` by hand. A Claude conversation the CLI no longer knows is replaced by a fresh one on the next
message (the studio's own state is unaffected).

## Tools

101 tools; names are grouped by prefix, and each description teaches its conventions (rig angles, cheap motion before
drawn motion, "always `render_guide` before drawing", "references must be approved before use", review policy).

| Group | Tools |
|---|---|
| Studio | `studio_overview`, `studio_guide`, `say`, `set_status`, `settings_get` |
| Library | `library_list`, `library_get`, `library_create`, `library_update`, `library_model`, `request_sheet`, `create_composite`, `create_variant` |
| Projects, shots, scenes | `project_list`, `project_create`, `project_update`, `shot_create`, `shot_get`, `shot_update`, `scene_create`, `scene_from_shot`, `scene_get`, `camera_add`, `scene_camera_key`, `scene_cuts` |
| Cast, rig | `cast_add`, `cast_update`, `cast_remove`, `pose_set`, `pose_preset`, `pose_delete`, `pose_walk`, `pose_turn`, `pose_jump`, `pose_get`, `pose_reach`, `pose_look`, `pose_sit`, `pose_stand`, `pose_plant`, `pick_up`, `put_down`, `rig_info` |
| Cameras, blocks | `camera3d_key`, `camera_key`, `camera_key_delete`, `object_add`, `object_update`, `object_key`, `object_fit`, `object_delete`, `stage_plan` |
| Layers | `layer_add`, `layer_update`, `layer_reregister`, `layer_delete`, `layer_key`, `layer_key_delete` |
| Titles, credits | `title_add`, `title_update`, `credits_generate` |
| Drawing | `draw_key`, `plan_inbetweens`, `fill_motion`, `clear_drawings`, `part_layer`, `depth_order`, `paint_background`, `paint_plates`, `draw_prop` |
| Jobs, review | `jobs_list`, `job_get`, `review_queue`, `job_approve`, `job_reject`, `job_redraw`, `job_cancel`, `job_retry`, `job_bump` |
| Sound | `voices_list`, `voice_design`, `voice_save`, `audio_cue_add`, `audio_cue_update`, `audio_cue_delete`, `audio_take`, `audio_list`, `audio_quota` |
| Script | `script_get`, `script_update`, `script_link` |
| Notes | `notes_list`, `note_add`, `note_reply`, `note_resolve` |
| Seeing, output | `shot_qa`, `review_sequence` (a contact sheet of consecutive frames as MCP image content, at most 1280 px wide, with the flags as text), `render_guide`, `render_frame`, `view_image` (PNG as MCP image content, at most 1024 px wide), `export_shot` |

Scenes: `scene_get` returns the scene with the shot behind every cut (`cuts[].shot_id`) and the shots kept aside; `scene_cuts`
answers with `created` (new shots) and `aside` (shots no cut uses now, with their drawing counts). Frames of a scene's cameras
and cuts are scene frames. The person edits cameras and cuts in the interface too (their changes reach you with their
reasons at the start of your next turn); only they choose the shot in production, which limits the image queue to that shot.

Face layers: `part_layer` splits a cast member into cels: the `head` over the body, then `eyes` (with the brows) and `mouth`, drawings
laid on the head, stacked body, head, eyes, mouth (docs/design.md "Split cels and face layers"). Draw the body and the head first (a face
layer refuses until the head has a drawing); then `fill_motion` on the mouth and eyes layers plans a drawing only where the lip-sync shape, a blink, an
expression or the head layer's drawing (another one than the part in force was cut from) changes, and shows an earlier drawing again where the same shape was cut from the head drawing under it:
its answer lists `frames` (drawn: one key job each), `jobs` and `reused` (frames that show a picture made for another: no job, no cost). `cast_update`
with `blinks` (frames) or `auto_blinks` (one every 2 to 5 seconds and on head turns) says when the eyes shut. The head and body layers then hold while the
character talks: `fill_motion` asks nothing of them for a mouth or an expression. A face layer has no in-betweens (`plan_inbetweens` refuses it), shows
nothing while the head drawing shows the face turned away, and a mouth or eyes drawing is an edit of the head drawing it sits on: the studio marks a generous
region of that drawing's face (from the rig, so it is not where the mannequin's features are but where the region covers the drawing's own) and the image model redraws only
that, from a crop of the head drawing (never the mannequin); what is kept is the picture under the mask, in the head drawing's own pixels and with its placement. So it sits exactly where the
drawing's own mouth or eyes are, moves with that head drawing (and is cut to its outline), and is shown on that head drawing only: a new head drawing needs parts of its own,
and a head drawing drawn again flags its parts as outdated. Review a part in place, on its head, like any drawing.
The person sees the same in the timeline: each hold of a mouth or eyes row says what it shows, and the strip marks a frame that shows another mouth than
the voice makes.

Props that move: `object_key` keys where a layout block is and how it turns at a frame (it moves between keys like a camera);
`pick_up` has a character take a block in a hand at a frame (the arm reaches for it over the frames before, bending over when it
is low, and from then on the block follows the hand through walks and turns) and `put_down` sets it on the floor or on another
block (`onto`, or `at` [x, z]) upright. Walk the character within arm's reach first and stand them still to pick up or put down;
a block out of reach is refused with how far it is. A block that moves or is held is left out of background pictures and is drawn
in the hand that holds it; one that must be a drawn layer of its own is asked for with `draw_prop` and moved with `layer_key`.

Titles and credits: `title_add` puts words on the picture from a template (opening_title, title_card, lower_third, caption,
chapter_card, end_credits) as a vector layer that every export includes; `title_update` changes its words, style, timing or
animation; `credits_generate` makes the end credits from the project (the person's name and roles from Settings, the
characters and the voices that speak them, music, the tools used) in a shot of their own as long as the roll needs. The person
does the same in the Shot tab's Titles section, whose "Ask the director" button sends the request in words. Their name and
roles (`credits_name`, `credits_roles`) are theirs to set: agents can read them and cannot change them.

Colour and light in 3D: a shot (or scene) `look` (`shot_update`: sky `[top, horizon]`, fog `{color, near, far}`, bloom 0..1, merged by key), block `color`,
`emissive` and `opacity` (`object_add`, `object_update`), a cast member's `palette` (`cast_update`: skin, hair, body, accent) and the light rig make the
animatic a lit picture: mannequins in their palettes and blocks in their colours, cel-lit by the lights (hard key and fill, an ambient shadow colour, rim
highlights, practical lights by position), emissive blocks glowing, glass blended, a sky gradient, distance fog and bloom. It is the default for a shot that has a
look or lights (`render_frame` and the exports follow; the studio setting `animatic_look` and the person's Lit / Plain buttons choose otherwise), and "Lit look" in
`docs/design.md` has the arithmetic. A cut of a scene may have a `look` and `lights` of its own (`scene_cuts`). The pose guides the image model receives stay grey.

Previs: nothing is drawn for a shot until the person has watched its 3D animatic and approved it (setting `require_previs`, on by
default, only the person changes it). Stage and animate the whole shot first (poses, set blocks, the staging camera, lights), check it
with `render_frame` and `shot_qa`, then tell the person it is ready and ask them to press Play and Approve on the shot's previs banner.
`shot_get` carries `previs_state` (`status` none / approved / changed, `ok`, what `changed`, how many drawings are `held`, and a `text` in
plain words to relay). Until it is approved and current the studio holds every drawing of the shot (`draw_key`, `plan_inbetweens`,
`fill_motion`, `paint_background`, `paint_plates`, `draw_prop`) as waiting for previs approval: the request is accepted but nothing starts,
so do not queue before the approval. Work already queued or being drawn carries on when the staging changes; library sheets and sound are
never held. You cannot approve it (the studio answers 403 and says to ask the person); in a scene one approval covers all its cuts.

Shot plans (docs/design.md "Shot plans"): a shot's intent and its definition of done, kept on the shot so that it outlasts any one conversation. Write it
with `shot_update` (`plan`: purpose, beats, composition, screen direction, contacts, key poses, timing, layer strategy, acceptance) before you stage or draw, and keep it
current; `shot_get` shows it. Fields are merged by field (a list you send replaces that list; acceptance is merged by criterion id, so send only what you add or change), and
every beat that covers a frame is told to the drawing of that frame as "This moment: ...". Acceptance criteria are *measured* (`check` type coverage, direction, contacts, framing
or duration: the studio works them out from the rig and the shot, no pictures) or *judged* (only the person ticks them: you may add a note saying what you saw, and are refused
with a 403 if you tick one, or remove or clear one the person ticked; rewording a ticked one asks them again).
`shot_qa` answers each as pass, fail or unknown with the reason, under `acceptance`; a shot is done when all pass. A wrong plan or check comes back as an error that says what
was expected, so the details are not repeated in the tool list.

Outdated drawings and throughput: every approved key and in-between remembers what it was drawn from (the pose, body and camera at its
frame, the drawings an in-between was drawn between, the model sheet views it was given). `shot_qa` lists per cast layer the drawings
that are `outdated`: `count`, `frames` and `reasons` (`why` pose / body / camera / endpoint / design, a `text`, the `frames` it applies to
and the `job_ids` that drew them). When your own edit leaves drawings behind, say which and why; redraw them with `job_redraw` (the
reason as the note, keys before the in-betweens drawn from them) only when the person wants the drawings to follow the change. They have a
"Redraw outdated drawings" button on the timeline that does the same in the right order (an in-between waits for the new version of the key
it is drawn from, and review and the previs gate apply as ever). Drawings from before this was recorded are never listed, and nothing is
ever redrawn on its own. `studio_overview` has a `throughput` line (drawings approved of those asked for, the share right the first time,
accepted seconds of animation, typical drawing and review times, over the last 24 hours); the person's Progress tab has the numbers and
what to do when one is poor. A low first-time rate means fix the cause (model sheet, pose guide, directions) before drawing more.
Reviewing a run of drawings: `shot_qa` compares the rig's poses and never reads a drawing, so a figure that turns from red to
blue between frames passes it. `review_sequence` (`shot_id`, `layer_id`, `start`, `end` of at most 48 frames, `overlay`) reads the
pixels of the drawings the layer actually shows over those frames, placed as the compositor places them, against the rig's own
silhouette and planted feet, and answers with a contact sheet (consecutive frames, each numbered, flagged ones outlined and tagged)
and a list of flags: where (frames), what (pop, colour flicker, foot slip, size drift, off-model colours, a pose off the guide, a drawing held while the pose moves on, no drawing), how bad (high,
medium, low), a sentence, and a suggested redraw: the drawing's own frame number, the `job_id` for `job_redraw` when it has one (else
`draw_key` with the note as `direction`; a held drawing is answered with `plan_inbetweens` between it and the next one), and a note to
send. A figure the frame cuts off or that something stands in front of is judged by what shows of it, and what could not be checked, with
why (a figure out of the picture, too few drawings to tell a typical one by, no foot on the floor), is in the summary: read it before
trusting "nothing flagged". Look at the sheet first; the numbers cannot judge acting, appeal or timing,
a flag is a place to look, and the person decides. The studio's own thresholds are in docs/design.md "Sequence review". Run it after
a stretch is approved and before `export_shot`, not on single frames. The person sees the same in the interface (Sequence review).

A drawing in review is judged the same way, as a frame of its shot and never alone: `job_get` of a key, in-between or edit in `review` returns
the job as before, then a strip (the drawing placed as if approved, three frames either side as the layer exposes them, the frames as
drawn and again with the pose guide over them; the drawing under review outlined in blue) and its checks in words: does it pop, flicker,
slip or drift against its neighbours, and does its pose follow the guide at its frame (`ok`, `flag`, `not checked`, or a `note` that
frames held beside it want drawings of their own). Approve it only when it fits in sequence and makes the guide's motion; otherwise
`job_reject` with `regenerate` (or `job_redraw`) and a note that says what is wrong at which frame. Any other job comes back as the job
only.

Reviewing in the shot (docs/design.md "Reviewing in the shot"): the person judges a drawing where it sits, so every drawing waiting for review is shown in place in
their Composite view; do the same: `render_frame` with `candidates` true shows the drawings awaiting review in place (outlined, marked IN REVIEW; finished renders and exports never
hold one) so you can judge fit, scale and holds before you approve or reject. Background plates awaiting review are shown the same way, on their layers as approving them
would put them (a camera-mapped plate re-projected through the staging camera, and in the holdouts cut from it), so judge a plate in the shot before you approve it. To change one part of a drawing, `job_redraw` with a `region` ({x, y, w, h} or a polygon [[x, y], ...], in
frame pixels as `render_frame` shows them) redraws only that part: the studio gives the image model a crop and pastes its answer back under the mark, so everything outside it stays
byte for byte; the `note` is the sentence (what the part should look like) and the result is a new job in review (type `edit`) that replaces the drawing only when it is approved, under the
review policy of the drawing's class. What the person said was wrong with a drawing is kept on its job (`job_get`: `feedback`) and as a note; read it before you redraw.

List results are digests (jobs and assets without prompts or history) and failures come back as `isError` results with the
studio's own message. Agents cannot delete library items or shots, approve a previs or change settings; the review policy decides whether an
agent may approve an image or a take (`review_queue` shows `you_may_approve`); when it may not, the agent leaves a note
instead.

### Sound

The director makes sound from text (docs/design.md "Audio"): `voices_list` / `voice_design` / `voice_save` cast a voice for
each speaking character (`voices_list` with `library: true` searches ElevenLabs' public Voice Library of real voice actors by
`gender`, `age`, `accent`, `language`, `use_case` and `category`, and `voice_save` with the voice's `public_owner_id` adds the voice
to the person's account and makes it the character's; the director gives the person one pick per role with a reason and a
preview link), `audio_cue_add` writes dialogue, effects, music and ambience on the timeline, `audio_take` asks
ElevenLabs for takes, which wait in the review queue (class `audio`, default policy: the person) like drawings, and
`audio_list` shows a shot's cues with their takes. Takes are heard, not seen: an agent cannot judge them and should leave
that to the person, who plays them in the interface (the timeline's sound lanes, the cue editor and the Review tab, with an A/B
against the take in use). Approved takes are mixed into `export_shot`. `audio_quota` shows what
the studio has spent of the person's monthly allowance. The ElevenLabs key never reaches the studio or the agents: it lives
in a file on the desktop host (`qinda`) and every request is made there through a small proxy, so there is nothing to
configure for the agents. Only the person changes the settings behind it (`elevenlabs_host`, `elevenlabs_keyfile`,
`elevenlabs_url`, `tts_model`, `sfx_model`, `music_model`, `audio_format`, `audio_workers`, `audio_enabled`,
`elevenlabs_month_chars`, and the review policy of `audio`).

### Script

The screenplay of a project is Fountain text that the person writes or dictates in the Script workspace (docs/design.md
"Script"). `script_get` reads it (summary, scenes with a breakdown status, stale lines; with a scene number that scene's
lines with their ids, delivery and what each already made), `script_update` writes it (the whole text, an addition at the
end, or one exact passage replaced), and everything the director makes from a line records where it came from: the
optional `source` argument (a line id) of `library_create`, `scene_create`, `shot_create`, `cast_add` and `audio_cue_add`,
or `script_link` afterwards (also for a motion: a cast member's frames). A conversation opened in the Script workspace may
create every kind of library item and is told how to break a scene down (`director.SCRIPT_DESK`); when the person changes
a line that made things, their reason reaches the director with its next message and `script_get` lists what went stale.

## Command line

```
python3 -m animator serve [--host H] [--port N] [--data DIR]   run the studio (writes <data>/server.pid)
python3 -m animator mcp                                          MCP server on stdio
python3 -m animator status | assets [kind] | jobs [status]       what is going on
python3 -m animator approve JOB | reject JOB [note...] [--regenerate]
python3 -m animator export SHOT [--format mp4|png] [--mode final|animatic] [--no-wait]
python3 -m animator mcp-config [--codex]                         config snippets for this checkout
```

## Limits

- Replies appear when each message completes (no token streaming); the CLI's usage limits apply to every turn.
- The Claude and Codex event parsers are tested against fake CLIs that emit the documented stream formats
  (`tests/fake_claude.py`); no test ever starts a model turn.
- Directors do not poll for finished images; they queue work, say what is waiting and stop. Ask them to check the queue.

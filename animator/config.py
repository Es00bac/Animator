"""Locations and default settings."""

import os
from pathlib import Path

HOST = os.environ.get("ANIMATOR_HOST", "127.0.0.1")
PORT = int(os.environ.get("ANIMATOR_PORT", "8765"))
ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"


def data_dir() -> Path:
    base = os.environ.get("ANIMATOR_HOME")
    if base:
        return Path(base).expanduser()
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg) / "animator"


def server_url() -> str:
    return os.environ.get("ANIMATOR_URL", f"http://{HOST}:{PORT}")


# Settings stored in the database override these.
DEFAULT_SETTINGS = {
    # Codex image worker. The model and effort go to the Codex app-server; an empty
    # value leaves the choice to the user's own ~/.codex/config.toml.
    "codex_model": "gpt-6.1-sol",
    "codex_effort": "max",
    # ANIMATOR_CODEX lets tests and demos point the workers at tests/fake_codex.py.
    "codex_command": os.environ.get("ANIMATOR_CODEX", "codex"),
    "image_workers": 1,          # parallel Codex image turns (each counts against plan limits)
    # Each Codex worker is a codex app-server process of about 1 GB: no worker starts while the machine has less
    # than this much memory available (MB), so a big queue never pushes the desktop into swap or the OOM killer.
    "min_free_memory_mb": 3000,
    # A worker's app-server grows with every turn: it is replaced by a fresh one after this many drawings (0 = never).
    "worker_recycle_after": 6,
    # Extra Codex workers on other machines over ssh (key auth): [{"host": "qinda", "count": 10}]. The memory floor
    # above applies to each host too. Inputs are copied there per turn and results fetched back.
    "remote_workers": [],
    "ssh_command": "ssh",
    "queue_paused": False,
    # Previs gate (docs/design.md "Previs"): no drawing of a shot (key, in-between, background, plate, set-piece cut-out) is
    # prepared for the image workers until the person has watched the shot's 3D animatic and approved it; staging changes after
    # the approval ask again, and work already prepared or running carries on. Reference sheets and sound are never held. Only
    # the person can change it.
    "require_previs": True,
    # The animatic's stand-ins (docs/design.md "Lit look"): "auto" lights them (colors, lights, fog, bloom) when the shot has a look or
    # lights and keeps the grey guide otherwise; "lit" and "plain" decide for every shot.
    "animatic_look": "auto",
    # Director agents that operate the studio through MCP tools.
    "director_backend": "claude",  # "claude" or "codex"
    # Where director turns run: "local" (this machine) or an ssh host whose Claude Code / Codex login is used (the studio
    # and its data stay here; the director's MCP server there reaches this studio by its URL). director_root is the
    # Animator checkout on that host ("" = /usr/share/animator, the Portage install).
    "director_host": "local",
    "director_root": "",
    "director_model": "",           # empty = the CLI's own default
    "claude_command": "claude",
    "max_directors": 2,
    # Who must approve generated images before they become sources of truth.
    # "human": wait for the user; "agent": a director may approve; "auto": approve on arrival.
    "review_policy": {
        "reference": "human",
        "key": "human",
        "inbetween": "agent",
        "background": "human",
        "audio": "human",    # voice, effect and music takes (a director cannot hear them: the person approves)
    },
    # Generation canvas. GPT image sizes: 1536x1024, 1024x1024, 1024x1536.
    "gen_size": [1536, 1024],
    # Sound, made with ElevenLabs (docs/design.md "Audio"). The API key exists only on the desktop host: every request
    # runs on `elevenlabs_host` ("local" = this machine) through a small proxy that reads the key from
    # `elevenlabs_keyfile` there, so it never reaches the studio. ANIMATOR_ELEVENLABS_URL points the proxy at
    # tests/fake_elevenlabs.py.
    "audio_enabled": True,
    "audio_workers": 2,             # parallel ElevenLabs requests (takes)
    "elevenlabs_host": "qinda",
    "elevenlabs_keyfile": "~/Adulting/api-keys.env",
    "elevenlabs_url": os.environ.get("ANIMATOR_ELEVENLABS_URL", "https://api.elevenlabs.io"),
    "elevenlabs_month_chars": 0,    # characters (credits) the studio may spend a month on takes; 0 = no cap
    "tts_model": "eleven_v3",       # voices speak with this model unless the voice names its own
    "sfx_model": "",                # empty = ElevenLabs' current default
    "music_model": "",
    "audio_format": "mp3_44100_128",  # mp3_* or wav_*: the takes are stored as returned (music is always mp3)
    # How the person is credited at the end of a film (the end credits start from these). Only the person changes them.
    "credits_name": "",
    "credits_roles": ["Director"],
}

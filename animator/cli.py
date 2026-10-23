"""Command line: run the studio, run the MCP server for director agents, and inspect or steer a running studio.

    python3 -m animator serve [--port N] [--data DIR]     the studio (web interface + API)
    python3 -m animator mcp                               MCP server on stdio (what Claude Code / Codex launch)
    python3 -m animator status | assets [kind] | jobs [status] | approve JOB | reject JOB [note...]
    python3 -m animator export SHOT [--format mp4|png] [--mode final|animatic] [--look lit|plain|auto]
    python3 -m animator mcp-config [--codex]              ready-to-paste MCP config for this checkout
    python3 -m animator reel build|bundle|run|report|compare   the quality reel: hard cases drawn once per context strategy (reel.py)
"""

import argparse
import atexit
import json
import os
import signal
import sys
import time
from pathlib import Path

from . import config
from .mcp import Api, ToolError, server_spec


def table(rows, headers):
    rows = [[str(c) for c in r] for r in rows]
    widths = [max(len(h), *(len(r[i]) for r in rows)) if rows else len(h) for i, h in enumerate(headers)]
    for r in [headers, *rows]:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip())


def cmd_serve(a):
    if a.data:
        os.environ["ANIMATOR_HOME"] = str(Path(a.data).expanduser())
    if a.paused:
        os.environ["ANIMATOR_PAUSED"] = "1"
    host, port = a.host or config.HOST, a.port or config.PORT
    os.environ["ANIMATOR_URL"] = f"http://{host}:{port}"  # director sessions reach this studio through it
    data = config.data_dir()
    data.mkdir(parents=True, exist_ok=True)
    pidfile = data / "server.pid"
    pidfile.write_text(str(os.getpid()))
    # Where this studio answers, so the desktop app (electron/studio.cjs) finds it on whatever port it runs.
    record = data / "server.json"
    record.write_text(json.dumps({"pid": os.getpid(), "host": host, "port": int(port), "url": f"http://{host}:{port}"}))
    atexit.register(lambda: pidfile.unlink(missing_ok=True))
    atexit.register(lambda: record.unlink(missing_ok=True))

    def stop(*_):
        raise KeyboardInterrupt  # lets serve() shut the job engine and director sessions down cleanly

    signal.signal(signal.SIGTERM, stop)
    from . import server
    server.serve(host, port, data_dir=data)


def cmd_mcp(a):
    from .mcp import main
    main()


def cmd_status(api, a):
    o = api.get("/api/state")
    s, jobs = o["settings"], o["jobs"]
    words = [f"{jobs[k]} {label}" for k, label in (("running", "drawing"), ("queued", "queued"), ("waiting", "waiting"),
                                                   ("review", "to review"), ("failed", "failed")) if jobs.get(k)]
    print(f"Animator studio at {api.base}")
    held = (o.get("previs") or {}).get("held", 0)   # drawings the person has not approved the previs of yet
    print(f"Queue: {'PAUSED' if s['queue_paused'] else 'running'}; {', '.join(words) or 'nothing queued'}"
          + (f" ({held} of the waiting ones wait for previs approval)" if held else ""))
    print("Review policy: " + " ".join(f"{k}={v}" for k, v in s["review_policy"].items()))
    a = o.get("audio")
    if a:
        u = a["usage"]
        print(f"Sound: {'on' if a['enabled'] else 'OFF'}, {a['workers']} workers on {a['host']}; this month "
              f"{u['chars']:,} characters spent" + (f" of {u['cap']:,}" if u["cap"] else ""))
    print("Library: " + (", ".join(f"{n} {k}" for k, n in o["library"].items() if n) or "empty"))
    print("Projects: " + (", ".join(f"{p['name']} ({len(p['shots'])} shots)" for p in o["projects"]) or "none"))
    print(f"Open notes: {o['open_notes']}")
    for ag in o["agents"]:
        print(f"Agent {ag['id']}: {ag['state']}" + (f" - {ag['task']}" if ag.get("task") else ""))
    try:
        for d in api.get("/api/directors"):
            print(f"Director {d['id']} ({d['backend']}, {d['state']}): {d['title']}")
    except ToolError:
        pass


def cmd_assets(api, a):
    items = api.get("/api/assets", kind=a.kind)
    table([(x["id"], x["kind"], x["name"], f"{sum(1 for v in x['views'].values() if v.get('approved'))}/{len(x['views'])} approved")
           for x in items], ["ID", "KIND", "NAME", "VIEWS"])


def cmd_jobs(api, a):
    items = api.get("/api/jobs", status=a.status, limit=a.limit)
    table([(j["id"], j["status"], j.get("title") or j["type"], j.get("error") or "") for j in items],
          ["JOB", "STATUS", "TITLE", "ERROR"])


def cmd_approve(api, a):
    j = api.post(f"/api/jobs/{a.job}/approve")
    print(f"Approved {j['id']}: {j.get('title', '')}")


def cmd_reject(api, a):
    r = api.post(f"/api/jobs/{a.job}/reject", {"note": " ".join(a.note), "regenerate": a.regenerate})
    print(f"Rejected {r['rejected']}" + (f"; new attempt {r['retry']}" if r.get("retry") else ""))


def cmd_export(api, a):
    st = api.post(f"/api/shots/{a.shot}/export", {"format": a.format, "mode": a.mode, **({"look": a.look} if a.look else {})})
    while st["status"] == "running" and not a.no_wait:
        print(f"\rExporting... {int(st.get('progress', 0) * 100)}%", end="", flush=True)
        time.sleep(1)
        st = api.get(f"/api/exports/{st['id']}")
    print("\r" + " " * 24 + "\r", end="")
    if st["status"] == "failed":
        raise ToolError(f"Export failed: {st.get('error')}")
    where = config.data_dir() / "exports" / st["file"]
    print(f"{st['status']}: {where if where.exists() else st['file']}" + (f"  ({api.base}{st['url']})" if st.get("url") else ""))


def cmd_reel(a):
    from . import reel   # (its report and comparison need Pillow, imported only when they are asked for)
    return reel.main(a)


def cmd_mcp_config(a):
    spec = server_spec("codex" if a.codex else "claude")
    spec["command"] = "python3"
    spec["env"].pop("ANIMATOR_URL")  # the default (127.0.0.1:8765) is right unless you moved the studio
    if a.codex:
        q = json.dumps
        print("[mcp_servers.animator]\ncommand = " + q(spec["command"]) + "\nargs = " + q(spec["args"]) +
              '\nstartup_timeout_sec = 30\ntool_timeout_sec = 180\ndefault_tools_approval_mode = "approve"\n\n[mcp_servers.animator.env]')
        for k, v in spec["env"].items():
            print(f"{k} = {q(v)}")
    else:
        print(json.dumps({"mcpServers": {"animator": {"type": "stdio", **spec}}}, indent=2))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="animator", description="Animator: an agent-operated animation studio.")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the studio (web interface + API)")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.add_argument("--data", help="data directory (default $ANIMATOR_HOME or ~/.local/share/animator)")
    s.add_argument("--paused", action="store_true",
                   help="start with the image queue paused, so no queued job reaches Codex until you resume it")
    s.set_defaults(run=cmd_serve, local=True)
    sub.add_parser("mcp", help="MCP server on stdio for director agents").set_defaults(run=cmd_mcp, local=True)
    sub.add_parser("status", help="queue, library, agents").set_defaults(run=cmd_status)
    x = sub.add_parser("assets", help="list library assets")
    x.add_argument("kind", nargs="?")
    x.set_defaults(run=cmd_assets)
    x = sub.add_parser("jobs", help="list image jobs (status: waiting, queued, running, review, ...)")
    x.add_argument("status", nargs="?")
    x.add_argument("-n", "--limit", type=int, default=40)
    x.set_defaults(run=cmd_jobs)
    x = sub.add_parser("approve", help="approve an image in review")
    x.add_argument("job")
    x.set_defaults(run=cmd_approve)
    x = sub.add_parser("reject", help="reject an image in review")
    x.add_argument("job")
    x.add_argument("note", nargs="*")
    x.add_argument("--regenerate", action="store_true", help="queue a new attempt using the note")
    x.set_defaults(run=cmd_reject)
    x = sub.add_parser("export", help="render a shot")
    x.add_argument("shot")
    x.add_argument("--format", choices=["mp4", "png"], default="mp4")
    x.add_argument("--mode", choices=["final", "animatic"], default="final")
    x.add_argument("--look", choices=["lit", "plain", "auto"], help="an animatic's stand-ins in colour and light, or grey (default: the studio's setting animatic_look)")
    x.add_argument("--no-wait", action="store_true")
    x.set_defaults(run=cmd_export)
    x = sub.add_parser("mcp-config", help="print MCP config for this checkout (Claude Code .mcp.json, or --codex TOML)")
    x.add_argument("--codex", action="store_true")
    x.set_defaults(run=cmd_mcp_config, local=True)
    x = sub.add_parser("reel", help="the quality reel: build, run, report and compare the hard cases per context strategy")
    from .reel import add_parsers
    add_parsers(x)
    x.set_defaults(run=cmd_reel, local=True)
    a = p.parse_args(argv)
    if getattr(a, "local", False):
        return a.run(a) or 0
    try:
        a.run(Api(agent="user", autostart=False), a)
    except ToolError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0

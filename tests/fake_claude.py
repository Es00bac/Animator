#!/usr/bin/env python3
"""Offline stand-in for the `claude` and `codex exec` CLIs: director tests never start a model turn.

It records how it was called (FAKE_AGENT_LOG, one JSON object per line: flavor, argv, the prompt on stdin, which API-key
variables were present, cwd), then plays a canned turn in the real streaming format (Claude Code `stream-json`, or
Codex `exec --json`). The prompt text chooses the scenario:
  SLEEP     print the first event, then wait (to test stop)
  BOOM      end with an error result and exit code 1
  TOOLFAIL  one tool call that comes back as an error
  MCP       start the studio's MCP server from the config it was given and really call `say` through it
  (other)   text, a tool call, its result, more text, a normal end
Claude sessions are remembered in FAKE_AGENT_STATE so resuming an unknown session fails like the real CLI does.
"""
import json
import os
import subprocess
import sys
import time

LOG = os.environ.get("FAKE_AGENT_LOG")
STATE = os.environ.get("FAKE_AGENT_STATE") or (LOG + ".sessions" if LOG else None)
argv = sys.argv[1:]
flavor = "codex" if argv[:1] == ["exec"] else "claude"
prompt = sys.stdin.read()


def emit(obj):
    print(json.dumps(obj), flush=True)


def arg(flag, default=None, many=False):
    vals = [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == flag]
    return (vals if many else (vals[-1] if vals else default))


if LOG:
    with open(LOG, "a") as fh:
        fh.write(json.dumps({"flavor": flavor, "pid": os.getpid(), "argv": argv, "stdin": prompt, "cwd": os.getcwd(),
                             "env": {k: k in os.environ for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
                                                                 "OPENAI_API_KEY", "CODEX_API_KEY")}}) + "\n")


def mcp_say(spec, message):
    """Launch the MCP server like the real CLI would and call `say` (and tools/list) through it."""
    p = subprocess.Popen([spec["command"], *spec.get("args", [])], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         text=True, env={**os.environ, **spec.get("env", {})}, cwd="/")

    def rpc(i, method, params=None):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}) + "\n")
        p.stdin.flush()
        return json.loads(p.stdout.readline())

    rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "fake", "version": "0"}})
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
    count = len(rpc(2, "tools/list")["result"]["tools"])
    res = rpc(3, "tools/call", {"name": "say", "arguments": {"message": message}})["result"]
    p.stdin.close()
    p.wait(10)
    return count, res["content"][0]["text"], bool(res.get("isError"))


def claude():
    sid = arg("--session-id") or arg("--resume")
    known = set(open(STATE).read().split()) if STATE and os.path.exists(STATE) else set()
    base = {"session_id": sid}
    problem = None
    if arg("--resume") and sid not in known:
        problem = f"No conversation found with session ID: {sid}"
    elif arg("--session-id") and sid in known:
        problem = f"Session ID {sid} is already in use."
    if problem:
        emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "errors": [problem], **base})
        sys.exit(1)
    if STATE:
        with open(STATE, "a") as fh:
            fh.write(sid + "\n")
    emit({"type": "system", "subtype": "init", "cwd": os.getcwd(), "tools": ["mcp__animator__say"], "model": "fake-claude",
          "mcp_servers": [{"name": "animator", "status": "connected"}], "permissionMode": "dontAsk",
          "apiKeySource": "none", **base})

    def assistant(*blocks):
        emit({"type": "assistant", "message": {"id": "msg_x", "type": "message", "role": "assistant", "model": "fake-claude",
                                                "content": list(blocks)}, "parent_tool_use_id": None, **base})

    def result(text, error=False):
        emit({"type": "result", "subtype": "success", "is_error": error, "result": text, "num_turns": 2,
              "duration_ms": 5, **base})
        sys.exit(1 if error else 0)

    def tool_result(uid, text, error=False):
        emit({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": uid, "content": [{"type": "text", "text": text}], "is_error": error}]},
            "parent_tool_use_id": None, **base})

    if "SLEEP" in prompt:
        time.sleep(60)
    if "BOOM" in prompt:
        result("Not logged in · Please run /login", error=True)
    assistant({"type": "text", "text": "On it. Let me look at the studio."})
    if "MCP" in prompt:
        cfg = json.load(open(arg("--mcp-config")))["mcpServers"]["animator"]
        count, text, err = mcp_say(cfg, "Hello from the fake director")
        assistant({"type": "tool_use", "id": "toolu_1", "name": "mcp__animator__say",
                   "input": {"message": "Hello from the fake director"}})
        tool_result("toolu_1", text, err)
        assistant({"type": "text", "text": f"The studio exposed {count} tools."})
    elif "TOOLFAIL" in prompt:
        assistant({"type": "tool_use", "id": "toolu_1", "name": "mcp__animator__library_get", "input": {"asset_id": "ast_nope"}})
        tool_result("toolu_1", "no asset with id ast_nope", error=True)
        assistant({"type": "text", "text": "That asset does not exist."})
    else:
        assistant({"type": "tool_use", "id": "toolu_1", "name": "mcp__animator__say",
                   "input": {"message": "Checking the library", "frame": 3}})
        tool_result("toolu_1", "ok")
        assistant({"type": "text", "text": "All set."})
    result("All set.")


def codex():
    import tomllib

    resume = argv[1:2] == ["resume"]
    tid = next((a for a in argv[2:] if len(a) == 36 and a.count("-") == 4), None) if resume else "0199a213-81c0-7800-8aa1-bbab2a035a53"
    cfg = {}
    for kv in arg("-c", many=True) or []:
        key, _, val = kv.partition("=")
        cfg[key] = tomllib.loads(f"v={val}")["v"]
    emit({"type": "thread.started", "thread_id": tid})
    emit({"type": "turn.started"})
    if "SLEEP" in prompt:
        time.sleep(60)
    if "BOOM" in prompt:
        emit({"type": "error", "message": "Reconnecting... 1/5"})
        emit({"type": "turn.failed", "error": {"message": "unexpected status 401 Unauthorized: not logged in"}})
        sys.exit(1)
    text, message = "ok", "Checking the library"
    if "MCP" in prompt:
        spec = {"command": cfg["mcp_servers.animator.command"], "args": cfg["mcp_servers.animator.args"],
                "env": cfg["mcp_servers.animator.env"]}
        _, text, _ = mcp_say(spec, "Hello from the fake director")
        message = "Hello from the fake director"
    item = {"id": "item_0", "type": "mcp_tool_call", "server": "animator", "tool": "say", "arguments": {"message": message},
            "result": None, "error": None, "status": "in_progress"}
    emit({"type": "item.started", "item": item})
    emit({"type": "item.completed", "item": {**item, "status": "completed",
                                             "result": {"content": [{"type": "text", "text": text}], "structured_content": None}}})
    emit({"type": "item.completed", "item": {"id": "item_1", "type": "agent_message", "text": "All set."}})
    emit({"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 3}})


(codex if flavor == "codex" else claude)()

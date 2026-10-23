"""Director sessions against a fake `claude` / `codex` (tests/fake_claude.py): no model turn is ever started."""
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FAKE = Path(__file__).with_name("fake_claude.py")

from animator import director, server  # noqa: E402
from animator.studio import StudioError  # noqa: E402

SECRETS = {"ANTHROPIC_API_KEY": "sk-ant-test", "ANTHROPIC_AUTH_TOKEN": "tok", "OPENAI_API_KEY": "sk-test", "CODEX_API_KEY": "cx"}


class DirectorBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.log = self.tmp / "agent.log"
        self.saved = {k: os.environ.get(k) for k in [*SECRETS, "FAKE_AGENT_LOG", "FAKE_AGENT_STATE"]}
        os.environ.update(SECRETS)
        os.environ["FAKE_AGENT_LOG"] = str(self.log)
        os.environ["FAKE_AGENT_STATE"] = str(self.tmp / "sessions")
        self.studio = server.build(self.tmp / "data", start_engine=False)
        self.fake = f"{shlex.quote(sys.executable)} {shlex.quote(str(FAKE))}"
        self.studio.update_settings({"claude_command": self.fake, "codex_command": self.fake}, "user")
        self.mgr = self.studio.directors

    def tearDown(self):
        self.mgr.shutdown()
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    # helpers
    def wait(self, did, states=("idle", "error", "stopped"), timeout=20):
        end = time.time() + timeout
        while time.time() < end:
            d = self.mgr.get(did)
            if d["state"] in states:
                return d
            time.sleep(0.05)
        self.fail(f"director stayed {self.mgr.get(did)['state']}")

    def calls(self, n=None):
        end = time.time() + 5
        while time.time() < end:
            rows = [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []
            if len(rows) >= (n or 1):
                return rows
            time.sleep(0.05)
        self.fail("the fake agent was not started")

    def events(self, type_):
        return [e for e in self.studio.bus.since(0, 10000) if e["type"] == type_]

    @staticmethod
    def value(argv, flag):
        return argv[argv.index(flag) + 1]


class DirectorTest(DirectorBase):
    # Claude -------------------------------------------------------------------------------------------
    def test_create_and_list(self):
        d = self.mgr.create(title="Pilot chat")
        self.assertEqual((d["backend"], d["state"], d["title"]), ("claude", "idle", "Pilot chat"))
        self.assertRegex(d["session_ref"], r"^[0-9a-f-]{36}$")
        self.assertEqual(d["agent"], f"claude-{d['id'][-4:]}")
        agent = self.studio.agents[d["agent"]]
        self.assertEqual((agent["state"], agent["kind"]), ("idle", "claude"))
        row = self.mgr.list()[0]
        self.assertEqual((row["id"], row["message_count"]), (d["id"], 0))
        self.assertNotIn("messages", row)
        self.assertEqual(self.events("director.state")[0]["data"]["state"], "idle")
        with self.assertRaises(StudioError):
            self.mgr.create(backend="gpt")
        self.assertEqual(self.mgr.create(backend="codex")["session_ref"], None)
        # the list rows say which workspace and item a conversation belongs to (the interface files them by it)
        scoped = self.mgr.create(workspace="character", asset_id="ast_x1")
        rows = {r["id"]: r for r in self.mgr.list()}
        self.assertEqual((rows[scoped["id"]]["workspace"], rows[scoped["id"]]["asset_id"]), ("character", "ast_x1"))
        self.assertEqual((rows[d["id"]]["workspace"], rows[d["id"]]["asset_id"]), (None, None))
        self.assertEqual(rows[scoped["id"]]["agent"], scoped["agent"])

    def test_turn_streams_messages_events_and_state(self):
        d = self.mgr.create()
        ctx = {"project_id": None, "shot_id": None, "frame": 12, "selection": {"castId": "cst_9", "layerId": "lyr_2"}}
        snap = self.mgr.send(d["id"], "  Please look around  ", ctx)
        self.assertEqual(snap["state"], "working")
        self.assertEqual([m["role"] for m in snap["messages"]], ["user"])
        self.assertEqual(self.studio.agents[snap["agent"]]["state"], "working")
        self.assertEqual(snap["title"], "Please look around")
        done = self.wait(d["id"])
        self.assertEqual(done["state"], "idle")
        msgs = done["messages"]
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant", "tool", "assistant"])
        self.assertEqual(msgs[0]["text"], "Please look around")
        self.assertEqual(msgs[1]["text"], "On it. Let me look at the studio.")
        self.assertEqual((msgs[2]["tool"], msgs[2]["input"]), ("say", {"message": "Checking the library", "frame": 3}))
        self.assertIn("message=Checking the library", msgs[2]["text"])
        self.assertEqual(msgs[3]["text"], "All set.")
        # events: one per message plus the state changes, attributed to the agent
        said = self.events("director.message")
        self.assertEqual([e["data"]["role"] for e in said], ["user", "assistant", "tool", "assistant"])
        self.assertEqual(said[2]["data"]["tool"], "say")
        self.assertEqual(said[0]["agent"], "user")
        self.assertEqual(said[1]["agent"], done["agent"])
        self.assertEqual({e["data"]["director_id"] for e in said}, {d["id"]})
        self.assertEqual([e["data"]["state"] for e in self.events("director.state")], ["idle", "working", "idle"])
        self.assertEqual(self.studio.agents[done["agent"]]["state"], "idle")
        # how the CLI was started
        call = self.calls()[0]
        argv = call["argv"]
        self.assertEqual(argv[0], "-p")
        self.assertEqual(self.value(argv, "--output-format"), "stream-json")
        for flag in ("--verbose", "--strict-mcp-config", "--disable-slash-commands"):
            self.assertIn(flag, argv)
        self.assertEqual(self.value(argv, "--allowedTools"), "mcp__animator")
        self.assertIn("Bash", self.value(argv, "--disallowedTools").split(","))
        self.assertEqual(self.value(argv, "--permission-mode"), "dontAsk")
        self.assertEqual(self.value(argv, "--session-id"), done["session_ref"])
        self.assertNotIn("--resume", argv)
        self.assertNotIn("--model", argv)
        prompt = self.value(argv, "--append-system-prompt")
        self.assertIn("director and lead animator", prompt)
        self.assertTrue(prompt.endswith(f"Your agent id in the studio is {done['agent']}."))
        self.assertTrue(call["stdin"].startswith("[Studio context: frame 12; selected cast member cst_9, layer lyr_2]"))
        self.assertTrue(call["stdin"].endswith("Please look around"))
        self.assertEqual(call["env"], {k: False for k in SECRETS})  # subscription only: no API keys reach the agent
        self.assertTrue(call["cwd"].endswith(f"work/director-{d['id']}"))
        cfg = json.loads(Path(self.value(argv, "--mcp-config")).read_text())["mcpServers"]["animator"]
        self.assertEqual(cfg["args"], ["-m", "animator", "mcp"])
        self.assertEqual(cfg["env"]["ANIMATOR_AGENT"], done["agent"])
        self.assertEqual(cfg["env"]["ANIMATOR_INSTRUCTIONS"], "0")
        self.assertEqual(cfg["env"]["PYTHONPATH"], str(ROOT))

    def test_a_turn_can_run_on_another_host_over_ssh(self):
        """director_host: the turn runs on that machine (its login is used) through ssh; the MCP config travels as a JSON
        string, points at the remote Animator code and back at this studio's URL; API keys are unset there too."""
        fake_ssh = self.tmp / "fake_ssh.py"
        home = self.tmp / "remote-home"
        fake_ssh.write_text(
            "import os, sys\n"
            f"os.environ['HOME'] = {str(home)!r}\n"
            "os.execvp('sh', ['sh', '-c', sys.argv[-1]])\n")
        self.studio.update_settings({"ssh_command": f"{shlex.quote(sys.executable)} {shlex.quote(str(fake_ssh))}",
                                     "director_host": "elsewhere", "director_root": "/opt/animator"}, "user")
        argv, _env, _cwd = self.mgr.command(self.mgr.create())
        self.assertEqual(argv[-2], "elsewhere")
        self.assertIn("BatchMode=yes", argv)
        self.assertIn("exec env -u ANTHROPIC_API_KEY -u ANTHROPIC_AUTH_TOKEN", argv[-1])
        self.assertIn("CLAUDE_CODE_DISABLE_CLAUDE_MDS=1", argv[-1])
        d = self.mgr.create()
        self.mgr.send(d["id"], "Hello from far away", {})
        done = self.wait(d["id"])
        self.assertEqual(done["state"], "idle")
        self.assertEqual(done["messages"][-1]["text"], "All set.")
        call = self.calls()[-1]
        self.assertEqual(call["env"], {k: False for k in SECRETS})
        self.assertTrue(call["cwd"].endswith(f".cache/animator-director/{d['id']}"))
        self.assertTrue(call["cwd"].startswith(str(home)))
        cfg = json.loads(self.value(call["argv"], "--mcp-config"))["mcpServers"]["animator"]
        self.assertEqual((cfg["command"], cfg["args"]), ("python3", ["-m", "animator", "mcp"]))
        self.assertEqual(cfg["env"]["PYTHONPATH"], "/opt/animator")
        self.assertEqual(cfg["env"]["ANIMATOR_AGENT"], done["agent"])
        self.assertNotIn("ANIMATOR_HOME", cfg["env"])
        # a host that names this machine is this machine
        self.assertEqual(director.director_host({"director_host": __import__("socket").gethostname()}), "local")

    def test_next_message_resumes_the_session_and_uses_the_model_setting(self):
        self.studio.update_settings({"director_model": "opus"}, "user")
        d = self.mgr.create()
        self.mgr.send(d["id"], "one")
        self.wait(d["id"])
        self.mgr.send(d["id"], "two")
        done = self.wait(d["id"])
        first, second = self.calls(2)
        self.assertEqual(self.value(first["argv"], "--session-id"), done["session_ref"])
        self.assertEqual(self.value(second["argv"], "--resume"), done["session_ref"])
        self.assertNotIn("--session-id", second["argv"])
        self.assertEqual(self.value(second["argv"], "--model"), "opus")
        self.assertEqual(len(done["messages"]), 8)

    def test_one_run_at_a_time_and_stop(self):
        d = self.mgr.create()
        self.mgr.send(d["id"], "SLEEP please")
        pid = self.calls()[0]["pid"]
        with self.assertRaisesRegex(StudioError, "still working"):
            self.mgr.send(d["id"], "again")
        with self.assertRaises(StudioError):
            self.mgr.send(d["id"], "   ")
        t0 = time.time()
        stopped = self.mgr.stop(d["id"])
        self.assertLess(time.time() - t0, 10)
        self.assertEqual(stopped["state"], "stopped")
        self.assertEqual(stopped["messages"][-1], {**stopped["messages"][-1], "role": "system", "text": "Stopped."})
        self.assertEqual(self.studio.agents[stopped["agent"]]["state"], "stopped")
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.assertEqual(self.mgr.runs, {})
        self.assertEqual(self.mgr.stop(d["id"])["state"], "stopped")  # stopping twice is harmless
        self.mgr.send(d["id"], "resume please")  # a stopped session accepts new messages
        self.assertEqual(self.wait(d["id"])["state"], "idle")

    def test_limit_on_directors_working_at_once(self):
        self.studio.update_settings({"max_directors": 1}, "user")
        a, b = self.mgr.create(), self.mgr.create()
        self.mgr.send(a["id"], "SLEEP")
        with self.assertRaisesRegex(StudioError, "1 director"):
            self.mgr.send(b["id"], "hello")
        self.mgr.stop(a["id"])
        self.mgr.send(b["id"], "hello")
        self.assertEqual(self.wait(b["id"])["state"], "idle")

    def test_login_error_is_explained(self):
        d = self.mgr.create()
        self.mgr.send(d["id"], "BOOM")
        done = self.wait(d["id"])
        self.assertEqual(done["state"], "error")
        self.assertIn("Not logged in", done["messages"][-1]["text"])
        self.assertIn("sign in with your subscription", done["messages"][-1]["text"])
        self.assertEqual(self.studio.agents[done["agent"]]["state"], "error")
        self.assertEqual(self.events("director.state")[-1]["data"]["state"], "error")

    def test_tool_errors_show_up(self):
        d = self.mgr.create()
        self.mgr.send(d["id"], "TOOLFAIL")
        done = self.wait(d["id"])
        self.assertEqual(done["state"], "idle")
        tools = [m for m in done["messages"] if m["role"] == "tool"]
        self.assertEqual([m["tool"] for m in tools], ["library_get", "library_get"])
        self.assertEqual(tools[1]["text"], "failed: no asset with id ast_nope")

    def test_lost_claude_session_starts_fresh(self):
        d = self.mgr.create()
        self.mgr.send(d["id"], "one")
        first = self.wait(d["id"])
        os.remove(os.environ["FAKE_AGENT_STATE"])  # the CLI no longer knows the conversation
        self.mgr.send(d["id"], "two")
        again = self.wait(d["id"])   # answered at once on a fresh session: the message is not lost
        self.assertEqual(again["state"], "idle")
        self.assertNotEqual(again["session_ref"], first["session_ref"])
        self.assertIn("starts a fresh one", " ".join(m["text"] for m in again["messages"] if m["role"] == "system"))
        last = self.calls()[-1]
        self.assertIn("--session-id", last["argv"])
        self.assertTrue(last["stdin"].endswith("two"))
        self.assertEqual(again["messages"][-1]["role"], "assistant")

    def test_missing_cli_is_reported(self):
        self.studio.update_settings({"claude_command": "/nonexistent/claude"}, "user")
        d = self.mgr.create()
        self.mgr.send(d["id"], "hello")
        done = self.wait(d["id"])
        self.assertEqual(done["state"], "error")
        self.assertIn("Could not start claude", done["messages"][-1]["text"])

    def test_interrupted_runs_are_recovered_on_restart(self):
        d = self.mgr.create()
        self.mgr._patch(d["id"], state="working")
        again = director.DirectorManager(self.studio)
        self.assertIs(self.studio.directors, again)
        got = again.get(d["id"])
        self.assertEqual(got["state"], "idle")
        self.assertIn("restarted", got["messages"][-1]["text"])

    def test_context_line(self):
        p = self.studio.create_project("Pilot")
        s = self.studio.create_shot(p["id"], "Opening")
        d = self.mgr.create(project_id=p["id"], shot_id=s["id"])
        line = self.mgr.context_line(d, {"frame": 0, "selection": {"asset_id": "ast_1", "jobId": "job_2"}})
        self.assertEqual(line, f'[Studio context: project "Pilot" ({p["id"]}); shot "Opening" ({s["id"]}); frame 0; '
                               "selected asset ast_1, job job_2]")
        self.assertEqual(self.mgr.context_line(self.mgr.create(), None), "[Studio context: nothing open]")

    def test_images_the_director_looks_at_are_attached(self):
        d = self.mgr.create()
        blob = "ab" * 32
        stream = director.ClaudeStream(self.mgr, d["id"])
        stream.feed({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "mcp__animator__view_image", "input": {"blob": blob, "width": 512}}]}})
        msg = self.mgr.get(d["id"])["messages"][-1]
        self.assertEqual((msg["tool"], msg["blob"], msg["text"]), ("view_image", blob, "blob=abababab…, width=512"))
        self.assertEqual(self.events("director.message")[-1]["data"]["blob"], blob)

    def test_helpers(self):
        self.assertEqual(director.argv_of("python3 'a b.py'"), ["python3", "a b.py"])
        self.assertEqual(director.argv_of(["x", "y z"]), ["x", "y z"])
        self.assertEqual(director.toml({"A": "x\n\"q\" é", "n": 3, "l": ["a", True]}), '{A="x\\n\\"q\\" é",n=3,l=["a",true]}')
        long = {"s": "x" * 500, "l": list(range(30)), "n": {"a": {"b": {"c": {"d": {"e": 1}}}}}}
        small = director.compact(long)
        self.assertEqual(len(small["s"]), 240)
        self.assertEqual(len(small["l"]), 13)
        self.assertEqual(small["n"]["a"]["b"]["c"], "{…}")

    @unittest.skipUnless(shutil.which("claude"), "claude CLI not installed")
    def test_claude_flags_exist_in_the_real_cli(self):
        self.studio.update_settings({"claude_command": "claude"}, "user")
        argv, env, _ = self.mgr.command(self.mgr.create())
        # Into a file, not a pipe: the CLI can exit before a long piped --help is flushed (it was cut at 8 KiB).
        with tempfile.TemporaryFile("w+") as out:
            subprocess.run(["claude", "--help"], stdout=out, stderr=subprocess.DEVNULL, timeout=60)
            out.seek(0)
            helptext = out.read()
        for flag in {a for a in argv if a.startswith("--")}:
            self.assertIn(flag, helptext, flag)
        self.assertNotIn("ANTHROPIC_API_KEY", env)

    # Codex --------------------------------------------------------------------------------------------
    def test_codex_turn_and_resume(self):
        d = self.mgr.create(backend="codex")
        self.mgr.send(d["id"], "Look around", {"shot_id": None})
        done = self.wait(d["id"])
        self.assertEqual([m["role"] for m in done["messages"]], ["user", "tool", "assistant"])
        self.assertEqual((done["messages"][1]["tool"], done["messages"][1]["input"]), ("say", {"message": "Checking the library"}))
        self.assertEqual(done["messages"][2]["text"], "All set.")
        self.assertEqual(done["session_ref"], "0199a213-81c0-7800-8aa1-bbab2a035a53")
        self.assertEqual(self.studio.agents[done["agent"]]["kind"], "codex")
        call = self.calls()[0]
        argv = call["argv"]
        self.assertEqual(argv[:2], ["exec", "--json"])
        self.assertEqual((argv[-1], "resume" in argv), ("-", False))
        for flag in ("--skip-git-repo-check", "--ignore-user-config"):
            self.assertIn(flag, argv)
        overrides = [argv[i + 1] for i, a in enumerate(argv) if a == "-c"]
        for want in ('sandbox_mode="read-only"', 'approval_policy="never"', "features.shell_tool=false",
                     "features.multi_agent=false", 'mcp_servers.animator.default_tools_approval_mode="approve"',
                     'mcp_servers.animator.command="%s"' % sys.executable):
            self.assertIn(want, overrides)
        self.assertTrue(any(o.startswith("developer_instructions=") and "director and lead animator" in o for o in overrides))
        env = next(o for o in overrides if o.startswith("mcp_servers.animator.env="))
        self.assertIn(f'ANIMATOR_AGENT="{done["agent"]}"', env)
        self.assertEqual(call["env"], {k: False for k in SECRETS})
        self.assertTrue(call["stdin"].startswith("[Studio context: nothing open]"))
        self.mgr.send(d["id"], "And again")
        self.wait(d["id"])
        argv2 = self.calls(2)[1]["argv"]
        self.assertEqual(argv2[:3], ["exec", "resume", "--json"])
        self.assertEqual(argv2[-2:], ["0199a213-81c0-7800-8aa1-bbab2a035a53", "-"])

    def test_codex_failure(self):
        d = self.mgr.create(backend="codex")
        self.mgr.send(d["id"], "BOOM")
        done = self.wait(d["id"])
        self.assertEqual(done["state"], "error")
        self.assertIn("Unauthorized", done["messages"][-1]["text"])
        self.assertIn("codex login", done["messages"][-1]["text"])

    @unittest.skipUnless(shutil.which("codex"), "codex CLI not installed")
    def test_codex_overrides_are_valid_config(self):
        """`codex mcp get` parses the same -c overrides without starting a model turn."""
        d = self.mgr.create(backend="codex")
        argv, _, _ = self.mgr.command(d)
        overrides = [x for i, a in enumerate(argv) if a == "-c" for x in ("-c", argv[i + 1])]
        out = subprocess.run(["codex", *overrides, "mcp", "get", "animator"], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("default_tools_approval_mode: approve", out.stdout)
        self.assertIn(f"command: {sys.executable}", out.stdout)


class DirectorMcpTest(DirectorBase):
    """The fake agent really launches the studio's MCP server from the config it was given."""

    def setUp(self):
        super().setUp()
        server.Handler.studio = self.studio
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.mgr.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def check(self, backend):
        d = self.mgr.create(backend=backend)
        self.mgr.send(d["id"], "MCP please")
        done = self.wait(d["id"])
        self.assertEqual(done["state"], "idle", done["messages"])
        said = [e for e in self.studio.bus.since(0, 10000) if e["type"] == "agent.said"]
        self.assertEqual([(e["agent"], e["message"]) for e in said], [(done["agent"], "Hello from the fake director")])
        return done

    def test_claude_reaches_the_studio_through_mcp(self):
        done = self.check("claude")
        self.assertRegex(done["messages"][-1]["text"], r"exposed \d+ tools")

    def test_codex_reaches_the_studio_through_mcp(self):
        self.check("codex")


if __name__ == "__main__":
    unittest.main()

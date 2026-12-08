"""1.7: pick your own council in plain words, ids read from each CLI, the
member's own councils file, and Codex + Hermes as the worker. Fake CLIs only:
no model is called in this file."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from council_runner import advisors, consult, picker  # noqa: E402
from council_runner.orchestrator import CouncilError  # noqa: E402

AGY_MODELS = """Fetching available models...
gemini-4-neon-high\tGemini 4 Neon (High)
gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)
gemini-4-neon-medium\tGemini 4 Neon (Medium)
gemini-4-carbon-medium\tGemini 4 Carbon (Medium)
gemini-4-carbon-high\tGemini 4 Carbon (High)
gemini-3-neon-high\tGemini 3 Neon (High)
claude-opus-5-5-high\tClaude Opus 5.5 (High)
"""
LEVELS6 = [{"effort": e, "description": e} for e in ("low", "medium", "high", "xhigh", "max", "ultra")]
CLAUDE_HELP = ("Usage: claude [options]\n"
               "  --effort <level>                      Effort level for the current session\n"
               "                                        (low, medium, high, xhigh, max)\n"
               "  --model <model>                       Model for the current session.\n")
CODEX_MODELS = json.dumps({"models": [
    {"slug": "gpt-6.2-sol", "visibility": "list"},
    {"slug": "gpt-6.2-astra", "visibility": "list", "supported_reasoning_levels": LEVELS6},
    {"slug": "gpt-6-astra", "visibility": "list"},
    {"slug": "gpt-7-astra", "visibility": "hide"},
]})


def claude_reply(model_id):
    return json.dumps({"is_error": False, "result": "READY",
                       "modelUsage": {model_id: {"inputTokens": 2}}})


CLAUDE_LEVELS5 = ["low", "medium", "high", "xhigh", "max"]


def claude_init_answer(claude, levels=None):
    """What `claude -p --bare --input-format stream-json ...` answers to the
    `initialize` control request (shape read from Claude Code 2.1.337 on the
    mini, 7 Dec 2026): one control_response with the model list. Fable is
    listed under its full id with a context tag, as on the real machine.
    levels: {alias: [levels] | [] (no effort setting)}; default all five."""
    rows = []
    for alias, mid in claude.items():
        lv = (levels or {}).get(alias, CLAUDE_LEVELS5)
        row = {"value": f"{mid}[1m]" if alias == "fable" else alias, "resolvedModel": mid,
               "displayName": alias.title(), "description": "fake"}
        if lv:
            row.update(supportsEffort=True, supportedEffortLevels=list(lv))
        rows.append(row)
    if "opus" in claude:
        rows.insert(0, dict(rows[[r["resolvedModel"] for r in rows].index(claude["opus"])],
                            value="default", displayName="Default (recommended)"))
    return json.dumps({"type": "control_response",
                       "response": {"subtype": "success", "request_id": "fusion-advisors-models",
                                    "response": {"models": rows, "account": {"tokenSource": "none"}}}}) + "\n"


def fake_runner(calls=None, agy=AGY_MODELS, codex=CODEX_MODELS, claude=None, agy_rc=0,
                claude_levels=None, claude_init_rc=0):
    claude = claude or {"fable": "claude-fable-5-2", "opus": "claude-opus-5-5"}

    def run(argv, timeout, input=None):
        if calls is not None:
            calls.append(list(argv))
        if argv[:2] == ["agy", "models"]:
            return agy_rc, agy if agy_rc == 0 else "", "" if agy_rc == 0 else "error: not signed in"
        if argv[:3] == ["codex", "debug", "models"]:
            return 0, codex, ""
        if argv[:2] == ["claude", "--help"]:
            return 0, CLAUDE_HELP, ""
        if argv[0] == "claude" and "--input-format" in argv:          # the model list, no model call
            if claude_init_rc:
                return claude_init_rc, "", "error: unknown option '--bare'"
            if '"initialize"' not in (input or ""):
                return 1, "", "no initialize request on stdin"
            return 0, claude_init_answer(claude, claude_levels), ""
        if argv[0] == "claude":
            alias = argv[argv.index("--model") + 1]
            if alias not in claude:
                return 1, json.dumps({"is_error": True, "result": f"model {alias} not on this plan"}), ""
            return 0, claude_reply(claude[alias]), ""
        return 127, "", "not installed"
    return run


def catalog(**kw):
    return picker.LiveCatalog(runner=fake_runner(**kw), workdir=Path(tempfile.mkdtemp()))


# --------------------------------------------------------------------------- #
class TestPlainWords(unittest.TestCase):
    def p(self, text):
        r = picker.parse_words(text)
        return r.worker, r.advisors, r.level

    def test_gabriels_sentence(self):
        self.assertEqual(self.p("Fable works, Astra and Neon advise"), ("fable", ["astra", "neon"], "normal"))

    def test_other_ways_of_saying_it(self):
        cases = {
            "Astra and Carbon advise, Opus works": ("opus", ["astra", "carbon"]),
            "Use Claude Fable as the worker and GPT-6.2 Astra plus Gemini Neon as advisors": ("fable", ["astra", "neon"]),
            "Opus does the work while Gemini 4 Carbon and Astra advise": ("opus", ["carbon", "astra"]),
            "Worker: Fable. Advisors: Astra, Neon": ("fable", ["astra", "neon"]),
            "let Astra lead and have Fable and Neon check it": ("astra", ["fable", "neon"]),
            "Hermes works, Opus and Neon advise": ("hermes", ["opus", "neon"]),
            "NeonMax works, Astra and Fable advise": ("neon", ["astra", "fable"]),
        }
        for text, (w, a) in cases.items():
            self.assertEqual(self.p(text)[:2], (w, a), text)

    def test_max_words(self):
        self.assertEqual(self.p("Fable works, Astra and Neon advise at max")[2], "max")
        self.assertEqual(self.p("Fable works, Astra and Opus advise on the hardest setting")[2], "max")

    def test_unclear_words_are_refused_not_guessed(self):
        for text, why in (
            ("", "say who works"),
            ("Fable and Astra", "can't tell"),
            ("Fable works, Opus works, Neon advises", "exactly one worker"),
            ("Fable works", "two or more advisors"),
            ("Fable works, Astra advises", "Advisors work in twos or more"),
            ("Fable works, Gemini and Astra advise", "Gemini.*alone is not enough"),
            ("Claude works, Astra advises", "Claude.*alone is not enough"),
            ("Fable works, Hermes advises", "Hermes can be the worker, not an advisor"),
            ("Opus works, Neon, Carbon, Astra, Fable and Opus advise", "four advisors at most"),
        ):
            with self.assertRaisesRegex(CouncilError, why, msg=text):
                picker.parse_words(text)

    def test_same_advisor_twice_counts_once(self):
        # the same advisor twice is one advisor, and one advisor is refused
        with self.assertRaisesRegex(CouncilError, "twos or more"):
            self.p("Fable works, Astra advises and Astra advises")


class TestIdsReadFromTheClis(unittest.TestCase):
    def test_newest_version_and_effort_are_read_from_agy(self):
        cat = catalog()
        self.assertEqual(cat.resolve("neon", "normal").seat.model, "gemini-4-neon-high")
        self.assertEqual(cat.resolve("neon", "max").seat.model, "gemini-4-neon-xhigh")
        # Carbon has no xhigh here: max falls back to high
        self.assertEqual(cat.resolve("carbon", "max").seat.model, "gemini-4-carbon-high")

    def test_astra_from_codex_catalog_skips_hidden(self):
        seat = catalog().resolve("astra", "normal").seat
        self.assertEqual((seat.cli, seat.model, seat.effort), ("codex", "gpt-6.2-astra", "high"))
        self.assertEqual(catalog().resolve("astra", "max").seat.effort, "xhigh")

    def test_claude_alias_resolved_by_one_ready_call(self):
        calls = []
        cat = catalog(calls=calls)
        self.assertEqual(cat.resolve("fable", "normal").seat.model, "claude-fable-5-2")
        self.assertEqual(cat.resolve("fable", "normal").seat.model, "claude-fable-5-2")
        claude_calls = [c for c in calls if c[0] == "claude" and "--help" not in c
                        and "--input-format" not in c]           # the model list calls no model
        self.assertEqual(len(claude_calls), 1)                 # cached: one call per alias
        c = claude_calls[0]
        self.assertIn("Reply with only the word READY.", c)
        self.assertEqual(c[c.index("--tools") + 1], "")
        self.assertIn("--no-session-persistence", c)

    def test_newer_release_on_the_machine_wins_without_a_code_change(self):
        agy = AGY_MODELS + "gemini-4.1-neon-high\tGemini 4.1 Neon (High)\n"
        codex = json.dumps({"models": [{"slug": "gpt-6.3-astra", "visibility": "list"},
                                       {"slug": "gpt-6.2-astra", "visibility": "list"}]})
        cat = catalog(agy=agy, codex=codex, claude={"fable": "claude-fable-5-3"})
        self.assertEqual(cat.resolve("neon", "normal").seat.model, "gemini-4.1-neon-high")
        self.assertEqual(cat.resolve("astra", "normal").seat.model, "gpt-6.3-astra")
        self.assertEqual(cat.resolve("fable", "normal").seat.model, "claude-fable-5-3")

    def test_unavailable_is_said_plainly(self):
        r = catalog(agy_rc=1).resolve("neon", "normal")
        self.assertIsNone(r.seat)
        self.assertIn("not signed in", r.problem)
        r = catalog(claude={"opus": "claude-opus-5-5"}).resolve("fable", "normal")
        self.assertIsNone(r.seat)
        self.assertIn("not on this plan", r.problem)

    def test_list_models_lines(self):
        lines = "\n".join(picker.list_models(catalog()))
        for want in ("Gemini Neon", "gemini-4-neon-high", "gpt-6.2-astra", "claude-fable-5-2", "claude-opus-5-5"):
            self.assertIn(want, lines)


class TestMemberCouncilsFile(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.dict(os.environ, {"FUSION_ADVISORS_HOME": str(self.home)})
        p.start()
        self.addCleanup(p.stop)
        self.shipped = set(consult.load_councils(ROOT / "councils.yaml")[0])

    def write(self, words, host="claude", **kw):
        pick = picker.parse_words(words)
        worker, seats, _ = picker.build_seats(pick, host, catalog())
        name = kw.pop("name", None) or picker.council_name(pick, host)
        return name, picker.write_member_council(name, worker, seats, words=pick.words,
                                                 shipped_names=self.shipped, **kw)

    def test_pick_writes_a_council_the_loader_reads(self):
        name, path = self.write("Fable works, Astra and Neon advise")
        self.assertEqual(name, "my-fable-astra-neon")
        self.assertEqual(path, self.home / "my-councils.yaml")
        councils, _ = consult.load_all_councils(ROOT / "councils.yaml")
        c = councils[name]
        self.assertEqual((c.source, c.host, c.worker.model), ("yours", "claude", "claude-fable-5-2"))
        self.assertEqual([(s.cli, s.model) for s in c.advisors],
                         [("codex", "gpt-6.2-astra"), ("antigravity", "gemini-4-neon-high")])
        self.assertEqual(c.fanout, "every_n:3")
        self.assertIn("[yours]", c.describe())
        self.assertIn("frontier", councils)                      # shipped ones are still there

    def test_second_pick_keeps_the_first_and_same_name_replaces(self):
        self.write("Fable works, Astra and Neon advise")
        self.write("Opus works, Carbon and Astra advise")
        self.write("Fable works, Astra and Neon advise at max", name="my-fable-astra-neon")
        councils, _ = consult.load_all_councils(ROOT / "councils.yaml")
        self.assertIn("my-opus-carbon-astra", councils)
        self.assertEqual(councils["my-fable-astra-neon"].advisors[1].model, "gemini-4-neon-xhigh")
        text = (self.home / "my-councils.yaml").read_text()
        self.assertEqual(text.count("my-fable-astra-neon:"), 1)
        self.assertTrue(list(self.home.glob("my-councils.yaml.bak-*")))

    def test_update_of_the_install_folder_never_touches_it(self):
        self.write("Fable works, Astra and Neon advise")
        self.assertFalse(str(self.home / "my-councils.yaml").startswith(str(ROOT)))

    def test_shipped_names_are_refused(self):
        with self.assertRaisesRegex(CouncilError, "shipped council name"):
            self.write("Fable works, Astra and Neon advise", name="frontier")

    def test_hand_written_clash_is_loud(self):
        (self.home / "my-councils.yaml").write_text(
            "daily:\n  - { seat: worker, cli: claude, model: a }\n  - { seat: advisor, cli: codex, model: b }\n")
        with self.assertRaisesRegex(CouncilError, "reuses a shipped name"):
            consult.load_all_councils(ROOT / "councils.yaml")

    def test_forget(self):
        self.write("Fable works, Astra and Neon advise")
        self.write("Opus works, Carbon and Astra advise")
        self.assertTrue(picker.forget_member_council("my-fable-astra-neon"))
        councils, _ = consult.load_all_councils(ROOT / "councils.yaml")
        self.assertNotIn("my-fable-astra-neon", councils)
        self.assertIn("my-opus-carbon-astra", councils)
        self.assertFalse(picker.forget_member_council("nope"))

    def test_worker_must_live_in_the_host(self):
        with self.assertRaisesRegex(CouncilError, "cannot be the worker in Claude Code"):
            self.write("Neon works, Astra and Opus advise", host="claude")
        name, _ = self.write("Neon works, Astra and Fable advise", host="antigravity")
        councils, _ = consult.load_all_councils(ROOT / "councils.yaml")
        self.assertEqual(councils[name].host, "antigravity")

    def test_hermes_and_codex_hosts(self):
        name, _ = self.write("Hermes works, Opus and Neon advise", host="hermes")
        name2, _ = self.write("Astra works, Fable and Carbon advise", host="codex")
        councils, _ = consult.load_all_councils(ROOT / "councils.yaml")
        self.assertEqual((councils[name].worker.cli, councils[name].worker.model), ("hermes", "any"))
        self.assertEqual((councils[name2].worker.cli, councils[name2].worker.model), ("codex", "gpt-6.2-astra"))
        self.assertIsNone(councils[name2].worker.effort)

    def test_nothing_is_written_when_an_advisor_is_missing(self):
        pick = picker.parse_words("Fable works, Astra and Neon advise")
        with self.assertRaisesRegex(CouncilError, "nothing was written"):
            picker.build_seats(pick, "claude", catalog(agy_rc=1))
        self.assertFalse((self.home / "my-councils.yaml").exists())

    def test_same_model_matching(self):
        sm = consult.same_model
        self.assertTrue(sm("claude-fable-5-2", "claude-fable-5-2"))
        self.assertTrue(sm("anthropic/claude-fable-5-2", "claude-fable-5-2"))
        self.assertTrue(sm("claude-fable-5-2", "fable"))
        self.assertTrue(sm("anything", "any"))
        self.assertFalse(sm("claude-opus-5-5", "claude-fable-5-2"))
        self.assertFalse(sm("gemini-4-carbon-high", "gemini-4-neon-high"))


# --------------------------------------------------------------------------- #
# Codex and Hermes as the worker
# --------------------------------------------------------------------------- #
from test_consult import fake_bin  # noqa: E402

SID = "019b-codex-session-0001"


class HostCase(unittest.TestCase):
    host = "codex"

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.bin = fake_bin()
        patches = [
            mock.patch.dict(os.environ, {"FUSION_ADVISORS_HOME": str(self.home)}),
            mock.patch.object(advisors, "get_login_path", return_value=str(self.bin)),
            mock.patch.object(advisors, "cli_versions", return_value={"claude": "1", "codex": "1", "antigravity": "1"}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop(consult.CHILD_ENV, None)
        (self.home / "my-councils.yaml").write_text(
            "my-astra-fable-neon:\n"
            "  - { seat: worker, cli: codex, model: gpt-6.2-astra }\n"
            "  - { seat: advisor, cli: claude, model: claude-fable-5-2 }\n"
            "  - { seat: advisor, cli: antigravity, model: gemini-4-neon-high }\n"
            "my-hermes-opus-neon:\n"
            "  - { seat: worker, cli: hermes, model: any }\n"
            "  - { seat: advisor, cli: claude, model: claude-opus-5-5 }\n"
            "  - { seat: advisor, cli: antigravity, model: gemini-4-neon-high }\n")

    def runs(self):
        return sorted((self.home / "council-runs").glob("*-consult-*"))


class TestCodexHook(HostCase):
    def hook(self, event, **fields):
        data = dict({"session_id": SID, "hook_event_name": event, "cwd": "/work",
                     "model": "gpt-6.2-astra", "turn_id": "t1"}, **fields)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = advisors.run_codex_hook(json.dumps(data))
        self.assertEqual(rc, 0)
        return json.loads(out.getvalue()) if out.getvalue().strip() else None

    def tool(self, i):
        return self.hook("PostToolUse", tool_name="Bash", tool_use_id=f"call_{i}",
                         tool_input={"command": f"ls step{i}"}, tool_response=f"output {i}")

    def test_off_does_nothing(self):
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="Plan my launch."))
        self.assertIsNone(self.tool(1))
        self.assertFalse((self.home / "council-runs").exists())

    def test_typed_on_is_done_by_the_hook_and_blocks_the_line(self):
        out = self.hook("UserPromptSubmit", prompt="fusion-advisors on my-astra-fable-neon")
        self.assertEqual(out["decision"], "block")
        self.assertIn("ON for this session", out["reason"])
        self.assertIn("Reply with only the word READY.", (self.bin / "agy.args").read_text())
        self.assertEqual(advisors.load_state(SID)["host"], "codex")
        out = self.hook("UserPromptSubmit", prompt="$fusion-advisors status")
        self.assertIn("ON for this session", out["reason"])
        out = self.hook("UserPromptSubmit", prompt="/fusion-advisors on frontier")
        self.assertIn("only runs inside Claude Code", out["reason"])

    def test_message_then_every_third_tool_call(self):
        self.hook("UserPromptSubmit", prompt="fusion-advisors on my-astra-fable-neon")
        out = self.hook("UserPromptSubmit", prompt="Plan my launch week.")
        ctx = out["hookSpecificOutput"]
        self.assertEqual(ctx["hookEventName"], "UserPromptSubmit")
        self.assertIn("### Advisor A", ctx["additionalContext"])
        self.assertNotIn("claude-fable", ctx["additionalContext"])     # blind
        self.assertIn("check-in 1 [message]", out["systemMessage"])
        packet = (self.runs()[0] / "packet.md").read_text()
        self.assertIn("Plan my launch week.", packet)
        self.assertIsNone(self.tool(1))
        self.assertIsNone(self.tool(2))
        out = self.tool(3)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertIn("[step3]", out["systemMessage"])
        packet = (self.runs()[-1] / "packet.md").read_text()
        self.assertIn("action: Bash", packet)
        self.assertIn("output 3", packet)
        self.assertEqual(len(self.runs()), 2)
        # a new message resets the count
        self.hook("UserPromptSubmit", prompt="Now the emails.")
        self.assertIsNone(self.tool(1))

    def test_off_removes_its_log(self):
        self.hook("UserPromptSubmit", prompt="fusion-advisors on my-astra-fable-neon")
        self.hook("UserPromptSubmit", prompt="Plan.")
        self.assertTrue(advisors._events_file(SID).exists())
        out = self.hook("UserPromptSubmit", prompt="fusion-advisors off")
        self.assertIn("OFF for this session", out["reason"])
        self.assertFalse(advisors._events_file(SID).exists())

    def test_advisor_child_and_junk_are_ignored(self):
        with mock.patch.dict(os.environ, {consult.CHILD_ENV: "1"}):
            self.assertIsNone(self.hook("UserPromptSubmit", prompt="fusion-advisors on my-astra-fable-neon"))
        self.assertEqual(advisors.run_codex_hook("not json"), 0)

    def test_codex_hooks_json_shape(self):
        data = json.loads((ROOT / "codex" / "hooks.json").read_text())
        self.assertEqual(set(data["hooks"]), {"UserPromptSubmit", "PostToolUse"})
        for groups in data["hooks"].values():
            h = groups[0]["hooks"][0]
            self.assertEqual(h["type"], "command")
            self.assertIn("codex-hook.sh", h["command"])
            self.assertGreaterEqual(h["timeout"], 300)
            self.assertGreaterEqual(h["additionalContextLimit"], 3000)

    def test_codex_wrapper_is_quiet_when_nothing_is_on(self):
        e = dict(os.environ, FUSION_ADVISORS_HOME=str(Path(tempfile.mkdtemp())))
        r = subprocess.run(["sh", str(ROOT / "codex" / "codex-hook.sh")], input='{"session_id":"x"}',
                           capture_output=True, text=True, env=e, timeout=60)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))


HSID = "20261207_211500_abc123"


class TestHermesHook(HostCase):
    def call(self, **payload):
        payload.setdefault("session_id", HSID)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = advisors.run_hermes_hook(json.dumps(payload))
        self.assertEqual(rc, 0)
        return json.loads(out.getvalue())

    def test_command_on_status_off(self):
        out = self.call(event="command", args="on my-hermes-opus-neon")
        self.assertIn("ON for this session", out["text"])
        self.assertIn("Main agent: whatever model this Hermes session runs", out["text"])
        self.assertIn("ON for this session", self.call(event="command", args="status")["text"])
        out = self.call(event="command", args="on daily")
        self.assertIn("only runs inside Claude Code", out["text"])
        self.assertIn("OFF for this session", self.call(event="command", args="off")["text"])

    def test_typed_switch_in_a_message_blocks_the_turn(self):
        out = self.call(event="pre_llm_call", user_message="fusion-advisors on my-hermes-opus-neon",
                        conversation_history=[])
        self.assertIn("ON for this session", out["block"])

    def test_start_of_message_and_every_third_step_go_to_the_inbox(self):
        self.call(event="command", args="on my-hermes-opus-neon")
        history = [{"role": "user", "content": "Earlier: write the brief."},
                   {"role": "assistant", "content": "Done, brief written.",
                    "tool_calls": [{"id": "c0", "function": {"name": "write_file", "arguments": "{\"path\": \"b.md\"}"}}]},
                   {"role": "tool", "tool_call_id": "c0", "content": "ok"}]
        self.assertEqual(self.call(event="pre_llm_call", user_message="Plan the launch.",
                                   conversation_history=history, model="claude-opus-5-5"), {})
        items = advisors.take_inbox(HSID)
        self.assertEqual(len(items), 1)
        self.assertIn("### Advisor A", items[0]["text"])
        self.assertIn("check-in 1 [message]", items[0]["user"])
        packet = (self.runs()[0] / "packet.md").read_text()
        self.assertIn("Plan the launch.", packet)
        self.assertIn("Earlier: write the brief.", packet)
        self.assertEqual(advisors.take_inbox(HSID), [])          # taken once
        # two tools in ONE batch (same api_request_id) are one step
        for rid, tid in (("r1", "a"), ("r1", "b"), ("r2", "c")):
            self.call(event="tool", tool_name="terminal", args={"command": tid},
                      result=f"out {tid}", api_request_id=rid, tool_call_id=tid)
        self.assertEqual(advisors.take_inbox(HSID), [])
        self.assertEqual(advisors.load_state(HSID)["step"], 2)
        self.call(event="tool", tool_name="read_file", args={"path": "x"}, result="contents",
                  api_request_id="r3", tool_call_id="d")
        items = advisors.take_inbox(HSID)
        self.assertEqual(items[0]["trigger"], "step3")
        self.assertIn("read_file", (self.runs()[-1] / "packet.md").read_text())

    def test_off_session_and_other_session_do_nothing(self):
        self.assertEqual(self.call(event="pre_llm_call", user_message="hi", conversation_history=[]), {})
        self.call(event="command", args="on my-hermes-opus-neon")
        self.assertEqual(self.call(event="pre_llm_call", session_id="20261207_000000_other1",
                                   user_message="hi", conversation_history=[]), {})
        self.assertEqual(self.runs(), [])                     # only `on`'s READY pings, no check-in

    def test_busy_marker_skips_a_second_overlapping_check_in(self):
        self.call(event="command", args="on my-hermes-opus-neon")
        advisors._busy_file(HSID).write_text(str(os.getpid()))   # "a check-in is running"
        self.call(event="pre_llm_call", user_message="Plan.", conversation_history=[])
        self.assertEqual(advisors.take_inbox(HSID), [])
        advisors._busy_file(HSID).write_text("999999")           # stale: that process is gone
        self.call(event="pre_llm_call", user_message="Plan.", conversation_history=[])
        self.assertEqual(len(advisors.take_inbox(HSID)), 1)

    def test_history_conversion(self):
        evs = advisors._history_events([
            {"role": "user", "content": [{"type": "text", "text": "Do X"}]},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "1", "function": {"name": "terminal", "arguments": "{\"command\": \"ls\"}"}}]},
            {"role": "tool", "tool_call_id": "1", "content": "a.txt"},
            {"role": "user", "content": "fusion-advisors on x"},
            {"role": "user", "content": "[Message withheld: a pre_llm_call policy hook blocked it.]"},
            {"role": "assistant", "content": "Fusion advisors — switching on council 'x'"},
        ])
        self.assertEqual([e["kind"] for e in evs], ["request", "action", "result"])
        self.assertEqual(evs[2]["tool"], "terminal")


class TestHermesPlugin(unittest.TestCase):
    """The plugin file itself, loaded without Hermes (its imports are guarded)."""

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "fa_hermes_plugin", ROOT / "hermes" / "fusion-advisors" / "__init__.py")
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.dict(os.environ, {"FUSION_ADVISORS_HOME": str(self.home),
                                         "FUSION_PLUGIN_ROOT": str(ROOT)})
        p.start()
        self.addCleanup(p.stop)

    def test_manifest(self):
        text = (ROOT / "hermes" / "fusion-advisors" / "plugin.yaml").read_text()
        for word in ("name: fusion-advisors", "pre_llm_call", "transform_tool_result"):
            self.assertIn(word, text)

    def test_registers_two_hooks_and_a_command(self):
        got = {"hooks": [], "commands": []}

        class Ctx:
            def register_hook(self, name, fn):
                got["hooks"].append(name)

            def register_command(self, name, handler=None, description="", **kw):
                got["commands"].append(name)
        self.mod.register(Ctx())
        self.assertEqual(sorted(got["hooks"]), ["pre_llm_call", "transform_tool_result"])
        self.assertEqual(got["commands"], ["fusion-advisors", "fusion-advisor"])   # singular too

    def test_costs_nothing_when_off(self):
        with mock.patch.object(self.mod.subprocess, "Popen") as popen:
            self.assertIsNone(self.mod.on_pre_llm_call(session_id=HSID, user_message="hi",
                                                       conversation_history=[]))
            self.assertIsNone(self.mod.on_transform_tool_result(
                session_id=HSID, tool_name="terminal", args={}, result="x"))
            popen.assert_not_called()

    def test_late_notes_are_delivered_on_the_next_tool_result(self):
        sessions = self.home / "advisors" / "sessions"
        sessions.mkdir(parents=True)
        (sessions / f"{HSID}.json").write_text(json.dumps({"session_id": HSID, "host": "hermes",
                                                           "council": "x"}))
        (sessions / f"{HSID}.inbox").write_text(json.dumps(
            [{"kind": "context", "text": "FUSION ADVISORS — check-in. ### Advisor A\nDo Y.",
              "user": "seen", "trigger": "message"}]))
        with mock.patch.object(self.mod, "_run_runner", return_value=None):
            out = self.mod.on_transform_tool_result(session_id=HSID, tool_name="terminal",
                                                    args={}, result="plain result",
                                                    api_request_id="r1", tool_call_id="t")
        self.assertTrue(out.startswith("plain result"))
        self.assertIn("arrived late", out)
        self.assertIn("Do Y.", out)
        self.assertFalse((sessions / f"{HSID}.inbox").exists())


if __name__ == "__main__":
    unittest.main()

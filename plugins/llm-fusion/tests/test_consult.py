"""Consult mode ("Fusion advisors"): council presets, adapter argv, the packet
builder, a failing advisor, and the Claude Code hook."""
import asyncio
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

from council_runner import advisors, consult  # noqa: E402
from council_runner.adapters import get_adapter  # noqa: E402
from council_runner.core import (  # noqa: E402
    AgentSpec, Status, _mini_yaml, strip_self_identification,
)
from council_runner.orchestrator import CouncilError  # noqa: E402

ASTRA = "gpt-6.2-astra"
NEON = "gemini-4-neon-high"


# --------------------------------------------------------------------------- #
# Fake CLIs (argv recorders) — no model is called in this file
# --------------------------------------------------------------------------- #
def _write_exe(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)


def fake_bin(codex="ok", agy="ok", claude="ok") -> Path:
    """A folder holding fake codex / agy / claude. Each records its argv and
    the FUSION_ADVISOR_CHILD value it was started with."""
    d = Path(tempfile.mkdtemp())
    record = (f"printf '%s\\n' \"$@\" > '{d}/NAME.args'\n"
              f"printf '%s' \"$FUSION_ADVISOR_CHILD\" > '{d}/NAME.child'\n")
    codex_ok = ("out=''\nprev=''\nfor a in \"$@\"; do [ \"$prev\" = '-o' ] && out=\"$a\"; prev=\"$a\"; done\n"
                "printf 'NOTE FROM CODEX: check the outline order.' > \"$out\"\n")
    bodies = {
        "codex": {"ok": codex_ok,
                  "old": f"echo run >> '{d}/codex.runs'\n"
                         "for a in \"$@\"; do [ \"$a\" = '--disable' ] && "
                         "{ echo 'Error: Unknown feature flag: apps' >&2; exit 1; }; done\n" + codex_ok,
                  "fail": f"echo run >> '{d}/codex.runs'\n"
                          "echo \"ERROR: The 'x' model is not supported\" >&2\nexit 1\n"},
        "agy": {"ok": "printf '{\"status\":\"SUCCESS\",\"response\":\"NOTE FROM AGY: add a pilot week.\"}'\n",
                "fail": "printf '{\"status\":\"ERROR\",\"response\":\"\",\"error\":\"invalid model selection\"}'\n"
                        "echo 'error: invalid model selection' >&2\nexit 1\n"},
        "claude": {"ok": "printf '{\"is_error\":false,\"result\":\"NOTE FROM CLAUDE: name the keeper.\"}'\n",
                   "fail": "exit 1\n"},
    }
    for name, mode in (("codex", codex), ("agy", agy), ("claude", claude)):
        _write_exe(d / name, record.replace("NAME", name) + bodies[name][mode])
    return d


def args_of(d: Path, name: str) -> list:
    return (d / f"{name}.args").read_text().splitlines()


def shipped():
    return consult.load_councils(ROOT / "councils.yaml")


def run(coro):
    return asyncio.run(coro)


def consult_once(council_name: str, bindir: Path, packet="## The user's request\nPlan a course.",
                 runs=None):
    councils, _ = shipped()
    return run(consult.run_consult(
        councils[council_name], packet,
        prompt_template=consult.load_advisor_prompt(ROOT),
        runs_base=runs or Path(tempfile.mkdtemp()), login_path=str(bindir),
        timeout=10, retries=0, quiet=True))


# --------------------------------------------------------------------------- #
# Council presets
# --------------------------------------------------------------------------- #
class TestCouncilPresets(unittest.TestCase):
    def _load(self, body: str):
        f = Path(tempfile.mkdtemp()) / "councils.yaml"
        f.write_text(body)
        return consult.load_councils(f)

    def test_shipped_councils_match_gabriels_table(self):
        councils, defaults = shipped()
        want = {
            "frontier": ("claude-fable-5-2", [("codex", ASTRA), ("antigravity", "gemini-4-carbon-high")]),
            "frontier-neon": ("claude-fable-5-2", [("codex", ASTRA), ("antigravity", NEON)]),
            "daily": ("claude-opus-5-5", [("codex", ASTRA), ("antigravity", NEON)]),
            "self": ("claude-fable-5-2", [("claude", "claude-fable-5-2"), ("claude", "claude-fable-5-2")]),
        }
        for name, (worker, advisors_) in want.items():
            c = councils[name] if name == "self" else consult.get_council(councils, name)
            if name == "self":
                with self.assertRaisesRegex(CouncilError, "different model"):
                    consult.get_council(councils, name)
            self.assertEqual((c.worker.cli, c.worker.model), ("claude", worker), name)
            self.assertEqual([(s.cli, s.model) for s in c.advisors], advisors_, name)
            self.assertEqual(c.fanout, "every_n:3", name)
        self.assertEqual(defaults["fanout"], "every_n:3")

    def test_oversize_saved_group_cannot_switch_on(self):
        text = "old:\n  - { seat: worker, cli: hermes, model: any }\n"
        text += "".join("  - { seat: advisor, cli: codex, model: m-%s }\n" % n for n in range(5))
        councils, _ = self._load(text)
        with self.assertRaisesRegex(CouncilError, "up to four"):
            consult.get_council(councils, "old")

    def test_astra_lead_is_written_down_but_not_switched_on(self):
        councils, _ = shipped()
        self.assertIn("astra-lead", councils)
        self.assertFalse(councils["astra-lead"].enabled)
        self.assertEqual(councils["astra-lead"].worker.cli, "codex")
        with self.assertRaisesRegex(CouncilError, "not switched on yet"):
            consult.get_council(councils, "astra-lead")

    def test_no_grok_in_any_shipped_council(self):
        councils, _ = shipped()
        for c in councils.values():
            for seat in (c.worker,) + c.advisors:
                self.assertNotIn("grok", (seat.cli + seat.model).lower(), c.name)
        self.assertNotIn("grok", (ROOT / "prompts" / "advisor_consult.md").read_text().lower())

    def test_grok_seat_is_rejected(self):
        for seat in ("{ seat: advisor, cli: grok, model: grok-4.6 }",
                     "{ seat: advisor, cli: codex, model: grok-4.6 }"):
            with self.assertRaisesRegex(CouncilError, "Grok is not allowed"):
                self._load("x:\n  - { seat: worker, cli: claude, model: m }\n  - " + seat + "\n")

    def test_dead_gemini_cli_is_rejected(self):
        with self.assertRaisesRegex(CouncilError, "unsupported cli 'gemini'"):
            self._load("x:\n  - { seat: worker, cli: claude, model: m }\n"
                       "  - { seat: advisor, cli: gemini, model: gemini-4 }\n")

    def test_needs_exactly_one_worker_and_an_advisor(self):
        with self.assertRaisesRegex(CouncilError, "exactly one worker"):
            self._load("x:\n  - { seat: advisor, cli: codex, model: a }\n")
        with self.assertRaisesRegex(CouncilError, "exactly one worker"):
            self._load("x:\n  - { seat: worker, cli: claude, model: a }\n"
                       "  - { seat: worker, cli: claude, model: b }\n"
                       "  - { seat: advisor, cli: codex, model: c }\n")
        with self.assertRaisesRegex(CouncilError, "at least one advisor"):
            self._load("x:\n  - { seat: worker, cli: claude, model: a }\n")

    def test_worker_must_be_a_known_app_and_later_still_parks(self):
        # 1.7: the worker can be Claude Code, Antigravity, Codex or Hermes.
        with self.assertRaisesRegex(CouncilError, "unsupported cli 'cursor' for a consult worker seat"):
            self._load("x:\n  - { seat: worker, cli: cursor, model: a }\n"
                       "  - { seat: advisor, cli: claude, model: b }\n")
        body = ("x:\n  - { seat: worker, cli: codex, model: a }\n"
                "  - { seat: advisor, cli: claude, model: b }\n"
                "  - { seat: advisor, cli: antigravity, model: c }\n")
        self.assertTrue(self._load(body)[0]["x"].enabled)
        # 1.7.1: advisors work in twos or more. A hand-written one-advisor
        # council still loads (the file keeps working) but never switches on.
        one = self._load("y:\n  - { seat: worker, cli: codex, model: a }\n"
                         "  - { seat: advisor, cli: claude, model: b }\n")[0]["y"]
        self.assertFalse(one.enabled)
        with self.assertRaisesRegex(CouncilError, "Advisors work in twos or more"):
            consult.get_council({"y": one}, "y")
        councils, _ = self._load("later:\n  x: \"not yet\"\n" + body)
        self.assertFalse(councils["x"].enabled)

    def test_fanout_parsing_and_overrides(self):
        self.assertEqual(consult.parse_fanout("user_turn"), ("user_turn", None))
        self.assertEqual(consult.parse_fanout("manual"), ("manual", None))
        self.assertEqual(consult.parse_fanout("every_n:3"), ("every_n", 3))
        for bad in ("every_n:0", "every_n", "always", ""):
            with self.assertRaises(CouncilError):
                consult.parse_fanout(bad)
        councils, _ = self._load(
            "defaults:\n  fanout: user_turn\nfanout:\n  y: \"every_n:5\"\n"
            "x:\n  - { seat: worker, cli: claude, model: a }\n  - { seat: advisor, cli: codex, model: b }\n"
            "y:\n  - { seat: worker, cli: claude, model: a }\n  - { seat: advisor, cli: codex, model: b }\n")
        self.assertEqual(councils["x"].fanout, "user_turn")
        self.assertEqual(councils["y"].every_n, 5)
        with self.assertRaisesRegex(CouncilError, "bad fanout"):
            self._load("defaults:\n  fanout: sometimes\n"
                       "x:\n  - { seat: worker, cli: claude, model: a }\n"
                       "  - { seat: advisor, cli: codex, model: b }\n")

    def test_unknown_council_lists_the_usable_ones(self):
        councils, _ = shipped()
        with self.assertRaisesRegex(CouncilError, "daily"):
            consult.get_council(councils, "course")

    def test_subset_loader_matches_pyyaml(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        text = (ROOT / "councils.yaml").read_text()
        self.assertEqual(_mini_yaml(text), yaml.safe_load(text))

    def test_one_shared_brief_no_roles(self):
        prompt = consult.load_advisor_prompt(ROOT)
        self.assertIn("{{PACKET}}", prompt)
        self.assertNotIn("{{ROLE}}", prompt)
        self.assertIn("advisor, not the acting agent", prompt)
        councils, _ = shipped()
        self.assertEqual({s.role for s in consult.advisor_specs(councils["daily"])}, {"-"})

    def test_old_modes_keep_their_own_catalog_rule(self):
        # consult presets must not leak into the sealed-council catalog (3 models, 2 providers)
        from council_runner.model_catalog import MODEL_CHOICES
        self.assertEqual(len(MODEL_CHOICES), 3)
        self.assertNotIn(ASTRA, {c.model for c in MODEL_CHOICES})


# --------------------------------------------------------------------------- #
# Adapter argv
# --------------------------------------------------------------------------- #
class TestConsultArgv(unittest.TestCase):
    def test_every_advisor_gets_the_same_prompt_and_right_flags(self):
        d = fake_bin()
        out = consult_once("daily", d)
        self.assertEqual(out.arrived, 2)
        prompt = (out.paths.root / "prompt.md").read_text()

        codex = args_of(d, "codex")
        self.assertEqual(codex[0], "exec")
        for flag in ("--ephemeral", "--ignore-user-config", "--skip-git-repo-check"):
            self.assertIn(flag, codex)
        self.assertEqual(codex[codex.index("-s") + 1], "read-only")
        self.assertEqual(codex[codex.index("-m") + 1], ASTRA)
        # no skill or app listings for a seat that only writes a note
        self.assertIn("skills.include_instructions=false", codex)
        self.assertEqual([codex[i + 1] for i, a in enumerate(codex) if a == "--disable"], ["apps", "plugins"])

        agy = args_of(d, "agy")
        self.assertEqual(agy[0], "--print")
        self.assertEqual(agy[agy.index("--model") + 1], NEON)
        self.assertIn("--sandbox", agy)
        self.assertEqual(agy[agy.index("--output-format") + 1], "json")
        self.assertNotIn("--dangerously-skip-permissions", agy)

        # same brief for all: both argv carry the identical prompt text
        self.assertIn(prompt.strip(), (d / "codex.args").read_text())
        self.assertIn(prompt.strip(), (d / "agy.args").read_text())
        self.assertIn("Plan a course.", prompt)

    def test_claude_advisor_seat_has_no_tools(self):
        d = fake_bin()
        out = consult_once("self", d)
        self.assertEqual(out.arrived, 2)
        claude = args_of(d, "claude")
        self.assertEqual(claude[0], "-p")
        self.assertEqual(claude[claude.index("--model") + 1], "claude-fable-5-2")
        self.assertEqual(claude[claude.index("--tools") + 1], "")
        self.assertIn("--no-session-persistence", claude)
        self.assertNotIn("--append-system-prompt", claude)   # no role text in consult

    def _codex_call(self, d, **kw):
        spec = AgentSpec(name="a", cli="codex", model=ASTRA, role="-")
        wd = Path(tempfile.mkdtemp())
        if kw.get("execute"):
            kw["sandbox"] = wd / "sandbox"
            kw["sandbox"].mkdir()
        return run(get_adapter(spec, str(d)).invoke("hi", model=ASTRA, workdir=wd, timeout=5, **kw))

    def test_codex_executor_keeps_skills_and_apps(self):
        d = fake_bin()
        self.assertEqual(self._codex_call(d, execute=True).status, Status.OK)
        codex = args_of(d, "codex")
        self.assertEqual(codex[codex.index("-s") + 1], "workspace-write")
        self.assertNotIn("--disable", codex)
        self.assertNotIn("skills.include_instructions=false", codex)

    def test_older_codex_that_rejects_the_lean_flags_still_answers(self):
        d = fake_bin(codex="old")
        res = self._codex_call(d)
        self.assertEqual(res.status, Status.OK)
        self.assertIn("NOTE FROM CODEX", res.answer)
        self.assertEqual((d / "codex.runs").read_text().split(), ["run", "run"])
        codex = args_of(d, "codex")
        self.assertNotIn("--disable", codex)
        self.assertIn("--ignore-user-config", codex)
        self.assertEqual(codex[codex.index("-s") + 1], "read-only")

    def test_other_codex_failures_are_not_run_twice(self):
        d = fake_bin(codex="fail")
        self.assertEqual(self._codex_call(d).status, Status.ERROR)
        self.assertEqual((d / "codex.runs").read_text().split(), ["run"])

    def test_codex_effort_can_be_set_per_seat(self):
        d = fake_bin()
        for effort, want in ((None, 'model_reasoning_effort="xhigh"'), ("high", 'model_reasoning_effort="high"')):
            spec = AgentSpec(name="a", cli="codex", model=ASTRA, role="-", effort=effort)
            wd = Path(tempfile.mkdtemp())
            res = run(get_adapter(spec, str(d)).invoke("hi", model=ASTRA, workdir=wd, timeout=5))
            self.assertEqual(res.status, Status.OK)
            self.assertIn(want, args_of(d, "codex"))

    def test_claude_effort_can_be_set_per_seat(self):
        d = fake_bin()
        wd = Path(tempfile.mkdtemp())
        spec_default = AgentSpec(name="a", cli="claude", model="claude-fable-5-2", role="-")
        res = run(get_adapter(spec_default, str(d)).invoke("hi", model="claude-fable-5-2", workdir=wd, timeout=5))
        self.assertEqual(res.status, Status.OK)
        self.assertNotIn("--effort", args_of(d, "claude"))

        spec_high = AgentSpec(name="a", cli="claude", model="claude-fable-5-2", role="-", effort="high")
        res = run(get_adapter(spec_high, str(d)).invoke("hi", model="claude-fable-5-2", workdir=wd, timeout=5))
        self.assertEqual(res.status, Status.OK)
        argv = args_of(d, "claude")
        self.assertEqual(argv[argv.index("--effort") + 1], "high")

    def test_advisor_children_carry_the_guard_and_it_does_not_leak(self):
        os.environ.pop(consult.CHILD_ENV, None)
        d = fake_bin()
        consult_once("daily", d)
        self.assertEqual((d / "codex.child").read_text(), "1")
        self.assertEqual((d / "agy.child").read_text(), "1")
        self.assertNotIn(consult.CHILD_ENV, os.environ)


# --------------------------------------------------------------------------- #
# Run folder, the seal, and a failing advisor
# --------------------------------------------------------------------------- #
class TestConsultRun(unittest.TestCase):
    def test_run_folder_holds_packet_raw_answers_mapping_and_meta(self):
        d = fake_bin()
        out = consult_once("daily", d)
        root = out.paths.root
        self.assertIn("-consult-daily-", root.name)
        self.assertEqual((root / "packet.md").read_text().strip(), "## The user's request\nPlan a course.")
        self.assertTrue((root / "private" / "advisor-1-codex" / "answer.md").exists())
        self.assertTrue((root / "private" / "advisor-2-antigravity" / "stdout.txt").exists())
        mapping = json.loads((root / "mapping.json").read_text())
        self.assertEqual(sorted(mapping), ["A", "B"])
        self.assertEqual({m["model"] for m in mapping.values()}, {ASTRA, NEON})
        meta = json.loads((root / "meta.json").read_text())
        self.assertEqual(meta["mode"], "consult")
        self.assertEqual(meta["council"], "daily")
        self.assertEqual(meta["status"], "complete")
        self.assertEqual(meta["worker"]["model"], "claude-opus-5-5")
        self.assertEqual([s["model"] for s in meta["seats"]], [ASTRA, NEON])
        self.assertTrue(all("duration_s" in s for s in meta["seats"]))

    def test_worker_text_is_lettered_and_never_names_a_model(self):
        d = fake_bin()
        out = consult_once("daily", d)
        text = consult.format_notes(out)
        self.assertIn("### Advisor A", text)
        self.assertIn("### Advisor B", text)
        self.assertIn("advice", text)
        for name in (ASTRA, NEON, "codex", "antigravity", "gemini", "gpt"):
            self.assertNotIn(name, text.lower().replace("note from codex", "").replace("note from agy", ""))
        self.assertEqual((out.paths.root / "notes.md").read_text(), text)

    def test_one_advisor_failing_returns_the_rest_loudly(self):
        d = fake_bin(agy="fail")
        out = consult_once("daily", d)
        self.assertEqual((out.arrived, out.asked), (1, 2))
        self.assertEqual([r.model for r in out.failed], [NEON])
        text = consult.format_notes(out)
        self.assertIn("1 of 2 notes arrived", text)
        self.assertIn("LOUD: 1 of 2 advisors FAILED", text)
        self.assertIn("NOTE FROM CODEX", text)
        self.assertNotIn(NEON, text)                       # worker stays blind
        loud = consult.failure_lines(out)                   # the user is told which one
        self.assertEqual(len(loud), 1)
        self.assertIn(f"antigravity/{NEON}", loud[0])
        self.assertIn("invalid model selection", loud[0])
        meta = json.loads((out.paths.root / "meta.json").read_text())
        self.assertEqual(meta["status"], "degraded")
        self.assertEqual(meta["notes_arrived"], 1)
        self.assertIn(NEON, meta["failed"][0])
        self.assertEqual(len(json.loads((out.paths.root / "mapping.json").read_text())), 1)

    def test_all_advisors_failing_does_not_raise(self):
        d = fake_bin(codex="fail", agy="fail")
        out = consult_once("daily", d)
        self.assertEqual(out.arrived, 0)
        text = consult.format_notes(out)
        self.assertIn("LOUD: 2 of 2 advisors FAILED", text)
        self.assertIn("without advice", text)
        self.assertEqual(json.loads((out.paths.root / "meta.json").read_text())["status"], "failed")

    def test_codex_failure_reason_is_the_error_line(self):
        d = fake_bin(codex="fail")
        out = consult_once("daily", d)
        self.assertIn("model is not supported", consult.failure_lines(out)[0])

    def test_notes_block_stays_under_the_hook_cap(self):
        d = fake_bin()
        out = consult_once("daily", d)
        out.notes = {"A": "x" * 30000, "B": "y" * 30000}
        text = consult.format_notes(out)
        self.assertLess(len(text), 10000)
        self.assertIn("cut to fit", text)
        self.assertIn("### Advisor B", text)

    def test_empty_packet_is_refused(self):
        with self.assertRaisesRegex(CouncilError, "packet is empty"):
            consult_once("daily", fake_bin(), packet="   ")

    def test_narrow_scrub_keeps_tool_names_but_hides_self_naming(self):
        text, hits = strip_self_identification(
            "Use a Claude Code hook and the Codex sandbox, such as Gemini does.")
        self.assertEqual(hits, [])
        self.assertIn("Claude Code hook", text)
        text, hits = strip_self_identification("I am Gemini. As Claude, I would wait.")
        self.assertEqual(len(hits), 2)
        self.assertNotIn("Gemini", text)

    def test_cli_consult_mode_end_to_end(self):
        from council_runner import cli
        d = fake_bin(agy="fail")
        runs = Path(tempfile.mkdtemp())
        packet = runs / "packet.md"
        packet.write_text("## The user's request\nPlan a course.")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli, "get_login_path", return_value=str(d)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(["--mode", "consult", "--council", "daily",
                           "--packet-file", str(packet), "--runs-dir", str(runs)])
        self.assertEqual(rc, 0)
        self.assertIn("### Advisor A", out.getvalue())
        self.assertNotIn(NEON, out.getvalue())
        self.assertIn(f"ADVISOR FAILED: antigravity/{NEON}", err.getvalue())
        self.assertEqual(len(list(runs.glob("*-consult-daily-manual"))), 1)

    def test_cli_rejects_unknown_and_parked_councils(self):
        from council_runner import cli
        for name in ("nope", "astra-lead"):
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                rc = cli.main(["--mode", "consult", "--council", name, "--packet-file", "/dev/null"])
            self.assertEqual(rc, 2)


# --------------------------------------------------------------------------- #
# Packet builder
# --------------------------------------------------------------------------- #
def _row(kind, content, **extra):
    msg = {"role": kind, "content": content}
    if kind == "assistant":
        msg["id"] = extra.pop("mid", "msg_1")
        msg["model"] = extra.pop("model", "claude-opus-5-5")
    return dict({"type": kind, "isSidechain": False, "message": msg}, **extra)


def _tool_use(tid, name, inp):
    return {"type": "tool_use", "id": tid, "name": name, "input": inp}


def _tool_result(tid, text):
    return {"type": "tool_result", "tool_use_id": tid, "content": [{"type": "text", "text": text}]}


def transcript(rows) -> Path:
    f = Path(tempfile.mkdtemp()) / "t.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return f


class TestPacketBuilder(unittest.TestCase):
    def setUp(self):
        self.big = "START" + ("x" * 9000) + "END"
        self.rows = [
            {"type": "queue-operation", "operation": "enqueue"},
            _row("user", "Old question about pricing."),
            _row("assistant", [{"type": "text", "text": "Old answer: charge monthly."}], mid="m0"),
            _row("user", "<system-reminder>hidden rules</system-reminder>Plan my 6 month course."),
            _row("user", "meta noise", isMeta=True),
            _row("assistant", [{"type": "thinking", "thinking": "secret thoughts"},
                               {"type": "text", "text": "I will read the notes first."}], mid="m1"),
            _row("assistant", [_tool_use("t1", "Read", {"file_path": "/notes/course.md"})], mid="m1"),
            _row("user", [_tool_result("t1", self.big)]),
            _row("assistant", [_tool_use("s1", "Bash", {"command": "ls"})], mid="sub", isSidechain=True),
            _row("assistant", [_tool_use("t2", "Bash", {"command": "ls modules"})], mid="m2"),
            _row("user", [_tool_result("t2", "module-1\nmodule-2")]),
            _row("user", "[Request interrupted by user]"),
        ]
        self.events = advisors.read_transcript(transcript(self.rows))

    def test_request_actions_as_lines_results_as_previews(self):
        packet = advisors.build_packet(self.events, cwd="/work")
        self.assertIn("## The user's request\nPlan my 6 month course.", packet)
        self.assertIn("Working folder: /work", packet)
        self.assertIn('[step 1] action: Read {"file_path": "/notes/course.md"}', packet)
        self.assertIn("[step 1] worker said: I will read the notes first.", packet)
        self.assertIn('[step 2] action: Bash {"command": "ls modules"}', packet)
        self.assertIn("[step 2] result (Bash): module-1\nmodule-2", packet)

    def test_tool_result_is_cut_to_about_4000_start_and_end(self):
        packet = advisors.build_packet(self.events)
        line = [p for p in packet.split("[step ") if p.startswith("1] result (Read)")][0]
        self.assertIn("START", line)
        self.assertIn("END", line)
        self.assertIn("characters cut", line)
        self.assertLess(len(line), 4300)
        self.assertEqual(len(advisors.preview("a" * 100)), 100)

    def test_noise_is_left_out(self):
        packet = advisors.build_packet(self.events)
        for gone in ("hidden rules", "meta noise", "secret thoughts", "Request interrupted",
                     '"command": "ls"}'):
            self.assertNotIn(gone, packet)

    def test_earlier_turns_are_summarised_not_replayed(self):
        packet = advisors.build_packet(self.events)
        self.assertIn("## Earlier in this session", packet)
        self.assertIn("The user asked: Old question about pricing.", packet)
        self.assertIn("ended with: Old answer: charge monthly.", packet)

    def test_new_message_is_the_request_and_nothing_is_done_yet(self):
        packet = advisors.build_packet(self.events, prompt="Now write module 1.")
        self.assertIn("## The user's request\nNow write module 1.", packet)
        self.assertIn("Nothing yet. The worker is about to start.", packet)
        self.assertIn("The user asked: Plan my 6 month course.", packet)
        self.assertNotIn("[step 2] action", packet)

    def test_new_message_already_in_transcript_is_not_doubled(self):
        events = advisors.read_transcript(transcript(self.rows[:3] + [_row("user", "Now write module 1.")]))
        packet = advisors.build_packet(events, prompt="Now write module 1.")
        self.assertEqual(packet.count("Now write module 1."), 1)

    def test_hook_batch_fills_in_what_the_transcript_lacks(self):
        calls = [{"tool_name": "Bash", "tool_use_id": "t2", "tool_input": {"command": "ls modules"},
                  "tool_response": "dup"},
                 {"tool_name": "Write", "tool_use_id": "t3", "tool_input": {"file_path": "/m1.md"},
                  "tool_response": {"ok": True}}]
        packet = advisors.build_packet(self.events, tool_calls=calls)
        self.assertNotIn("dup", packet)                       # already in the transcript
        self.assertIn('action: Write {"file_path": "/m1.md"}', packet)
        self.assertIn('result (Write): {\n "ok": true\n}', packet)

    def test_oldest_lines_are_cut_first_and_request_is_kept(self):
        rows = [_row("user", "Plan my 6 month course.")]
        for i in range(40):
            rows.append(_row("assistant", [_tool_use(f"t{i}", "Read", {"n": i})], mid=f"m{i}"))
            rows.append(_row("user", [_tool_result(f"t{i}", f"RESULT-{i:02d} " + "z" * 3000)]))
        packet = advisors.build_packet(advisors.read_transcript(transcript(rows)), max_chars=20000)
        self.assertIn("Plan my 6 month course.", packet)
        self.assertIn("RESULT-39", packet)
        self.assertNotIn("RESULT-00", packet)
        self.assertIn("earlier lines cut to fit", packet)
        self.assertLess(len(packet), 24001)

    def test_secrets_are_scrubbed_before_the_packet_leaves(self):
        rows = [_row("user", "Check my env."),
                _row("assistant", [_tool_use("t1", "Bash", {"command": "env"})], mid="m1"),
                _row("user", [_tool_result(
                    "t1", "MY_API_TOKEN=abcdef1234567890\nOPENAI_API_KEY=sk-abcdefghijklmnopqrstuvwx\nHOME=/home/x")])]
        packet = advisors.build_packet(advisors.read_transcript(transcript(rows)))
        self.assertNotIn("abcdef1234567890", packet)
        self.assertNotIn("sk-abcdefghij", packet)
        self.assertIn("HOME=/home/x", packet)

    def test_json_style_secrets_are_scrubbed(self):
        out = advisors.redact_secrets('{"api_key": "abcd1234efgh", "password": "hunter2hunter2", "name": "course"}')
        self.assertNotIn("abcd1234efgh", out)
        self.assertNotIn("hunter2hunter2", out)
        self.assertIn('"name": "course"', out)

    def test_secret_is_scrubbed_before_text_is_shortened(self):
        key = "-----BEGIN RSA PRIVATE KEY-----\n" + ("QUJD" * 400) + "\n-----END RSA PRIVATE KEY-----"
        rows = [_row("user", "Save my key."),
                _row("assistant", [_tool_use("t1", "Write", {"file_path": "/k.pem", "content": key})], mid="m1"),
                _row("user", [_tool_result("t1", "top\n" + key + "\n" + ("z" * 9000))])]
        packet = advisors.build_packet(advisors.read_transcript(transcript(rows)))
        self.assertNotIn("QUJDQUJD", packet)
        self.assertIn("[private key removed]", packet)
        # a key whose end marker is already gone is still removed
        self.assertNotIn("QUJD", advisors.redact_secrets("-----BEGIN PRIVATE KEY-----\nQUJDQUJD"))

    def test_hook_result_keeps_the_step_of_its_action(self):
        events = advisors.read_transcript(transcript(self.rows[:-2]))   # t2 action there, its result not yet
        packet = advisors.build_packet(events, tool_calls=[
            {"tool_name": "Bash", "tool_use_id": "t2", "tool_input": {"command": "ls modules"},
             "tool_response": "module-1"}])
        self.assertIn("[step 2] result (Bash): module-1", packet)

    def test_a_compaction_summary_is_not_the_users_request(self):
        rows = self.rows[:4] + [
            _row("user", "This session is being continued from a previous conversation. Summary: ..."),
            _row("user", "Summary of everything so far.", isCompactSummary=True)]
        packet = advisors.build_packet(advisors.read_transcript(transcript(rows)))
        self.assertIn("## The user's request\nPlan my 6 month course.", packet)
        self.assertNotIn("Summary of everything", packet)

    def test_worker_model_is_read_from_the_transcript(self):
        self.assertEqual(advisors.worker_model(self.events), "claude-opus-5-5")

    def test_missing_transcript_gives_an_empty_event_list(self):
        self.assertEqual(advisors.read_transcript("/no/such/file.jsonl"), [])
        self.assertEqual(advisors.read_transcript(None), [])


# --------------------------------------------------------------------------- #
# Session state + hook
# --------------------------------------------------------------------------- #
SID = "sess-0000-1111-2222"


class HookCase(unittest.TestCase):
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
        self.transcript = transcript([
            _row("user", "Plan my 6 month course."),
            _row("assistant", [_tool_use("t1", "Read", {"file_path": "/notes.md"})], mid="m1"),
            _row("user", [_tool_result("t1", "notes about the course")]),
        ])

    def on(self, council="daily"):
        advisors.save_state({"session_id": SID, "council": council, "fanout": "every_n:3",
                             "step": 0, "turns": 0, "checkins": 0})

    def hook(self, event, **fields):
        data = dict({"session_id": SID, "hook_event_name": event,
                     "transcript_path": str(self.transcript), "cwd": "/work"}, **fields)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = advisors.run_hook(json.dumps(data))
        self.assertEqual(rc, 0)
        return json.loads(out.getvalue()) if out.getvalue().strip() else None

    def runs(self):
        return sorted((self.home / "council-runs").glob("*-consult-*"))


class TestHook(HookCase):
    def test_off_session_does_nothing_and_calls_nothing(self):
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="Plan my course."))
        self.assertIsNone(self.hook("PostToolBatch", tool_calls=[]))
        self.assertFalse((self.bin / "codex.args").exists())
        self.assertFalse((self.home / "council-runs").exists())

    def test_other_sessions_state_does_not_switch_this_one_on(self):
        self.on()
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="Plan.", session_id="another-session-9"))
        self.assertFalse((self.bin / "codex.args").exists())

    def test_advisor_child_never_triggers_the_hook(self):
        self.on()
        with mock.patch.dict(os.environ, {consult.CHILD_ENV: "1"}):
            self.assertIsNone(self.hook("UserPromptSubmit", prompt="Plan my course."))
        self.assertFalse((self.bin / "codex.args").exists())

    def test_subagent_events_are_ignored(self):
        self.on()
        for _ in range(3):
            self.assertIsNone(self.hook("PostToolBatch", tool_calls=[], agent_id="agent-7"))
        self.assertEqual(advisors.load_state(SID)["step"], 0)

    def test_check_in_at_the_start_of_a_message(self):
        self.on()
        out = self.hook("UserPromptSubmit", prompt="Plan my 6 month course.")
        spec = out["hookSpecificOutput"]
        self.assertEqual(spec["hookEventName"], "UserPromptSubmit")
        ctx = spec["additionalContext"]
        self.assertLess(len(ctx), 10000)
        self.assertIn("FUSION ADVISORS", ctx)
        self.assertIn("not orders", ctx)
        self.assertIn("### Advisor A", ctx)
        self.assertNotIn(ASTRA, ctx)
        self.assertIn("2 of 2 notes", out["systemMessage"])
        self.assertEqual(len(self.runs()), 1)
        self.assertIn("-001-message", self.runs()[0].name)
        packet = (self.runs()[0] / "packet.md").read_text()
        self.assertIn("## The user's request\nPlan my 6 month course.", packet)
        meta = json.loads((self.runs()[0] / "meta.json").read_text())
        self.assertEqual((meta["session_id"], meta["trigger"], meta["checkin"]), (SID, "message", 1))
        state = advisors.load_state(SID)
        self.assertEqual((state["step"], state["checkins"], state["turns"]), (0, 1, 1))

    def test_check_in_on_every_third_step_only(self):
        self.on()
        self.assertIsNone(self.hook("PostToolBatch", tool_calls=[]))
        self.assertIsNone(self.hook("PostToolBatch", tool_calls=[]))
        self.assertEqual(len(self.runs()), 0)
        third = self.hook("PostToolBatch", tool_calls=[
            {"tool_name": "Write", "tool_use_id": "t9", "tool_input": {"file_path": "/plan.md"},
             "tool_response": "wrote the plan"}])
        self.assertEqual(third["hookSpecificOutput"]["hookEventName"], "PostToolBatch")
        self.assertEqual(len(self.runs()), 1)
        self.assertIn("-step3", self.runs()[0].name)
        packet = (self.runs()[0] / "packet.md").read_text()
        self.assertIn("notes about the course", packet)
        self.assertIn("wrote the plan", packet)
        for _ in range(2):
            self.assertIsNone(self.hook("PostToolBatch", tool_calls=[]))
        self.assertIsNotNone(self.hook("PostToolBatch", tool_calls=[]))
        self.assertIn("-step6", self.runs()[-1].name)

    def test_a_new_message_resets_the_step_count(self):
        self.on()
        self.hook("PostToolBatch", tool_calls=[])
        self.hook("PostToolBatch", tool_calls=[])
        self.hook("UserPromptSubmit", prompt="Next part please.")
        self.assertEqual(advisors.load_state(SID)["step"], 0)
        self.assertIsNone(self.hook("PostToolBatch", tool_calls=[]))

    def test_user_turn_and_manual_rhythms(self):
        base = {"session_id": SID, "council": "daily", "step": 0}
        cases = (("user_turn", "message", None), ("manual", None, None), ("every_n:2", "message", "step2"))
        for fanout, on_message, on_second_step in cases:
            council = consult.Council("daily", consult.Seat("claude", "m"),
                                      (consult.Seat("codex", "a"),), fanout=fanout)
            with mock.patch.object(advisors, "_load_council", return_value=(council, {})):
                state = dict(base)
                self.assertEqual(advisors.hook_decide(
                    state, {"hook_event_name": "UserPromptSubmit", "prompt": "go"}), on_message, fanout)
                advisors.hook_decide(state, {"hook_event_name": "PostToolBatch"})
                self.assertEqual(advisors.hook_decide(
                    state, {"hook_event_name": "PostToolBatch"}), on_second_step, fanout)

    def test_switching_command_is_not_a_job_to_advise_on(self):
        # 1.7.1: the hook answers the command itself and blocks the line, so
        # the model never sees it and no check-in is made on it.
        self.on()
        out = self.hook("UserPromptSubmit", prompt="/fusion-advisors status")
        self.assertEqual(out["decision"], "block")
        self.assertIn("ON for this session", out["reason"])
        out = self.hook("UserPromptSubmit", prompt="/llm-fusion:fusion-advisors off")
        self.assertIn("OFF for this session", out["reason"])
        self.assertEqual(len(self.runs()), 0)

    def test_failed_advisor_is_named_to_the_user_not_the_worker(self):
        self.bin = fake_bin(agy="fail")
        with mock.patch.object(advisors, "get_login_path", return_value=str(self.bin)):
            self.on()
            out = self.hook("UserPromptSubmit", prompt="Plan my course.")
        self.assertIn("LOUD: 1 of 2 advisors FAILED", out["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn(NEON, out["hookSpecificOutput"]["additionalContext"])
        self.assertIn(f"ADVISOR FAILED: antigravity/{NEON}", out["systemMessage"])

    def test_wrong_worker_model_is_flagged_once_and_never_switched(self):
        self.on("frontier")          # expects claude-fable-5-2; transcript says claude-opus-5-5
        first = self.hook("UserPromptSubmit", prompt="Plan.")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("claude-fable-5-2", first)
        self.assertIn("/model", first)
        self.assertIn("Do not switch the model yourself", first)
        second = self.hook("UserPromptSubmit", prompt="Again.")["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("/model", second)

    def test_a_crash_inside_the_hook_never_blocks_the_worker(self):
        self.on()
        with mock.patch.object(advisors, "check_in", side_effect=RuntimeError("boom")):
            out = self.hook("UserPromptSubmit", prompt="Plan.")
        self.assertNotIn("hookSpecificOutput", out)
        self.assertIn("could not run", out["systemMessage"])
        self.assertIn("boom", (self.home / "advisors" / "hook-errors.log").read_text())

    def test_bad_stdin_is_ignored(self):
        self.assertEqual(advisors.run_hook("not json"), 0)
        self.assertEqual(advisors.run_hook(""), 0)


class TestOnOffStatus(HookCase):
    def cmd(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = advisors.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_on_pings_routes_then_writes_state(self):
        rc, out, _ = self.cmd("on", "daily", "--session-id", SID)
        self.assertEqual(rc, 0)
        self.assertIn(f"✓ codex/{ASTRA}", out)
        self.assertIn(f"✓ antigravity/{NEON}", out)
        self.assertIn("ON for this session", out)
        self.assertIn("claude-opus-5-5", out)
        self.assertIn("Reply with only the word READY.", args_of(self.bin, "agy"))
        state = advisors.load_state(SID)
        self.assertEqual((state["council"], state["fanout"]), ("daily", "every_n:3"))

    def test_on_refuses_when_a_route_is_dead(self):
        self.bin = fake_bin(agy="fail")
        with mock.patch.object(advisors, "get_login_path", return_value=str(self.bin)):
            rc, out, _ = self.cmd("on", "daily", "--session-id", SID)
        self.assertEqual(rc, 1)
        self.assertIn(f"✗ antigravity/{NEON}", out)
        self.assertIn("NOT SWITCHED ON", out)
        self.assertIsNone(advisors.load_state(SID))

    def test_on_refuses_parked_and_unknown_councils(self):
        for name in ("astra-lead", "course"):
            rc, _, err = self.cmd("on", name, "--session-id", SID)
            self.assertEqual(rc, 2)
            self.assertTrue(err.startswith("error:"))
            self.assertIsNone(advisors.load_state(SID))

    def test_version_change_is_said_loudly(self):
        (self.home / "advisors").mkdir(parents=True)
        (self.home / "advisors" / "cli-versions.json").write_text(
            json.dumps({"versions": {"antigravity": "0.9", "codex": "1", "claude": "1"}}))
        _, out, _ = self.cmd("on", "daily", "--session-id", SID)
        self.assertIn("CHANGED: antigravity was 0.9, is now 1", out)

    def test_off_and_status(self):
        self.cmd("on", "daily", "--session-id", SID)
        rc, out, _ = self.cmd("status", "--session-id", SID)
        self.assertIn("ON for this session", out)
        self.assertIn("advisors: GPT-6.2 Astra", out)
        self.assertNotIn("astra-lead", out)
        rc, out, _ = self.cmd("off", "--session-id", SID)
        self.assertEqual(rc, 0)
        self.assertIsNone(advisors.load_state(SID))
        _, out, _ = self.cmd("status", "--session-id", SID)
        self.assertIn("OFF for this session", out)

    def test_ask_now_prints_notes_and_needs_on_first(self):
        rc, out, _ = self.cmd("ask-now", "--session-id", SID)
        self.assertEqual(rc, 1)
        self.on()
        state = advisors.load_state(SID)
        state["transcript_path"] = str(self.transcript)
        advisors.save_state(state)
        rc, out, _ = self.cmd("ask-now", "--session-id", SID)
        self.assertEqual(rc, 0)
        self.assertIn("### Advisor A", out)
        self.assertIn("-asknow", self.runs()[0].name)

    def test_session_id_falls_back_to_claude_codes_env(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": SID}):
            self.assertEqual(advisors._session_arg("${CLAUDE_SESSION_ID}"), SID)
            self.assertEqual(advisors._session_arg(None), SID)
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "", "CLAUDE_SESSION_ID": ""}):
            with self.assertRaises(CouncilError):
                advisors._session_arg("../../etc")


# --------------------------------------------------------------------------- #
# Plugin wiring
# --------------------------------------------------------------------------- #
class TestPluginWiring(unittest.TestCase):
    def test_hooks_json_shape(self):
        data = json.loads((ROOT / "hooks" / "hooks.json").read_text())
        self.assertEqual(set(data["hooks"]), {"UserPromptSubmit", "PostToolBatch"})
        _, defaults = shipped()
        for event, groups in data["hooks"].items():
            hook = groups[0]["hooks"][0]
            self.assertEqual(hook["type"], "command")
            self.assertIn("${CLAUDE_PLUGIN_ROOT}/hooks/advisors-hook.sh", hook["command"])
            # must be set by hand: UserPromptSubmit's default is only 30 s
            self.assertGreater(hook["timeout"], int(defaults["advisor_timeout_sec"]))
            self.assertLessEqual(hook["timeout"], 600)

    def _sh(self, home: Path, stdin: str, **env):
        e = dict(os.environ, FUSION_ADVISORS_HOME=str(home), **env)
        e.pop("CLAUDE_PLUGIN_ROOT", None)
        if "FUSION_ADVISOR_CHILD" not in env:
            e.pop("FUSION_ADVISOR_CHILD", None)
        return subprocess.run(["sh", str(ROOT / "hooks" / "advisors-hook.sh")], input=stdin,
                              capture_output=True, text=True, env=e, timeout=60)

    def test_shell_wrapper_exits_at_once_when_nothing_is_on(self):
        r = self._sh(Path(tempfile.mkdtemp()), '{"session_id": "x"}')
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_shell_wrapper_exits_at_once_inside_an_advisor(self):
        home = Path(tempfile.mkdtemp())
        (home / "advisors" / "sessions").mkdir(parents=True)
        (home / "advisors" / "sessions" / f"{SID}.json").write_text("{}")
        r = self._sh(home, json.dumps({"session_id": SID}), FUSION_ADVISOR_CHILD="1")
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_shell_wrapper_reaches_python_and_stays_quiet_for_another_session(self):
        home = Path(tempfile.mkdtemp())
        (home / "advisors" / "sessions").mkdir(parents=True)
        (home / "advisors" / "sessions" / f"{SID}.json").write_text(
            json.dumps({"session_id": SID, "council": "daily"}))
        r = self._sh(home, json.dumps({"session_id": "some-other-session",
                                       "hook_event_name": "PostToolBatch"}))
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_skill_exists_with_the_four_commands(self):
        text = (ROOT / "skills" / "fusion-advisors" / "SKILL.md").read_text()
        self.assertTrue(text.startswith("---\nname: fusion-advisors\n"))
        for word in ("on <council>", "off", "status", "ask-now", "/model", "Never switch the model yourself"):
            self.assertIn(word, text)


if __name__ == "__main__":
    unittest.main()

"""Fusion advisors with Antigravity as the worker (council `neon-lead`):
the preset, the reader for Antigravity's session record, the PreInvocation
hook, the in-app switch, and the plugin files. No model is called here."""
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
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_consult as base  # noqa: E402  (helpers only; its tests are not re-collected)
from council_runner import advisors, consult  # noqa: E402
from council_runner.core import AgentResult, Status  # noqa: E402
from council_runner.orchestrator import CouncilError  # noqa: E402

ASTRA = "gpt-6.2-astra"
NEON = "gemini-4-neon-high"
OPUS = "claude-opus-5-5"
CONV = "9f9dec79-34f8-495d-a4e3-5b5c018285cf"
AGY_DIR = ROOT / "antigravity" / "fusion-advisors"
STAMPS = ("Created At: 2026-11-28T11:17:55+08:00\nCompleted At: 2026-11-28T11:17:56+08:00\n"
          "Created At: 2026-11-28T11:17:55+08:00\nCompleted At: 2026-11-28T11:17:56+08:00\n")


# --------------------------------------------------------------------------- #
# Rows shaped like a real transcript_full.jsonl (agy 1.5.18, 28 Nov 2026)
# --------------------------------------------------------------------------- #
def u(text):
    return {"source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
            "content": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n"
                       "The current local time is: 2026-11-28T11:23:27+08:00.\n</ADDITIONAL_METADATA>\n"}


def plan(content="", *calls):
    return {"source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "model": NEON,
            "content": content, "thinking": "private thoughts",
            "tool_calls": [{"name": n, "args": a} for n, a in calls]}


def res(text):
    return {"source": "MODEL", "type": "GENERIC", "status": "DONE", "content": STAMPS + text}


def sysm(text, source="SYSTEM_SDK"):
    return {"source": source, "type": "SYSTEM_MESSAGE", "status": "DONE",
            "content": "The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n" + text}


def agy_transcript(rows) -> Path:
    f = Path(tempfile.mkdtemp()) / "transcript_full.jsonl"
    with f.open("w") as fh:
        for i, row in enumerate(rows):
            fh.write(json.dumps(dict(row, step_index=i)) + "\n")
    return f


COURSE = [
    u("Plan my 6 month course."),
    sysm("FUSION ADVISORS — check-in (neon-lead council). ### Advisor A old note"),
    plan("", ("read_file", {"Path": "/work/notes.md"})),
    res("Showing lines 1-1 of 1\n1: notes about the course"),
    plan("", ("run_command", {"CommandLine": "ls modules"})),
    res("m1.md\nm2.md"),
]


# --------------------------------------------------------------------------- #
class TestNeonLeadCouncil(unittest.TestCase):
    def test_neon_lead_is_neon_in_antigravity_with_astra_and_opus_advising(self):
        councils, _ = base.shipped()
        c = consult.get_council(councils, "neon-lead")
        self.assertEqual((c.worker.cli, c.worker.model, c.host), ("antigravity", NEON, "antigravity"))
        self.assertEqual([(s.cli, s.model) for s in c.advisors], [("codex", ASTRA), ("claude", OPUS)])
        self.assertEqual(c.fanout, "every_n:3")
        self.assertIn("in Antigravity", c.describe())

    def test_max_twins_are_a_gemini_in_antigravity_with_astra_and_fable_on_xhigh(self):
        councils, _ = base.shipped()
        self.assertNotIn("neon-lead-fable", councils)
        for name, worker in (("neon-max", NEON), ("carbon-max", "gemini-4-carbon-high")):
            c = consult.get_council(councils, name)
            self.assertEqual((c.worker.cli, c.worker.model, c.host), ("antigravity", worker, "antigravity"))
            self.assertEqual(
                [(s.cli, s.model, s.effort) for s in c.advisors],
                [("codex", ASTRA, "xhigh"), ("claude", "claude-fable-5-2", "xhigh")],
            )
            self.assertEqual(c.fanout, "every_n:3")
            self.assertIn("gpt-6.2-astra (xhigh)", c.describe())
            self.assertIn("claude-fable-5-2 (xhigh)", c.describe())
            d = base.fake_bin()
            out = base.consult_once(name, d)
            self.assertEqual(out.arrived, 2)
            self.assertIn('model_reasoning_effort="xhigh"', base.args_of(d, "codex"))
            claude_args = base.args_of(d, "claude")
            self.assertEqual(claude_args[claude_args.index("--model") + 1], "claude-fable-5-2")
            self.assertEqual(claude_args[claude_args.index("--effort") + 1], "xhigh")

    def test_claude_councils_say_claude_code(self):
        councils, _ = base.shipped()
        self.assertEqual(councils["daily"].host, "claude")
        self.assertIn("in Claude Code", councils["daily"].describe())

    def test_codex_and_hermes_can_be_the_worker_in_1_7(self):
        # 1.6 pinned "Codex as the worker is not built". 1.7 builds it (Codex
        # hooks) and adds Hermes, so the rule this test pins is the new one.
        f = Path(tempfile.mkdtemp()) / "councils.yaml"
        f.write_text("x:\n  - { seat: worker, cli: codex, model: a }\n"
                     "  - { seat: advisor, cli: claude, model: b }\n"
                     "h:\n  - { seat: worker, cli: hermes, model: any }\n"
                     "  - { seat: advisor, cli: codex, model: c }\n")
        councils, _ = consult.load_councils(f)
        self.assertEqual((councils["x"].host, councils["h"].host), ("codex", "hermes"))
        self.assertIn("in Codex", councils["x"].describe())
        self.assertIn("the model Hermes is set to", councils["h"].describe())
        for bad in ("{ seat: worker, cli: grok-cli, model: a }", "{ seat: worker, cli: gemini, model: a }"):
            f.write_text("x:\n  - " + bad + "\n  - { seat: advisor, cli: claude, model: b }\n")
            with self.assertRaisesRegex(CouncilError, "unsupported cli|Grok"):
                consult.load_councils(f)
        # Hermes cannot advise, and `any` is only for a Hermes worker
        f.write_text("x:\n  - { seat: worker, cli: claude, model: a }\n"
                     "  - { seat: advisor, cli: hermes, model: any }\n")
        with self.assertRaisesRegex(CouncilError, "unsupported cli 'hermes'"):
            consult.load_councils(f)
        # 1.7.1: `any` (whatever the session runs) is fine for every worker
        # seat (the step-by-step questions write it), never for an advisor.
        f.write_text("x:\n  - { seat: worker, cli: claude, model: any }\n"
                     "  - { seat: advisor, cli: codex, model: b }\n  - { seat: advisor, cli: claude, model: c }\n")
        self.assertEqual(consult.load_councils(f)[0]["x"].worker.model, "any")
        f.write_text("x:\n  - { seat: worker, cli: claude, model: a }\n"
                     "  - { seat: advisor, cli: codex, model: any }\n")
        with self.assertRaisesRegex(CouncilError, "only for the worker seat"):
            consult.load_councils(f)


# --------------------------------------------------------------------------- #
class TestCheckInTimeBudget(unittest.TestCase):
    """A hook is killed at its timeout, so a check-in it runs has a hard limit."""
    def _consult(self, results, budget, retries=1):
        calls = []

        async def fake_run_one(adapter, **kw):
            calls.append(kw)
            status = results[min(len(calls), len(results)) - 1]
            return AgentResult(name="a", cli="codex", model=ASTRA, status=status,
                               answer="a note" if status == Status.OK else "")

        async def no_sleep(_):
            return None

        councils, _ = base.shipped()
        one_advisor = consult.Council(name="neon-lead", worker=councils["neon-lead"].worker,
                                      advisors=councils["neon-lead"].advisors[:1])
        with mock.patch.object(consult, "_run_one_agent", fake_run_one), \
                mock.patch.object(consult.asyncio, "sleep", no_sleep):
            outcome = base.run(consult.run_consult(
                one_advisor, "## The user's request\nPlan.", prompt_template=consult.load_advisor_prompt(ROOT),
                runs_base=Path(tempfile.mkdtemp()), login_path=str(base.fake_bin()),
                timeout=240, retries=retries, quiet=True, budget_sec=budget))
        return outcome, calls

    def test_no_try_runs_past_the_budget(self):
        outcome, calls = self._consult([Status.OK], budget=100)
        self.assertEqual(len(calls), 1)
        self.assertLessEqual(calls[0]["timeout"], 100)
        self.assertEqual(calls[0]["retries"], 0)             # retries are decided here, inside the budget
        self.assertEqual(outcome.arrived, 1)

    def test_a_retry_that_fits_is_made(self):
        outcome, calls = self._consult([Status.EMPTY, Status.OK], budget=290)
        self.assertEqual(len(calls), 2)
        self.assertEqual(outcome.arrived, 1)

    def test_a_retry_that_would_not_fit_is_not_started(self):
        outcome, calls = self._consult([Status.EMPTY, Status.OK], budget=12)
        self.assertEqual(len(calls), 1)
        self.assertEqual((outcome.arrived, len(outcome.failed)), (0, 1))     # failed loudly, on time

    def test_a_timeout_is_never_retried(self):
        _, calls = self._consult([Status.TIMEOUT, Status.OK], budget=290)
        self.assertEqual(len(calls), 1)

    def test_without_a_budget_the_old_path_is_used(self):
        _, calls = self._consult([Status.OK], budget=None)
        self.assertEqual((calls[0]["timeout"], calls[0]["retries"]), (240, 1))


# --------------------------------------------------------------------------- #
class TestAntigravityRecord(unittest.TestCase):
    def test_request_actions_and_results_are_read(self):
        ev = advisors.read_agy_transcript(agy_transcript(COURSE))
        self.assertEqual([(e["kind"], e["step"]) for e in ev],
                         [("request", 0), ("action", 1), ("result", 1), ("action", 2), ("result", 2)])
        self.assertEqual(ev[0]["text"], "Plan my 6 month course.")       # no wrapper, no metadata
        self.assertEqual(ev[1]["text"], 'read_file {"Path": "/work/notes.md"}')
        self.assertEqual(ev[2]["tool"], "read_file")
        self.assertTrue(ev[2]["text"].startswith("Showing lines"))       # time stamps stripped
        self.assertNotIn("Created At", ev[2]["text"])
        self.assertEqual(ev[4]["text"], "m1.md\nm2.md")

    def test_system_messages_and_thinking_are_left_out(self):
        text = json.dumps(advisors.read_agy_transcript(agy_transcript(COURSE)))
        self.assertNotIn("old note", text)           # advisors never read their own old notes
        self.assertNotIn("private thoughts", text)

    def test_steps_restart_with_each_user_message(self):
        ev = advisors.read_agy_transcript(agy_transcript(
            COURSE + [plan("Here is the plan."), u("Now add a pilot week."),
                      plan("", ("read_file", {"Path": "/work/plan.md"})), res("the plan")]))
        self.assertEqual([e["step"] for e in ev if e["kind"] == "request"], [0, 0])
        self.assertEqual(ev[-1]["step"], 1)
        self.assertEqual([e["text"] for e in ev if e["kind"] == "say"], ["Here is the plan."])

    def test_a_turn_that_only_switched_advisors_is_skipped_whole(self):
        ev = advisors.read_agy_transcript(agy_transcript(
            [u("/fusion-advisors on neon-lead"),
             plan("", ("read_file", {"Path": "/x/skills/fusion-advisors/SKILL.md"})), res("skill text"),
             plan("Advisors are on.")] + COURSE + [u("/fusion-advisors ask-now")]))
        self.assertEqual([e["text"] for e in ev if e["kind"] == "request"], ["Plan my 6 month course."])
        self.assertNotIn("SKILL.md", json.dumps(ev))
        self.assertNotIn("Advisors are on.", json.dumps(ev))

    def test_parallel_tool_calls_get_their_own_results_in_order(self):
        ev = advisors.read_agy_transcript(agy_transcript([
            u("Read both."),
            plan("", ("read_file", {"Path": "a"}), ("run_command", {"CommandLine": "cat b"})),
            res("content a"), res("content b")]))
        results = [(e["tool"], e["text"], e["step"]) for e in ev if e["kind"] == "result"]
        self.assertEqual(results, [("read_file", "content a", 1), ("run_command", "content b", 1)])

    def test_worker_model_and_packet(self):
        ev = advisors.read_agy_transcript(agy_transcript(COURSE))
        self.assertEqual(advisors.worker_model(ev), NEON)
        packet = advisors.build_packet(ev, cwd="/work")
        self.assertIn("## The user's request\nPlan my 6 month course.", packet)
        self.assertIn('[step 1] action: read_file {"Path": "/work/notes.md"}', packet)
        self.assertIn("[step 2] result (run_command): m1.md", packet)

    def test_secrets_in_a_result_are_scrubbed(self):
        ev = advisors.read_agy_transcript(agy_transcript([
            u("Check the env."), plan("", ("run_command", {"CommandLine": "cat .env"})),
            res("OPENAI_API_KEY=sk-abcdefghijklmnopqrstuvwxyz123456")]))
        self.assertNotIn("abcdefghijklmnop", advisors.build_packet(ev))

    def test_missing_or_broken_record_gives_no_events(self):
        self.assertEqual(advisors.read_agy_transcript(None), [])
        self.assertEqual(advisors.read_agy_transcript("/nope/x.jsonl"), [])
        f = Path(tempfile.mkdtemp()) / "t.jsonl"
        f.write_text("not json\n[1, 2]\n")
        self.assertEqual(advisors.read_agy_transcript(f), [])

    def test_read_events_picks_the_reader_by_app(self):
        t = agy_transcript(COURSE)
        self.assertEqual(len(advisors.read_events({"host": "antigravity", "transcript_path": str(t)})), 5)
        self.assertEqual(advisors.read_events({"transcript_path": str(t)}), [])   # Claude reader: not its shape


# --------------------------------------------------------------------------- #
class AgyCase(base.HookCase):
    def setUp(self):
        super().setUp()
        self.transcript = agy_transcript(COURSE)

    def on(self, council="neon-lead"):
        advisors.save_state({"session_id": CONV, "council": council, "fanout": "every_n:3",
                             "host": "antigravity", "step": 0, "turns": 0, "checkins": 0})

    def hook(self, n=0, last="Plan my 6 month course.", **fields):
        data = dict({"hookEventName": "PreInvocation", "conversationId": CONV, "invocationNum": n,
                     "initialNumSteps": 1, "lastUserInput": last, "modelName": NEON,
                     "transcriptPath": str(self.transcript), "cwd": "/work",
                     "workspacePaths": ["/work"]}, **fields)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = advisors.run_agy_hook(json.dumps(data))
        self.assertEqual(rc, 0)
        answer = json.loads(out.getvalue())          # ALWAYS one JSON object, nothing else
        self.assertIsInstance(answer, dict)
        return answer

    @staticmethod
    def worker_text(answer):
        return "\n".join(s["systemMessage"]["systemMessage"]
                         for s in answer.get("injectSteps", []) if "systemMessage" in s)

    @staticmethod
    def user_text(answer):
        return "\n".join(s["errorMessage"]["userMessage"]
                         for s in answer.get("injectSteps", []) if "errorMessage" in s)


class TestAntigravityHook(AgyCase):
    def test_off_session_answers_empty_and_calls_nothing(self):
        self.assertEqual(self.hook(0), {})
        self.assertEqual(self.hook(3), {})
        self.assertFalse((self.bin / "codex.args").exists())
        self.assertFalse((self.home / "council-runs").exists())

    def test_another_conversation_is_not_switched_on(self):
        self.on()
        self.assertEqual(self.hook(0, conversationId="11111111-2222-3333-4444-555555555555"), {})
        self.assertFalse((self.bin / "codex.args").exists())

    def test_other_events_and_bad_input_answer_empty(self):
        self.on()
        self.assertEqual(self.hook(0, hookEventName="PostToolUse"), {})
        for junk in ("", "not json", "[1, 2]"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(advisors.run_agy_hook(junk), 0)
            self.assertEqual(json.loads(out.getvalue()), {})

    def test_advisor_child_never_triggers_the_hook(self):
        self.on()
        with mock.patch.dict(os.environ, {consult.CHILD_ENV: "1"}):
            self.assertEqual(self.hook(0), {})
        self.assertFalse((self.bin / "codex.args").exists())

    def test_check_in_at_the_start_of_a_message(self):
        self.on()
        answer = self.hook(0)
        text = self.worker_text(answer)
        self.assertLess(len(text), 10000)
        self.assertIn("FUSION ADVISORS — check-in (neon-lead council, 2 of 2 notes arrived)", text)
        self.assertIn("### Advisor A", text)
        self.assertIn("### Advisor B", text)
        for name in (ASTRA, OPUS, "codex", "NOTE FROM CODEX: check"):
            self.assertTrue(name == "NOTE FROM CODEX: check" or name not in text, name)
        self.assertEqual(self.user_text(answer), "")
        self.assertTrue((self.bin / "codex.args").exists())
        self.assertTrue((self.bin / "claude.args").exists())
        self.assertFalse((self.bin / "agy.args").exists())     # Neon is the worker here, not an advisor
        run = self.runs()[0]
        self.assertIn(f"{CONV[:8]}-001-message", run.name)
        packet = (run / "packet.md").read_text()
        self.assertIn("## The user's request\nPlan my 6 month course.", packet)
        self.assertIn("Nothing yet. The worker is about to start.", packet)
        meta = json.loads((run / "meta.json").read_text())
        self.assertEqual((meta["session_id"], meta["trigger"], meta["host"]), (CONV, "message", "antigravity"))
        self.assertEqual(meta["budget_sec"], advisors.HOOK_BUDGET_SEC)   # ends before the hook is killed
        state = advisors.load_state(CONV)
        self.assertEqual((state["step"], state["checkins"], state["turns"]), (0, 1, 1))
        self.assertEqual(state["transcript_path"], str(self.transcript))

    def test_check_in_on_every_third_step_only(self):
        self.on()
        fired = [n for n in range(1, 8) if self.hook(n) != {}]
        self.assertEqual(fired, [3, 6])
        names = [r.name for r in self.runs()]
        self.assertTrue(names[0].endswith("-001-step3") and names[1].endswith("-002-step6"), names)
        packet = (self.runs()[0] / "packet.md").read_text()
        self.assertIn("[step 2] result (run_command): m1.md", packet)
        self.assertEqual(advisors.load_state(CONV)["step"], 7)

    def test_a_new_message_starts_a_new_count(self):
        self.on()
        self.hook(0); self.hook(1); self.hook(2)
        self.assertNotEqual(self.hook(0, last="Now add a pilot week."), {})
        state = advisors.load_state(CONV)
        self.assertEqual((state["step"], state["turns"], state["checkins"]), (0, 2, 2))

    def test_switching_command_is_not_a_job_to_advise_on(self):
        self.on()
        self.assertEqual(self.hook(3, last="/fusion-advisors on neon-lead"), {})
        self.assertEqual(self.runs(), [])

    def test_failed_advisor_is_named_to_the_user_not_the_worker(self):
        self.on()
        with mock.patch.object(advisors, "get_login_path", return_value=str(base.fake_bin(claude="fail"))):
            answer = self.hook(0)
        text, shown = self.worker_text(answer), self.user_text(answer)
        self.assertIn("LOUD: 1 of 2 advisors FAILED", text)
        self.assertNotIn(OPUS, text)
        self.assertIn(f"ADVISOR FAILED: claude/{OPUS}", shown)
        self.assertIn("1 of 2 notes arrived", shown)

    def test_wrong_worker_model_is_flagged_once_and_never_switched(self):
        self.on()
        text = self.worker_text(self.hook(0, modelName="gemini-4-carbon-high",
                                          transcriptPath=str(agy_transcript([u("Plan my 6 month course.")]))))
        self.assertIn("meant to have gemini-4-neon-high as the worker", text)
        self.assertIn("running gemini-4-carbon-high", text)
        self.assertIn("Do not switch the model yourself", text)
        again = self.worker_text(self.hook(0, modelName="gemini-4-carbon-high", last="Next message.",
                                           transcriptPath=str(agy_transcript([u("Next message.")]))))
        self.assertNotIn("meant to have", again)

    def test_a_crash_inside_the_hook_never_blocks_the_worker(self):
        self.on()
        with mock.patch.object(advisors, "check_in", side_effect=RuntimeError("boom")):
            answer = self.hook(0)
        self.assertEqual(self.worker_text(answer), "")
        self.assertIn("could not run (RuntimeError: boom)", self.user_text(answer))
        self.assertIn("boom", (self.home / "advisors" / "hook-errors.log").read_text())

    def test_claude_code_hook_ignores_an_antigravity_session(self):
        self.on()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            advisors.run_hook(json.dumps({"session_id": CONV, "hook_event_name": "UserPromptSubmit",
                                          "prompt": "Plan my course."}))
        self.assertEqual(out.getvalue(), "")
        self.assertFalse((self.bin / "codex.args").exists())


class TestAntigravitySwitch(AgyCase):
    def test_on_is_done_by_the_hook_and_pings_the_advisors(self):
        answer = self.hook(0, last="/fusion-advisors on neon-lead")
        text = self.worker_text(answer)
        self.assertIn("answer to `/fusion-advisors on`", text)
        self.assertIn("Run no command", text)
        self.assertIn(f"✓ codex/{ASTRA}", text)
        self.assertIn(f"✓ claude/{OPUS}", text)
        self.assertIn("ON for this session", text)
        self.assertIn("NEXT message", text)
        self.assertIn("Privacy: advisors also read the last few messages", text)
        self.assertIn("Reply with only the word READY.", base.args_of(self.bin, "claude"))
        state = advisors.load_state(CONV)
        self.assertEqual((state["council"], state["host"], state["cwd"]), ("neon-lead", "antigravity", "/work"))
        self.assertEqual(state["transcript_path"], str(self.transcript))
        self.assertEqual(self.runs(), [])                       # no check-in on the switching message

    def test_later_steps_of_the_switching_message_stay_quiet(self):
        self.hook(0, last="/fusion-advisors on neon-lead")
        for n in (1, 2, 3):
            self.assertEqual(self.hook(n, last="/fusion-advisors on neon-lead"), {})
        self.assertEqual(self.runs(), [])

    def test_a_claude_code_council_is_refused_inside_antigravity(self):
        text = self.worker_text(self.hook(0, last="/fusion-advisors on daily"))
        self.assertIn("NOT SWITCHED ON", text)
        self.assertIn("only runs inside Claude Code", text)
        self.assertIn("Type /fusion-advisors on its own to pick advisors for Antigravity", text)
        self.assertIsNone(advisors.load_state(CONV))
        self.assertFalse((self.bin / "codex.args").exists())    # refused before any call

    def test_neon_lead_is_refused_inside_claude_code(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = advisors.main(["on", "neon-lead", "--session-id", base.SID])
        self.assertEqual(rc, 1)
        self.assertIn("NOT SWITCHED ON", out.getvalue())
        self.assertIn("only runs inside Antigravity", out.getvalue())
        self.assertIn("Type /fusion-advisors on its own", out.getvalue())
        self.assertIsNone(advisors.load_state(base.SID))

    def test_on_refuses_when_a_route_is_dead(self):
        with mock.patch.object(advisors, "get_login_path", return_value=str(base.fake_bin(codex="fail"))):
            text = self.worker_text(self.hook(0, last="/fusion-advisors on neon-lead"))
        self.assertIn(f"✗ codex/{ASTRA}", text)
        self.assertIn("NOT SWITCHED ON", text)
        self.assertIsNone(advisors.load_state(CONV))

    def test_unknown_parked_and_missing_council(self):
        self.assertIn("saved setup was not found", self.worker_text(self.hook(0, last="/fusion-advisors on course")))
        self.assertIn("not switched on yet", self.worker_text(self.hook(0, last="/fusion-advisors on astra-lead")))
        text = self.worker_text(self.hook(0, last="/fusion-advisors on"))
        self.assertIn("Type /fusion-advisors on its own", text)
        self.assertNotIn("on <council>", text)
        self.assertIsNone(advisors.load_state(CONV))

    def test_status_and_off(self):
        self.assertIn("OFF for this session", self.worker_text(self.hook(0, last="/fusion-advisors status")))
        self.on()
        self.assertIn("ON for this session.",
                      self.worker_text(self.hook(0, last="/fusion-advisors status")))
        text = self.worker_text(self.hook(0, last="/fusion-advisors off"))
        self.assertIn("OFF for this session", text)
        self.assertIsNone(advisors.load_state(CONV))
        self.assertEqual(self.hook(0), {})

    def test_ask_now_advises_on_the_real_job_not_on_the_command(self):
        self.assertIn("OFF for this session", self.worker_text(self.hook(0, last="/fusion-advisors ask-now")))
        self.on()
        t = agy_transcript(COURSE + [plan("Draft plan is ready."), u("/fusion-advisors ask-now")])
        text = self.worker_text(self.hook(0, last="/fusion-advisors ask-now", transcriptPath=str(t)))
        self.assertIn("### Advisor A", text)
        run = self.runs()[0]
        self.assertTrue(run.name.endswith("-001-asknow"), run.name)
        packet = (run / "packet.md").read_text()
        self.assertIn("## The user's request\nPlan my 6 month course.", packet)
        self.assertIn("Draft plan is ready.", packet)
        self.assertNotIn("ask-now", packet)

    def test_a_word_that_only_starts_like_a_command_does_not_switch(self):
        self.on()
        text = self.worker_text(self.hook(0, last="/fusion-advisors offline"))
        self.assertIn('did not catch "offline"', text)                 # answered, never switched
        self.assertIsNotNone(advisors.load_state(CONV))                 # still on
        m = advisors.parse_command
        self.assertEqual(m("/fusion-advisors on neon-lead"), ("on", "neon-lead"))
        self.assertEqual(m("/fusion-advisors ask-now"), ("ask-now", None))
        self.assertEqual(m("/llm-fusion:fusion-advisors off"), ("off", None))
        self.assertEqual(m("fusion-advisors"), ("", None))               # bare: the questions
        self.assertIsNone(m("/fusion-advisorson neon-lead"))
        self.assertEqual(m("/fusion-advisors on neon-lead and plan my course")[0], "unknown")  # answered, never switched
        self.assertIsNone(m("fusion advisors are new to me, explain them"))   # a normal message

    def test_only_a_whole_line_command_switches(self):
        self.on()
        answer = self.hook(0, last="please use fusion-advisors on neon-lead for my course plan")
        self.assertIn("FUSION ADVISORS — check-in", self.worker_text(answer))   # treated as a normal job


# --------------------------------------------------------------------------- #
class TestAntigravityPluginFiles(unittest.TestCase):
    def test_hooks_json_is_in_antigravitys_shape(self):
        data = json.loads((AGY_DIR / "hooks.json").read_text())
        self.assertEqual(list(data), ["fusion-advisors"])       # a NAMED hook, not Claude's "hooks" key
        spec = data["fusion-advisors"]
        self.assertEqual(list(spec), ["PreInvocation"])
        hook = spec["PreInvocation"][0]                         # flat list: no matcher wrapper
        self.assertEqual((hook["type"], hook["command"]), ("command", "sh ./advisors-hook.sh"))
        _, defaults = base.shipped()
        # must be set by hand: Antigravity's default is only 30 s
        self.assertGreater(hook["timeout"], int(defaults["advisor_timeout_sec"]))
        self.assertLessEqual(hook["timeout"], 600)
        # the whole check-in must end, with room to spare, before the hook is killed
        self.assertGreaterEqual(hook["timeout"] - advisors.HOOK_BUDGET_SEC, 30)
        claude = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
        for groups in claude.values():
            self.assertGreaterEqual(groups[0]["hooks"][0]["timeout"] - advisors.HOOK_BUDGET_SEC, 30)

    def test_plugin_manifest_and_skill(self):
        self.assertEqual(json.loads((AGY_DIR / "plugin.json").read_text())["name"], "fusion-advisors")
        text = (AGY_DIR / "skills" / "fusion-advisors" / "SKILL.md").read_text()
        self.assertTrue(text.startswith("---\nname: fusion-advisors\n"))
        for word in ("on <council>", "off", "status", "ask-now", "Run nothing",
                     "Never switch the model yourself", "the hook did not run", "--doctor --council neon-lead",
                     "`FUSION ADVISORS — check-in`. That is a success", "nothing is broken"):
            self.assertIn(word, text)
        self.assertNotIn("CLAUDE_PLUGIN_ROOT", text)

    def test_claude_code_plugin_is_untouched_by_the_antigravity_folder(self):
        self.assertFalse((ROOT / "hooks.json").exists())        # Antigravity must not read the Claude plugin root
        self.assertTrue((ROOT / "hooks" / "hooks.json").exists())
        self.assertEqual(sorted(p.name for p in (ROOT / "antigravity").iterdir()),
                         ["README.md", "fusion-advisors"])

    def _sh(self, home: Path, stdin: str, **env):
        e = dict(os.environ, FUSION_ADVISORS_HOME=str(home), **env)
        e.pop("FUSION_PLUGIN_ROOT", None)
        if "FUSION_ADVISOR_CHILD" not in env:
            e.pop("FUSION_ADVISOR_CHILD", None)
        # Antigravity runs the hook from the folder that holds hooks.json
        return subprocess.run(["sh", "./advisors-hook.sh"], input=stdin, cwd=str(AGY_DIR),
                              capture_output=True, text=True, env=e, timeout=60)

    def _home_with_state(self) -> Path:
        home = Path(tempfile.mkdtemp())
        (home / "advisors" / "sessions").mkdir(parents=True)
        (home / "advisors" / "sessions" / f"{CONV}.json").write_text(
            json.dumps({"session_id": CONV, "council": "neon-lead", "host": "antigravity"}))
        return home

    def test_wrapper_answers_empty_json_when_nothing_is_on(self):
        r = self._sh(Path(tempfile.mkdtemp()), json.dumps({"hookEventName": "PreInvocation",
                                                           "lastUserInput": "hello"}))
        self.assertEqual((r.returncode, r.stdout.strip(), r.stderr), (0, "{}", ""))

    def test_wrapper_answers_empty_json_inside_an_advisor(self):
        r = self._sh(self._home_with_state(),
                     json.dumps({"hookEventName": "PreInvocation", "conversationId": CONV,
                                 "invocationNum": 0, "lastUserInput": "/fusion-advisors status"}),
                     FUSION_ADVISOR_CHILD="1")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "{}"))

    def test_wrapper_reaches_python_and_stays_empty_for_another_conversation(self):
        r = self._sh(self._home_with_state(),
                     json.dumps({"hookEventName": "PreInvocation", "invocationNum": 0,
                                 "conversationId": "11111111-2222-3333-4444-555555555555",
                                 "lastUserInput": "hello"}))
        self.assertEqual((r.returncode, r.stdout.strip(), r.stderr), (0, "{}", ""))

    def test_wrapper_answers_a_status_command_end_to_end(self):
        r = self._sh(Path(tempfile.mkdtemp()),
                     json.dumps({"hookEventName": "PreInvocation", "conversationId": CONV,
                                 "invocationNum": 0, "lastUserInput": "/fusion-advisors status"}))
        self.assertEqual(r.returncode, 0)
        text = json.loads(r.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("OFF for this session", text)
        self.assertIn("Type /fusion-advisors on its own", text)
        self.assertNotIn("worker", text.lower())

    def test_doctor_asks_antigravity_whether_it_accepts_the_hook_file(self):
        ok, lines = advisors.agy_plugin_check(str(base.fake_bin()))
        self.assertTrue(ok)
        self.assertIn("✓ Antigravity accepts the hook file", lines[0])
        bad, lines = advisors.agy_plugin_check(str(base.fake_bin(agy="fail")))
        self.assertFalse(bad)
        self.assertIn("✗ Antigravity accepts the hook file", lines[0])

    def test_doctor_says_whether_the_plugin_is_registered_and_how(self):
        want = str((ROOT / "antigravity").resolve())
        fake_home = Path(tempfile.mkdtemp())
        cfg = fake_home / ".gemini" / "config"
        cfg.mkdir(parents=True)
        with mock.patch.object(advisors.Path, "home", return_value=fake_home):
            ok, lines = advisors.agy_plugin_check(str(base.fake_bin()))
            self.assertTrue(ok)
            self.assertIn("NOT registered", lines[1])
            self.assertIn(want, lines[2])
            (cfg / "plugins.json").write_text(json.dumps({"entries": [{"path": want}]}))
            ok, lines = advisors.agy_plugin_check(str(base.fake_bin()))
            self.assertTrue(ok)
            self.assertIn("✓ registered for every Antigravity session", lines[1])
            # the `~` form resolves to the same folder, but Antigravity loads no hooks from it
            short = "~/" + str(Path(want).relative_to(Path(os.path.expanduser("~"))))
            (cfg / "plugins.json").write_text(json.dumps({"entries": [{"path": short}]}))
            ok, lines = advisors.agy_plugin_check(str(base.fake_bin()))
            self.assertFalse(ok)
            self.assertIn("Write the full path", lines[1])


if __name__ == "__main__":
    unittest.main()

"""1.7.1: one command that asks. `/fusion-advisors` (or `/fusion-advisor`)
alone asks, one multiple-choice question at a time: which model, then how hard
it should think (only the levels that model offers), advisor 2 the same way,
then "1 Switch on · 2 Add advisor 3". Never on with fewer than two advisors.
A message that is not an answer goes to the main agent untouched.

Fake CLIs only: no model is called in this file."""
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

from council_runner import advisors, consult, menu, picker  # noqa: E402
from council_runner.orchestrator import CouncilError  # noqa: E402
from test_consult import fake_bin  # noqa: E402
from test_pick_and_hosts import CODEX_MODELS, fake_runner  # noqa: E402

# What `agy models` lists on the mini on 7 Dec 2026 (Neon: four tiers, Carbon: three).
AGY = """Fetching available models...
gemini-4-neon-high\tGemini 4 Neon (High)
gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)
gemini-4-neon-medium\tGemini 4 Neon (Medium)
gemini-4-neon-low\tGemini 4 Neon (Low)
gemini-4-carbon-medium\tGemini 4 Carbon (Medium)
gemini-4-carbon-high\tGemini 4 Carbon (High)
gemini-4-carbon-low\tGemini 4 Carbon (Low)
claude-opus-5-5-high\tClaude Opus 5.5 (High)
"""

HSID = "20261207_221500_menu01"        # Hermes
CSID = "019b-codex-menu-0001"          # Codex
KSID = "4f1d2c3b-claude-menu-0001"     # Claude Code
GSID = "agy-conv-menu-0001"            # Antigravity


class MenuCase(unittest.TestCase):
    agy_rc = 0
    claude_models = None
    claude_levels = None          # {alias: levels} in Claude Code's own model list (default: all five)
    claude_init_rc = 0

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.bin = fake_bin()
        self.calls = []
        runner = fake_runner(calls=self.calls, agy=AGY, codex=CODEX_MODELS, agy_rc=self.agy_rc,
                             claude=self.claude_models, claude_levels=self.claude_levels,
                             claude_init_rc=self.claude_init_rc)
        patches = [
            mock.patch.dict(os.environ, {"FUSION_ADVISORS_HOME": str(self.home)}),
            mock.patch.object(advisors, "get_login_path", return_value=str(self.bin)),
            mock.patch.object(advisors, "cli_versions",
                              return_value={"claude": "1", "codex": "1", "antigravity": "1"}),
            mock.patch.object(menu, "_catalog", side_effect=lambda *a, **k: picker.LiveCatalog(
                runner=runner, workdir=self.home / "pick", cache_file=self.home / "claude-models.json")),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop(consult.CHILD_ENV, None)

    # the engine directly, as every door uses it
    def bare(self, sid=HSID, host="hermes", words=""):
        return menu.open_menu(sid, host, words=words)

    def say(self, text, sid=HSID, host="hermes"):
        return menu.handle_reply(sid, host, text)

    def options(self, text):
        return [ln.split("  ", 1)[1] for ln in text.splitlines() if ln[:1].isdigit() and "  " in ln]

    def pick_two(self, sid=HSID, host="hermes"):
        """Astra xhigh + Neon high, the step-by-step way."""
        self.bare(sid, host)
        self.say("3", sid, host)            # GPT-6.2 Astra
        self.say("4", sid, host)            # xhigh
        self.say("1", sid, host)            # Gemini 4 Neon
        return self.say("3", sid, host)     # high


# --------------------------------------------------------------------------- #
class TestTheQuestions(MenuCase):
    def test_B_model_question_lists_the_models_found_on_this_machine(self):
        text = self.bare()
        self.assertTrue(text.startswith("Advisor 1: which model?"), text)
        self.assertEqual(self.options(text), ["Gemini 4 Neon", "Gemini 4 Carbon", "GPT-6.2 Astra",
                                              "Claude Opus 5.5", "Claude Fable 5.2"])
        self.assertIn("Reply with one number.", text)
        self.assertIn("Anything else you type goes to your main agent", text)
        for word in ("council", "worker"):
            self.assertNotIn(word, text.lower())
        self.assertTrue(menu.has_ask(HSID))

    def test_C_effort_shows_only_that_models_levels_six_for_astra(self):
        self.bare()
        text = self.say("3")
        self.assertTrue(text.startswith("Advisor 1: how hard should GPT-6.2 Astra think?"), text)
        self.assertEqual(self.options(text), ["low", "medium", "high", "xhigh", "max", "ultra"])

    def test_C_effort_three_levels_for_carbon_and_a_number_off_the_list(self):
        self.bare()
        text = self.say("2")
        self.assertEqual(self.options(text), ["low", "medium", "high"])      # Carbon has no xhigh
        text = self.say("4")
        self.assertTrue(text.startswith("4 is not on the list."), text)
        self.assertEqual(self.options(text), ["low", "medium", "high"])      # asked again

    def test_C_claude_levels_come_from_claudes_model_list_and_neon_from_agy(self):
        self.bare()
        self.assertEqual(self.options(self.say("5")), ["low", "medium", "high", "xhigh", "max"])
        menu.drop_ask(HSID)
        self.bare()
        self.assertEqual(self.options(self.say("1")), ["low", "medium", "high", "xhigh"])
        self.assertTrue(any(c[0] == "claude" and "--bare" in c and "--input-format" in c for c in self.calls))
        self.assertNotIn(["claude", "--help"], self.calls)     # the flag's list is never a model's list

    def test_D_second_advisor_leaves_the_first_model_out(self):
        self.bare()
        self.say("3")
        text = self.say("4")
        self.assertTrue(text.startswith("Advisor 2: which model?"), text)
        self.assertNotIn("GPT-6.2 Astra", self.options(text))
        self.assertEqual(len(self.options(text)), 4)
        self.assertIn("already advising is left out", text)

    def test_E_after_two_switch_on_or_add_up_to_four(self):
        text = self.pick_two()
        self.assertTrue(text.startswith("Advisors so far: GPT-6.2 Astra (xhigh) + Gemini 4 Neon (high)"), text)
        self.assertEqual(self.options(text), ["Switch on", "Add advisor 3"])
        text = self.say("2")
        self.assertTrue(text.startswith("Advisor 3: which model?"), text)
        self.say("Claude Fable 5.2")                    # a choice's own words work too
        text = self.say("max")
        self.assertEqual(self.options(text), ["Switch on", "Add advisor 4"])
        self.say("2")
        self.say("1")                                   # Gemini 4 Carbon (Neon is taken)
        text = self.say("1")                            # low: four advisors, nothing more to add
        # never switched on in this app before: the privacy line, then a manual switch-on
        self.assertIn(menu.privacy_line("hermes"), text)
        self.assertEqual(self.options(text), ["Switch on", "Cancel"])
        self.assertIsNone(advisors.load_state(HSID))
        text = self.say("1")
        self.assertIn("Fusion advisors are on:", text)
        state = advisors.load_state(HSID)
        council, _ = advisors._load_council(state["council"])
        self.assertEqual(len(council.advisors), 4)
        self.assertFalse(menu.has_ask(HSID))

    def test_F_switch_on_one_real_call_each_then_two_lines(self):
        self.pick_two()
        text = self.say("1")
        lines = text.splitlines()
        self.assertEqual(len(lines), 2, text)
        self.assertEqual(lines[0], "Fusion advisors are on: GPT-6.2 Astra (xhigh) and Gemini 4 Neon (high) "
                                   "advise your main agent.")
        self.assertIn("after every 3 steps", lines[1])
        self.assertIn("Reply with only the word READY.", (self.bin / "codex.args").read_text())
        self.assertIn('model_reasoning_effort="xhigh"', (self.bin / "codex.args").read_text())
        self.assertIn("gemini-4-neon-high", (self.bin / "agy.args").read_text())
        state = advisors.load_state(HSID)
        self.assertEqual((state["host"], state["council"]), ("hermes", "my-hermes-astra-xhigh-neon-high"))
        mine = (self.home / "my-councils.yaml").read_text()
        self.assertIn("{ seat: advisor, cli: codex, model: gpt-6.2-astra, effort: xhigh }", mine)
        self.assertIn("{ seat: worker, cli: hermes, model: any }", mine)
        status = advisors._capture(advisors.cmd_status, session_id=HSID, host="hermes")
        self.assertIn("advisors: GPT-6.2 Astra (xhigh) + Gemini 4 Neon (high)", status)

    def test_F_claude_effort_reaches_the_app(self):
        self.bare(KSID, "claude")
        for a in ("5", "5", "1", "4"):                 # Fable max, Neon xhigh
            text = self.say(a, KSID, "claude")
        self.say("1", KSID, "claude")
        args = (self.bin / "claude.args").read_text().splitlines()
        self.assertEqual(args[args.index("--effort") + 1], "max")
        self.assertIn("gemini-4-neon-xhigh", (self.bin / "agy.args").read_text())
        self.assertIn("Switch on", text)

    def test_F_a_failed_advisor_switches_nothing_on(self):
        self.bin = fake_bin(agy="fail")
        with mock.patch.object(advisors, "get_login_path", return_value=str(self.bin)):
            self.pick_two()
            text = self.say("1")
        self.assertTrue(text.startswith("Not switched on."), text)
        self.assertIn("/fusion-advisors to try again", text)
        self.assertIsNone(advisors.load_state(HSID))

    def test_upgrade_from_one_saved_pair_offers_it_without_activating(self):
        (self.home / "my-councils.yaml").write_text(
            "old-pair:\n  - { seat: worker, cli: hermes, model: any }\n"
            "  - { seat: advisor, cli: codex, model: gpt-6.2-astra, effort: xhigh }\n"
            "  - { seat: advisor, cli: antigravity, model: gemini-4-neon-high }\n")
        text = self.bare()
        self.assertIn("Same as last time (Astra xhigh + Neon high)", text)
        self.assertIn("Privacy:", text)
        self.assertIsNone(advisors.load_state(HSID))

    def test_A_same_as_last_time_comes_first(self):
        self.pick_two()
        self.say("1")
        advisors._capture(advisors.cmd_off, session_id=HSID)
        text = self.bare()
        self.assertTrue(text.startswith("Fusion advisors: who should advise your main agent?"), text)
        self.assertEqual(self.options(text), ["Same as last time (Astra xhigh + Neon high)", "Pick new advisors"])
        text = self.say("1")
        self.assertTrue(text.startswith("Fusion advisors are on: GPT-6.2 Astra (xhigh)"), text)
        advisors._capture(advisors.cmd_off, session_id=HSID)
        self.bare()
        self.assertTrue(self.say("2").startswith("Advisor 1: which model?"))
        # another app has its own "last time"
        self.assertTrue(self.bare(CSID, "codex").startswith("Advisor 1: which model?"))

    def test_on_already_asks_off_ask_now_or_change(self):
        self.pick_two()
        self.say("1")
        text = self.bare()
        self.assertTrue(text.startswith("Fusion advisors are on: GPT-6.2 Astra (xhigh) and Gemini 4 Neon (high)"),
                        text)
        self.assertEqual(self.options(text), ["Switch off", "Ask now", "Change advisors"])
        text = self.say("3")
        self.assertIn("stay on until the new ones switch on", text)
        self.assertIsNotNone(advisors.load_state(HSID))
        menu.drop_ask(HSID)
        self.bare()
        self.assertIn("OFF for this session", self.say("off"))
        self.assertIsNone(advisors.load_state(HSID))

    def test_G_answers_are_one_number_or_the_choices_own_words(self):
        self.bare()
        self.assertIn("how hard", self.say(" 3. "))
        self.assertIn("Advisor 2", self.say("xhigh"))
        self.assertIn("how hard", self.say("#1"))

    def test_H_not_an_answer_goes_to_the_main_agent_and_drops_the_question(self):
        self.bare()
        self.assertIsNone(self.say("Plan my launch week, please."))
        self.assertFalse(menu.has_ask(HSID))
        self.assertIsNone(self.say("3"))            # the question is gone: "3" is a normal message now
        self.bare()
        self.say("3")
        self.assertIsNone(self.say("high level plan first"))   # starts like a level, is not one
        self.assertFalse(menu.has_ask(HSID))

    def test_I_plain_words_with_an_effort_after_each_model(self):
        text = self.bare(words="Hermes works, Astra xhigh and Neon high advise")
        # first switch-on in this app: the privacy line and one number first
        self.assertTrue(text.startswith("Ready to switch on: GPT-6.2 Astra (xhigh) and Gemini 4 Neon (high)"), text)
        self.assertIn(menu.privacy_line("hermes"), text)
        self.assertIsNone(advisors.load_state(HSID))
        text = self.say("1")
        self.assertTrue(text.startswith("Fusion advisors are on: GPT-6.2 Astra (xhigh) and Gemini 4 Neon (high)"),
                        text)
        advisors._capture(advisors.cmd_off, session_id=HSID)
        menu.drop_ask(HSID)
        self.bare(CSID, "codex")
        text = self.say("astra ultra and carbon medium", CSID, "codex")
        self.assertTrue(text.startswith("Advisors so far: GPT-6.2 Astra (ultra) + Gemini 4 Carbon (medium)"), text)
        self.bare(CSID, "codex")
        text = self.say("astra max and carbon xhigh", CSID, "codex")
        self.assertIn("Gemini 4 Carbon offers low, medium, high, not xhigh", text)
        self.bare(CSID, "codex")
        text = self.say("neon and fable", CSID, "codex")              # no effort: it is asked
        self.assertTrue(text.startswith("Advisor 1: how hard should Gemini 4 Neon think?"), text)
        self.say("2", CSID, "codex")
        self.assertTrue(self.say("5", CSID, "codex").startswith("Advisors so far:"))


class TestNeverFewerThanTwo(MenuCase):
    agy_rc = 1                                       # no Gemini on this machine
    claude_models = {"opus": "claude-opus-5-5"}      # and no Fable on this plan

    def test_unavailable_models_are_listed_with_the_reason_not_hidden(self):
        text = self.bare()
        self.assertEqual(self.options(text), ["GPT-6.2 Astra", "Claude Opus 5.5"])
        self.assertIn("Gemini Neon: not available here (agy models: error: not signed in)", text)
        self.assertIn("Claude Fable: not available here", text)

    def test_no_switch_on_after_one_advisor(self):
        self.bare()
        self.say("1")
        text = self.say("3")                          # Astra high: one advisor so far
        self.assertTrue(text.startswith("Advisor 2: which model?"), text)
        self.assertNotIn("Switch on", text)
        self.assertEqual(self.options(text), ["Claude Opus 5.5"])

    def test_a_machine_with_one_advisor_model_refuses_plainly(self):
        with mock.patch.object(picker, "codex_catalog", return_value=([], "codex is not installed", {})):
            text = self.bare()
        self.assertTrue(text.startswith("Advisors work in twos or more."), text)
        self.assertIn("1 advisor model ready", text)
        self.assertFalse(menu.has_ask(HSID))


class TestOneAdvisorIsRefusedInEveryDoor(MenuCase):
    ONE = ("my-one:\n  - { seat: worker, cli: hermes, model: any }\n"
           "  - { seat: advisor, cli: codex, model: gpt-6.2-astra, effort: high }\n"
           "my-one-codex:\n  - { seat: worker, cli: codex, model: any }\n"
           "  - { seat: advisor, cli: codex, model: gpt-6.2-astra }\n"
           "my-one-claude:\n  - { seat: worker, cli: claude, model: any }\n"
           "  - { seat: advisor, cli: codex, model: gpt-6.2-astra }\n"
           "my-one-agy:\n  - { seat: worker, cli: antigravity, model: any }\n"
           "  - { seat: advisor, cli: codex, model: gpt-6.2-astra }\n")

    def setUp(self):
        super().setUp()
        (self.home / "my-councils.yaml").write_text(self.ONE)

    def test_pick_words(self):
        with self.assertRaisesRegex(CouncilError, "^Advisors work in twos or more. Pick one more advisor.$"):
            picker.parse_words("Hermes works, Astra xhigh advises")
        self.assertTrue(self.bare(words="Hermes works, Astra advises").startswith(
            "Not switched on: Advisors work in twos or more."))

    def test_hand_written_file_still_loads_but_never_switches_on(self):
        councils, _ = advisors.all_councils()
        self.assertFalse(councils["my-one"].enabled)
        self.assertIn("frontier", councils)                 # the rest of the file still works

    def test_on_in_hermes(self):
        out = advisors._hermes_hook({"event": "command", "session_id": HSID, "args": "on my-one"})
        self.assertIn("Advisors work in twos or more", out["text"])
        self.assertIsNone(advisors.load_state(HSID))

    def test_on_in_codex(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            advisors.run_codex_hook(json.dumps({"session_id": CSID, "hook_event_name": "UserPromptSubmit",
                                                "prompt": "fusion-advisors on my-one-codex"}))
        self.assertIn("Advisors work in twos or more", json.loads(out.getvalue())["reason"])

    def test_on_in_claude_code(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            advisors.run_hook(json.dumps({"session_id": KSID, "hook_event_name": "UserPromptSubmit",
                                          "prompt": "/fusion-advisors on my-one-claude"}))
        self.assertIn("Advisors work in twos or more", json.loads(out.getvalue())["reason"])
        self.assertIn("Advisors work in twos or more",
                      advisors._capture(advisors.cmd_on, session_id=KSID, council="my-one-claude",
                                        host="claude", transcript_path=None, cwd=None))

    def test_on_in_antigravity(self):
        out = advisors._agy_hook({"hookEventName": "PreInvocation", "conversationId": GSID,
                                  "invocationNum": 0, "lastUserInput": "/fusion-advisors on my-one-agy"})
        self.assertIn("Advisors work in twos or more", out["injectSteps"][0]["systemMessage"]["systemMessage"])


# --------------------------------------------------------------------------- #
# The four doors
# --------------------------------------------------------------------------- #
class TestDoors(MenuCase):
    def hermes(self, **payload):
        payload.setdefault("session_id", HSID)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            advisors.run_hermes_hook(json.dumps(payload))
        return json.loads(out.getvalue())

    def codex(self, prompt):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            advisors.run_codex_hook(json.dumps({"session_id": CSID, "hook_event_name": "UserPromptSubmit",
                                                "prompt": prompt, "cwd": "/w"}))
        return json.loads(out.getvalue()) if out.getvalue().strip() else None

    def claude(self, prompt):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            advisors.run_hook(json.dumps({"session_id": KSID, "hook_event_name": "UserPromptSubmit",
                                          "prompt": prompt, "cwd": "/w"}))
        return json.loads(out.getvalue()) if out.getvalue().strip() else None

    def agy(self, last):
        out = advisors._agy_hook({"hookEventName": "PreInvocation", "conversationId": GSID,
                                  "invocationNum": 0, "lastUserInput": last, "cwd": "/w"})
        steps = out.get("injectSteps") or []
        return steps[0]["systemMessage"]["systemMessage"] if steps else None

    def test_hermes_command_then_answers_in_messages(self):
        text = self.hermes(event="command", args="")["text"]
        self.assertTrue(text.startswith("Advisor 1: which model?"), text)
        out = self.hermes(event="pre_llm_call", user_message="3", conversation_history=[])
        self.assertIn("how hard should GPT-6.2 Astra think?", out["block"])
        for answer in ("4", "1"):
            out = self.hermes(event="pre_llm_call", user_message=answer, conversation_history=[])
        out = self.hermes(event="pre_llm_call", user_message="3", conversation_history=[])
        self.assertIn("1  Switch on", out["block"])
        out = self.hermes(event="pre_llm_call", user_message="1", conversation_history=[])
        self.assertTrue(out["block"].startswith("Fusion advisors are on:"), out)
        self.assertEqual(advisors.load_state(HSID)["host"], "hermes")

    def test_hermes_singular_typed_line_and_not_an_answer(self):
        out = self.hermes(event="pre_llm_call", user_message="fusion advisor", conversation_history=[])
        self.assertTrue(out["block"].startswith("Advisor 1: which model?"))
        out = self.hermes(event="pre_llm_call", user_message="Write the launch email.", conversation_history=[])
        self.assertEqual(out, {})                               # untouched: goes to the main agent
        self.assertFalse(menu.has_ask(HSID))

    def test_codex(self):
        self.assertTrue(self.codex("$fusion-advisor")["reason"].startswith("Advisor 1: which model?"))
        out = self.codex("fusion-advisors")
        self.assertEqual(out["decision"], "block")
        self.assertTrue(out["reason"].startswith("Advisor 1: which model?"))
        self.assertIn("how hard", self.codex("3")["reason"])
        self.assertIsNone(self.codex("Plan my week."))         # not an answer: Codex carries on
        self.assertFalse(menu.has_ask(CSID))

    def test_claude_code(self):
        for line in ("/fusion-advisors", "/fusion-advisor", "/llm-fusion:fusion-advisors"):
            out = self.claude(line)
            self.assertEqual(out["decision"], "block", line)
            self.assertTrue(out["reason"].startswith("Advisor 1: which model?"), line)
        self.assertIn("how hard", self.claude("1")["reason"])
        self.assertIsNone(self.claude("What did we decide yesterday?"))
        self.assertFalse(menu.has_ask(KSID))

    def test_antigravity_worker_relays_the_question(self):
        text = self.agy("/fusion-advisors")
        self.assertIn("EXACTLY as written", text)
        self.assertIn("Advisor 1: which model?", text)
        self.assertIn("how hard", self.agy("2"))
        self.assertIsNone(self.agy("Draft the outline."))     # not an answer: nothing injected
        self.assertFalse(menu.has_ask(GSID))

    def test_old_words_keep_working(self):
        (self.home / "my-councils.yaml").write_text(
            "my-h:\n  - { seat: worker, cli: hermes, model: any }\n"
            "  - { seat: advisor, cli: codex, model: gpt-6.2-astra, effort: ultra }\n"
            "  - { seat: advisor, cli: antigravity, model: gemini-4-carbon-low }\n")
        text = self.hermes(event="command", args="on my-h")["text"]
        self.assertIn("ON for this session", text)
        self.assertIn("Advisors: GPT-6.2 Astra (ultra) + Gemini 4 Carbon (low)", text)
        self.assertIn("OFF for this session", self.hermes(event="command", args="off")["text"])

    def test_menu_cli_for_the_claude_skill(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = advisors.main(["menu", "--host", "claude", "--session-id", KSID, "--json"])
        self.assertEqual(rc, 0)
        self.assertIn("Advisor 1: which model?", out.getvalue())
        q = json.loads(out.getvalue().split("QUESTION-JSON ", 1)[1])
        self.assertEqual(len(q["options"]), 5)
        self.assertFalse(q["picker_fits"])                  # Claude Code's question tool holds four
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = advisors.main(["menu", "--host", "claude", "--session-id", KSID, "--answer", "hello there"])
        self.assertEqual(rc, 3)
        self.assertIn("NOT-AN-ANSWER", out.getvalue())


class TestShellDoorsWakeUp(unittest.TestCase):
    """The shell wrappers start Python only when needed: now also for the bare
    command (singular or plural) and while a question is open."""

    def run_sh(self, script, payload, home):
        env = dict(os.environ, FUSION_ADVISORS_HOME=str(home), CLAUDE_PLUGIN_ROOT=str(ROOT),
                   FUSION_PLUGIN_ROOT=str(ROOT))
        env.pop(consult.CHILD_ENV, None)
        return subprocess.run(["sh", str(ROOT / script)], input=json.dumps(payload), capture_output=True,
                              text=True, env=env, timeout=60)

    def test_quiet_for_a_normal_line(self):
        home = Path(tempfile.mkdtemp())
        for script in ("hooks/advisors-hook.sh", "codex/codex-hook.sh"):
            r = self.run_sh(script, {"session_id": "abcdef12", "hook_event_name": "UserPromptSubmit",
                                     "prompt": "Plan my week."}, home)
            self.assertEqual((r.returncode, r.stdout), (0, ""), script)

    def test_wakes_for_the_command_and_an_open_question(self):
        home = Path(tempfile.mkdtemp())
        r = self.run_sh("hooks/advisors-hook.sh", {"session_id": "abcdef12", "hook_event_name": "UserPromptSubmit",
                                                    "prompt": "/fusion-advisor status"}, home)
        self.assertEqual(json.loads(r.stdout)["decision"], "block")
        (home / "advisors" / "sessions").mkdir(parents=True)
        (home / "advisors" / "sessions" / "abcdef12.ask.json").write_text("{}")
        r = self.run_sh("codex/codex-hook.sh", {"session_id": "abcdef12", "hook_event_name": "UserPromptSubmit",
                                                 "prompt": "Plan my week."}, home)
        self.assertEqual((r.returncode, r.stdout), (0, ""))          # woke, saw an old question, passed on
        self.assertFalse((home / "advisors" / "sessions" / "abcdef12.ask.json").exists())


if __name__ == "__main__":
    unittest.main()

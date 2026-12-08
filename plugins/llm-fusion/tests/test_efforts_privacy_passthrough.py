"""1.7.1: effort levels are read PER MODEL (Claude too), no effort is ever
filled in by the numbered questions, the privacy line comes before the first
switch-on in each app, and a message that is not an answer goes to the main
agent untouched, even when it names a model or holds a number.

`claude --help` lists every level the --effort FLAG takes, and Claude Code
silently lowers a level the chosen model lacks ("after any silent downgrade
for the selected model", Claude Code 2.1.337). So a Claude model's levels come
from Claude Code's own model list (`supportedEffortLevels`, the stream-json
`initialize` answer, started with --bare: no model call, no sign-in read).

Fake CLIs only: no model is called in this file."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from council_runner import advisors, menu, picker  # noqa: E402
from test_menu import AGY, CSID, HSID, MenuCase  # noqa: E402
from test_pick_and_hosts import CLAUDE_HELP, claude_init_answer, fake_runner  # noqa: E402

OPUS_NO_XHIGH = {"opus": ["low", "medium", "high", "max"]}


def catalog(calls=None, **kw):
    return picker.LiveCatalog(runner=fake_runner(calls=calls, agy=AGY, **kw), workdir=Path(tempfile.mkdtemp()))


# --------------------------------------------------------------------------- #
# Reading Claude's levels per model
# --------------------------------------------------------------------------- #
class TestClaudeLevelsPerModel(unittest.TestCase):
    # The real answer on the mini, 7 Dec 2026 (Claude Code 2.1.337, --bare,
    # tokenSource none), cut to the fields read here.
    REAL = json.dumps({"type": "control_response", "response": {
        "subtype": "success", "request_id": "fusion-advisors-models", "response": {"models": [
            {"value": "default", "resolvedModel": "claude-opus-5-5", "displayName": "Default (recommended)",
             "supportsEffort": True, "supportedEffortLevels": ["low", "medium", "high", "xhigh", "max"]},
            {"value": "opus", "resolvedModel": "claude-opus-5-5", "displayName": "Opus",
             "supportsEffort": True, "supportedEffortLevels": ["low", "medium", "high", "xhigh", "max"]},
            {"value": "claude-fable-5-2[1m]", "resolvedModel": "claude-fable-5-2", "displayName": "Fable",
             "supportsEffort": True, "supportedEffortLevels": ["low", "medium", "high", "xhigh", "max"]},
            {"value": "haiku", "resolvedModel": "claude-haiku-5-5", "displayName": "Haiku"},
        ]}}})

    def test_the_real_answer_shape_is_read(self):
        rows, problem = picker.claude_model_catalog(lambda argv, timeout, input=None: (0, self.REAL + "\n", ""))
        self.assertIsNone(problem)
        self.assertEqual(picker.claude_levels_for(rows, "fable", "claude-fable-5-2"),
                         ["low", "medium", "high", "xhigh", "max"])          # matched through "[1m]"
        self.assertEqual(picker.claude_levels_for(rows, "opus", "claude-opus-5-5"),
                         ["low", "medium", "high", "xhigh", "max"])
        self.assertEqual(picker.claude_levels_for(rows, "haiku", "claude-haiku-5-5"), [])  # no effort setting
        self.assertIsNone(picker.claude_levels_for(rows, "sonnet", "claude-sonnet-9"))

    def test_the_call_feeds_one_initialize_and_calls_no_model(self):
        seen = {}

        def run(argv, timeout, input=None):
            seen.update(argv=list(argv), input=input)
            return 0, self.REAL, ""
        picker.claude_model_catalog(run)
        argv = seen["argv"]
        self.assertEqual(argv[:3], ["claude", "-p", "--bare"])            # no hooks, no keychain, no sign-in
        self.assertNotIn("--model", argv)
        self.assertEqual(json.loads(seen["input"])["request"], {"subtype": "initialize"})
        self.assertNotIn('"user"', seen["input"])                          # no message: nothing reaches a model

    def test_each_claude_model_gets_its_own_levels_not_the_help_list(self):
        calls = []
        cat = catalog(calls=calls, claude_levels=OPUS_NO_XHIGH)
        self.assertEqual(cat.efforts("opus"), (["low", "medium", "high", "max"], None))
        self.assertEqual(cat.efforts("fable")[0], ["low", "medium", "high", "xhigh", "max"])
        self.assertIn("xhigh", CLAUDE_HELP)                                  # the flag takes it...
        self.assertNotIn(["claude", "--help"], calls)                        # ...but help is not asked
        r = cat.resolve("opus", "normal", effort="xhigh")                    # plain words: no silent renaming
        self.assertIsNone(r.seat)
        self.assertIn("offers low, medium, high, max here, not xhigh", r.problem)
        self.assertEqual(cat.resolve("opus", "normal", effort="max").seat.effort, "max")

    def test_no_model_list_means_no_claude_levels(self):
        cat = catalog(claude_init_rc=1)
        levels, problem = cat.efforts("fable")
        self.assertEqual(levels, [])
        self.assertIn("unknown option '--bare'", problem)
        rows = {m["family"]: m for m in picker.menu_catalog(cat)}
        self.assertFalse(rows["fable"]["available"])
        self.assertFalse(rows["opus"]["available"])
        self.assertIn("did not list its models' effort levels", rows["opus"]["problem"])
        self.assertTrue(rows["astra"]["available"])

    def test_a_model_with_no_levels_is_not_offered(self):
        rows = {m["family"]: m for m in picker.menu_catalog(catalog(claude_levels={"opus": []}))}
        self.assertFalse(rows["opus"]["available"])
        self.assertIn("lists no effort levels for claude-opus-5-5", rows["opus"]["problem"])
        codex = json.dumps({"models": [{"slug": "gpt-6.2-astra", "visibility": "list"}]})
        rows = {m["family"]: m for m in picker.menu_catalog(catalog(codex=codex))}
        self.assertFalse(rows["astra"]["available"])
        self.assertIn("Codex lists no effort levels for gpt-6.2-astra", rows["astra"]["problem"])

    def test_a_model_the_list_does_not_name(self):
        def run(argv, timeout, input=None):
            if "--input-format" in argv:
                return 0, claude_init_answer({"opus": "claude-opus-5-5"}), ""
            return fake_runner(agy=AGY)(argv, timeout, input=input)
        levels, problem = picker.LiveCatalog(runner=run, workdir=Path(tempfile.mkdtemp())).efforts("fable")
        self.assertEqual(levels, [])
        self.assertIn("does not name claude-fable-5-2", problem)

    def test_a_runner_that_cannot_feed_stdin_is_a_plain_problem(self):
        rows, problem = picker.claude_model_catalog(lambda argv, timeout: (0, "", ""))
        self.assertEqual(rows, [])
        self.assertIn("cannot ask Claude Code", problem)

    def test_default_runner_feeds_stdin_only_when_asked(self):
        run = picker.default_runner(None)
        echo = [sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"]
        self.assertEqual(run(echo, 30, input="hello")[1].strip(), "'hello'")
        self.assertEqual(run(echo, 30)[1].strip(), "''")                     # stdin closed: never waits

    def test_models_lines_say_when_levels_were_not_read(self):
        lines = "\n".join(picker.list_models(catalog(claude_init_rc=1)))
        self.assertIn("efforts: not read (Claude Code did not list", lines)


# --------------------------------------------------------------------------- #
# The numbered questions
# --------------------------------------------------------------------------- #
class TestNumberedLevelsPerModel(MenuCase):
    claude_levels = OPUS_NO_XHIGH

    def test_opus_question_shows_only_opus_levels(self):
        self.bare()
        text = self.say("4")                                                 # Claude Opus 5.5
        self.assertTrue(text.startswith("Advisor 1: how hard should Claude Opus 5.5 think?"), text)
        self.assertEqual(self.options(text), ["low", "medium", "high", "max"])
        menu.drop_ask(HSID)
        self.bare()
        self.assertEqual(self.options(self.say("5")), ["low", "medium", "high", "xhigh", "max"])   # Fable

    def test_typed_opus_xhigh_is_refused_not_renamed(self):
        self.bare()
        text = self.say("opus xhigh and neon high")
        self.assertTrue(text.startswith("Not taken: Claude Opus 5.5 offers low, medium, high, max, not xhigh."),
                        text)
        self.assertTrue(menu.has_ask(HSID))


class TestNoClaudeListNoClaudeChoice(MenuCase):
    claude_init_rc = 1

    def test_claude_models_listed_as_not_available_with_the_reason(self):
        text = self.bare()
        self.assertEqual(self.options(text), ["Gemini 4 Neon", "Gemini 4 Carbon", "GPT-6.2 Astra"])
        self.assertIn("Claude Opus 5.5: not available here (Claude Code did not list its models' effort levels",
                      text)
        text = self.say("fable max and astra high")
        self.assertIn("Claude Fable 5.2 is not available here", text)


class TestNoSilentEffort(MenuCase):
    def stale_catalog(self):
        """An open question saved with a model whose levels are missing."""
        self.bare()
        ask = menu.load_ask(HSID)
        for m in ask["catalog"]:
            if m["family"] == "astra":
                m["efforts"] = []
        menu.save_ask(HSID, ask)

    def test_a_model_without_levels_is_never_given_one(self):
        self.stale_catalog()
        text = menu._question(menu.load_ask(HSID))
        self.assertNotIn("GPT-6.2 Astra", self.options(text))
        self.assertIn("GPT-6.2 Astra: not available here", text)
        text = self.say("astra and neon")
        self.assertIn("GPT-6.2 Astra is not available here", text)
        self.assertEqual(menu.load_ask(HSID)["picks"], [])

    def test_effort_question_for_it_is_refused(self):
        self.stale_catalog()
        ask = menu.load_ask(HSID)
        entry = next(m for m in ask["catalog"] if m["family"] == "astra")
        text = menu._ask_effort(HSID, ask, entry)
        self.assertIn("none is filled in for you", text)
        self.assertEqual(menu.load_ask(HSID)["picks"], [])

    def test_a_name_without_an_effort_is_asked_its_levels(self):
        self.bare()
        text = self.say("fable and neon")
        self.assertTrue(text.startswith("Advisor 1: how hard should Claude Fable 5.2 think?"), text)
        self.assertEqual(self.options(text), ["low", "medium", "high", "xhigh", "max"])


# --------------------------------------------------------------------------- #
# Privacy before the first switch-on
# --------------------------------------------------------------------------- #
class TestPrivacyBeforeFirstSwitchOn(MenuCase):
    def four(self, sid=HSID, host="hermes"):
        self.bare(sid, host)
        return self.say("astra xhigh, neon high, fable max and carbon low", sid, host)

    def test_first_switch_on_question_carries_the_privacy_line(self):
        text = self.pick_two()
        self.assertIn(menu.privacy_line("hermes"), text)
        self.assertIn("last few messages of this chat from before now", text)
        self.assertEqual(self.options(text), ["Switch on", "Add advisor 3"])
        self.assertFalse(menu.privacy_seen("hermes"))
        self.assertTrue(self.say("1").startswith("Fusion advisors are on:"))
        self.assertTrue(menu.privacy_seen("hermes"))
        advisors._capture(advisors.cmd_off, session_id=HSID)
        menu.drop_ask(HSID)
        self.bare()
        text = self.say("2")                                                 # Pick new advisors
        for a in ("3", "4", "1"):
            text = self.say(a)
        text = self.say("3")
        self.assertTrue(text.startswith("Advisors so far:"), text)
        self.assertNotIn("Privacy:", text)                                    # said once per app

    def test_fourth_advisor_waits_for_a_manual_switch_on_the_first_time(self):
        text = self.four()
        self.assertTrue(text.startswith("Advisors so far: GPT-6.2 Astra (xhigh) + Gemini 4 Neon (high) + "
                                        "Claude Fable 5.2 (max) + Gemini 4 Carbon (low)"), text)
        self.assertIn(menu.privacy_line("hermes"), text)
        self.assertEqual(self.options(text), ["Switch on", "Cancel"])
        self.assertIsNone(advisors.load_state(HSID))
        self.assertFalse((self.home / "my-councils.yaml").exists())         # nothing written yet
        self.assertEqual(self.say("2"), "Not switched on. Nothing was sent to an advisor.")
        self.assertFalse(menu.has_ask(HSID))
        self.assertFalse(menu.privacy_seen("hermes"))
        self.assertFalse((self.bin / "codex.args").exists())                # no advisor was called

    def test_fourth_advisor_still_waits_for_switch_after_privacy_was_seen(self):
        self.four()
        self.assertTrue(self.say("1").startswith("Fusion advisors are on:"))
        advisors._capture(advisors.cmd_off, session_id=HSID)
        menu.drop_ask(HSID)
        self.bare()
        self.say("2")                                                        # Pick new advisors
        text = self.say("astra xhigh, neon high, fable max and carbon low")
        self.assertEqual(self.options(text), ["Switch on", "Cancel"])
        self.assertIsNone(advisors.load_state(HSID))
        self.assertTrue((self.say("1") or "").startswith("Fusion advisors are on:"))
        council, _ = advisors._load_council(advisors.load_state(HSID)["council"])
        self.assertEqual(len(council.advisors), 4)

    def test_each_app_has_its_own_line_and_its_own_first_time(self):
        self.pick_two()
        self.say("1")
        text = self.pick_two(CSID, "codex")
        self.assertIn(menu.privacy_line("codex"), text)
        self.assertIn("from your next message on", text)
        self.assertNotEqual(menu.privacy_line("codex"), menu.privacy_line("hermes"))

    def test_same_as_last_time_from_a_pick_never_switched_on(self):
        (self.home / "my-councils.yaml").write_text(
            "my-h:\n  - { seat: worker, cli: hermes, model: any }\n"
            "  - { seat: advisor, cli: codex, model: gpt-6.2-astra, effort: xhigh }\n"
            "  - { seat: advisor, cli: antigravity, model: gemini-4-neon-high }\n")
        menu.remember_last("hermes", "my-h")                                 # what `advisors pick` leaves
        text = self.bare()
        self.assertTrue(text.startswith("Fusion advisors: who should advise your main agent?"), text)
        self.assertIn(menu.privacy_line("hermes"), text)
        self.assertTrue(self.say("1").startswith("Fusion advisors are on:"))
        self.assertTrue(menu.privacy_seen("hermes"))

    def test_words_confirm_can_be_cancelled_and_later_go_straight_on(self):
        text = self.bare(words="Hermes works, Astra xhigh and Neon high advise")
        self.assertEqual(self.options(text), ["Switch on", "Cancel"])
        q = menu.question_json(HSID)
        self.assertIn(menu.privacy_line("hermes"), q["question"])
        self.assertEqual(q["privacy"], menu.privacy_line("hermes"))
        self.assertEqual(self.say("cancel"), "Not switched on. Nothing was sent to an advisor.")
        self.assertIsNone(advisors.load_state(HSID))
        self.bare(words="Hermes works, Astra xhigh and Neon high advise")
        self.say("1")
        advisors._capture(advisors.cmd_off, session_id=HSID)
        text = self.bare(words="Hermes works, Astra xhigh and Neon high advise")
        self.assertTrue(text.startswith("Fusion advisors are on:"), text)


# --------------------------------------------------------------------------- #
# Not an answer: untouched, even with a model name or a number in it
# --------------------------------------------------------------------------- #
class TestNotAnAnswerPassesUntouched(MenuCase):
    SENTENCES = (
        "Compare Astra and Neon for me",
        "Is Neon high better than Astra?",
        "astra and neon are both slow today",
        "Use 3 bullet points",
        "2 more ideas please",
        "Give me 10 hooks",
        "Write v2 of the opus outline",
        "Fable works best when Astra advises, right?",
    )

    def test_at_every_question(self):
        for stage_setup in ((), ("3",), ("3", "4", "1", "3")):            # model, effort, switch-on
            for line in self.SENTENCES:
                menu.drop_ask(HSID)
                self.bare()
                for a in stage_setup:
                    self.say(a)
                self.assertTrue(menu.has_ask(HSID))
                self.assertIsNone(self.say(line), (stage_setup, line))
                self.assertFalse(menu.has_ask(HSID), (stage_setup, line))

    def test_real_answers_still_count(self):
        self.bare()
        self.assertIn("how hard", self.say("3."))
        self.assertIn("Advisor 2", self.say("xhigh"))
        self.assertIn("how hard", self.say("Gemini 4 Neon"))
        menu.drop_ask(HSID)
        self.bare()
        self.assertTrue(self.say("astra xhigh and neon high").startswith("Advisors so far:"))

    def test_a_damaged_question_file_never_eats_the_message(self):
        self.bare()
        ask = menu.load_ask(HSID)
        ask["stage"] = "effort"
        ask.pop("current", None)
        menu.save_ask(HSID, ask)
        self.assertIsNone(self.say("high"))
        self.assertFalse(menu.has_ask(HSID))

    def test_command_head_with_a_real_sentence_is_not_a_pick(self):
        for rest in ("should review the Astra and Neon notes",
                     "can Astra and Neon both advise on this?",
                     "work better when Astra and 2 others advise"):
            self.assertFalse(menu.looks_like_words(rest), rest)
            self.assertIsNone(advisors.parse_command("fusion advisors " + rest), rest)   # passed on
            self.assertEqual(advisors.parse_command("/fusion-advisors " + rest)[0], "unknown")  # typed as command
        for rest in ("Hermes works, Astra xhigh and Neon high advise",
                     "Use Claude Fable as the worker and GPT-6.2 Astra plus Gemini Neon as advisors",
                     "let Astra lead and have Fable and Neon check it",
                     "Worker: Fable. Advisors: Astra, Neon",
                     "Fable works, Gemini and Astra advise",            # still taken: it hears "which one?"
                     "astra xhigh and neon high"):
            self.assertTrue(menu.looks_like_words(rest), rest)
        self.assertIn("alone is not enough", self.bare(words="Fable works, Gemini and Astra advise"))

    def test_doors_pass_it_on_untouched(self):
        def hermes(msg):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                advisors.run_hermes_hook(json.dumps({"event": "pre_llm_call", "session_id": HSID,
                                                     "user_message": msg, "conversation_history": []}))
            return json.loads(out.getvalue())
        self.assertTrue(hermes("fusion advisor")["block"].startswith("Advisor 1: which model?"))
        self.assertEqual(hermes("Compare Astra and Neon in 3 lines"), {})
        self.assertFalse(menu.has_ask(HSID))
        self.assertEqual(hermes("fusion advisors should review the Astra and Neon notes"), {})

        def codex(prompt):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                advisors.run_codex_hook(json.dumps({"session_id": CSID, "hook_event_name": "UserPromptSubmit",
                                                    "prompt": prompt, "cwd": "/w"}))
            return json.loads(out.getvalue()) if out.getvalue().strip() else None
        self.assertEqual(codex("fusion-advisors")["decision"], "block")
        self.assertIsNone(codex("Give me 10 hooks about Neon"))
        self.assertFalse(menu.has_ask(CSID))


if __name__ == "__main__":
    unittest.main()

"""1.7.1: the app's own question picker for /fusion-advisors, numbers otherwise.

Claude Code: when the member types `/fusion-advisors` (or `/fusion-advisor`)
and the question it opens has 2 to 4 choices, the hook lets the line go on to
the skill, which asks it with AskUserQuestion and records the pick with ONE
pre-approved command (`hooks/advisors_menu.py`). Every typed answer, the line
without its slash, the old words, and a question with more choices stay with
the hook: blocked and shown as numbered text.

Hermes: the plugin's command asks each fitting question with Hermes' own
picker (`ctx.ask_choice`). No ask_choice (an older Hermes), nothing to ask
with, a closed picker or more than four choices: numbered text, and a number
in the next message answers it.

Fake CLIs and a fixed model list only: no model is called in this file.
"""
import contextlib
import importlib.util
import io
import json
import os
import re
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
from test_consult import fake_bin  # noqa: E402

KSID = "4f1d2c3b-claude-native-0001"      # Claude Code
HSID = "20261207_230000_native1"          # Hermes


def model(family, label, cli, model_id, efforts):
    return {"family": family, "label": label, "cli": cli, "model": model_id, "available": True,
            "efforts": list(efforts), "problem": None}


NEON = model("neon", "Gemini 4 Neon", "antigravity", "gemini-4-neon-high", ["low", "medium", "high", "xhigh"])
CARBON = model("carbon", "Gemini 4 Carbon", "antigravity", "gemini-4-carbon-medium", ["low", "medium", "high"])
ASTRA = model("astra", "GPT-6.2 Astra", "codex", "gpt-6.2-astra", ["low", "medium", "high", "xhigh", "max", "ultra"])
OPUS = model("opus", "Claude Opus 5.5", "claude", "claude-opus-5-5", ["low", "medium", "high", "xhigh", "max"])
FABLE = model("fable", "Claude Fable 5.2", "claude", "claude-fable-5-2", ["low", "medium", "high", "xhigh", "max"])
NO_FABLE = {"family": "fable", "label": "Claude Fable", "cli": "claude", "available": False,
            "efforts": [], "problem": "model fable not on this plan"}
FOUR = [NEON, CARBON, ASTRA, OPUS, NO_FABLE]          # 4 to pick from: fits the picker
FIVE = [NEON, CARBON, ASTRA, OPUS, FABLE]             # 5: numbered text

MY_COUNCILS = ("my-claude-pair:\n"
               "  - { seat: worker, cli: claude, model: any }\n"
               "  - { seat: advisor, cli: codex, model: gpt-6.2-astra, effort: xhigh }\n"
               "  - { seat: advisor, cli: antigravity, model: gemini-4-neon-high }\n"
               "my-hermes-pair:\n"
               "  - { seat: worker, cli: hermes, model: any }\n"
               "  - { seat: advisor, cli: codex, model: gpt-6.2-astra, effort: xhigh }\n"
               "  - { seat: advisor, cli: antigravity, model: gemini-4-neon-high }\n")


class PickerCase(unittest.TestCase):
    catalog = FOUR

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.bin = fake_bin()
        patches = [
            mock.patch.dict(os.environ, {"FUSION_ADVISORS_HOME": str(self.home)}),
            mock.patch.object(advisors, "get_login_path", return_value=str(self.bin)),
            mock.patch.object(advisors, "cli_versions",
                              return_value={"claude": "1", "codex": "1", "antigravity": "1"}),
            mock.patch.object(advisors, "_find_transcript", return_value=None),
            mock.patch.object(menu, "_catalog", return_value=None),
            mock.patch.object(picker, "menu_catalog", side_effect=lambda *a, **k: [dict(m) for m in self.catalog]),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop(consult.CHILD_ENV, None)

    def switch_on(self, sid, host, council):
        # First-use tests start without any saved pair; upgrade tests cover reuse.
        (self.home / "my-councils.yaml").write_text(MY_COUNCILS)
        advisors.save_state({"session_id": sid, "council": council, "fanout": "every_n:3", "host": host,
                             "step": 0, "turns": 0, "checkins": 0})


def question_of(context: str) -> dict:
    return json.loads(context.split("QUESTION-JSON ", 1)[1])


def numbered(text: str) -> list:
    return [ln.split("  ", 1)[1] for ln in text.splitlines() if re.match(r"^\d+  \S", ln)]


# --------------------------------------------------------------------------- #
# Claude Code: the hook hands a fitting question to the skill
# --------------------------------------------------------------------------- #
class TestClaudeCodeHook(PickerCase):
    def prompt(self, text, sid=KSID):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = advisors.run_hook(json.dumps({"session_id": sid, "hook_event_name": "UserPromptSubmit",
                                               "prompt": text, "cwd": "/w"}))
        self.assertEqual(rc, 0)
        return json.loads(out.getvalue()) if out.getvalue().strip() else None

    def test_slash_command_goes_to_the_skill_when_the_question_fits(self):
        for line in ("/fusion-advisors", "/fusion-advisor", "/llm-fusion:fusion-advisors",
                     "/llm-fusion:fusion-advisor"):
            out = self.prompt(line)
            self.assertNotIn("decision", out, line)                    # not blocked: the skill runs
            ctx = out["hookSpecificOutput"]
            self.assertEqual(ctx["hookEventName"], "UserPromptSubmit")
            note = ctx["additionalContext"]
            self.assertTrue(note.startswith("FUSION ADVISORS — open question."), note)
            self.assertIn("AskUserQuestion", note)
            self.assertIn("Advisor 1: which model?\n1  Gemini 4 Neon", note)   # the numbered fallback
            q = question_of(note)
            self.assertEqual(q["question"].splitlines()[0], "Advisor 1: which model?")
            self.assertIn("not available", q["question"])
            self.assertEqual(q["header"], "Advisors")
            self.assertLessEqual(len(q["header"]), 12)
            self.assertEqual([o["label"] for o in q["options"]],
                             ["Gemini 4 Neon", "Gemini 4 Carbon", "GPT-6.2 Astra", "Claude Opus 5.5"])
            self.assertEqual([o["number"] for o in q["options"]], [1, 2, 3, 4])
            self.assertTrue(q["picker_fits"])
            self.assertIn("Claude Fable: not available here (model fable not on this plan)", q["question"])
            self.assertFalse(any("Claude Fable" in n for n in q["notes"]))  # already visible in the question
            self.assertTrue(menu.has_ask(KSID))                         # open, for the skill's --answer

    def test_more_than_four_choices_stay_numbered_text_from_the_hook(self):
        self.catalog = FIVE
        out = self.prompt("/fusion-advisors")
        self.assertEqual(out["decision"], "block")
        self.assertTrue(out["reason"].startswith("Advisor 1: which model?"), out)
        self.assertEqual(len(numbered(out["reason"])), 5)

    def test_without_the_slash_no_skill_runs_so_numbers(self):
        out = self.prompt("fusion-advisors")
        self.assertEqual(out["decision"], "block")
        self.assertTrue(out["reason"].startswith("Advisor 1: which model?"))

    def test_a_typed_answer_is_answered_by_the_hook_and_a_normal_message_is_untouched(self):
        self.prompt("/fusion-advisors")
        out = self.prompt("1")                       # Neon: its 4 levels would fit, still the hook's
        self.assertEqual(out["decision"], "block")
        self.assertTrue(out["reason"].startswith("Advisor 1: how hard should Gemini 4 Neon think?"), out)
        self.assertEqual(numbered(out["reason"]), ["low", "medium", "high", "xhigh"])
        self.assertIsNone(self.prompt("Plan my launch week."))   # passes on untouched
        self.assertFalse(menu.has_ask(KSID))
        self.assertIsNone(self.prompt("2"))           # no question open: a number is a normal message

    def test_old_words_stay_with_the_hook(self):
        out = self.prompt("/fusion-advisors status")
        self.assertEqual(out["decision"], "block")
        self.assertIn("OFF for this session", out["reason"])

    def test_pick_words_that_open_a_fitting_question_go_to_the_skill(self):
        out = self.prompt("/fusion-advisors neon and carbon")    # no effort said: it is asked
        q = question_of(out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(q["question"], "Advisor 1: how hard should Gemini 4 Neon think?")
        self.assertEqual([o["label"] for o in q["options"]], ["low", "medium", "high", "xhigh"])

    def test_on_already_offers_off_ask_now_change_in_the_picker(self):
        self.switch_on(KSID, "claude", "my-claude-pair")
        q = question_of(self.prompt("/fusion-advisors")["hookSpecificOutput"]["additionalContext"])
        self.assertTrue(q["question"].startswith("Fusion advisors are on:"), q)
        self.assertEqual([o["label"] for o in q["options"]], ["Switch off", "Ask now", "Change advisors"])

    def test_menu_steps_are_not_worker_steps(self):
        self.switch_on(KSID, "claude", "my-claude-pair")
        script = f'python3 "{ROOT}/hooks/advisors_menu.py" --session-id "{KSID}" --answer "1" --json'

        def batch(*calls):
            with contextlib.redirect_stdout(io.StringIO()):
                advisors.run_hook(json.dumps({"session_id": KSID, "hook_event_name": "PostToolBatch",
                                              "tool_calls": list(calls)}))
            return advisors.load_state(KSID)["step"]
        ask = {"tool_name": "AskUserQuestion", "tool_use_id": "a", "tool_input": {"questions": []}}
        answer = {"tool_name": "Bash", "tool_use_id": "b", "tool_input": {"command": script}}
        work = {"tool_name": "Bash", "tool_use_id": "c", "tool_input": {"command": "ls"}}
        self.assertEqual(batch(ask), 0)
        self.assertEqual(batch(answer), 0)
        self.assertEqual(batch(work), 1)
        self.assertEqual(batch(answer, work), 2)       # a batch with real work still counts


class TestClaudeMenuScript(PickerCase):
    """The one command the skill runs, as a real process (no catalog needed:
    advisors are on, so the question is Switch off / Ask now / Change)."""

    def run_script(self, *args):
        env = {"PATH": f"{self.bin}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(self.home),
               "FUSION_ADVISORS_HOME": str(self.home), "SHELL": "/bin/sh", "LANG": "C.UTF-8"}
        return subprocess.run([sys.executable, str(ROOT / "hooks" / advisors.CLAUDE_MENU_SCRIPT), *args],
                              capture_output=True, text=True, env=env, timeout=120, cwd=str(self.home))

    def test_open_answer_and_not_an_answer(self):
        self.switch_on(KSID, "claude", "my-claude-pair")
        r = self.run_script("--session-id", KSID, "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("Fusion advisors are on:"), r.stdout)
        q = question_of(r.stdout)
        self.assertEqual([o["label"] for o in q["options"]], ["Switch off", "Ask now", "Change advisors"])
        self.assertTrue(q["picker_fits"])
        r = self.run_script("--session-id", KSID, "--answer", "1", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("OFF for this session", r.stdout)
        self.assertIn("QUESTION-JSON null", r.stdout)
        self.assertIsNone(advisors.load_state(KSID))
        r = self.run_script("--session-id", KSID, "--answer", "hello there")
        self.assertEqual(r.returncode, 3)
        self.assertIn("NOT-AN-ANSWER", r.stdout)


# --------------------------------------------------------------------------- #
# Claude Code: the skills
# --------------------------------------------------------------------------- #
def frontmatter(path: Path) -> tuple:
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.DOTALL)
    fields = {}
    for line in m.group(1).splitlines():
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    return fields, m.group(2)


class TestClaudeSkills(unittest.TestCase):
    RULE = 'Bash(python3 "${CLAUDE_PLUGIN_ROOT}/hooks/advisors_menu.py" *)'
    RUN = 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/advisors_menu.py" '

    def picker_block(self, body):
        return body[body.index("<!-- picker:start -->"): body.index("<!-- picker:end -->")]

    def test_plural_and_singular_skills(self):
        plural, pbody = frontmatter(ROOT / "skills" / "fusion-advisors" / "SKILL.md")
        single, sbody = frontmatter(ROOT / "skills" / "fusion-advisor" / "SKILL.md")
        self.assertEqual((plural["name"], single["name"]), ("fusion-advisors", "fusion-advisor"))
        self.assertEqual(single.get("disable-model-invocation"), "true")   # typed only, never auto-loaded
        for fields in (plural, single):
            self.assertEqual(fields["allowed-tools"], self.RULE)
        self.assertEqual(self.picker_block(pbody), self.picker_block(sbody))
        block = self.picker_block(pbody)
        for word in ("AskUserQuestion", "QUESTION-JSON", "picker_fits", "--answer", "NOT-AN-ANSWER",
                     "EXACTLY as written", "FUSION ADVISORS — open question", "${CLAUDE_SESSION_ID}"):
            self.assertIn(word, block)
        # every menu command the skills run is the one line allowed-tools pre-approves
        for body in (pbody, sbody):
            runs = [ln.strip() for ln in body.splitlines() if "advisors_menu.py" in ln and "python3" in ln]
            self.assertTrue(runs)
            for ln in runs:
                self.assertTrue(ln.startswith(self.RUN), ln)
        self.assertTrue((ROOT / "hooks" / advisors.CLAUDE_MENU_SCRIPT).is_file())

    def test_the_hook_reads_every_name_the_skills_answer_to(self):
        for line in ("/fusion-advisors", "/fusion-advisor", "/llm-fusion:fusion-advisors",
                     "/llm-fusion:fusion-advisor"):
            self.assertEqual(advisors.parse_command(line), ("", None), line)
        self.assertIn(advisors.CLAUDE_MENU_SCRIPT, TestClaudeSkills.RUN)


# --------------------------------------------------------------------------- #
# Hermes: the runner side
# --------------------------------------------------------------------------- #
class TestHermesRunner(PickerCase):
    def call(self, **payload):
        payload.setdefault("session_id", HSID)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            advisors.run_hermes_hook(json.dumps(payload))
        return json.loads(out.getvalue())

    def test_the_command_returns_the_question_as_picker_data(self):
        out = self.call(event="command", args="")
        self.assertTrue(out["text"].startswith("Advisor 1: which model?"))
        q = out["question"]
        self.assertTrue(q["picker_fits"])
        self.assertEqual([o["number"] for o in q["options"]], [1, 2, 3, 4])

    def test_old_words_never_reopen_a_question_left_open(self):
        self.call(event="command", args="")
        self.assertTrue(menu.has_ask(HSID))
        out = self.call(event="command", args="status")
        self.assertIn("OFF for this session", out["text"])
        self.assertIsNone(out["question"])

    def test_answers_by_number_walk_to_switched_on(self):
        out = self.call(event="command", args="")
        for _ in range(12):
            if not out.get("question"):
                break
            self.assertTrue(out["question"]["picker_fits"], out)
            out = self.call(event="answer", answer="1")
        self.assertTrue(out["text"].startswith("Fusion advisors are on:"), out)
        self.assertIsNone(out["question"])
        self.assertEqual(advisors.load_state(HSID)["host"], "hermes")

    def test_a_pick_that_is_not_a_choice_closes_the_questions(self):
        self.call(event="command", args="")
        out = self.call(event="answer", answer="something else")
        self.assertIn("not one of the choices", out["text"])
        self.assertFalse(menu.has_ask(HSID))
        out = self.call(event="answer", answer="1")
        self.assertIn("that question is closed", out["text"])


# --------------------------------------------------------------------------- #
# Hermes: the plugin side (loaded without Hermes)
# --------------------------------------------------------------------------- #
def load_plugin():
    spec = importlib.util.spec_from_file_location("fa_hermes_plugin_native",
                                                  ROOT / "hermes" / "fusion-advisors" / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Ctx:
    def __init__(self, ask=None):
        self.commands = {}
        if ask is not None:
            self.ask_choice = ask

    def register_hook(self, name, fn):
        pass

    def register_command(self, name, handler=None, description="", **kw):
        self.commands[name] = handler


class TestHermesPluginPicker(PickerCase):
    def setUp(self):
        super().setUp()
        self.mod = load_plugin()
        self.asked = []
        self.runner_calls = []

        def in_process(payload, wait):               # the runner, without a subprocess
            self.runner_calls.append(payload.get("event"))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                advisors.run_hermes_hook(json.dumps(payload, default=str))
            return json.loads(out.getvalue())
        p = mock.patch.object(self.mod, "_run_runner", side_effect=in_process)
        p.start()
        self.addCleanup(p.stop)

    def register(self, picks=None, raise_error=False, has_ask=True):
        picks = list(picks or [])

        def ask_choice(question, choices):
            self.asked.append((question, choices))
            if raise_error:
                raise RuntimeError("no surface")
            return picks.pop(0) if picks else None
        ctx = Ctx(ask_choice if has_ask else None)
        self.mod.register(ctx)
        self.assertEqual(sorted(ctx.commands), ["fusion-advisor", "fusion-advisors"])
        return ctx.commands["fusion-advisors"]

    def test_each_fitting_question_is_asked_with_the_picker(self):
        command = self.register(picks=["1", "3", "1", "2", "1"])     # Neon high, Carbon medium, Switch on
        text = command("", session_id=HSID, platform="cli")
        self.assertTrue(text.startswith("Fusion advisors are on:"), text)
        self.assertIn("Gemini 4 Neon (high)", text)
        self.assertIn("Gemini 4 Carbon (medium)", text)
        question, choices = self.asked[0]
        self.assertTrue(question.startswith("Advisor 1: which model?"))
        self.assertIn("not available", question)                     # the note rides on the question
        self.assertEqual(choices, [{"value": "1", "label": "Gemini 4 Neon"},
                                   {"value": "2", "label": "Gemini 4 Carbon"},
                                   {"value": "3", "label": "GPT-6.2 Astra"},
                                   {"value": "4", "label": "Claude Opus 5.5"}])
        self.assertTrue(self.asked[1][0].startswith("Advisor 1: how hard should Gemini 4 Neon think?"))
        self.assertEqual(len(self.asked), 5)
        self.assertEqual(advisors.load_state(HSID)["host"], "hermes")
        self.assertFalse(menu.has_ask(HSID))

    def test_no_pick_means_numbers_and_a_typed_number_still_answers(self):
        command = self.register(picks=[])                             # closed, timed out, or cannot ask
        text = command("", session_id=HSID)
        self.assertTrue(text.startswith("Advisor 1: which model?\n1  Gemini 4 Neon"), text)
        self.assertIn("Reply with one number.", text)
        self.assertTrue(menu.has_ask(HSID))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            advisors.run_hermes_hook(json.dumps({"event": "pre_llm_call", "session_id": HSID,
                                                 "user_message": "2", "conversation_history": []}))
        self.assertIn("how hard should Gemini 4 Carbon think?", json.loads(out.getvalue())["block"])

    def test_an_older_hermes_without_ask_choice_gets_numbers(self):
        command = self.register(has_ask=False)
        text = command("", session_id=HSID)
        self.assertTrue(text.startswith("Advisor 1: which model?"))
        self.assertEqual(self.runner_calls, ["command"])

    def test_more_than_four_choices_are_never_put_in_the_picker(self):
        self.catalog = FIVE
        command = self.register(picks=["1"])
        text = command("", session_id=HSID)
        self.assertEqual(self.asked, [])
        self.assertEqual(len(numbered(text)), 5)

    def test_a_picker_that_fails_falls_back_to_numbers(self):
        command = self.register(raise_error=True)
        self.assertTrue(command("", session_id=HSID).startswith("Advisor 1: which model?"))
        self.assertTrue(menu.has_ask(HSID))

    def test_old_words_never_open_the_picker(self):
        command = self.register(picks=[])
        command("", session_id=HSID)                                  # leaves a question open
        self.asked.clear()
        text = command("status", session_id=HSID)
        self.assertIn("OFF for this session", text)
        self.assertEqual(self.asked, [])

    def test_singular_command_is_the_same_handler(self):
        ctx = Ctx()
        self.mod.register(ctx)
        self.assertIs(ctx.commands["fusion-advisor"], ctx.commands["fusion-advisors"])


# --------------------------------------------------------------------------- #
# Hermes' real ask_choice, when its source is on this machine
# --------------------------------------------------------------------------- #
HERMES_CHOICES = Path(os.environ.get("HERMES_AGENT_DIR", str(Path.home() / ".hermes" / "hermes-agent"))) \
    / "hermes_cli" / "plugin_choices.py"


@unittest.skipUnless(HERMES_CHOICES.is_file(), "Hermes source not on this machine")
class TestRealHermesAskChoice(PickerCase):
    """Hermes' own `ask_choice` (hermes_cli/plugin_choices.py, standalone
    stdlib module) with an asker that taps a label, as its surfaces do."""

    def setUp(self):
        super().setUp()
        spec = importlib.util.spec_from_file_location("hermes_plugin_choices_probe", HERMES_CHOICES)
        self.pc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.pc)
        self.mod = load_plugin()

        def in_process(payload, wait):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                advisors.run_hermes_hook(json.dumps(payload, default=str))
            return json.loads(out.getvalue())
        p = mock.patch.object(self.mod, "_run_runner", side_effect=in_process)
        p.start()
        self.addCleanup(p.stop)

        class RealCtx(Ctx):
            ask_choice = staticmethod(self.pc.ask_choice)
        self.ctx = RealCtx()
        self.mod.register(self.ctx)

    def test_a_tapped_label_comes_back_as_its_number(self):
        shown = []

        def tap_second(question, labels):
            shown.append(labels)
            return labels[1]                      # the surface returns the label it showed
        self.switch_on(HSID, "hermes", "my-hermes-pair")
        with self.pc.bind_asker(tap_second):
            text = self.ctx.commands["fusion-advisors"]("", session_id=HSID)
        self.assertEqual(shown[0], ["Switch off", "Ask now", "Change advisors"])
        # 2 = Ask now: a check-in with the fake advisors, then no question is left
        self.assertIn("FUSION ADVISORS", text)
        self.assertFalse(menu.has_ask(HSID))

    def test_nothing_bound_to_ask_means_numbers(self):
        self.switch_on(HSID, "hermes", "my-hermes-pair")
        text = self.ctx.commands["fusion-advisors"]("", session_id=HSID)
        self.assertEqual(numbered(text), ["Switch off", "Ask now", "Change advisors"])
        self.assertTrue(menu.has_ask(HSID))


if __name__ == "__main__":
    unittest.main()

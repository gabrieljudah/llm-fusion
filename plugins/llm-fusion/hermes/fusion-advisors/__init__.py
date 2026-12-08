"""Fusion advisors for Hermes (LLM Fusion 1.7).

Hermes is the worker: it does all the writing and acting. Advisor models (Gemini
through the member's own Antigravity CLI, GPT Astra through Codex, Claude through
Claude Code) read a packet of its progress and send short notes:
  - at the start of each user message  (hook: pre_llm_call, notes join the message)
  - after every third step              (hook: transform_tool_result, notes join
                                         that tool result)
The rhythm is kept by this code, not by the model remembering.

One command per chat: /fusion-advisors (or /fusion-advisor). Typed alone it
asks, one multiple-choice question at a time: which model for advisor 1, how
hard it should think (only the levels that model offers), advisor 2 the same
way, then "1 Switch on · 2 Add advisor 3".
  - A question with 2 to 4 choices goes to Hermes' own picker
    (`ctx.ask_choice`: buttons on Telegram, Discord and Slack, the picker in the
    CLI, TUI and Desktop, a numbered list elsewhere), when this Hermes has it.
  - Otherwise (more choices, an older Hermes, nothing can ask here, the member
    closes the picker) the question is shown as numbered text and the member
    answers with a number in their next message. A message that is not an
    answer goes to the main agent untouched.
The old words still work: /fusion-advisors on <council> | off | status | ask-now.

Everything real runs in the llm-fusion runner as a SEPARATE process
(`python3 -m council_runner.advisors hermes-hook`), so the advisors' own env
guard and event loop never touch Hermes. While advisors are off, the hooks
return at once and start nothing.

Time: Hermes stops waiting for a plugin hook after `plugins.hook_callback_timeout`
seconds (30 by default). A check-in usually takes 30 s to 2 min, so the installer
sets that to 300. If a check-in still runs past it, its notes are not lost: they
arrive with the next tool result or message, marked as late.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
_CMD_WORDS = ("fusion-advisor", "fusion advisor")      # covers the plural too


def _home_override():
    """advisors-home.txt beside this plugin, if present: a separate place for this
    Hermes profile's advisor state and check-ins (default ~/.llm-council)."""
    f = HERE / "advisors-home.txt"
    try:
        text = f.read_text(encoding="utf-8").strip() if f.exists() else ""
    except OSError:
        text = ""
    return text or None


def _home() -> Path:
    base = os.environ.get("FUSION_ADVISORS_HOME") or _home_override()
    return Path(base).expanduser() if base else Path.home() / ".llm-council"


def _sessions() -> Path:
    return _home() / "advisors" / "sessions"


def _runner_root():
    """Where the llm-fusion runner lives: $FUSION_PLUGIN_ROOT, the path the
    installer wrote into runner-root.txt, or ~/llm-fusion."""
    cands = [os.environ.get("FUSION_PLUGIN_ROOT")]
    f = HERE / "runner-root.txt"
    if f.exists():
        cands.append(f.read_text(encoding="utf-8").strip())
    cands.append(str(Path.home() / "llm-fusion"))
    for c in cands:
        if c and (Path(c) / "council_runner").is_dir():
            return c
    return None


def _is_on(session_id: str) -> bool:
    return bool(session_id) and (_sessions() / f"{session_id}.json").exists()


def _has_question(session_id: str) -> bool:
    """A /fusion-advisors question is open: the next message may be its answer."""
    return bool(session_id) and (_sessions() / f"{session_id}.ask.json").exists()


def _wait_budget() -> float:
    """How long Hermes lets this hook run, minus a margin."""
    try:
        from hermes_cli.plugins import _resolve_hook_callback_timeout  # type: ignore
        t = float(_resolve_hook_callback_timeout())
    except Exception:
        t = 30.0
    if t <= 0:                       # 0 = no limit in Hermes
        t = 330.0
    return max(t - 4.0, 5.0)


def _python() -> str:
    exe = sys.executable or ""
    return exe if exe and "python" in Path(exe).name.lower() else "python3"


def _run_runner(payload: dict, wait: float):
    """Start the runner, wait up to `wait` seconds. Returns its JSON answer, or
    None if it is still running (it then finishes on its own and posts to the
    inbox, which the next hook call reads)."""
    root = _runner_root()
    if not root:
        return None
    env = dict(os.environ)
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.pop("FUSION_ADVISOR_CHILD", None)
    if not env.get("FUSION_ADVISORS_HOME") and _home_override():
        env["FUSION_ADVISORS_HOME"] = str(_home_override())
    try:
        proc = subprocess.Popen([_python(), "-m", "council_runner.advisors", "hermes-hook"],
                                cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception:
        return None
    try:
        proc.stdin.write(json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"))
        proc.stdin.close()
    except Exception:
        pass
    try:
        proc.wait(timeout=wait)
    except subprocess.TimeoutExpired:
        threading.Thread(target=proc.wait, daemon=True).start()   # reap it later
        return None
    try:
        return json.loads((proc.stdout.read() or b"{}").decode("utf-8", "replace") or "{}")
    except Exception:
        return {}


def _take_inbox(session_id: str) -> list:
    f = _sessions() / f"{session_id}.inbox"
    try:
        items = json.loads(f.read_text(encoding="utf-8"))
        f.unlink()
    except Exception:
        return []
    return items if isinstance(items, list) else []


def _inbox_text(session_id: str, *, since: float) -> str:
    """Notes waiting for this session. Notes from a check-in that started before
    this hook call are marked late (Hermes stopped waiting for them earlier)."""
    parts = []
    for item in _take_inbox(session_id):
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        if float(item.get("started") or 0) < since - 1:
            trig = str(item.get("trigger") or "")
            about = "the start of an earlier message" if trig == "message" else f"the work up to {trig}"
            text = (f"(These notes arrived late: they were written about {about}. "
                    "Use what still applies.)\n" + text)
        parts.append(text)
    return "\n\n".join(parts)


def _trim_history(history, keep: int = 60, cap: int = 6000):
    out = []
    for msg in list(history or [])[-keep:]:
        if not isinstance(msg, dict) or msg.get("role") not in {"user", "assistant", "tool"}:
            continue
        m = {k: msg.get(k) for k in ("role", "content", "tool_calls", "tool_call_id", "name") if k in msg}
        if isinstance(m.get("content"), str) and len(m["content"]) > cap:
            m["content"] = m["content"][: cap // 2] + "\n[...]\n" + m["content"][-cap // 2:]
        out.append(m)
    return out


# --------------------------------------------------------------------------- #
# Hooks
# --------------------------------------------------------------------------- #
def on_pre_llm_call(session_id: str = "", user_message: str = "", conversation_history=None,
                    model: str = "", **kwargs):
    msg = str(user_message or "")
    typed = len(msg) < 200 and msg.strip().lower().lstrip("/$").startswith(_CMD_WORDS)
    if not (typed or _is_on(session_id) or _has_question(session_id)):
        return None
    since = time.time()
    out = _run_runner({"event": "pre_llm_call", "session_id": session_id, "user_message": msg,
                       "conversation_history": _trim_history(conversation_history), "model": model},
                      _wait_budget()) or {}
    if out.get("block"):
        return {"action": "block", "message": out["block"]}
    text = _inbox_text(session_id, since=since)
    return {"context": text} if text else None


def on_transform_tool_result(tool_name: str = "", args=None, result=None, session_id: str = "",
                             tool_call_id: str = "", api_request_id: str = "", **kwargs):
    if not _is_on(session_id):
        return None
    since = time.time()
    out = _run_runner({"event": "tool", "session_id": session_id, "tool_name": tool_name,
                       "args": args, "result": result if isinstance(result, str) else str(result),
                       "tool_call_id": tool_call_id, "api_request_id": api_request_id},
                      _wait_budget())
    del out
    text = _inbox_text(session_id, since=since)
    if not text:
        return None
    base = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
    return f"{base}\n\n{text}"


_STILL_WORKING = ("Fusion advisors: still reading your apps or checking the advisors. "
                  "Type /fusion-advisors again in a minute.")
_NO_ANSWER = "Fusion advisors: no answer from the runner. Is ~/llm-fusion there?"
_MAX_PICKS = 16          # more than the longest run of questions (four advisors)
_ask_choice = None       # ctx.ask_choice, when this Hermes has it (set in register)


def _picker_text(question: dict) -> str:
    lines = [str(question.get("question") or "Fusion advisors")]
    lines += [str(n) for n in question.get("notes") or [] if str(n).strip()]
    return "\n".join(lines)


def _pick_loop(session_id: str, text: str, question) -> str:
    """Ask each open question with Hermes' own picker while it fits (2 to 4
    choices). Return the text to show: the result, or the open question as
    numbered text when the picker cannot take it. A question left open that way
    is answered by a number in the member's next message (pre_llm_call)."""
    for _ in range(_MAX_PICKS):
        if not (_ask_choice and isinstance(question, dict) and question.get("picker_fits")):
            return text
        choices = [{"value": str(o["number"]), "label": str(o["label"])}
                   for o in question.get("options") or [] if isinstance(o, dict)]
        try:
            picked = _ask_choice(_picker_text(question), choices)
        except Exception:
            picked = None
        if picked is None:      # nothing can ask here, closed, timed out, or typed another thing
            return text
        out = _run_runner({"event": "answer", "session_id": session_id, "answer": str(picked)}, 330.0)
        if out is None:
            return _STILL_WORKING
        text = str(out.get("text") or _NO_ANSWER)
        question = out.get("question")
    return text


def _command(raw_args: str = "", session_id: str = "", **kwargs) -> str:
    out = _run_runner({"event": "command", "session_id": session_id, "args": raw_args or ""}, 200.0)
    if out is None:
        return _STILL_WORKING
    return _pick_loop(session_id, str(out.get("text") or _NO_ANSWER), out.get("question"))


def register(ctx):
    global _ask_choice
    # ctx.ask_choice: Hermes' own picker for a plugin slash command (sync
    # handlers only; returns the picked value, or None when nothing can ask).
    # An older Hermes has no such method: then every question is numbered text.
    _ask_choice = getattr(ctx, "ask_choice", None)
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
    ctx.register_hook("transform_tool_result", on_transform_tool_result)
    for name in ("fusion-advisors", "fusion-advisor"):       # singular works too
        ctx.register_command(name, handler=_command,
                             description="Fusion advisors: type it alone, then pick who advises")

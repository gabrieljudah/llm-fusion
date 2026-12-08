"""Fusion advisors — the worker-session side of consult mode.

    python3 -m council_runner.advisors on <council>   # ping routes, switch on
    python3 -m council_runner.advisors off
    python3 -m council_runner.advisors status
    python3 -m council_runner.advisors ask-now        # one check-in right now
    python3 -m council_runner.advisors hook           # called by hooks/hooks.json (Claude Code)
    python3 -m council_runner.advisors agy-hook       # called by antigravity/…/hooks.json

The worker is the live session: a Claude Code session, or an Antigravity (agy)
session when a Gemini model leads. Advisors are switched on PER SESSION: a
small state file keyed by the session id (Antigravity: the conversation id).
With no state file for a session the hook does nothing and costs nothing.

Inside Antigravity there is no Bash call to switch advisors on: its hook sees
the user's own typed line (`/fusion-advisors on neon-lead`) and does the
switching itself, then hands the answer to the worker as a system message.

Rhythm (the council's `fanout`), same as Hermes MoA:
    user_turn  -> ask at the start of each user message
    every_n:N  -> also ask after every Nth worker step in that message
    manual     -> only on ask-now
A "worker step" is one batch of tool calls (Claude Code: one PostToolBatch
hook event. Antigravity: PreInvocation number N comes after N such batches).
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .consult import (
    ANY_MODEL,
    CHILD_ENV,
    MAX_CONTEXT_CHARS,
    WORKER_HOST_NAMES,
    Council,
    failure_lines,
    format_notes,
    get_council,
    load_advisor_prompt,
    load_all_councils,
    ping_routes,
    print_ping,
    run_consult,
    same_model,
)
from .orchestrator import CouncilError, get_login_path

PKG_ROOT = Path(__file__).resolve().parent.parent
_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{6,80}$")
PREVIEW_CHARS = 4000          # per tool result: start and end, like Hermes
MAX_PACKET_CHARS = 60000
_STALE_DAYS = 7
# A check-in run BY A HOOK must end before the hook's own timeout (330 s in both
# hooks.json files), or the app kills the hook and the worker gets nothing.
HOOK_BUDGET_SEC = 290

# The app's own question picker, used for a /fusion-advisors question when it
# fits: Claude Code's AskUserQuestion tool ("Must have 2-4 options", read from
# Claude Code 2.1.337) and Hermes' clarify picker behind `ctx.ask_choice`
# (tools/clarify_tool.py: MAX_CHOICES = 4). Both add their own "Other" row.
# A question with more choices is shown as numbered text instead.
PICKER_MIN, PICKER_MAX = 2, 4
PICKER_HEADER = "Advisors"           # AskUserQuestion's chip: a very short label
# The one command line Claude Code's skill runs for the questions (its
# allowed-tools pre-approves exactly this script).
CLAUDE_MENU_SCRIPT = "advisors_menu.py"


# --------------------------------------------------------------------------- #
# Places
# --------------------------------------------------------------------------- #
def home() -> Path:
    """~/.llm-council (or $FUSION_ADVISORS_HOME for tests). Deliberately NOT
    ${CLAUDE_PLUGIN_DATA}: the hook and the skill's Bash call must agree on one
    place, and that variable differs between them."""
    base = os.environ.get("FUSION_ADVISORS_HOME")
    return Path(base).expanduser() if base else Path.home() / ".llm-council"


def sessions_dir() -> Path:
    return home() / "advisors" / "sessions"


def runs_dir() -> Path:
    return home() / "council-runs"


def _state_file(session_id: str) -> Path:
    if not _SESSION_RE.match(session_id or ""):
        raise CouncilError(f"bad session id {session_id!r}")
    return sessions_dir() / f"{session_id}.json"


def load_state(session_id: str) -> Optional[dict]:
    try:
        f = _state_file(session_id)
    except CouncilError:
        return None
    if not f.exists():
        return None
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_state(state: dict) -> None:
    f = _state_file(state["session_id"])
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(f)


def _prune_stale() -> None:
    cutoff = time.time() - _STALE_DAYS * 86400
    d = sessions_dir()
    if not d.is_dir():
        return
    for pattern in ("*.json", "*.events.jsonl", "*.inbox", "*.busy"):
        for f in d.glob(pattern):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- #
# Packet builder (reads the Claude Code transcript)
# --------------------------------------------------------------------------- #
_REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
_NOT_A_REQUEST = ("<local-command", "<command-name>", "<command-message>",
                  "[Request interrupted", "<task-notification", "<bash-",
                  "This session is being continued from a previous conversation")


# Best-effort scrub before a packet leaves this machine for the advisors' CLIs.
# It catches the common shapes (NAME_TOKEN=value, sk-…, bearer tokens, private
# key blocks). It is a seat belt, not a guarantee.
_SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
     "[private key removed]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*", re.DOTALL), "[private key removed]"),
    (re.compile(r"(?i)\b([A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY)[A-Z0-9_]*)"
                r"([\"']?\s*[=:]\s*)[\"']?[^\s\"',}]{6,}[\"']?"),
     r"\1\2[removed]"),
    (re.compile(r"\b(sk|pk|rk)-[A-Za-z0-9_\-]{16,}"), "[key removed]"),
    (re.compile(r"\b(ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}"), "[key removed]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"), "[key removed]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), "[key removed]"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]{20,}"), r"\1 [removed]"),
]


def redact_secrets(text: str) -> str:
    for pat, repl in _SECRET_PATTERNS:
        text = pat.sub(repl, text)
    return text


def preview(text: str, limit: int = PREVIEW_CHARS) -> str:
    """Cut-down preview: the start and the end, with the cut size in between."""
    text = redact_secrets((text or "").strip())    # scrub first: a cut can hide a secret's end
    if len(text) <= limit:
        return text
    half = limit // 2
    return (text[:half].rstrip()
            + f"\n[... {len(text) - 2 * half} characters cut ...]\n"
            + text[-half:].lstrip())


def _blocks_text(content) -> str:
    """Text of a message `content` (string, or list of blocks)."""
    if isinstance(content, str):
        return content
    out = []
    for b in content or []:
        if isinstance(b, dict):
            if b.get("type") == "text":
                out.append(str(b.get("text") or ""))
            elif b.get("type") == "image":
                out.append("[image]")
        elif isinstance(b, str):
            out.append(b)
    return "\n".join(out)


def _clean_user_text(text: str) -> str:
    return _REMINDER_RE.sub("", text or "").strip()


def _one_line(value, limit: int = 300) -> str:
    try:
        s = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    except Exception:
        s = str(value)
    s = " ".join(redact_secrets(s).split())
    return s if len(s) <= limit else s[: limit - 12].rstrip() + f" …[+{len(s) - limit + 12}]"


def read_transcript(path) -> list:
    """Flatten a Claude Code transcript (.jsonl) into ordered events:
    {kind: request|say|action|result, text, step, tool, id, model}.
    Subagent rows, meta rows and thinking are skipped."""
    events: list = []
    if not path:
        return events
    p = Path(path)
    if not p.exists():
        return events
    step, last_msg_id = 0, None
    tool_names: dict = {}
    with p.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                e = json.loads(line)
            except Exception:
                continue
            kind = e.get("type")
            if kind not in ("user", "assistant") or e.get("isSidechain") or e.get("isMeta") \
                    or e.get("isCompactSummary") or e.get("isVisibleInTranscriptOnly"):
                continue
            msg = e.get("message") or {}
            content = msg.get("content")
            if kind == "assistant":
                mid = msg.get("id") or e.get("uuid")
                if mid != last_msg_id:
                    step, last_msg_id = step + 1, mid
                for b in content if isinstance(content, list) else []:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "text" and str(b.get("text") or "").strip():
                        events.append({"kind": "say", "text": b["text"].strip(), "step": step,
                                       "model": msg.get("model")})
                    elif b.get("type") == "tool_use":
                        tool_names[b.get("id")] = b.get("name")
                        events.append({"kind": "action", "step": step, "tool": b.get("name"),
                                       "id": b.get("id"), "model": msg.get("model"),
                                       "text": f"{b.get('name')} {_one_line(b.get('input'))}"})
                continue
            # user rows: either tool results, or something the user typed
            results = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"] \
                if isinstance(content, list) else []
            if results:
                for b in results:
                    tid = b.get("tool_use_id")
                    events.append({"kind": "result", "step": step, "id": tid,
                                   "tool": tool_names.get(tid) or "tool",
                                   "text": _blocks_text(b.get("content"))})
                continue
            text = _clean_user_text(_blocks_text(content))
            if not text or text.startswith(_NOT_A_REQUEST) or e.get("rowSource") == "harness":
                continue
            events.append({"kind": "request", "text": text, "step": step})
            step, last_msg_id = 0, None      # steps are counted per user message
    return events


def worker_model(events: list) -> Optional[str]:
    for ev in reversed(events):
        if ev.get("model") and not str(ev["model"]).startswith("<"):
            return ev["model"]
    return None


# --------------------------------------------------------------------------- #
# The same events, read from an Antigravity (agy) session record
# --------------------------------------------------------------------------- #
# What the user types for advisors, in every app: `/fusion-advisors` alone
# (the questions), the singular `/fusion-advisor`, the old verbs
# (`on <council> | off | status | ask-now`), or plain pick words
# (`/fusion-advisors Astra xhigh and Neon high`). A leading `/` or `$` and a
# plugin prefix (`/llm-fusion:fusion-advisors`) are fine. Words must be split
# by spaces: "offline" is not "off" + "line".
_CMD_HEAD_RE = re.compile(r"^\s*[/$]?(?:[\w.-]+:)?fusion[- ]advisors?(?![\w-])(?P<rest>[^\n]*)$",
                          re.IGNORECASE)
_VERB_RE = re.compile(r"^(on|off|status|ask-now)(?:[ \t]+([A-Za-z0-9][\w-]*))?$", re.IGNORECASE)


def parse_command(text) -> Optional[tuple]:
    """-> (verb, arg) or None when the line is not for the advisors.
    verb: "" (bare: ask the questions), on/off/status/ask-now, or "words"."""
    m = _CMD_HEAD_RE.match(str(text or "").strip())
    if not m:
        return None
    rest = m.group("rest").strip().lstrip(":").strip()
    if not rest:
        return ("", None)
    v = _VERB_RE.match(rest)
    if v:
        return (v.group(1).lower(), v.group(2))
    slash = str(text or "").strip()[:1] in "/$"
    if re.match(r"^(on|off|status|ask-now)\b", rest, re.IGNORECASE):
        return ("unknown", rest) if slash else None     # an old verb with extra words: never guessed
    from .menu import looks_like_words
    if looks_like_words(rest):
        return ("words", rest)
    if slash:
        return ("unknown", rest)            # clearly typed as the command: answer, never pass on
    return None


def is_command(text) -> bool:
    return parse_command(text) is not None
_AGY_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_AGY_STAMP_RE = re.compile(r"^(?:Created At|Completed At): \S+[ \t]*\n?", re.MULTILINE)


def read_agy_transcript(path) -> list:
    """Flatten an Antigravity transcript (transcript_full.jsonl) into the same
    events read_transcript gives. Rows there: USER_INPUT (the request, wrapped
    in <USER_REQUEST>), PLANNER_RESPONSE (what the worker said + its tool
    calls), then one row per tool result. SYSTEM_MESSAGE rows are skipped: they
    hold harness reminders and the advisors' own earlier notes. A turn that only
    switched advisors (`/fusion-advisors …`) is skipped whole."""
    events: list = []
    if not path:
        return events
    p = Path(path)
    if not p.exists():
        return events
    step, skipping, pending = 0, True, []
    with p.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                e = json.loads(line)
            except Exception:
                continue
            if not isinstance(e, dict):
                continue
            typ = e.get("type")
            content = e.get("content")
            content = content if isinstance(content, str) else ""
            if typ == "USER_INPUT":
                m = _AGY_REQ_RE.search(content)
                text = (m.group(1) if m else content).strip()
                step, pending = 0, []
                skipping = (not text) or is_command(text)
                if not skipping:
                    events.append({"kind": "request", "text": text, "step": 0})
                continue
            if skipping or typ == "SYSTEM_MESSAGE":
                continue
            if typ == "PLANNER_RESPONSE":
                step += 1
                if content.strip():
                    events.append({"kind": "say", "text": content.strip(), "step": step,
                                   "model": e.get("model")})
                for i, call in enumerate(e.get("tool_calls") or []):
                    if not isinstance(call, dict):
                        continue
                    name = str(call.get("name") or "tool")
                    tid = f"agy-{e.get('step_index')}-{i}"
                    pending.append((tid, name))
                    events.append({"kind": "action", "step": step, "tool": name, "id": tid,
                                   "model": e.get("model"),
                                   "text": f"{name} {_one_line(call.get('args'))}"})
                continue
            if e.get("source") != "MODEL" or not pending:
                continue                    # not a tool result of the worker
            tid, name = pending.pop(0)
            events.append({"kind": "result", "step": step, "id": tid, "tool": name,
                           "text": _AGY_STAMP_RE.sub("", content).strip()})
    return events


# --------------------------------------------------------------------------- #
# Codex and Hermes: the hooks themselves log the session's events
# --------------------------------------------------------------------------- #
# Codex says its transcript format "is not a stable interface for hooks", and a
# Hermes plugin is handed the conversation directly. So for those two apps the
# hook writes the events it sees (the request, each action, each result) to a
# small log beside the session's state file, and the packet is built from it.
def _events_file(session_id: str) -> Path:
    return _state_file(session_id).with_suffix(".events.jsonl")


def append_events(session_id: str, events: list) -> None:
    f = _events_file(session_id)
    f.parent.mkdir(parents=True, exist_ok=True)
    with f.open("a", encoding="utf-8") as fh:
        for ev in events:
            fh.write(json.dumps(ev, ensure_ascii=False) + "\n")


def replace_events(session_id: str, events: list) -> None:
    f = _events_file(session_id)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(ev, ensure_ascii=False) + "\n" for ev in events), encoding="utf-8")
    tmp.replace(f)


def read_logged_events(session_id: str, keep: int = 400) -> list:
    try:
        lines = _events_file(session_id).read_text(encoding="utf-8").splitlines()
    except (OSError, CouncilError):
        return []
    out = []
    for line in lines[-keep:]:
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if isinstance(ev, dict) and ev.get("kind") in ("request", "say", "action", "result"):
            out.append(ev)
    return out


def read_events(state: dict) -> list:
    """The session's events, read the right way for the app it runs in."""
    if state.get("host") == "antigravity":
        return read_agy_transcript(state.get("transcript_path"))
    if state.get("host") in ("codex", "hermes"):
        return read_logged_events(state["session_id"])
    return read_transcript(state.get("transcript_path"))


def _earlier_turns(turns: list, budget: int = 10000, keep: int = 4) -> str:
    lines = []
    for request, body in turns[-keep:]:
        lines.append("- The user asked: " + preview(request, 1200))
        says = [ev["text"] for ev in body if ev["kind"] == "say"]
        actions = sum(1 for ev in body if ev["kind"] == "action")
        if says:
            lines.append(f"  The worker ({actions} tool calls) ended with: " + preview(says[-1], 1500))
    text = "\n".join(lines)
    return text if len(text) <= budget else text[-budget:]


def build_packet(events: list, *, prompt: Optional[str] = None, tool_calls: Optional[list] = None,
                 cwd: Optional[str] = None, max_chars: int = MAX_PACKET_CHARS) -> str:
    """The packet every advisor reads, built the way Hermes MoA does it: the
    user's request, then each worker action as one text line and each tool
    result as a cut-down preview (about 4,000 characters, start and end).

    `prompt` is a message the user has JUST sent (UserPromptSubmit): it is the
    request, and nothing has been done on it yet. `tool_calls` is the batch a
    PostToolBatch hook reports, used for results not yet in the transcript."""
    turns: list = []            # [(request_text, [events])]
    for ev in events:
        if ev["kind"] == "request":
            turns.append((ev["text"], []))
        elif turns:
            turns[-1][1].append(ev)
    new_prompt = _clean_user_text(prompt) if prompt else None
    if new_prompt and turns and turns[-1][0].strip() == new_prompt and not turns[-1][1]:
        turns.pop()             # the transcript already holds this same message
    if new_prompt:
        request, body, earlier = new_prompt, [], turns
    elif turns:
        request, body, earlier = turns[-1][0], list(turns[-1][1]), turns[:-1]
    else:
        request, body, earlier = "", [], []

    # results the hook knows about that the transcript does not show yet
    seen_results = {ev.get("id") for ev in body if ev["kind"] == "result"}
    seen_actions = {ev.get("id"): ev["step"] for ev in body if ev["kind"] == "action"}
    last_step = max([ev["step"] for ev in body] or [0])
    for call in tool_calls or []:
        if not isinstance(call, dict):
            continue
        tid, name = call.get("tool_use_id"), call.get("tool_name") or "tool"
        if tid not in seen_actions:
            body.append({"kind": "action", "step": last_step + 1, "tool": name, "id": tid,
                         "text": f"{name} {_one_line(call.get('tool_input'))}"})
        if tid not in seen_results:
            resp = call.get("tool_response")
            body.append({"kind": "result", "step": seen_actions.get(tid, last_step + 1),
                         "tool": name, "id": tid,
                         "text": resp if isinstance(resp, str)
                         else json.dumps(resp, ensure_ascii=False, indent=1) if resp is not None else ""})

    parts = ["## The user's request\n" + (preview(request, 8000) or "(no request text found)")]
    if cwd:
        parts.append(f"Working folder: {cwd}")
    if earlier:
        parts.append("## Earlier in this session (oldest first)\n" + _earlier_turns(earlier))

    lines = []
    for ev in body:
        tag = f"[step {ev['step']}]"
        if ev["kind"] == "say":
            lines.append(f"{tag} worker said: {preview(ev['text'], 2000)}")
        elif ev["kind"] == "action":
            lines.append(f"{tag} action: {ev['text']}")
        elif ev["kind"] == "result":
            lines.append(f"{tag} result ({ev['tool']}): {preview(ev['text']) or '(empty)'}")
    if not lines:
        parts.append("## What the worker has done so far on this request\n"
                     "Nothing yet. The worker is about to start. Advise on how to approach it.")
    else:
        used = sum(len(p) for p in parts) + 200
        room = max(max_chars - used, 4000)
        kept, total = [], 0
        for line in reversed(lines):            # keep the newest, cut the oldest
            if total + len(line) + 1 > room and kept:
                break
            kept.append(line)
            total += len(line) + 1
        kept.reverse()
        cut = len(lines) - len(kept)
        head = "## What the worker has done so far on this request (oldest first)\n"
        if cut:
            head += f"[... {cut} earlier lines cut to fit; the newest are kept ...]\n"
        parts.append(head + "\n".join(kept))
    return redact_secrets("\n\n".join(parts))[: max_chars + 4000]


# --------------------------------------------------------------------------- #
# One check-in for a session
# --------------------------------------------------------------------------- #
def all_councils() -> tuple:
    """The shipped councils plus the member's own (~/.llm-council/my-councils.yaml)."""
    return load_all_councils(PKG_ROOT / "councils.yaml")


def _load_council(name: str) -> tuple:
    councils, defaults = all_councils()
    return get_council(councils, name), defaults


def _model_note(state: dict, council: Council, events: list) -> Optional[str]:
    """Tell the worker (once per model) when the live session is not running
    the council's worker model. The worker must tell the user, never switch."""
    live = worker_model(events) or state.get("live_model")
    if not live or same_model(live, council.worker.model) or state.get("model_flagged") == live:
        return None
    state["model_flagged"] = live
    how = {"antigravity": "they can change the model in Antigravity",
           "codex": "they can switch with /model in Codex",
           "hermes": "they can switch with /model in Hermes"}.get(
        state.get("host"), "they can switch with /model")
    return (f"Note: the {council.name} council is meant to have {council.worker.model} as the worker, "
            f"but this session is running {live}. Tell the user once, in plain words, that {how}. "
            "Do not switch the model yourself.")


def check_in(state: dict, *, trigger: str, prompt: Optional[str] = None,
             tool_calls: Optional[list] = None, quiet: bool = True,
             budget_sec: Optional[int] = None):
    """Run one consult for this session and record it. Returns (outcome, text).
    Hooks pass `budget_sec` so the check-in always ends before they are killed."""
    council, defaults = _load_council(state["council"])
    events = read_events(state)
    packet = build_packet(events, prompt=prompt, tool_calls=tool_calls, cwd=state.get("cwd"))
    n = int(state.get("checkins", 0)) + 1
    label = f"{state['session_id'][:8]}-{n:03d}-{trigger}"
    outcome = asyncio.run(run_consult(
        council, packet,
        prompt_template=load_advisor_prompt(PKG_ROOT),
        runs_base=runs_dir(), login_path=get_login_path(),
        timeout=int(defaults.get("advisor_timeout_sec", 240)),
        retries=int(defaults.get("retries", 1)),
        label=label, quiet=quiet, budget_sec=budget_sec,
        extra_meta={"session_id": state["session_id"], "trigger": trigger,
                    "checkin": n, "step": state.get("step", 0),
                    "host": state.get("host", "claude"),
                    "worker_model_live": worker_model(events) or state.get("live_model")}))
    extra = []
    note = _model_note(state, council, events)
    if note:
        extra.append(note)
    text = format_notes(outcome, max_chars=MAX_CONTEXT_CHARS, extra_lines=extra)
    (outcome.paths.root / "notes.md").write_text(text, encoding="utf-8")
    # A check-in takes a while; another hook call may have saved the state
    # meanwhile (step count, events). Keep its fields, add only this check-in's.
    fresh = load_state(state["session_id"])
    if fresh and fresh.get("council") == state.get("council"):
        for key, val in fresh.items():
            if key not in ("checkins", "last_checkin", "history", "model_flagged"):
                state[key] = val
    elif fresh is None and state.get("host") in ("codex", "hermes"):
        return outcome, text                # switched off while the advisors were thinking
    state["checkins"] = n
    state["last_checkin"] = {"at": _now(), "trigger": trigger, "run": str(outcome.paths.root),
                             "arrived": outcome.arrived, "asked": outcome.asked,
                             "wall_s": outcome.wall_s}
    state.setdefault("history", []).append(state["last_checkin"])
    state["history"] = state["history"][-200:]
    save_state(state)
    return outcome, text


# --------------------------------------------------------------------------- #
# The hook
# --------------------------------------------------------------------------- #
def _log_hook_error(message: str) -> None:
    try:
        f = home() / "advisors" / "hook-errors.log"
        f.parent.mkdir(parents=True, exist_ok=True)
        with f.open("a", encoding="utf-8") as fh:
            fh.write(f"{_now()} {message}\n")
    except Exception:
        pass


def hook_decide(state: dict, data: dict) -> Optional[str]:
    """Update the step count and say whether this event is a check-in.
    Returns the trigger name, or None for 'do nothing'."""
    council, _ = _load_council(state["council"])
    event = data.get("hook_event_name")
    if data.get("transcript_path"):
        state["transcript_path"] = data["transcript_path"]
    if data.get("cwd"):
        state["cwd"] = data["cwd"]
    if event == "UserPromptSubmit":
        state["step"] = 0
        state["turns"] = int(state.get("turns", 0)) + 1
        prompt = str(data.get("prompt") or "").strip()
        if not prompt or is_command(prompt):
            return None                     # switching advisors is not a job to advise on
        return None if council.fanout_kind == "manual" else "message"
    if event == "PostToolBatch":
        if _menu_only_batch(data.get("tool_calls")):
            return None                     # the member answering /fusion-advisors: not work
        state["step"] = int(state.get("step", 0)) + 1
        n = council.every_n
        if council.fanout_kind == "every_n" and n and state["step"] % n == 0:
            return f"step{state['step']}"
    return None


def run_hook(stdin_text: str) -> int:
    """Entry for both hooks. Prints hook JSON on a check-in, nothing otherwise.
    Never blocks or breaks the worker: every failure ends in exit 0."""
    if os.environ.get(CHILD_ENV):
        return 0
    try:
        data = json.loads(stdin_text or "{}")
    except Exception:
        return 0
    if not isinstance(data, dict) or data.get("agent_id"):
        return 0                            # a subagent's steps are not the worker's
    sid = str(data.get("session_id") or "")
    if data.get("hook_event_name") == "UserPromptSubmit" and _SESSION_RE.match(sid):
        prompt = str(data.get("prompt") or "").strip()
        try:
            answer = _menu_first(sid, "claude", prompt,
                                 cwd=data.get("cwd"), transcript_path=data.get("transcript_path"))
            handoff = _claude_picker_handoff(sid, prompt, answer) if answer is not None else None
        except Exception as e:
            _log_hook_error(f"UserPromptSubmit menu: {type(e).__name__}: {e}")
            answer = f"Fusion advisors: could not ask ({type(e).__name__}: {e})."
            handoff = None
        if handoff is not None:
            # Typed as the slash command and the question fits Claude Code's
            # own picker: let the line through so the skill asks it with
            # AskUserQuestion. The question is already open; this says which.
            print(json.dumps(handoff))
            return 0
        if answer is not None:
            # The hook did it. Block the line (it never reaches the model) and show the answer.
            print(json.dumps({"decision": "block", "reason": answer}))
            return 0
    state = load_state(sid)
    if not state or state.get("host", "claude") != "claude":
        return 0
    event = data.get("hook_event_name")
    try:
        trigger = hook_decide(state, data)
        save_state(state)
        if not trigger:
            return 0
        _load_env()
        outcome, text = check_in(
            state, trigger=trigger,
            prompt=data.get("prompt") if event == "UserPromptSubmit" else None,
            tool_calls=data.get("tool_calls") if event == "PostToolBatch" else None,
            budget_sec=HOOK_BUDGET_SEC)
    except Exception as e:
        _log_hook_error(f"{event}: {type(e).__name__}: {e}")
        print(json.dumps({"systemMessage":
                          f"Fusion advisors: check-in could not run ({type(e).__name__}: {e}). "
                          "The main agent carries on without advice."}))
        return 0
    seen = (f"Fusion advisors ({outcome.council.name}): check-in {state['checkins']} "
            f"[{trigger}], {outcome.arrived} of {outcome.asked} notes in {outcome.wall_s}s. "
            f"Saved: {outcome.paths.root}")
    fails = failure_lines(outcome)
    if fails:
        seen += "\n" + "\n".join(fails)
    print(json.dumps({
        "hookSpecificOutput": {"hookEventName": event, "additionalContext": text},
        "systemMessage": seen,
    }))
    return 0


# --------------------------------------------------------------------------- #
# The Antigravity hook (PreInvocation: runs before every model call)
# --------------------------------------------------------------------------- #
def _agy_inject(text: Optional[str], error: Optional[str] = None) -> dict:
    """Hook answer for Antigravity. `text` goes to the worker as a system
    message. `error` is shown to the USER only (it names the failed model, which
    the worker must not see)."""
    steps = []
    if text:
        steps.append({"systemMessage": {"systemMessage": text}})
    if error:
        steps.append({"errorMessage": {"userMessage": error}})
    return {"injectSteps": steps} if steps else {}


def agy_decide(state: dict, data: dict) -> Optional[str]:
    """Antigravity twin of hook_decide. `invocationNum` restarts at 0 with each
    user message and goes up by one after each batch of tool calls, so it IS the
    step count. Returns the trigger name, or None for 'do nothing'."""
    council, _ = _load_council(state["council"])
    n = int(data.get("invocationNum") or 0)
    if data.get("transcriptPath"):
        state["transcript_path"] = data["transcriptPath"]
    if data.get("cwd"):
        state["cwd"] = data["cwd"]
    model = str(data.get("modelName") or "").strip()
    if model and model != "auto":
        state["live_model"] = model
    state["step"] = n
    if n == 0:
        state["turns"] = int(state.get("turns", 0)) + 1
    last = str(data.get("lastUserInput") or "").strip()
    if not last or is_command(last):
        return None                         # switching advisors is not a job to advise on
    if n == 0:
        return None if council.fanout_kind == "manual" else "message"
    every = council.every_n
    if council.fanout_kind == "every_n" and every and n % every == 0:
        return f"step{n}"
    return None


def _capture(fn, **kwargs) -> str:
    """Run one of the cmd_* functions and return what it printed."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            fn(argparse.Namespace(**kwargs))
        except CouncilError as e:
            msg = str(e)
            if msg.startswith("no council named"):
                msg = "That saved setup was not found. Type /fusion-advisors to pick advisors."
            else:
                msg = re.sub(r"\bcouncils?\b", "setup", msg, flags=re.I)
                msg = re.sub(r"\bworker\b", "main agent", msg, flags=re.I)
            print(f"error: {msg}")
    return buf.getvalue().strip()


def _checkin_failure_note(state: dict, outcome, trigger: str) -> Optional[str]:
    fails = failure_lines(outcome)
    if not fails:
        return None
    return (f"Fusion advisors ({outcome.council.name}): check-in {state['checkins']} [{trigger}], "
            f"{outcome.arrived} of {outcome.asked} notes arrived.\n" + "\n".join(fails)
            + f"\nSaved: {outcome.paths.root}")


_AGY_RELAY = ("FUSION ADVISORS — the advisors hook has already handled the user's last line "
              "(`/fusion-advisors` or their answer to its question). Show the text below to the user "
              "EXACTLY as written, numbers and all: it is a multiple-choice question or the result. "
              "Add nothing, run no command, and do not switch anything yourself.\n\n")


def _agy_command(session_id: str, verb: str, council_name: Optional[str], data: dict) -> dict:
    """The user typed `/fusion-advisors …` inside Antigravity. Do it here,
    in the hook, and give the worker the answer to relay."""
    head = (f"FUSION ADVISORS — answer to `/fusion-advisors {verb}`.\n"
            "The advisors hook has already done this. Relay the answer below to the user in "
            "plain words. Run no command for it, and do not switch anything yourself.\n\n")
    if verb in ("", "words", "unknown"):
        return _agy_inject(_AGY_RELAY + typed_command(
            session_id, verb, council_name, host="antigravity",
            cwd=data.get("cwd"), transcript_path=data.get("transcriptPath")))
    if verb == "ask-now":
        state = load_state(session_id)
        if not state or state.get("host") != "antigravity":
            return _agy_inject(head + "Fusion advisors are OFF for this session. "
                               "Type /fusion-advisors on its own to pick advisors first.")
        if data.get("transcriptPath"):
            state["transcript_path"] = data["transcriptPath"]
        _load_env()
        outcome, text = check_in(state, trigger="asknow", budget_sec=HOOK_BUDGET_SEC)
        return _agy_inject(text, _checkin_failure_note(state, outcome, "asknow"))
    if verb == "on" and council_name:
        out = _capture(cmd_on, session_id=session_id, council=council_name, host="antigravity",
                       transcript_path=data.get("transcriptPath"), cwd=data.get("cwd"))
    elif verb == "off":
        out = _capture(cmd_off, session_id=session_id)
    else:
        out = _capture(cmd_status, session_id=session_id, host="antigravity")
        if verb == "on":
            out += "\n\nType /fusion-advisors on its own to pick your advisors."
    return _agy_inject(head + out)


def _agy_hook(data) -> dict:
    if not isinstance(data, dict) or data.get("hookEventName") != "PreInvocation":
        return {}
    session_id = str(data.get("conversationId") or "")
    if not _SESSION_RE.match(session_id):
        return {}
    n = int(data.get("invocationNum") or 0)
    last = str(data.get("lastUserInput") or "").strip()
    cmd = parse_command(last) if n == 0 else None
    if cmd:
        return _agy_command(session_id, cmd[0], cmd[1], data)
    if n == 0:
        from . import menu
        if menu.has_ask(session_id):
            reply = menu.handle_reply(session_id, "antigravity", last, cwd=data.get("cwd"),
                                      transcript_path=data.get("transcriptPath"))
            if reply is not None:
                return _agy_inject(_AGY_RELAY + reply)
    state = load_state(session_id)
    if not state or state.get("host") != "antigravity":
        return {}
    trigger = agy_decide(state, data)
    save_state(state)
    if not trigger:
        return {}
    _load_env()
    outcome, text = check_in(state, trigger=trigger, prompt=last if n == 0 else None,
                             budget_sec=HOOK_BUDGET_SEC)
    return _agy_inject(text, _checkin_failure_note(state, outcome, trigger))


def run_agy_hook(stdin_text: str) -> int:
    """Entry for the Antigravity hook. Antigravity wants a JSON object on
    stdout every time, so this ALWAYS prints one ({} = do nothing) and never
    lets anything else reach stdout. Every failure still ends in exit 0."""
    out: dict = {}
    if not os.environ.get(CHILD_ENV):
        real_stdout = sys.stdout
        try:
            data = json.loads(stdin_text or "{}")
        except Exception:
            data = None                     # not for us: stay silent
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                out = _agy_hook(data)
        except Exception as e:
            _log_hook_error(f"agy PreInvocation: {type(e).__name__}: {e}")
            out = _agy_inject(None, f"Fusion advisors: check-in could not run "
                                    f"({type(e).__name__}: {e}). The main agent carries on without advice.")
        finally:
            sys.stdout = real_stdout
    print(json.dumps(out))
    return 0


# --------------------------------------------------------------------------- #
# Codex and Hermes: switching by a typed line, and their hooks
# --------------------------------------------------------------------------- #
def typed_command(session_id: str, verb: str, council_name: Optional[str], *, host: str,
                  cwd: Optional[str] = None, transcript_path: Optional[str] = None) -> str:
    """Do `fusion-advisors <verb>` for a session; return the answer for the
    USER (it may name models: the user is not the blind worker). The bare
    command (verb "") asks the questions; "words" is a plain-word pick."""
    verb = (verb or "").lower()
    if verb == "unknown":
        from .menu import cmd_word
        return (f"Fusion advisors: I did not catch \"{council_name}\". Type {cmd_word(host)} on its "
                "own: it asks who should advise, and you answer with a number.")
    if verb in ("", "words"):
        from . import menu
        return menu.open_menu(session_id, host, words=(council_name or "") if verb == "words" else "",
                              cwd=cwd, transcript_path=transcript_path)
    if verb == "on" and council_name:
        return _capture(cmd_on, session_id=session_id, council=council_name, host=host,
                        transcript_path=None, cwd=cwd)
    if verb == "off":
        return _capture(cmd_off, session_id=session_id)
    if verb == "ask-now":
        state = load_state(session_id)
        if not state or state.get("host") != host:
            from .menu import cmd_word
            return (f"Fusion advisors are off in this chat. Type {cmd_word(host)} to pick advisors first.")
        _load_env()
        outcome, text = check_in(state, trigger="asknow", budget_sec=HOOK_BUDGET_SEC)
        fails = failure_lines(outcome)
        return text + ("\n\n" + "\n".join(fails) if fails else "")
    out = _capture(cmd_status, session_id=session_id, host=host)
    if verb == "on":
        from .menu import cmd_word
        out += f"\n\nTo pick advisors step by step, type {cmd_word(host)} on its own."
    return out


def _menu_first(session_id: str, host: str, text: str, *, cwd=None, transcript_path=None) -> Optional[str]:
    """The member's line, seen first by every app's door: a command, or the
    answer to an open question. Returns the text to show them (the line is
    then NOT passed to the main agent), or None to carry on as usual."""
    cmd = parse_command(text)
    if cmd:
        return typed_command(session_id, cmd[0], cmd[1], host=host, cwd=cwd,
                             transcript_path=transcript_path)
    from . import menu
    if menu.has_ask(session_id):
        return menu.handle_reply(session_id, host, text, cwd=cwd, transcript_path=transcript_path)
    return None


# --------------------------------------------------------------------------- #
# The app's own picker for the open question (Claude Code and Hermes)
# --------------------------------------------------------------------------- #
_CHOICE_LINE_RE = re.compile(r"^\d+ {2}\S")          # "3  GPT-6.2 Astra" (menu's numbered choice)
_HOW_TO_REPLY = ("Reply with one number", "Anything else you type goes to your main agent")


def picker_question(session_id: str, text: Optional[str] = None) -> Optional[dict]:
    """The question now open for this session, as data for the app's own
    picker, or None when no question is open. `text` is what the member would
    be shown as numbered text; its other lines (a note before the question,
    models not available here) come back as `notes`. `picker_fits` says
    whether the choices fit Claude Code's AskUserQuestion and Hermes' picker
    (2 to 4 choices); when it is False the numbered text is shown instead.
    Answer with the choice's NUMBER: menu.handle_reply takes the number."""
    from . import menu
    q = menu.question_json(session_id)
    if not q:
        return None
    options = [{"number": int(o["number"]), "label": str(o["label"])} for o in q.get("options") or []]
    head = str(q.get("question") or "").strip()       # may carry the privacy line too
    notes = []
    for line in (text or "").splitlines():
        s = line.strip()
        if (not s or s in head or _CHOICE_LINE_RE.match(s) or s.startswith(_HOW_TO_REPLY)):
            continue
        notes.append(s)
    out = dict(q)                            # keep what the menu says (e.g. its privacy line)
    out.update(question=head or "Fusion advisors", header=PICKER_HEADER, notes=notes, options=options,
               picker_fits=bool(q.get("picker_fits", True)) and PICKER_MIN <= len(options) <= PICKER_MAX)
    return out


_CLAUDE_PICKER_NOTE = (
    "FUSION ADVISORS — open question. The member typed /fusion-advisors and the advisors hook has "
    "already opened its first question for this session. Follow the fusion-advisors skill: ask it "
    "with the AskUserQuestion tool (one question; header, question and options exactly as in "
    "QUESTION-JSON, in that order), then record the pick by its number with the skill's --answer "
    "command. Do not run the menu command to open it again. If AskUserQuestion is not available "
    "here, show the member the text below EXACTLY as written, numbers and all, and stop: their "
    "number in the next message answers it.\n\n")


def _claude_picker_handoff(session_id: str, prompt: str, text: str) -> Optional[dict]:
    """Claude Code: the member typed `/fusion-advisors` (alone, singular, with
    the plugin prefix, or with pick words) and the question it opened fits
    AskUserQuestion. Then the line is NOT blocked: it goes on to the skill, and
    this hook output tells the model which question is open. Everything else
    (a typed number or other answer, the line without its slash, old verbs, a
    question with more than four choices) stays with the hook: blocked and
    shown as numbered text."""
    if not str(prompt or "").lstrip().startswith("/"):
        return None                         # no slash, no skill: numbers
    cmd = parse_command(prompt)
    if not cmd or cmd[0] not in ("", "words"):
        return None
    q = picker_question(session_id, text)
    if not q or not q["picker_fits"]:
        return None
    return {"hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": _CLAUDE_PICKER_NOTE + text.strip() + "\n\nQUESTION-JSON "
        + json.dumps(q, ensure_ascii=False)}}


def _menu_only_batch(tool_calls) -> bool:
    """A Claude Code tool batch that only asked or answered a /fusion-advisors
    question (AskUserQuestion, or the skill's menu command). Not a worker step."""
    calls = [c for c in tool_calls or [] if isinstance(c, dict)]
    if not calls:
        return False
    for c in calls:
        name = str(c.get("tool_name") or "")
        if name == "AskUserQuestion":
            continue
        cmd = (c.get("tool_input") or {}).get("command") if isinstance(c.get("tool_input"), dict) else None
        if name == "Bash" and CLAUDE_MENU_SCRIPT in str(cmd or ""):
            continue
        return False
    return True


def _seen_line(state: dict, outcome, trigger: str) -> str:
    seen = (f"Fusion advisors ({outcome.council.name}): check-in {state.get('checkins')} "
            f"[{trigger}], {outcome.arrived} of {outcome.asked} notes in {outcome.wall_s}s. "
            f"Saved: {outcome.paths.root}")
    fails = failure_lines(outcome)
    return seen + ("\n" + "\n".join(fails) if fails else "")


def run_codex_hook(stdin_text: str) -> int:
    """Entry for the Codex hooks (UserPromptSubmit + PostToolUse). Prints hook
    JSON on a check-in or a typed command, nothing otherwise. Never blocks or
    breaks the worker: every failure ends in exit 0.

    A Codex "step" is one tool call (PostToolUse fires once per call)."""
    if os.environ.get(CHILD_ENV):
        return 0
    try:
        data = json.loads(stdin_text or "{}")
    except Exception:
        return 0
    if not isinstance(data, dict):
        return 0
    event = data.get("hook_event_name")
    session_id = str(data.get("session_id") or "")
    if not _SESSION_RE.match(session_id) or event not in ("UserPromptSubmit", "PostToolUse"):
        return 0
    try:
        if event == "UserPromptSubmit":
            prompt = str(data.get("prompt") or "").strip()
            answer = _menu_first(session_id, "codex", prompt, cwd=data.get("cwd"))
            if answer is not None:
                # The hook did it; nothing for the model to do. Block the line
                # and show the answer to the user.
                print(json.dumps({"decision": "block", "reason": answer}))
                return 0
        state = load_state(session_id)
        if not state or state.get("host") != "codex":
            return 0
        council, _ = _load_council(state["council"])
        if data.get("cwd"):
            state["cwd"] = data["cwd"]
        if data.get("model"):
            state["live_model"] = str(data["model"])
        if event == "UserPromptSubmit":
            state["step"], state["turns"] = 0, int(state.get("turns", 0)) + 1
            state["last_tool_turn"] = None
            save_state(state)
            append_events(session_id, [{"kind": "request", "text": prompt, "step": 0}])
            if council.fanout_kind == "manual" or not prompt:
                return 0
            trigger = "message"
        else:
            step = int(state.get("step", 0)) + 1
            state["step"] = step
            name = str(data.get("tool_name") or "tool")
            resp = data.get("tool_response")
            tid = str(data.get("tool_use_id") or f"codex-{step}")
            append_events(session_id, [
                {"kind": "action", "step": step, "tool": name, "id": tid,
                 "model": state.get("live_model"),
                 "text": f"{name} {_one_line(data.get('tool_input'))}"},
                {"kind": "result", "step": step, "tool": name, "id": tid,
                 "text": resp if isinstance(resp, str)
                 else json.dumps(resp, ensure_ascii=False, indent=1) if resp is not None else ""}])
            save_state(state)
            n = council.every_n
            if not (council.fanout_kind == "every_n" and n and step % n == 0):
                return 0
            trigger = f"step{step}"
        _load_env()
        outcome, text = check_in(state, trigger=trigger, budget_sec=HOOK_BUDGET_SEC)
    except Exception as e:
        _log_hook_error(f"codex {event}: {type(e).__name__}: {e}")
        print(json.dumps({"systemMessage": f"Fusion advisors: check-in could not run "
                                           f"({type(e).__name__}: {e}). The main agent carries on without advice."}))
        return 0
    print(json.dumps({
        "hookSpecificOutput": {"hookEventName": event, "additionalContext": text},
        "systemMessage": _seen_line(state, outcome, trigger),
    }))
    return 0


# --------------------------------------------------------------------------- #
# Hermes: called by the Hermes plugin (hermes/fusion-advisors) as a subprocess
# --------------------------------------------------------------------------- #
# The plugin runs inside Hermes. It hands each hook call to this runner as a
# separate process (so the advisors' env guard and event loop never touch the
# Hermes process), waits as long as Hermes lets a hook take, and then reads the
# answer from the session's INBOX file. A check-in that finishes after the hook
# had to return is still delivered: at the next hook call, marked as late.
def _inbox_file(session_id: str) -> Path:
    return _state_file(session_id).with_suffix(".inbox")


def _busy_file(session_id: str) -> Path:
    return _state_file(session_id).with_suffix(".busy")


def _post_inbox(session_id: str, kind: str, text: str, user: Optional[str] = None,
                trigger: str = "", started: float = 0.0) -> None:
    f = _inbox_file(session_id)
    f.parent.mkdir(parents=True, exist_ok=True)
    try:
        items = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    except Exception:
        items = []
    items.append({"kind": kind, "text": text, "user": user, "trigger": trigger, "at": _now(),
                  "started": started})
    tmp = f.with_suffix(".inbox.tmp")
    tmp.write_text(json.dumps(items[-5:], ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)


def _history_events(history: list) -> list:
    """Hermes `conversation_history` (OpenAI-style messages) -> events."""
    events, step, names = [], 0, {}
    for msg in history or []:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")
        if isinstance(content, list):
            content = "\n".join(str(b.get("text") or "") for b in content
                                if isinstance(b, dict) and b.get("type") in ("text", "input_text"))
        content = content if isinstance(content, str) else ""
        if role == "user":
            text = _clean_user_text(content)
            skip_reply = (not text or is_command(text) or text.startswith("FUSION ADVISORS")
                          or text.startswith("[Message withheld"))
            if not skip_reply:
                events.append({"kind": "request", "text": text, "step": 0})
                step = 0
        elif role == "assistant":
            if content.strip().startswith(("Fusion advisors", "FUSION ADVISORS")) and not msg.get("tool_calls"):
                continue                       # the answer to a typed switch, not the worker's work
            step += 1
            if content.strip():
                events.append({"kind": "say", "text": content.strip(), "step": step})
            for call in msg.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                fn = call.get("function") or {}
                name = str(fn.get("name") or call.get("name") or "tool")
                names[call.get("id")] = name
                events.append({"kind": "action", "step": step, "tool": name, "id": call.get("id"),
                               "text": f"{name} {_one_line(fn.get('arguments'))}"})
        elif role == "tool":
            tid = msg.get("tool_call_id")
            events.append({"kind": "result", "step": step, "id": tid,
                           "tool": names.get(tid) or str(msg.get("name") or "tool"), "text": content})
    return events


def _hermes_checkin(state: dict, trigger: str) -> None:
    """Run one check-in and post it to the inbox. One at a time per session:
    if the previous one is still running, this one is skipped (said in the log)."""
    sid = state["session_id"]
    busy = _busy_file(sid)
    if busy.exists():
        try:
            pid = int(busy.read_text().strip() or "0")
            os.kill(pid, 0)
            _log_hook_error(f"hermes {trigger}: skipped, the previous check-in is still running")
            return
        except (ValueError, OSError):
            pass                               # stale marker: the process is gone
    busy.write_text(str(os.getpid()))
    started = time.time()
    try:
        _load_env()
        outcome, text = check_in(state, trigger=trigger, budget_sec=HOOK_BUDGET_SEC)
        if load_state(sid) is None:
            return                              # switched off meanwhile
        _post_inbox(sid, "context", text, user=_seen_line(state, outcome, trigger), trigger=trigger,
                    started=started)
    finally:
        busy.unlink(missing_ok=True)


def run_hermes_hook(stdin_text: str) -> int:
    """Entry for the Hermes plugin. Input: one JSON object with `event` =
    command | answer | pre_llm_call | tool. Output (stdout): {"text": ...,
    "question": ...} for a command or a picker answer (`question` is the open
    /fusion-advisors question as picker data, or None), {"block": ...} when the
    user's message was a typed switch or a typed answer, else {}. Notes
    themselves go to the session's inbox (see above). Always exit 0."""
    out: dict = {}
    if os.environ.get(CHILD_ENV):
        print("{}")
        return 0
    try:
        data = json.loads(stdin_text or "{}")
    except Exception:
        data = {}
    real_stdout = sys.stdout
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            out = _hermes_hook(data if isinstance(data, dict) else {})
    except Exception as e:
        _log_hook_error(f"hermes {data.get('event') if isinstance(data, dict) else '?'}: "
                        f"{type(e).__name__}: {e}")
        out = {"user": f"Fusion advisors: could not run ({type(e).__name__}: {e}). "
                       "The main agent carries on without advice."}
    finally:
        sys.stdout = real_stdout
    print(json.dumps(out, ensure_ascii=False))
    return 0


def _hermes_hook(data: dict) -> dict:
    event = data.get("event")
    session_id = str(data.get("session_id") or "")
    if event == "command":
        if not _SESSION_RE.match(session_id):
            return {"text": "Fusion advisors: this chat has no session yet. Send one message first, "
                            "then switch advisors on."}
        cmd = parse_command("fusion-advisors " + str(data.get("args") or ""))
        if not cmd:
            return {"text": "Type /fusion-advisors on its own: it asks who should advise, one "
                            "question at a time, and you answer with a number."}
        text = typed_command(session_id, cmd[0], cmd[1], host="hermes", cwd=data.get("cwd"))
        # Only the questions themselves go to Hermes' picker: never a question
        # left open from earlier under `status`, `off` or `on <council>`.
        asked = cmd[0] in ("", "words")
        return {"text": text, "question": picker_question(session_id, text) if asked else None}
    if event == "answer":
        # A pick from Hermes' own picker (ctx.ask_choice): the choice's number.
        if not _SESSION_RE.match(session_id):
            return {"text": "", "question": None}
        from . import menu
        if not menu.has_ask(session_id):
            return {"text": "Fusion advisors: that question is closed. Type /fusion-advisors to start again.",
                    "question": None}
        text = menu.handle_reply(session_id, "hermes", str(data.get("answer") or ""), cwd=data.get("cwd"))
        if text is None:
            return {"text": "Fusion advisors: that was not one of the choices, so the questions are closed. "
                            "Type /fusion-advisors to start again.", "question": None}
        return {"text": text, "question": picker_question(session_id, text)}
    if not _SESSION_RE.match(session_id):
        return {}
    if event == "pre_llm_call":
        message = str(data.get("user_message") or "").strip()
        answer = _menu_first(session_id, "hermes", message, cwd=data.get("cwd"))
        if answer is not None:
            return {"block": answer}
        state = load_state(session_id)
        if not state or state.get("host") != "hermes":
            return {}
        council, _ = _load_council(state["council"])
        events = _history_events(data.get("conversation_history") or [])
        if message and not (events and events[-1]["kind"] == "request" and events[-1]["text"] == message):
            events.append({"kind": "request", "text": message, "step": 0})
        replace_events(session_id, events)
        state.update(step=0, turns=int(state.get("turns", 0)) + 1, last_request_id=None)
        if data.get("model"):
            state["live_model"] = str(data["model"])
        if data.get("cwd"):
            state["cwd"] = data["cwd"]
        save_state(state)
        if council.fanout_kind != "manual" and message:
            _hermes_checkin(state, "message")
        return {}
    if event == "tool":
        state = load_state(session_id)
        if not state or state.get("host") != "hermes":
            return {}
        council, _ = _load_council(state["council"])
        # A step is one assistant message's batch of tool calls: the calls of
        # one batch share one api_request_id. Without it, each call is a step.
        rid = data.get("api_request_id") or data.get("tool_call_id") or _now()
        new_step = rid != state.get("last_request_id")
        if new_step:
            state["step"] = int(state.get("step", 0)) + 1
            state["last_request_id"] = rid
        step = int(state.get("step", 0))
        name = str(data.get("tool_name") or "tool")
        tid = str(data.get("tool_call_id") or f"hermes-{step}")
        result = data.get("result")
        append_events(session_id, [
            {"kind": "action", "step": step, "tool": name, "id": tid,
             "text": f"{name} {_one_line(data.get('args'))}"},
            {"kind": "result", "step": step, "tool": name, "id": tid,
             "text": result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)}])
        save_state(state)
        n = council.every_n
        if new_step and council.fanout_kind == "every_n" and n and step % n == 0:
            _hermes_checkin(state, f"step{step}")
        return {}
    return {}


def take_inbox(session_id: str) -> list:
    """Read and empty the session's inbox (the Hermes plugin calls this)."""
    f = _inbox_file(session_id)
    try:
        items = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return []
    f.unlink(missing_ok=True)
    return items if isinstance(items, list) else []


# --------------------------------------------------------------------------- #
# Pick your own council (see picker.py)
# --------------------------------------------------------------------------- #
def cmd_models(args) -> int:
    from .picker import LiveCatalog, list_models
    print("Fusion advisors — models on this machine, read from each app now:")
    print("\n".join(list_models(LiveCatalog(get_login_path(), workdir=home() / "advisors" / "pick"))))
    print("\nOne tiny call per Claude model was made to read its id (Claude Code names "
          "its newest model by an alias). Gemini and Astra ids were listed without a call.")
    return 0


def cmd_pick(args) -> int:
    from .picker import LiveCatalog, build_seats, council_name, parse_words, write_member_council
    from .consult import load_councils
    host = args.host
    pick = parse_words(args.words)
    if args.max:
        pick.level = "max"
    name = (args.name or council_name(pick, host)).lower()
    shipped, _ = load_councils(PKG_ROOT / "councils.yaml")
    cat = LiveCatalog(get_login_path(), workdir=home() / "advisors" / "pick")
    worker, seats, notes = build_seats(pick, host, cat)
    where = WORKER_HOST_NAMES.get(host, host)
    print(f"Your advisors for {where}:")
    print("\n".join(re.sub(r"\bworker\b", "main agent", line, flags=re.I) for line in notes))
    if args.dry_run:
        print("\nDry run: nothing written.")
        return 0
    path = write_member_council(name, worker, seats, words=pick.words, shipped_names=set(shipped))
    from .menu import cmd_word, remember_last
    remember_last(host, name)
    print("\nSaved. Updating Fusion Advisors keeps your setup.")
    print(f"  Switch it on: type {cmd_word(host)} in {where} and pick 1 (Same as last time).")
    print("  Switching on makes one real call to each advisor first and refuses if one fails.")
    return 0


def cmd_menu(args) -> int:
    """The bare command's questions from a shell (Claude Code's skill uses
    this when its hook did not answer). No --answer: open the questions.
    --answer: the member's reply. A reply that is not an answer prints
    NOT-AN-ANSWER and drops the questions: hand the message to the main agent."""
    from . import menu
    session_id = _session_arg(args.session_id)
    if args.answer is None:
        text = menu.open_menu(session_id, args.host)
    else:
        text = menu.handle_reply(session_id, args.host, args.answer)
        if text is None:
            print("NOT-AN-ANSWER: the questions are dropped. Treat the message as a normal request.")
            return 3
    print(text)
    if args.json:
        # The open question as data for the app's own picker (see picker_question).
        q = picker_question(session_id, text)
        print("\nQUESTION-JSON " + json.dumps(q, ensure_ascii=False) if q else "\nQUESTION-JSON null")
    return 0


def cmd_forget(args) -> int:
    from .picker import forget_member_council
    if forget_member_council(args.name):
        print(f"Removed '{args.name}' from your saved setups. A backup was kept.")
        return 0
    print(f"No saved setup named '{args.name}'. Nothing changed.")
    return 1


# --------------------------------------------------------------------------- #
# on / off / status / ask-now
# --------------------------------------------------------------------------- #
def _session_arg(value: Optional[str]) -> str:
    """Session id: the flag if it is a real id, else the env Claude Code sets
    for its Bash tool."""
    for cand in (value, os.environ.get("CLAUDE_CODE_SESSION_ID"), os.environ.get("CLAUDE_SESSION_ID")):
        if cand and _SESSION_RE.match(cand.strip()):
            return cand.strip()
    raise CouncilError(
        "could not tell which Claude Code session this is. Pass --session-id <id> "
        "(it is the name of this session's transcript file).")


def _find_transcript(session_id: str) -> Optional[str]:
    hits = sorted((Path.home() / ".claude" / "projects").glob(f"*/{session_id}.jsonl"),
                  key=lambda p: p.stat().st_mtime, reverse=True)
    return str(hits[0]) if hits else None


def cli_versions(login_path: Optional[str]) -> dict:
    out = {}
    env = dict(os.environ)
    if login_path:
        env["PATH"] = login_path + os.pathsep + env.get("PATH", "")
    for name, binary in (("claude", "claude"), ("codex", "codex"), ("antigravity", "agy")):
        try:
            r = subprocess.run([binary, "--version"], capture_output=True, text=True,
                               timeout=30, env=env)
            line = (r.stdout or r.stderr).strip().splitlines()
            out[name] = line[0].strip() if line else "?"
        except Exception:
            out[name] = "not found"
    return out


def _version_report(login_path: Optional[str]) -> list:
    """Compare CLI versions with the last ones seen; say loudly what changed
    (agy updates itself when run)."""
    f = home() / "advisors" / "cli-versions.json"
    now = cli_versions(login_path)
    try:
        before = json.loads(f.read_text(encoding="utf-8")).get("versions", {})
    except Exception:
        before = {}
    lines = []
    for name, ver in now.items():
        old = before.get(name)
        if old and old != ver:
            lines.append(f"  CHANGED: {name} was {old}, is now {ver}. Tell the user.")
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"checked": _now(), "versions": now}, indent=2), encoding="utf-8")
    lines.insert(0, "  CLI versions: " + ", ".join(f"{k} {v}" for k, v in now.items()))
    return lines


AGY_PLUGIN_DIR = PKG_ROOT / "antigravity" / "fusion-advisors"


def agy_plugin_check(login_path: Optional[str]) -> tuple:
    """Keeper for the Antigravity side: ask THIS version of `agy` whether it
    still accepts our hook file, and say whether the plugin folder is registered
    for every Antigravity session. Returns (ok, lines)."""
    lines, ok = [], True
    env = dict(os.environ)
    if login_path:
        env["PATH"] = login_path + os.pathsep + env.get("PATH", "")
    try:
        r = subprocess.run(["agy", "plugin", "validate", str(AGY_PLUGIN_DIR)],
                           capture_output=True, text=True, timeout=60, env=env)
        good = r.returncode == 0
        tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
        detail = "" if good else (": " + tail[-1].strip() if tail else "")
    except Exception as e:
        good, detail = False, f": {type(e).__name__}: {e}"
    ok = ok and good
    lines.append(f"  {'✓' if good else '✗'} Antigravity accepts the hook file "
                 f"(agy plugin validate){detail}")
    want = str(AGY_PLUGIN_DIR.parent.resolve())
    registered, short_form = False, False
    try:
        cfg = json.loads((Path.home() / ".gemini" / "config" / "plugins.json").read_text(encoding="utf-8"))
        for entry in cfg.get("entries") or []:
            path = str((entry or {}).get("path") or "")
            if path and str(Path(path).expanduser().resolve()) == want:
                if path.startswith("/"):
                    registered = True
                else:
                    short_form = True
    except Exception:
        pass
    if registered:
        lines.append("  ✓ registered for every Antigravity session (~/.gemini/config/plugins.json)")
    elif short_form:
        ok = False
        lines.append("  ✗ ~/.gemini/config/plugins.json names the folder with `~`. Antigravity 1.5.18 "
                     "loads no hooks from that form. Write the full path: " + want)
    else:
        lines.append("  · NOT registered, so the hook will not run in your Antigravity sessions. "
                     "Put this in ~/.gemini/config/plugins.json:")
        lines.append('      { "entries": [ { "path": "' + want + '" } ] }')
    return ok, lines


def cmd_on(args) -> int:
    session_id = _session_arg(args.session_id)
    council, _ = _load_council(args.council)
    host = getattr(args, "host", None) or "claude"
    if council.host != host:
        here = WORKER_HOST_NAMES.get(host, host)
        there = WORKER_HOST_NAMES.get(council.host, council.host)
        from .menu import cmd_word
        print(f"NOT SWITCHED ON. That saved setup only runs inside {there}. This session is {here}.")
        print(f"  Type {cmd_word(host)} on its own to pick advisors for {here}.")
        return 1
    if len(council.advisors) < 2:
        from .consult import ONE_ADVISOR_LINE
        print(f"NOT SWITCHED ON. {ONE_ADVISOR_LINE}")
        return 1
    login_path = get_login_path()
    print("Fusion advisors: checking your setup.")
    for line in _version_report(login_path):
        print(line)
    print("  checking each advisor route with one real call...")
    results = asyncio.run(ping_routes(council, login_path, runs_dir()))
    if not print_ping(results):
        print("\nNOT SWITCHED ON. An advisor route failed the check above. "
              "Fix it (sign in to that CLI, or pick the advisors again so their model names are read "
              "fresh) and run on again.")
        return 1
    _prune_stale()
    prev = load_state(session_id) or {}
    state = {
        "session_id": session_id, "council": council.name, "fanout": council.fanout,
        "host": host,
        "on_at": _now(), "step": 0, "turns": 0, "checkins": int(prev.get("checkins", 0)),
        "history": prev.get("history", []),
        "transcript_path": getattr(args, "transcript_path", None) or prev.get("transcript_path")
        or (_find_transcript(session_id) if host == "claude" else None),
        "cwd": getattr(args, "cwd", None)
        or (os.environ.get("CLAUDE_PROJECT_DIR") if host == "claude" else None) or prev.get("cwd"),
    }
    save_state(state)
    try:
        from .menu import remember_last
        remember_last(host, council.name)
    except Exception:
        pass
    print(f"\nON for this session ({session_id[:8]}…).")
    print(f"  Rhythm: {_rhythm_words(council)}")
    print(f"  Advisors: {_advisor_words(council)}")
    how = "change the model in Antigravity" if host == "antigravity" else "switch with /model"
    if council.worker.model == ANY_MODEL:
        print(f"  Main agent: whatever model this {WORKER_HOST_NAMES.get(host, host)} session runs.")
    else:
        print(f"  Main agent for this setup: {council.worker.model}. If this session runs a "
              f"different model, tell the user they can {how}. Never switch it for them.")
    if host != "claude":
        print("  The first check-in happens at the user's NEXT message, not this one.")
    print(f"  Check-ins are saved under: {runs_dir()}")
    if host == "codex":
        print("  Privacy: advisors read what happens in this session from now on. Your request, "
              "each action and a cut-down preview of each result go to the advisor apps.")
    else:
        print("  Privacy: advisors also read the last few messages of this session from BEFORE now, "
              "not only what comes next. If something earlier must not leave this computer, switch "
              "off and use a fresh session.")
    return 0


def _advisor_words(council: Council) -> str:
    """'GPT-6.2 Astra (xhigh) + Gemini 4 Neon (high)': each advisor with its effort."""
    from .picker import seat_words
    return " + ".join(seat_words(s) for s in council.advisors)


def _rhythm_words(council: Council) -> str:
    kind, n = council.fanout_kind, council.every_n
    if kind == "manual":
        return "only when you run ask-now."
    if kind == "user_turn":
        return "advice at the start of each message."
    return f"advice at the start of each message, then after every {n} steps your main agent takes."


def cmd_off(args) -> int:
    session_id = _session_arg(args.session_id)
    state = load_state(session_id)
    if not state:
        print("Fusion advisors were not on for this session. Nothing to switch off.")
        return 0
    _state_file(session_id).unlink()
    for extra in (_events_file(session_id), _inbox_file(session_id)):
        extra.unlink(missing_ok=True)
    print(f"OFF for this session. {state.get('checkins', 0)} check-ins were saved under {runs_dir()}")
    return 0


def cmd_status(args) -> int:
    councils, _ = all_councils()
    try:
        state = load_state(_session_arg(args.session_id))
    except CouncilError:
        state = None
    if state:
        last = state.get("last_checkin") or {}
        print("Fusion advisors: ON for this session.")
        try:
            current = get_council(councils, state['council'])
            print(f"  advisors: {_advisor_words(current)}")
            print(f"  When: {_rhythm_words(current)}")
        except CouncilError:
            pass
        print(f"  steps in this message: {state.get('step', 0)} · check-ins so far: {state.get('checkins', 0)}")
        if last:
            print(f"  last check-in: {last.get('at')} [{last.get('trigger')}] "
                  f"{last.get('arrived')} of {last.get('asked')} notes, {last.get('wall_s')}s")
            print(f"  saved at: {last.get('run')}")
    else:
        print("Fusion advisors: OFF for this session. Type /fusion-advisors on its own to pick advisors.")
    return 0


def cmd_ask_now(args) -> int:
    session_id = _session_arg(args.session_id)
    state = load_state(session_id)
    if not state:
        print("Fusion advisors are OFF for this session. Type /fusion-advisors to pick advisors first.")
        return 1
    if not state.get("transcript_path"):
        state["transcript_path"] = _find_transcript(session_id)
    outcome, text = check_in(state, trigger="asknow", quiet=False)
    for line in failure_lines(outcome):
        print(line, file=sys.stderr)
    print(text)
    print(f"\nsaved: {outcome.paths.root}", file=sys.stderr)
    return 0 if outcome.notes else 1


def _load_env() -> None:
    """Same optional token file the runner reads (~/.llm-council/.env.local)."""
    from .cli import _load_local_env
    _load_local_env(home() / ".env.local")
    _load_local_env(PKG_ROOT / ".env.local")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="council_runner.advisors",
                                description="Fusion advisors for a Claude Code, Antigravity, Codex or "
                                            "Hermes session.")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("on", "off", "status", "ask-now"):
        sp = sub.add_parser(name)
        if name == "on":
            sp.add_argument("council")
        sp.add_argument("--session-id", default=None)
    sub.add_parser("models", help="what Neon, Carbon, Astra, Fable and Opus are on this machine")
    sp = sub.add_parser("pick", help='write your own council: "Fable works, Astra and Neon advise"')
    sp.add_argument("words")
    sp.add_argument("--host", required=True, choices=("claude", "antigravity", "codex", "hermes"),
                    help="the app the worker session runs in")
    sp.add_argument("--name", default=None)
    sp.add_argument("--max", action="store_true", help="advisors at their hardest setting")
    sp.add_argument("--dry-run", action="store_true")
    sp = sub.add_parser("forget", help="remove one of your own councils")
    sp.add_argument("name")
    sp = sub.add_parser("menu", help="the questions behind the bare /fusion-advisors (one number per answer)")
    sp.add_argument("--host", required=True, choices=("claude", "antigravity", "codex", "hermes"))
    sp.add_argument("--session-id", default=None)
    sp.add_argument("--answer", default=None, help="the member's reply to the open question")
    sp.add_argument("--json", action="store_true", help="also print the open question as data")
    sub.add_parser("hook")
    sub.add_parser("agy-hook")
    sub.add_parser("codex-hook")
    sub.add_parser("hermes-hook")
    return p


def main(argv: Optional[list] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "hook":
        return run_hook(sys.stdin.read())
    if args.cmd == "agy-hook":
        return run_agy_hook(sys.stdin.read())
    if args.cmd == "codex-hook":
        return run_codex_hook(sys.stdin.read())
    if args.cmd == "hermes-hook":
        return run_hermes_hook(sys.stdin.read())
    _load_env()
    try:
        return {"on": cmd_on, "off": cmd_off, "status": cmd_status,
                "ask-now": cmd_ask_now, "models": cmd_models, "pick": cmd_pick,
                "forget": cmd_forget, "menu": cmd_menu}[args.cmd](args)
    except CouncilError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

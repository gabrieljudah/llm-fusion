"""One command: `/fusion-advisors`. Then multiple-choice questions, one at a time.

The member remembers one thing. Typed alone (singular `/fusion-advisor` works
too) it asks, and each answer is ONE number (or a tap where the app has a
picker). Never a model name or an effort word to type, never a council name.

    advisors OFF, used before  ->  1 Same as last time (Astra xhigh + Neon high)
                                   2 Pick new advisors
    Advisor 1: which model?    ->  the models found on this machine, numbered;
                                   a model whose app is missing is listed as
                                   not available, with the reason
    Advisor 1: how hard should it think?
                               ->  ONLY the levels that model offers, under the
                                   app's own names (xhigh stays xhigh); no default
    Advisor 2: model, then effort (a model already picked is left out)
    after advisor 2            ->  1 Switch on · 2 Add advisor 3   (up to four)
    the fourth advisor         ->  1 Switch on · 2 Cancel
    Switch on                  ->  one real call per advisor, then two lines:
                                   who advises at which effort, when notes arrive
    advisors ON                ->  1 Switch off · 2 Ask now · 3 Change advisors

Privacy: until the member has once picked Switch on under it, every question
that can switch advisors on in that app says what the advisors read (the
privacy line), and nothing switches on without that pick.

It never switches on with fewer than two advisors. A reply that is not an
answer goes to the main agent untouched, and the questions are dropped. Only
a whole reply is an answer (a number on the list, a choice's own words, or
model names with effort words): a sentence that merely mentions a model or a
number is never taken.

State: one small file per session beside the advisors' own state
(`<session>.ask.json`). The effort lists are read live, PER MODEL, when the
model question is asked: `agy models` (the tiers in that model's ids),
`codex debug models` (that slug's supported_reasoning_levels), Claude Code's
own model list (that model's supportedEffortLevels; `claude --help` lists every
level the flag takes, not what a model has). A model whose levels could not be
read is listed as not available, with the reason: an effort is never filled in.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import time
from argparse import Namespace
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from . import advisors as A
from .consult import (
    ANY_MODEL,
    MAX_ADVISORS,
    MIN_ADVISORS,
    ONE_ADVISOR_LINE,
    CouncilError,
    Seat,
    load_councils,
)
from . import picker

ASK_TTL_SEC = 3600            # an unanswered question is forgotten after an hour
NOT_AVAILABLE = "not available"


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def cmd_word(host: str) -> str:
    """How the member types the command in that app."""
    return "fusion-advisors" if host == "codex" else "/fusion-advisors"


def ask_file(session_id: str) -> Path:
    return A._state_file(session_id).with_suffix(".ask.json")


def has_ask(session_id: str) -> bool:
    try:
        return ask_file(session_id).exists()
    except CouncilError:
        return False


def load_ask(session_id: str) -> Optional[dict]:
    try:
        f = ask_file(session_id)
        data = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if time.time() - float(data.get("at") or 0) > ASK_TTL_SEC:
        drop_ask(session_id)
        return None
    return data


def save_ask(session_id: str, ask: dict) -> None:
    ask["at"] = time.time()
    f = ask_file(session_id)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(ask, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)


def drop_ask(session_id: str) -> None:
    try:
        ask_file(session_id).unlink(missing_ok=True)
    except CouncilError:
        pass


def short_name(seat: Seat) -> str:
    """'GPT-6.2 Astra' -> 'Astra', 'Claude Fable 5.2' -> 'Fable', 'Gemini 4 Neon' -> 'Neon'."""
    label = picker.label_for(seat.cli, seat.model)
    words = [w for w in label.split() if not re.match(r"^[\d.]+$", w)]
    return words[-1] if words else label


def short_words(seats) -> str:
    """'Astra xhigh + Neon high'."""
    out = []
    for s in seats:
        eff = picker.seat_effort(s)
        out.append(short_name(s) + (f" {eff}" if eff else ""))
    return " + ".join(out)


def long_words(seats) -> str:
    """'GPT-6.2 Astra (xhigh) and Gemini 4 Neon (high)'."""
    parts = [picker.seat_words(s) for s in seats]
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def _norm(text: str) -> str:
    t = " ".join((text or "").strip().lower().split())
    return t.strip(" .!?\"'`")


def _catalog(login_path=None, runner=None) -> picker.LiveCatalog:
    return picker.LiveCatalog(login_path if login_path is not None else A.get_login_path(),
                              runner=runner, workdir=A.home() / "advisors" / "pick",
                              cache_file=A.home() / "advisors" / "claude-models.json")


# --------------------------------------------------------------------------- #
# "Same as last time"
# --------------------------------------------------------------------------- #
def _last_file(host: str) -> Path:
    return A.home() / "advisors" / f"last-{host}.json"


def remember_last(host: str, council_name: str) -> None:
    f = _last_file(host)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"council": council_name,
                             "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}),
                 encoding="utf-8")


def last_council(host: str):
    """The council last switched on in this app, if it can still run here."""
    try:
        councils, _ = A.all_councils()
        if _last_file(host).is_file():
            name = json.loads(_last_file(host).read_text(encoding="utf-8")).get("council")
        else:
            # Upgrades from 1.7.0 have no last-used marker. Prefer an actual
            # switch-on receipt; otherwise offer a single unambiguous saved pair.
            personal = {n for n, c in councils.items() if c.source == "yours" and
                        c.host == host and c.enabled and len(c.advisors) >= MIN_ADVISORS}
            seen = []
            for f in (A.home() / "advisors" / "sessions").glob("*.json"):
                try:
                    record = json.loads(f.read_text(encoding="utf-8"))
                    if record.get("host") == host and record.get("council") in personal and record.get("on_at"):
                        seen.append((record["on_at"],record["council"]))
                except (OSError, ValueError, AttributeError, TypeError):
                    continue
            name = max(seen)[1] if seen else (next(iter(personal)) if len(personal) == 1 else None)
    except Exception:
        return None
    c = councils.get(name or "")
    if not c or not c.enabled or c.host != host or len(c.advisors) < MIN_ADVISORS:
        return None
    return c


# --------------------------------------------------------------------------- #
# Privacy: said before the first switch-on in each app
# --------------------------------------------------------------------------- #
PRIVACY_LINES = {
    "codex": ("Privacy: from your next message on, your request, each action and a short preview of "
              "each result go to the advisor apps you picked."),
}
PRIVACY_DEFAULT = ("Privacy: the advisor apps you picked also read the last few messages of this chat from "
                   "before now, then your request, each action and a short preview of each result. If "
                   "something earlier must not leave this computer, do not switch on in this chat.")
_SWITCH_STAGES = ("same", "more", "confirm")      # questions whose answer can switch advisors on


def privacy_line(host: str) -> str:
    return PRIVACY_LINES.get(host, PRIVACY_DEFAULT)


def _privacy_file(host: str) -> Path:
    return A.home() / "advisors" / f"privacy-seen-{host}.json"


def privacy_seen(host: str) -> bool:
    """Has the member picked Switch on under this app's privacy line before?"""
    try:
        return _privacy_file(host).exists()
    except Exception:
        return False


def mark_privacy_seen(host: str) -> None:
    try:
        f = _privacy_file(host)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"seen": privacy_line(host),
                                 "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}),
                     encoding="utf-8")
    except OSError:
        pass


def _picked_under_privacy(ask: dict) -> None:
    """The member picked a switch-on choice; if the privacy line was on that
    question, it is now seen for this app."""
    if ask.get("privacy"):
        mark_privacy_seen(ask["host"])


# --------------------------------------------------------------------------- #
# Questions
# --------------------------------------------------------------------------- #
def _options(ask: dict) -> list:
    """[{key, label, words}] for the question now open."""
    stage = ask["stage"]
    picks = ask.get("picks") or []
    n = len(picks)
    if stage == "same":
        return [{"key": "same", "label": f"Same as last time ({ask['last_words']})",
                 "words": ["same", "same as last time", "last time"]},
                {"key": "new", "label": "Pick new advisors",
                 "words": ["new", "pick new", "pick new advisors", "new advisors"]}]
    if stage == "model":
        taken = {p["family"] for p in picks}
        out = []
        for m in ask.get("catalog") or []:
            if _usable(m) and m["family"] not in taken:
                fam = picker.FAMILIES[m["family"]]
                out.append({"key": m["family"], "label": m["label"],
                            "words": sorted({m["label"].lower(), fam.label.lower(), m["family"]})})
        return out
    if stage == "effort":
        return [{"key": e, "label": e, "words": [e]} for e in ask["current"]["efforts"]]
    switch = {"key": "on", "label": "Switch on", "words": ["switch on", "on", "go", "start"]}
    cancel = {"key": "cancel", "label": "Cancel", "words": ["cancel", "not now", "no"]}
    if stage == "more":
        if not _can_add(ask):
            return [switch, cancel]
        return [switch,
                {"key": "add", "label": f"Add advisor {n + 1}",
                 "words": ["add", "add advisor", f"add advisor {n + 1}", "add another", "another"]}]
    if stage == "confirm":
        return [switch, cancel]
    if stage == "on":
        return [{"key": "off", "label": "Switch off", "words": ["off", "switch off", "stop"]},
                {"key": "asknow", "label": "Ask now", "words": ["ask now", "ask-now", "ask"]},
                {"key": "change", "label": "Change advisors",
                 "words": ["change", "change advisors", "new advisors"]}]
    return []


def _question(ask: dict) -> str:
    stage = ask["stage"]
    picks = ask.get("picks") or []
    n = len(picks)
    if stage == "same":
        head = "Fusion advisors: who should advise your main agent?"
    elif stage == "model":
        head = f"Advisor {n + 1}: which model?"
    elif stage == "effort":
        cur = ask["current"]
        head = f"Advisor {n + 1}: how hard should {cur['label']} think?"
    elif stage == "more":
        head = "Advisors so far: " + " + ".join(f"{p['label']} ({p['effort']})" if p.get("effort")
                                                else p["label"] for p in picks)
    elif stage == "confirm":
        head = f"Ready to switch on: {ask.get('summary') or 'your advisors'} advise your main agent."
    else:
        head = ask.get("on_words") or "Fusion advisors are on."
    lines = [head]
    if stage in _SWITCH_STAGES and ask.get("privacy"):
        lines.append(privacy_line(ask["host"]))
    for i, opt in enumerate(_options(ask), 1):
        lines.append(f"{i}  {opt['label']}")
    if stage == "model":
        for m in ask.get("catalog") or []:
            if not _usable(m):
                why = m.get("problem") or ("its effort levels could not be read" if m.get("available")
                                           else "its app is missing")
                lines.append(f"–  {m['label']}: {NOT_AVAILABLE} here ({why})")
        if picks:
            lines.append("(A model already advising is left out of this list.)")
    lines.append("Reply with one number.")
    if ask.get("first"):
        lines.append("Anything else you type goes to your main agent as usual.")
    return "\n".join(lines)


def _show(session_id: str, ask: dict, prefix: str = "") -> str:
    if ask.get("stage") in _SWITCH_STAGES:
        ask["privacy"] = not privacy_seen(ask["host"])     # the guard before the first switch-on
    text = _question(ask)
    ask["first"] = False
    save_ask(session_id, ask)
    return (prefix + "\n" if prefix else "") + text


def question_json(session_id: str) -> Optional[dict]:
    """The open question as data, for apps with their own picker (Claude
    Code's question tool takes at most four choices). The privacy line, when
    the question carries one, is part of the question text."""
    ask = load_ask(session_id)
    if not ask:
        return None
    try:
        opts = _options(ask)
        lines = _question(ask).splitlines()
    except (KeyError, TypeError, ValueError, IndexError):
        return None
    note = privacy_line(ask["host"]) if ask.get("stage") in _SWITCH_STAGES and ask.get("privacy") else None
    notices = [line for line in lines[1:] if line.startswith(("–  ", "(A model already"))]
    return {"question": "\n".join([lines[0] + (" " + note if note else ""), *notices]),
            "privacy": note,
            "options": [{"number": i, "label": o["label"]} for i, o in enumerate(opts, 1)],
            "picker_fits": 2 <= len(opts) <= 4}


# --------------------------------------------------------------------------- #
# Opening the questions
# --------------------------------------------------------------------------- #
def _read_catalog(ask: dict, catalog: Optional[picker.LiveCatalog]) -> None:
    if ask.get("catalog"):
        return
    cat = catalog or _catalog()
    ask["catalog"] = picker.menu_catalog(cat)


def _usable(m: dict) -> bool:
    """Offered by number: its app answered AND its own effort levels were read
    (a model with no levels is never given one silently)."""
    return bool(m.get("available") and m.get("efforts"))


def _available(ask: dict) -> list:
    return [m for m in ask.get("catalog") or [] if _usable(m)]


def _can_add(ask: dict) -> bool:
    picks = ask.get("picks") or []
    taken = {p["family"] for p in picks}
    return len(picks) < MAX_ADVISORS and any(m["family"] not in taken for m in _available(ask))


def open_menu(session_id: str, host: str, *, words: str = "", cwd: Optional[str] = None,
              transcript_path: Optional[str] = None,
              catalog: Optional[picker.LiveCatalog] = None) -> str:
    """The bare command (or the command with plain pick words)."""
    drop_ask(session_id)
    words = (words or "").strip()
    if words:
        return _from_words(session_id, host, words, cwd=cwd, transcript_path=transcript_path,
                           catalog=catalog)
    state = A.load_state(session_id)
    if state and state.get("host") == host:
        try:
            council, _ = A._load_council(state["council"])
            on_words = (f"Fusion advisors are on: {long_words(council.advisors)} "
                        "advise your main agent.")
        except CouncilError:
            on_words = "Fusion advisors are on for this chat."
        ask = {"host": host, "stage": "on", "picks": [], "first": True, "on_words": on_words}
        return _show(session_id, ask)
    last = last_council(host)
    ask = {"host": host, "stage": "same" if last else "model", "picks": [], "first": True,
           "cwd": cwd, "transcript_path": transcript_path}
    if last:
        ask["last"] = last.name
        ask["last_words"] = short_words(last.advisors)
        return _show(session_id, ask)
    _read_catalog(ask, catalog)
    return _to_model_question(session_id, ask)


def _to_model_question(session_id: str, ask: dict, prefix: str = "") -> str:
    ask["stage"] = "model"
    if len(_available(ask)) < MIN_ADVISORS:
        drop_ask(session_id)
        missing = "\n".join(f"  {m['label']}: {m.get('problem')}" for m in ask.get("catalog") or []
                            if not _usable(m))
        n = len(_available(ask))
        return (f"{ONE_ADVISOR_LINE} This computer has {n} advisor model{'' if n == 1 else 's'} ready, "
                "so advisors cannot switch on yet. What is missing:\n" + missing)
    return _show(session_id, ask, prefix)


def _after_pick(session_id: str, ask: dict, *, cwd=None, transcript_path=None, catalog=None) -> str:
    picks = ask["picks"]
    queue = ask.get("queue") or []
    if queue:
        nxt = queue.pop(0)
        ask["queue"] = queue
        return _ask_effort(session_id, ask, nxt)
    left = [m for m in _available(ask) if m["family"] not in {p["family"] for p in picks}]
    if len(picks) < MIN_ADVISORS:
        if not left:
            drop_ask(session_id)
            return (f"{ONE_ADVISOR_LINE} No other advisor app is ready on this computer, "
                    "so advisors stay off.")
        return _to_model_question(session_id, ask)
    ask["stage"] = "more"           # before the first switch-on: 1 Switch on · 2 Cancel, under the privacy line
    return _show(session_id, ask)


def _ask_effort(session_id: str, ask: dict, entry: dict) -> str:
    """Effort question for one model: ONLY the levels it offers. A model with
    no readable levels is not picked (an effort is never filled in)."""
    if not entry.get("efforts"):
        ask["stage"] = "model"
        return _show(session_id, ask, f"{entry['label']} is {NOT_AVAILABLE} here: its effort levels "
                                      "could not be read, and none is filled in for you.")
    ask["stage"] = "effort"
    ask["current"] = entry
    return _show(session_id, ask)


# --------------------------------------------------------------------------- #
# Answers
# --------------------------------------------------------------------------- #
_CONNECT_RE = re.compile(r"\b(and|plus|with|then)\b|[,&+/]", re.IGNORECASE)
_FILLER_RE = re.compile(r"[()\[\]:;]|\b(at|on|effort|level|thinking)\b", re.IGNORECASE)


def _pick_phrase(text: str) -> Optional[list]:
    """'astra xhigh and neon high' -> [('astra','xhigh'), ('neon','high')], or
    None when the text holds anything but model names, effort words and 'and'."""
    efforts, rest = picker._named_efforts(text)
    names = [picker._family_of(m.group(0)) for m in picker._NAME_RE.finditer(rest)]
    if not names or "hermes" in names:
        return None
    leftover = _FILLER_RE.sub(" ", _CONNECT_RE.sub(" ", picker._NAME_RE.sub(" ", rest)))
    if leftover.strip():
        return None
    return [(f, efforts.get(f)) for f in dict.fromkeys(names)]


def _match(ask: dict, text: str):
    """-> ('opt', key) | ('bad', n) | ('phrase', [(family, effort)]) | None (not an answer)."""
    t = _norm(text)
    if not t:
        return None
    opts = _options(ask)
    m = re.fullmatch(r"#?(\d{1,2})", t)
    if m:
        n = int(m.group(1))
        return ("opt", opts[n - 1]["key"]) if 1 <= n <= len(opts) else ("bad", n)
    for o in opts:
        if t in o["words"]:
            return ("opt", o["key"])
    if ask["stage"] == "model":
        phrase = _pick_phrase(t)
        if phrase:
            return ("phrase", phrase)
    return None


def handle_reply(session_id: str, host: str, text: str, *, cwd: Optional[str] = None,
                 transcript_path: Optional[str] = None,
                 catalog: Optional[picker.LiveCatalog] = None) -> Optional[str]:
    """The member's next message while a question is open. Returns the text to
    show them, or None when the message is not an answer: then the questions
    are dropped and the message goes to the main agent untouched."""
    ask = load_ask(session_id)
    if not ask or ask.get("host") != host:
        drop_ask(session_id)
        return None
    try:
        got = _match(ask, text)
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        got = None                    # a damaged question file: never eat the message
    if got is None:
        drop_ask(session_id)
        return None
    kind, val = got
    if kind == "bad":
        return _show(session_id, ask, f"{val} is not on the list.")
    cwd = cwd or ask.get("cwd")
    transcript_path = transcript_path or ask.get("transcript_path")
    stage = ask["stage"]
    if kind == "phrase" and isinstance(val, list):
        return _take_phrase(session_id, ask, val, cwd=cwd, transcript_path=transcript_path)
    if stage == "same":
        if val == "same":
            _picked_under_privacy(ask)
            drop_ask(session_id)
            return switch_on(session_id, host, ask["last"], cwd=cwd, transcript_path=transcript_path)
        _read_catalog(ask, catalog)
        ask["picks"] = []
        return _to_model_question(session_id, ask)
    if stage == "model":
        entry = next(m for m in ask["catalog"] if m["family"] == val)
        return _ask_effort(session_id, ask, entry)
    if stage == "effort":
        cur = ask.pop("current")
        ask["picks"].append({"family": cur["family"], "label": cur["label"], "effort": val,
                             "model": cur["model"], "cli": cur["cli"]})
        return _after_pick(session_id, ask, cwd=cwd, transcript_path=transcript_path)
    if stage in ("more", "confirm") and val == "cancel":
        drop_ask(session_id)
        return _not_switched(session_id, host)
    if stage == "confirm":
        _picked_under_privacy(ask)
        drop_ask(session_id)
        return switch_on(session_id, host, ask["council"], cwd=cwd, transcript_path=transcript_path)
    if stage == "more":
        if val == "on":
            _picked_under_privacy(ask)
            return _switch_on_picks(session_id, ask, cwd=cwd, transcript_path=transcript_path)
        return _to_model_question(session_id, ask)
    if stage == "on":
        drop_ask(session_id)
        if val == "off":
            return A._capture(A.cmd_off, session_id=session_id)
        if val == "asknow":
            return A.typed_command(session_id, "ask-now", None, host=host, cwd=cwd)
        fresh: dict = {"host": host, "stage": "model", "picks": [], "first": False, "cwd": cwd,
                       "transcript_path": transcript_path}
        _read_catalog(fresh, catalog)
        return _to_model_question(session_id, fresh, "Your advisors stay on until the new ones switch on.")
    drop_ask(session_id)
    return None


def _not_switched(session_id: str, host: str) -> str:
    state = A.load_state(session_id)
    if state and state.get("host") == host:
        return "Nothing changed: your advisors stay as they were."
    return "Not switched on. Nothing was sent to an advisor."


def _take_phrase(session_id: str, ask: dict, phrase: list, *, cwd=None, transcript_path=None) -> str:
    """'astra xhigh and neon high' typed at a model question (rule I). A model
    named without an effort gets the effort question (only its own levels)."""
    by_family = {m["family"]: m for m in ask.get("catalog") or []}
    taken = {p["family"] for p in ask["picks"]}
    problems: list = []
    queue: list = []
    new: list = []
    for fam, eff in phrase:
        m = by_family.get(fam)
        if not m or not _usable(m):
            problems.append(f"{m['label'] if m else picker.FAMILIES[fam].label} is {NOT_AVAILABLE} here"
                            + (f" ({m['problem']})" if m and m.get("problem") else ""))
            continue
        if fam in taken:
            problems.append(f"{m['label']} is already advising")
            continue
        if eff and eff not in m["efforts"]:
            problems.append(f"{m['label']} offers {', '.join(m['efforts'])}, not {eff}")
            continue
        taken.add(fam)
        if eff:
            new.append({"family": fam, "label": m["label"], "effort": eff, "model": m["model"], "cli": m["cli"]})
        else:
            queue.append(m)
    if problems:                    # all or nothing: half a typed line is never kept quietly
        return _show(session_id, ask, "Not taken: " + "; ".join(problems) + ".")
    if len(ask["picks"]) + len(new) + len(queue) > MAX_ADVISORS:
        return _show(session_id, ask, "Four advisors at most.")
    ask["picks"].extend(new)
    ask["queue"] = queue
    return _after_pick(session_id, ask, cwd=cwd, transcript_path=transcript_path)


# --------------------------------------------------------------------------- #
# Switching on
# --------------------------------------------------------------------------- #
def _seat_for(pick: dict) -> Seat:
    if pick["cli"] == "antigravity":
        model = re.sub(r"-[a-z]+$", f"-{pick['effort']}", pick["model"]) if pick.get("effort") else pick["model"]
        return Seat("antigravity", model)
    return Seat(pick["cli"], pick["model"], pick.get("effort"))


def _switch_on_picks(session_id: str, ask: dict, *, cwd=None, transcript_path=None) -> str:
    host = ask["host"]
    cwd = cwd or ask.get("cwd")
    transcript_path = transcript_path or ask.get("transcript_path")
    picks = ask["picks"]
    drop_ask(session_id)
    if len(picks) < MIN_ADVISORS:
        return ONE_ADVISOR_LINE
    seats = [_seat_for(p) for p in picks]
    name = "my-" + host + "-" + "-".join(
        p["family"] + (f"-{p['effort']}" if p.get("effort") else "") for p in picks)
    shipped, _ = load_councils(A.PKG_ROOT / "councils.yaml")
    try:
        picker.write_member_council(name, Seat(host, ANY_MODEL), seats,
                                    words=f"picked step by step: {short_words(seats)}",
                                    shipped_names=set(shipped))
    except CouncilError as e:
        return f"Not switched on: {e}"
    return switch_on(session_id, host, name, cwd=cwd, transcript_path=transcript_path)


def _rhythm(council) -> str:
    kind, n = council.fanout_kind, council.every_n
    if kind == "manual":
        return f"Notes arrive only when you ask: type {cmd_word(council.host)} and pick Ask now."
    if kind == "user_turn":
        return "Notes arrive at the start of each message, starting with your next one."
    return (f"Notes arrive at the start of each message and after every {n} steps, "
            "starting with your next message.")


def switch_on(session_id: str, host: str, council_name: str, *, cwd=None, transcript_path=None) -> str:
    """One real call per advisor (cmd_on), then two lines. On a failure: what
    failed, in plain words, and nothing is switched on."""
    buf = io.StringIO()
    rc = 1
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            rc = A.cmd_on(Namespace(session_id=session_id, council=council_name, host=host,
                                    transcript_path=transcript_path, cwd=cwd))
        except CouncilError as e:
            print(f"error: {e}")
    full = buf.getvalue().strip()
    try:
        log = A.home() / "advisors" / "last-switch-on.txt"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(full + "\n", encoding="utf-8")
    except OSError:
        pass
    if rc == 0:
        council, _ = A._load_council(council_name)
        remember_last(host, council_name)
        return (f"Fusion advisors are on: {long_words(council.advisors)} advise your main agent.\n"
                + _rhythm(council))
    bad = [ln.strip() for ln in full.splitlines() if ln.strip().startswith(("✗", "error:"))]
    why = "\n".join(bad[:4]) or full.splitlines()[-1] if full else "no answer"
    return (f"Not switched on.\n{why}\n"
            f"Type {cmd_word(host)} to try again or pick other advisors.")


# --------------------------------------------------------------------------- #
# Plain words after the command (rule I)
# --------------------------------------------------------------------------- #
# The small words a pick sentence is built from ("Use Claude Fable as the
# worker and GPT-6.2 Astra plus Gemini Neon as advisors", "let Astra lead and
# have Fable and Neon check it"). "Gemini"/"Claude"/"GPT" alone stay in, so the
# member hears "which one?" instead of a pass-on.
_GLUE_RE = re.compile(r"\b(the|a|an|is|as|let|have|use|it|them|do|does|while|also|setting|hardest|highest|"
                      r"gemini|claude|gpt)\b", re.IGNORECASE)


def _only_pick_words(text: str) -> bool:
    """True when the text holds nothing but model names, role words ("works",
    "advise"), effort words and glue. A sentence that only MENTIONS models
    ("should Astra review the Neon notes?") is not a pick."""
    _, rest = picker._named_efforts(text or "")
    for rx in (picker._NAME_RE, picker._WORK_RE, picker._ADVISE_RE, picker._EFFORT_ANY_RE,
               _CONNECT_RE, _FILLER_RE, _GLUE_RE):
        rest = rx.sub(" ", rest)
    return not re.sub(r"[\s.,;:!()\[\]=-]+", "", rest)


def looks_like_words(rest: str) -> bool:
    """Is the text after the command a pick? ('Hermes works, Astra xhigh and
    Neon high advise', or only names and efforts: 'astra xhigh and neon high').
    Every word must belong to a pick; a real sentence that mentions a model
    (or a number) is not taken."""
    if not picker._NAME_RE.search(rest or ""):
        return False
    if _pick_phrase(_norm(rest)) is not None:
        return True
    if picker._WORK_RE.search(rest) or picker._ADVISE_RE.search(rest):
        return _only_pick_words(rest)
    return False


def _from_words(session_id: str, host: str, words: str, *, cwd=None, transcript_path=None,
                catalog=None) -> str:
    if picker._WORK_RE.search(words) or picker._ADVISE_RE.search(words):
        try:
            pick = picker.parse_words(words)
            cat = catalog or _catalog()
            worker, seats, _notes = picker.build_seats(pick, host, cat)
            shipped, _ = load_councils(A.PKG_ROOT / "councils.yaml")
            name = picker.council_name(pick, host)
            picker.write_member_council(name, worker, seats, words=pick.words, shipped_names=set(shipped))
        except CouncilError as e:
            return f"Not switched on: {e}"
        if not privacy_seen(host):
            # the first switch-on in this app: the privacy line first, then one number
            ask = {"host": host, "stage": "confirm", "council": name, "summary": long_words(seats),
                   "picks": [], "first": True, "cwd": cwd, "transcript_path": transcript_path}
            return _show(session_id, ask)
        return switch_on(session_id, host, name, cwd=cwd, transcript_path=transcript_path)
    phrase = _pick_phrase(_norm(words))
    if not phrase:
        return (f"I did not catch that. Type {cmd_word(host)} on its own and pick by number.")
    ask = {"host": host, "stage": "model", "picks": [], "first": True, "cwd": cwd,
           "transcript_path": transcript_path}
    _read_catalog(ask, catalog)
    return _take_phrase(session_id, ask, phrase, cwd=cwd, transcript_path=transcript_path)

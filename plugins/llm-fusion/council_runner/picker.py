"""Pick your own council in plain words, with model ids read from each CLI.

    python3 -m council_runner.advisors models
    python3 -m council_runner.advisors pick "Fable works, Astra and Neon advise" --host claude
    python3 -m council_runner.advisors forget <name>

The member says who works and who advises ("Fable works, Astra and Neon
advise"). This module turns the words into seats and writes the council into
the member's own file (~/.llm-council/my-councils.yaml). An update of
llm-fusion never touches that file.

Model ids are never typed from memory. They are read on the member's machine:
  - Gemini (Neon, Carbon): `agy models` (the member's own, unmodified Antigravity CLI;
    lists ids, calls no model)
  - GPT Astra:             `codex debug models` (Codex's own model catalog; calls no model)
  - Claude (Fable, Opus):  Claude Code's own alias (`fable`, `opus`) is resolved by ONE
    tiny real call ("Reply with only the word READY."); the id comes back in the reply.
So "the newest Neon" or "the newest Fable" means the newest on THIS machine today.
Say the same words again later to refresh the ids.

Effort levels are read per model, never from one list for a whole app:
  - Gemini: the tiers in the ids of the newest version (`gemini-4-neon-xhigh`)
  - Codex:  that model's own `supported_reasoning_levels`
  - Claude: that model's `supportedEffortLevels` from Claude Code's own model list
    (the stream-json `initialize` answer, started with --bare: no model call, no
    sign-in read, no hook run). `claude --help` is NOT used for this: it lists every
    level the --effort flag takes, and Claude Code silently lowers a level the
    model does not have.
"""
from __future__ import annotations

import functools
import json
import os
import re
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from .consult import (
    ANY_MODEL,
    EFFORT_ORDER,
    MAX_ADVISORS,
    MIN_ADVISORS,
    ONE_ADVISOR_LINE,
    WORKER_HOST_NAMES,
    CouncilError,
    Seat,
    load_councils,
    member_councils_path,
)

# --------------------------------------------------------------------------- #
# The families a member can name
# --------------------------------------------------------------------------- #
DEFAULT_EFFORT = "high"          # plain words with no effort word (said on screen, never silent)
# Display order of the question "which model?" (Gabriel's list, 7 Dec 2026).
MENU_ORDER = ("neon", "carbon", "astra", "opus", "fable")


@dataclass(frozen=True)
class Family:
    key: str
    label: str           # how the member says it
    cli: str             # which CLI runs it as an advisor
    pattern: Optional[str] = None   # regex over the CLI's model ids (agy, codex)
    alias: Optional[str] = None     # Claude Code alias (claude)


FAMILIES = {
    "neon": Family("neon", "Gemini Neon", "antigravity",
                   pattern=r"^gemini-(?P<ver>\d+(?:\.\d+)*)-neon-(?P<effort>[a-z]+)$"),
    "carbon": Family("carbon", "Gemini Carbon", "antigravity",
                     pattern=r"^gemini-(?P<ver>\d+(?:\.\d+)*)-carbon-(?P<effort>[a-z]+)$"),
    "astra": Family("astra", "GPT Astra", "codex",
                    pattern=r"^gpt-(?P<ver>\d+(?:\.\d+)*)-astra$"),
    "fable": Family("fable", "Claude Fable", "claude", alias="fable"),
    "opus": Family("opus", "Claude Opus", "claude", alias="opus"),
}

# Words that name a family. Longest first, so "gemini neon" wins over "neon".
_NAME_WORDS = [
    (r"gemini\s*\d*(?:\.\d+)?\s*neon|neonmax|neon", "neon"),
    (r"gemini\s*\d*(?:\.\d+)?\s*carbon|carbonmax|carbon", "carbon"),
    (r"gpt[\s-]*\d*(?:\.\d+)?[\s-]*astra|astra", "astra"),
    (r"claude\s*fable\s*\d*(?:\.\d+)?|fable\s*\d*(?:\.\d+)?|fable", "fable"),
    (r"claude\s*opus\s*\d*(?:\.\d+)?|opus\s*\d*(?:\.\d+)?|opus", "opus"),
    (r"hermes|my\s+hermes\s+model|whatever\s+hermes\s+runs", "hermes"),
]
_NAME_RE = re.compile(r"\b(" + "|".join(w for w, _ in _NAME_WORDS) + r")\b", re.IGNORECASE)
_AMBIGUOUS = {
    "gemini": "Gemini Neon or Gemini Carbon",
    "claude": "Claude Fable or Claude Opus",
    "gpt": "GPT Astra",
}
_WORK_RE = re.compile(r"\b(works?|working|leads?|lead|does\s+the\s+work|do\s+the\s+work|is\s+the\s+worker|"
                      r"as\s+(?:the\s+)?worker|worker|writes?|builds?)\b", re.IGNORECASE)
_ADVISE_RE = re.compile(r"\b(advis\w*|checks?|reviews?|watch(?:es)?)\b", re.IGNORECASE)
# An effort word right after a model name sets that advisor's effort:
# "Astra xhigh and Neon high advise", "Astra at max", "Neon (medium)".
_EFFORT_WORDS = r"minimal|low|medium|high|x-?high|extra[\s-]high|max|ultra"
_EFFORT_AFTER_RE = re.compile(rf"[ \t]*(?:at[ \t]+|on[ \t]+|[(:][ \t]*)?({_EFFORT_WORDS})\b[ \t]*\)?", re.IGNORECASE)
_EFFORT_ANY_RE = re.compile(rf"\b({_EFFORT_WORDS})\b", re.IGNORECASE)
# Old words for "every advisor at its hardest" (1.7.0): still understood.
_MAX_RE = re.compile(r"\b(hardest|highest|max)\b", re.IGNORECASE)


def effort_word(word: str) -> str:
    w = re.sub(r"[\s-]+", "", (word or "").lower())
    return {"extrahigh": "xhigh"}.get(w, w)


def _named_efforts(text: str) -> tuple:
    """-> ({family: effort} for effort words right after a name, text with
    those effort words blanked out)."""
    efforts: dict = {}
    spans: list = []
    for m in _NAME_RE.finditer(text):
        fam = _family_of(m.group(0))
        e = _EFFORT_AFTER_RE.match(text, m.end())
        if e and fam != "hermes":
            efforts.setdefault(fam, effort_word(e.group(1)))
            spans.append((e.start(1), e.end(1)))
    out = text
    for a, b in reversed(spans):
        out = out[:a] + " " * (b - a) + out[b:]
    return efforts, out


def _family_of(word: str) -> str:
    w = word.lower()
    for pat, key in _NAME_WORDS:
        if re.fullmatch(pat, w, re.IGNORECASE):
            return key
    raise CouncilError(f"unknown model word {word!r}")


@dataclass
class Pick:
    worker: str                       # family key, or "hermes"
    advisors: list = field(default_factory=list)
    level: str = "normal"             # "normal" or "max" (old 1.7.0 words: hardest each app has)
    words: str = ""
    efforts: dict = field(default_factory=dict)   # family -> the app's own effort word


def parse_words(text: str) -> Pick:
    """'Fable works, Astra and Neon advise' -> Pick(worker='fable', advisors=['astra','neon']).

    Each named model takes the role word that follows it in its clause
    ("works" / "advise"); "Worker: X. Advisors: A, B" works too. Anything
    unclear is refused with a plain question, never guessed."""
    raw = " ".join((text or "").split())
    if not raw:
        raise CouncilError("say who works and who advises, e.g. \"Fable works, Astra and Neon advise\"")
    efforts, rest = _named_efforts(raw)
    leftover_efforts = [effort_word(m.group(1)) for m in _EFFORT_ANY_RE.finditer(_NAME_RE.sub(" ", rest))]
    level = "max" if any(e in ("max",) for e in leftover_efforts) or re.search(r"\b(hardest|highest)\b", rest, re.I) \
        else "normal"
    common = next((e for e in leftover_efforts if e != "max"), None)
    work, advise = [], []
    # Form 1: "worker: X ... advisors: A, B"
    m_w = re.search(r"\bworker\s*[:=]\s*(.+?)(?=[.;]|\badvisors?\s*[:=]|$)", raw, re.IGNORECASE)
    m_a = re.search(r"\badvisors?\s*[:=]\s*(.+?)(?=[.;]|\bworker\s*[:=]|$)", raw, re.IGNORECASE)
    if m_w or m_a:
        work = [_family_of(x.group(0)) for x in _NAME_RE.finditer(m_w.group(1))] if m_w else []
        advise = [_family_of(x.group(0)) for x in _NAME_RE.finditer(m_a.group(1))] if m_a else []
    else:
        # Form 2: each name takes the first role word that follows it in its
        # sentence ("Fable works, Astra and Neon advise"); a name with no role
        # word after it takes the last one before it.
        for clause in re.split(r"[.;\n]", raw):
            names = [(m.start(), _family_of(m.group(0))) for m in _NAME_RE.finditer(clause)]
            if not names:
                continue
            roles = sorted([(m.start(), "work") for m in _WORK_RE.finditer(clause)]
                           + [(m.start(), "advise") for m in _ADVISE_RE.finditer(clause)])
            for pos, fam in names:
                after = [r for p, r in roles if p > pos]
                before = [r for p, r in roles if p < pos]
                role = after[0] if after else (before[-1] if before else None)
                if role is None:
                    raise CouncilError(
                        f"I can't tell whether {FAMILIES[fam].label if fam in FAMILIES else 'Hermes'} "
                        "works or advises. Say it like: \"Fable works, Astra and Neon advise\".")
                (work if role == "work" else advise).append(fam)
    leftover = _NAME_RE.sub(" ", raw)
    for word, options in _AMBIGUOUS.items():
        if re.search(rf"\b{word}\b", leftover, re.IGNORECASE):
            raise CouncilError(f"\"{word.title()}\" alone is not enough: which one, {options}?")
    if len(work) != 1:
        raise CouncilError(
            "name exactly one worker (the model that does the work), e.g. \"Fable works\". "
            f"I heard {len(work)}.")
    advise = list(dict.fromkeys(advise))           # same advisor twice adds nothing
    if "hermes" in advise:
        raise CouncilError("Hermes can be the worker, not an advisor. Advisors are Neon, Carbon, Astra, Fable or Opus.")
    if not advise:
        raise CouncilError("name two or more advisors, e.g. \"Astra and Neon advise\".")
    if len(advise) < MIN_ADVISORS:
        raise CouncilError(ONE_ADVISOR_LINE)
    if len(advise) > MAX_ADVISORS:
        raise CouncilError("four advisors at most: every advisor adds wait time and usage to each check-in.")
    if common:
        for fam in advise:
            efforts.setdefault(fam, common)
    efforts = {f: e for f, e in efforts.items() if f in advise}
    return Pick(worker=work[0], advisors=advise, level=level, words=raw, efforts=efforts)


# --------------------------------------------------------------------------- #
# Reading model ids from the CLIs on this machine
# --------------------------------------------------------------------------- #
# (argv, timeout[, input=text for stdin]) -> (rc, stdout, stderr)
Runner = Callable[..., tuple]


def _env(login_path: Optional[str]) -> dict:
    env = dict(os.environ)
    if login_path:
        env["PATH"] = login_path + os.pathsep + env.get("PATH", "")
    return env


def default_runner(login_path: Optional[str]) -> Runner:
    def run(argv: list, timeout: int, input: Optional[str] = None) -> tuple:
        feed: dict = {"input": input} if input is not None else {"stdin": subprocess.DEVNULL}
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=_env(login_path),
                               **feed)
            return r.returncode, r.stdout or "", r.stderr or ""
        except FileNotFoundError:
            return 127, "", f"{argv[0]} is not installed"
        except subprocess.TimeoutExpired:
            return 124, "", f"{argv[0]} did not answer within {timeout}s"
    return run


def _ver_key(v: str) -> tuple:
    return tuple(int(x) for x in v.split("."))


def agy_model_ids(run: Runner) -> tuple:
    """`agy models` -> ([ids], problem or None). Lists ids; calls no model."""
    rc, out, err = run(["agy", "models"], 120)
    ids = [ln.split("\t", 1)[0].strip() for ln in out.splitlines() if "\t" in ln]
    if rc != 0 or not ids:
        return [], (err or out or f"agy models exited {rc}").strip().splitlines()[-1][:200]
    return ids, None


def codex_catalog(run: Runner) -> tuple:
    """`codex debug models` -> ([listed slugs], problem or None, {slug: [effort levels]}).
    The levels are Codex's own `supported_reasoning_levels`. Calls no model."""
    rc, out, err = run(["codex", "debug", "models"], 60)
    levels: dict = {}
    try:
        data = json.loads(out)
        models = data.get("models", []) if isinstance(data, dict) else []
        ids = [m["slug"] for m in models if isinstance(m, dict) and m.get("slug")
               and m.get("visibility", "list") != "hide"]
        for m in models:
            if isinstance(m, dict) and m.get("slug"):
                got = [str(x.get("effort") if isinstance(x, dict) else x)
                       for x in (m.get("supported_reasoning_levels") or [])]
                levels[m["slug"]] = [x for x in got if x and x != "None"]
    except Exception:
        ids = []
    if rc != 0 or not ids:
        return [], (err or out or f"codex debug models exited {rc}").strip().splitlines()[-1][:200], {}
    return ids, None, levels


def codex_model_ids(run: Runner) -> tuple:
    """`codex debug models` -> ([listed slugs], problem or None). Calls no model."""
    ids, problem, _ = codex_catalog(run)
    return ids, problem


_CLAUDE_EFFORT_RE = re.compile(r"--effort\b[^\n]*\n?(?:[^\n]*\n){0,3}?[^\n]*?\(([a-z]+(?:,\s*[a-z]+)+)\)")


def claude_effort_levels(run: Runner) -> tuple:
    """`claude --help` -> ([every level the --effort FLAG takes], problem).
    Calls no model. This is NOT what a given model offers (Claude Code silently
    lowers a level the model lacks), so it is never shown as a model's levels:
    see claude_model_catalog."""
    rc, out, err = run(["claude", "--help"], 60)
    m = _CLAUDE_EFFORT_RE.search(out or "")
    if rc != 0 or not m:
        why = (err or out or f"claude --help exited {rc}").strip().splitlines()
        return [], ("claude --help lists no --effort levels" if rc == 0 else (why[-1][:200] if why else f"exit {rc}"))
    return [x.strip() for x in m.group(1).split(",") if x.strip()], None


# Claude Code's own model list, as its /model picker and the Agent SDK read it:
# one `initialize` control request on stream-json, then stdin closes and Claude
# Code exits. --bare: no hooks, plugins, keychain or sign-in are touched, and no
# model is called (no user message is ever sent).
CLAUDE_MODELS_ARGV = ("claude", "-p", "--bare", "--input-format", "stream-json",
                      "--output-format", "stream-json", "--verbose",
                      "--no-session-persistence", "--strict-mcp-config")
CLAUDE_MODELS_REQUEST = json.dumps({"type": "control_request", "request_id": "fusion-advisors-models",
                                    "request": {"subtype": "initialize"}}) + "\n"


def claude_model_catalog(run: Runner) -> tuple:
    """-> ([{"value", "model", "name", "efforts"}], problem or None): every model
    Claude Code lists here with ITS OWN effort levels (`supportedEffortLevels`).
    "efforts" is [] for a model Claude Code says takes no effort level."""
    try:
        rc, out, err = run(list(CLAUDE_MODELS_ARGV), 60, input=CLAUDE_MODELS_REQUEST)
    except TypeError:                  # a runner that cannot feed stdin
        return [], "this runner cannot ask Claude Code for its model list"
    rows: list = []
    problem = None
    for line in (out or "").splitlines():
        try:
            d = json.loads(line)
        except Exception:
            continue
        if not isinstance(d, dict) or d.get("type") != "control_response":
            continue
        resp = d.get("response")
        resp = resp if isinstance(resp, dict) else {}
        if resp.get("subtype") == "error":
            problem = str(resp.get("error") or "Claude Code refused the model-list request")[:200]
            continue
        body = resp.get("response")
        body = body if isinstance(body, dict) else {}
        for m in body.get("models") or []:
            if not isinstance(m, dict) or not m.get("value"):
                continue
            levels = m.get("supportedEffortLevels") if m.get("supportsEffort") else []
            rows.append({"value": str(m["value"]), "model": str(m.get("resolvedModel") or ""),
                         "name": str(m.get("displayName") or ""),
                         "efforts": [str(x) for x in (levels or []) if x]})
    if rows:
        return rows, None
    if problem is None:
        why = (err or "").strip().splitlines()
        problem = (why[-1][:200] if why else f"claude exited {rc}") if rc != 0 else \
            "Claude Code answered without a model list (update Claude Code: claude update)"
    return [], problem


def _claude_value_id(value: str) -> str:
    """'claude-fable-5-2[1m]' -> 'claude-fable-5-2' (the bracket is a context-size tag)."""
    return re.sub(r"\[[^\]]*\]$", "", value or "").strip()


def claude_levels_for(rows: list, alias: str, model_id: Optional[str]) -> Optional[list]:
    """The effort levels of ONE Claude model in Claude Code's list: matched by
    the id its alias resolved to, else by the alias itself. None: not listed."""
    alias = (alias or "").lower()
    hits = [r for r in rows if model_id and model_id in (r["model"], _claude_value_id(r["value"]))]
    if not hits:
        hits = [r for r in rows if alias and alias in (r["value"].lower(), r["name"].lower())]
    if not hits:
        return None
    hits.sort(key=lambda r: (r["value"].lower() != alias, r["value"] == "default"))
    return list(hits[0]["efforts"])


def order_efforts(levels) -> list:
    """The app's own levels, lowest first (unknown words keep the app's order, at the end)."""
    known = [e for e in EFFORT_ORDER if e in levels]
    return known + [e for e in levels if e not in known]


def label_for(cli: str, model: str, family: Optional[str] = None) -> str:
    """'gemini-4-neon-high' -> 'Gemini 4 Neon', 'gpt-6.2-astra' -> 'GPT-6.2 Astra',
    'claude-fable-5-2' -> 'Claude Fable 5.2'. Read from the id, never typed."""
    mid = (model or "").strip()
    m = re.match(r"^gemini-(\d+(?:\.\d+)*)-([a-z]+)-[a-z]+$", mid)
    if m:
        return f"Gemini {m.group(1)} {m.group(2).title()}"
    m = re.match(r"^gpt-(\d+(?:\.\d+)*)-([a-z]+)$", mid)
    if m:
        return f"GPT-{m.group(1)} {m.group(2).title()}"
    m = re.match(r"^claude-([a-z]+)-(\d+)-(\d+)(?:-.*)?$", mid)
    if m:
        return f"Claude {m.group(1).title()} {m.group(2)}.{m.group(3)}"
    if family in FAMILIES:
        return FAMILIES[family].label
    return mid or cli


def seat_effort(seat: Seat) -> Optional[str]:
    """The effort a seat runs at: its effort field, or the tier in a Gemini id."""
    if seat.effort:
        return seat.effort
    m = re.match(r"^gemini-\d+(?:\.\d+)*-[a-z]+-([a-z]+)$", seat.model or "")
    return m.group(1) if m else None


def seat_words(seat: Seat) -> str:
    """'GPT-6.2 Astra (xhigh)' — how the member sees an advisor."""
    eff = seat_effort(seat)
    return label_for(seat.cli, seat.model) + (f" ({eff})" if eff else " (the app's default effort)")


def claude_resolve_alias(alias: str, run: Runner, workdir: Path) -> tuple:
    """One tiny real call so Claude Code says which model its alias means today.
    -> (model id or None, problem or None)."""
    workdir.mkdir(parents=True, exist_ok=True)
    argv = ["claude", "-p", "Reply with only the word READY.", "--output-format", "json",
            "--model", alias, "--no-session-persistence", "--session-id", str(uuid.uuid4()),
            "--tools", "", "--strict-mcp-config"]
    rc, out, err = run(argv, 120)
    try:
        data = json.loads(out)
    except Exception:
        return None, (err or out or f"claude exited {rc}").strip().splitlines()[-1][:200] if (err or out) else f"claude exited {rc}"
    if data.get("is_error"):
        return None, str(data.get("result") or data.get("subtype") or "claude said is_error")[:200]
    usage = data.get("modelUsage") or {}
    ids = [k for k in usage if alias in k.split("-")] or list(usage)
    if not ids:
        return None, "Claude Code answered but did not say which model it used"
    return ids[0], None


def _id_rx(fam: Family) -> "re.Pattern[str]":
    """The regex over a listing CLI's ids (agy, codex). Claude families have none."""
    if not fam.pattern:
        raise CouncilError(f"{fam.label} is not read from a model list")
    return re.compile(fam.pattern)


def _newest_hits(fam: Family, ids: list) -> list:
    """[(match, id)] of the family's newest version in `ids` (every tier of it)."""
    rx = _id_rx(fam)
    hits = [(m, i) for i in ids for m in [rx.match(i)] if m]
    if not hits:
        return []
    newest = max(_ver_key(str(m.group("ver"))) for m, _ in hits)
    return [(m, i) for m, i in hits if _ver_key(str(m.group("ver"))) == newest]


def pick_from_list(fam: Family, ids: list, level: str) -> Optional[str]:
    """Newest version of the family; then the effort tier (Gemini ids carry it)."""
    rx = _id_rx(fam)
    hits = [(m, i) for i in ids for m in [rx.match(i)] if m]
    if not hits:
        return None
    newest = max(_ver_key(str(m.group("ver"))) for m, _ in hits)
    hits = [(m, i) for m, i in hits if _ver_key(str(m.group("ver"))) == newest]
    if "effort" not in rx.groupindex:
        return hits[0][1]
    by_effort = {m.group("effort"): i for m, i in hits}
    want = ("xhigh", "high") if level == "max" else ("high",)
    for e in want:
        if e in by_effort:
            return by_effort[e]
    return by_effort[max(by_effort, key=lambda e: EFFORT_ORDER.index(e) if e in EFFORT_ORDER else -1)]


@dataclass
class Resolved:
    family: str
    seat: Optional[Seat]
    source: str                       # where the id came from
    problem: Optional[str] = None


class LiveCatalog:
    """Reads each CLI at most once per pick."""

    def __init__(self, login_path: Optional[str] = None, runner: Optional[Runner] = None,
                 workdir: Optional[Path] = None, cache_file: Optional[Path] = None,
                 cache_hours: float = 24.0):
        self.run = runner or default_runner(login_path)
        self.workdir = workdir or (Path.home() / ".llm-council" / "advisors" / "pick")
        self.cache_file = cache_file          # Claude alias -> id, so the question shows fast
        self.cache_hours = cache_hours
        self._agy: Optional[tuple] = None
        self._codex: Optional[tuple] = None
        self._claude: dict = {}
        self._claude_efforts: Optional[tuple] = None
        self._claude_models: Optional[tuple] = None
        self._lock = threading.Lock()

    def agy(self) -> tuple:
        if self._agy is None:
            self._agy = agy_model_ids(self.run)
        return self._agy

    def codex_full(self) -> tuple:
        if self._codex is None:
            self._codex = codex_catalog(self.run)
        return self._codex

    def codex(self) -> tuple:
        ids, problem, _ = self.codex_full()
        return ids, problem

    def claude_efforts(self) -> tuple:
        """Levels the --effort FLAG takes (`claude --help`). Never a model's list."""
        if self._claude_efforts is None:
            self._claude_efforts = claude_effort_levels(self.run)
        return self._claude_efforts

    def claude_models(self) -> tuple:
        """Claude Code's own model list with each model's effort levels."""
        if self._claude_models is None:
            self._claude_models = claude_model_catalog(self.run)
        return self._claude_models

    def _cached_alias(self, alias: str):
        if not self.cache_file:
            return None
        try:
            item = json.loads(self.cache_file.read_text(encoding="utf-8")).get(alias) or {}
            if time.time() - float(item.get("at", 0)) < self.cache_hours * 3600 and item.get("id"):
                return item["id"]
        except Exception:
            pass
        return None

    def _remember_alias(self, alias: str, mid: str) -> None:
        if not self.cache_file:
            return
        with self._lock:
            try:
                data = json.loads(self.cache_file.read_text(encoding="utf-8"))
            except Exception:
                data = {}
            data[alias] = {"id": mid, "at": time.time()}
            try:
                self.cache_file.parent.mkdir(parents=True, exist_ok=True)
                self.cache_file.write_text(json.dumps(data, indent=1), encoding="utf-8")
            except OSError:
                pass

    def claude(self, alias: str):
        if alias not in self._claude:
            hit = self._cached_alias(alias)
            if hit:
                self._claude[alias] = (hit, None)
            else:
                mid, problem = claude_resolve_alias(alias, self.run, self.workdir)
                if mid:
                    self._remember_alias(alias, mid)
                self._claude[alias] = (mid, problem)
        return self._claude[alias]

    def warm(self, families=MENU_ORDER) -> None:
        """Read every app at once (threads), so the question appears fast."""
        jobs: list = []
        clis = {FAMILIES[f].cli for f in families if f in FAMILIES}
        if "antigravity" in clis:
            jobs.append(self.agy)
        if "codex" in clis:
            jobs.append(self.codex_full)
        if "claude" in clis:
            jobs.append(self.claude_models)
            for f in families:
                if f in FAMILIES and FAMILIES[f].cli == "claude":
                    jobs.append(functools.partial(self.claude, FAMILIES[f].alias or f))
        threads = [threading.Thread(target=j, daemon=True) for j in jobs]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=150)

    def efforts(self, family: str) -> tuple:
        """-> ([effort levels THIS model offers here, lowest first], problem or None).
        Read live, per model: the tiers in agy's ids for the newest version,
        Codex's supported_reasoning_levels for that slug, Claude Code's
        supportedEffortLevels for the id the alias resolves to. An empty list
        always comes with the reason (nothing is filled in from another list)."""
        fam = FAMILIES[family]
        if fam.cli == "antigravity":
            ids, problem = self.agy()
            if problem:
                return [], f"agy models: {problem}"
            hits = _newest_hits(fam, ids)
            if not hits:
                return [], f"agy models lists no {fam.label} model on this account"
            return order_efforts([str(m.group("effort")) for m, _ in hits]), None
        if fam.cli == "codex":
            ids, problem, levels = self.codex_full()
            if problem:
                return [], f"codex debug models: {problem}"
            mid = pick_from_list(fam, ids, "normal")
            if not mid:
                return [], f"Codex lists no {fam.label} model on this sign-in"
            got = order_efforts(levels.get(mid) or [])
            return (got, None) if got else ([], f"Codex lists no effort levels for {mid}")
        alias = fam.alias or family
        mid, problem = self.claude(alias)
        if problem or not mid:
            return [], f"Claude Code: {problem or 'no model id for ' + alias}"
        rows, problem = self.claude_models()
        if problem:
            return [], f"Claude Code did not list its models' effort levels ({problem})"
        listed = claude_levels_for(rows, alias, mid)
        if listed is None:
            return [], f"Claude Code's model list does not name {mid}, so its effort levels are unknown here"
        got = order_efforts(listed)
        return (got, None) if got else ([], f"Claude Code lists no effort levels for {mid}")

    def resolve(self, family: str, level: str, as_worker: bool = False,
                effort: Optional[str] = None) -> Resolved:
        """The seat for one family. `effort` is the app's own word; it must be
        one this model offers here (no silent renaming). Without it: `level`
        normal -> high, max -> xhigh (or the highest the app has)."""
        fam = FAMILIES[family]
        if effort and not as_worker:
            offered, problem = self.efforts(family)
            if problem:
                return Resolved(family, None, "effort list", problem)
            if offered and effort not in offered:
                return Resolved(family, None, "effort list",
                                f"{fam.label} offers {', '.join(offered)} here, not {effort}")
        if fam.cli == "antigravity":
            ids, problem = self.agy()
            if problem:
                return Resolved(family, None, "agy models", f"agy models: {problem}")
            if effort and not as_worker:
                mid = next((i for m, i in _newest_hits(fam, ids) if m.group("effort") == effort), None)
            else:
                mid = pick_from_list(fam, ids, level)
            if not mid:
                return Resolved(family, None, "agy models",
                                f"agy models lists no {fam.label} model on this account")
            return Resolved(family, Seat("antigravity", mid), "agy models")
        if fam.cli == "codex":
            ids, problem = self.codex()
            if problem:
                return Resolved(family, None, "codex debug models", f"codex debug models: {problem}")
            mid = pick_from_list(fam, ids, level)
            if not mid:
                return Resolved(family, None, "codex debug models",
                                f"Codex lists no {fam.label} model on this sign-in")
            if as_worker:
                eff = None
            elif effort:
                eff = effort
            else:
                offered = self.efforts(family)[0]
                eff = _level_effort(level, offered)
            return Resolved(family, Seat("codex", mid, eff), "codex debug models")
        mid, problem = self.claude(fam.alias or family)
        if problem or not mid:
            return Resolved(family, None, f"claude --model {fam.alias}", f"Claude Code: {problem}")
        if as_worker:
            eff = None
        elif effort:
            eff = effort
        else:
            eff = _level_effort(level, self.efforts(family)[0])
        return Resolved(family, Seat("claude", mid, eff), f"claude --model {fam.alias} (one READY call)")


def _level_effort(level: str, offered: list) -> Optional[str]:
    """No effort word given: high (said on screen). Old 1.7.0 "max"/"hardest":
    xhigh, or the highest the app lists if it has no xhigh."""
    if level == "max":
        if "xhigh" in offered or not offered:
            return "xhigh"
        return offered[-1]
    if offered and DEFAULT_EFFORT not in offered:
        return offered[-1]
    return DEFAULT_EFFORT


def menu_catalog(cat: LiveCatalog, families=MENU_ORDER) -> list:
    """Every model a member can pick, read from this machine now. Models whose
    app is missing are kept, with the reason (never hidden). A model is only
    offered when its own effort levels were read: the member then picks one of
    them by number, and no effort is ever filled in for them."""
    cat.warm(families)
    out = []
    for key in families:
        fam = FAMILIES[key]
        r = cat.resolve(key, "normal", as_worker=True)
        if not r.seat:
            out.append({"family": key, "label": fam.label, "cli": fam.cli, "available": False,
                        "problem": r.problem, "efforts": []})
            continue
        levels, problem = cat.efforts(key)
        label = label_for(fam.cli, r.seat.model, key)
        if not levels:
            out.append({"family": key, "label": label, "cli": fam.cli, "model": r.seat.model,
                        "available": False, "efforts": [],
                        "problem": problem or "its effort levels could not be read"})
            continue
        out.append({"family": key, "label": label, "cli": fam.cli,
                    "model": r.seat.model, "available": True, "efforts": levels,
                    "problem": None, "source": r.source})
    return out


def list_models(cat: LiveCatalog) -> list:
    """Plain lines for `advisors models`: what each family resolves to here."""
    lines = []
    for key, fam in FAMILIES.items():
        r = cat.resolve(key, "normal")
        if r.seat:
            levels, why = cat.efforts(key)
            how = f"   efforts: {', '.join(levels)}" if levels else f"   efforts: not read ({why})"
            lines.append(f"  ✓ {fam.label:<14} -> {r.seat.cli}/{r.seat.model}   (read from {r.source}){how}")
        else:
            lines.append(f"  ✗ {fam.label:<14} -> not available here: {r.problem}")
    return lines


# --------------------------------------------------------------------------- #
# Turning a pick into a council, and writing the member's own file
# --------------------------------------------------------------------------- #
HOST_WORKERS = {
    "claude": ("fable", "opus"),
    "antigravity": ("neon", "carbon"),
    "codex": ("astra",),
    "hermes": ("hermes", "fable", "opus", "neon", "carbon", "astra"),
}


def council_name(pick: Pick, host: str) -> str:
    parts = ["my", pick.worker]
    for fam in pick.advisors:
        parts.append(fam)
        if pick.efforts.get(fam):
            parts.append(pick.efforts[fam])
    if host == "hermes" and pick.worker != "hermes":
        parts.insert(1, "hermes")
    if pick.level == "max":
        parts.append("max")
    return "-".join(parts)


def build_seats(pick: Pick, host: str, cat: LiveCatalog) -> tuple:
    """-> (worker Seat, [advisor Seats], [lines saying where each id came from])."""
    if host not in HOST_WORKERS:
        raise CouncilError(f"unknown host {host!r}: use claude, antigravity, codex or hermes")
    where = WORKER_HOST_NAMES[host]
    if pick.worker not in HOST_WORKERS[host]:
        able = ", ".join(FAMILIES[f].label if f in FAMILIES else "Hermes" for f in HOST_WORKERS[host])
        raise CouncilError(
            f"{FAMILIES[pick.worker].label if pick.worker in FAMILIES else 'Hermes'} cannot be the worker "
            f"in {where}. In {where} the worker is {able}. The worker is the app you type into; "
            "pick it there, then name the advisors.")
    notes = []
    if host == "hermes":
        if pick.worker == "hermes":
            worker = Seat("hermes", ANY_MODEL)
            notes.append("  worker: the model Hermes is set to (Hermes picks it, not this file)")
        else:
            r = cat.resolve(pick.worker, pick.level, as_worker=True)
            if not r.seat:
                raise CouncilError(f"the worker {FAMILIES[pick.worker].label} is not available here: {r.problem}")
            worker = Seat("hermes", r.seat.model)
            notes.append(f"  worker: {r.seat.model} in Hermes (read from {r.source}); "
                         "Hermes must be set to this model, this file does not switch it")
    else:
        r = cat.resolve(pick.worker, pick.level, as_worker=True)
        if not r.seat:
            raise CouncilError(f"the worker {FAMILIES[pick.worker].label} is not available here: {r.problem}")
        worker = Seat(host, r.seat.model)
        notes.append(f"  worker: {r.seat.model} in {where} (read from {r.source})")
    seats, problems = [], []
    for fam in pick.advisors:
        r = cat.resolve(fam, pick.level, effort=pick.efforts.get(fam))
        if r.seat:
            seats.append(r.seat)
            said = "" if pick.efforts.get(fam) or pick.level == "max" else " (you named no effort, so high)"
            notes.append(f"  advisor: {seat_words(r.seat)} = {r.seat.cli}/{r.seat.model}"
                         f"{', effort ' + r.seat.effort if r.seat.effort else ''}{said} (read from {r.source})")
        else:
            problems.append(f"{FAMILIES[fam].label}: {r.problem}")
    if problems:
        raise CouncilError("an advisor is not available on this machine, so nothing was written:\n  "
                           + "\n  ".join(problems))
    return worker, seats, notes


def _seat_line(kind: str, seat: Seat) -> str:
    eff = f", effort: {seat.effort}" if seat.effort else ""
    return f"  - {{ seat: {kind}, cli: {seat.cli}, model: {seat.model}{eff} }}"


_HEADER = """# Your own Fusion advisors councils.
# Written by `python3 -m council_runner.advisors pick "<who works, who advises>"`.
# An update of llm-fusion never touches this file. Model ids here were READ from
# your own CLIs when you picked (agy models, codex debug models, claude --model).
# Say the same words again to refresh them. Same format as councils.yaml.
"""

_BLOCK_START = re.compile(r"^([a-z0-9][a-z0-9_-]*):\s*$")


def _split_blocks(text: str) -> tuple:
    """-> (header text, [(name, block text)]). Blocks start at a top-level `name:`."""
    header, blocks, cur_name, cur = [], [], None, []
    for line in text.splitlines(keepends=True):
        m = _BLOCK_START.match(line.rstrip("\n"))
        if m:
            if cur_name is not None:
                blocks.append((cur_name, "".join(cur)))
            cur_name, cur = m.group(1), [line]
        elif cur_name is None:
            header.append(line)
        else:
            cur.append(line)
    if cur_name is not None:
        blocks.append((cur_name, "".join(cur)))
    return "".join(header), blocks


def write_member_council(name: str, worker: Seat, advisors: list, *, words: str,
                         path: Optional[Path] = None, shipped_names=()) -> Path:
    """Add or replace ONE council in the member's file; every other council in
    it is kept. Validated by the same loader before it replaces the file."""
    path = path or member_councils_path()
    if name in shipped_names or name in ("defaults", "fanout", "later"):
        raise CouncilError(f"{name!r} is a shipped council name; pick another with --name")
    if not re.match(r"^[a-z0-9][a-z0-9_-]*$", name):
        raise CouncilError(f"bad council name {name!r}: lowercase letters, digits and dashes")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    safe_words = words.replace("\n", " ").replace('"', "'")
    block = (f"{name}:\n"
             f"  # picked {stamp}: \"{safe_words}\"\n"
             + _seat_line("worker", worker) + "\n"
             + "\n".join(_seat_line("advisor", s) for s in advisors) + "\n")
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    header, blocks = _split_blocks(old)
    if not header.strip():
        header = _HEADER
    out, replaced = [], False
    for n, b in blocks:
        if n == name:
            out.append((n, block))
            replaced = True
        elif n not in ("defaults", "fanout", "later"):
            out.append((n, b if b.endswith("\n") else b + "\n"))
        else:
            out.append((n, b if b.endswith("\n") else b + "\n"))
    if not replaced:
        out.append((name, block))
    text = header.rstrip("\n") + "\n\n" + "\n".join(b.rstrip("\n") + "\n" for _, b in out)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        load_councils(tmp, source="yours")          # never write a file the loader refuses
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    if path.exists():
        backup = path.with_name(path.name + time.strftime(".bak-%Y%m%d-%H%M%S"))
        backup.write_text(old, encoding="utf-8")
    tmp.replace(path)
    return path


def forget_member_council(name: str, path: Optional[Path] = None) -> bool:
    path = path or member_councils_path()
    if not path.exists():
        return False
    old = path.read_text(encoding="utf-8")
    header, blocks = _split_blocks(old)
    kept = [(n, b) for n, b in blocks if n != name]
    if len(kept) == len(blocks):
        return False
    text = header.rstrip("\n") + "\n\n" + "\n".join(b.rstrip("\n") + "\n" for _, b in kept)
    backup = path.with_name(path.name + time.strftime(".bak-%Y%m%d-%H%M%S"))
    backup.write_text(old, encoding="utf-8")
    if kept:
        path.write_text(text, encoding="utf-8")
    else:
        path.unlink()
    return True

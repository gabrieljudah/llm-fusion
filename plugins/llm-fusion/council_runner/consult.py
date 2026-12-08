"""Consult mode ("Fusion advisors") — the Mixture-of-Agents shape.

One model is the WORKER: it does all the writing and acting. The other models
are ADVISORS: they read a packet of the worker's progress and each send back a
short note. Every advisor gets the SAME brief (prompts/advisor_consult.md) —
no roles, no lenses — so the only thing that differs between seats is the
model. The worker reads the notes as "Advisor A / B" (the existing seal:
shuffled letters, mapping kept in the run folder) and combines them.

A COUNCIL is only: worker model + advisor models + rhythm. Councils live in
councils.yaml and are validated here, not by model_catalog (whose 3-models /
2-providers rule belongs to the older sealed advise/execute modes).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .adapters import get_adapter
from .core import (
    AgentResult,
    AgentSpec,
    RunPaths,
    Status,
    load_yaml,
    render,
    strip_self_identification,
)
from .orchestrator import (
    CouncilError,
    _parse_retry_after,
    _run_one_agent,
    anonymize_and_write,
    now_iso,
    write_meta,
)

# Advisor children carry this in their environment. The plugin's hooks exit at
# once when they see it, so an advisor can never start its own advisors.
CHILD_ENV = "FUSION_ADVISOR_CHILD"

# Advisor seats allowed in consult mode. No Grok (Gabriel, 28 Nov 2026). No
# `gemini` CLI either: it is dead for plan sign-ins; Gemini comes through the
# member's own, unmodified `agy` (Antigravity CLI) in headless mode, which
# Google's Antigravity terms (section 6) permit since 1 Dec 2026.
CONSULT_CLIS = ("claude", "codex", "antigravity")
# Who can be the worker, i.e. which app the live session runs in: Claude Code,
# Antigravity (so a Gemini model can lead), Codex (1.7) or Hermes (1.7). A
# Hermes worker runs whatever model Hermes is set to; its seat may say `any`.
WORKER_CLIS = ("claude", "antigravity", "codex", "hermes")
WORKER_HOST_NAMES = {"claude": "Claude Code", "antigravity": "Antigravity",
                     "codex": "Codex", "hermes": "Hermes"}
# The member's own councils live here, outside the install folder, so an
# update of llm-fusion never touches them. `advisors pick` writes this file.
MEMBER_COUNCILS_FILE = "my-councils.yaml"
ANY_MODEL = "any"
_RESERVED = ("defaults", "fanout", "later")
_FANOUT_RE = re.compile(r"^every_n:(\d+)$")
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
# Effort words. The apps list their own (codex debug models: low..ultra;
# claude --help: low..max; Gemini: the tier in the model id). The pick and the
# question flow read them live; the loader only checks the shape, and the
# one real call at switch-on is what proves an app accepts the level.
EFFORT_ORDER = ("minimal", "low", "medium", "high", "xhigh", "max", "ultra")
_EFFORTS = EFFORT_ORDER
_EFFORT_WORD_RE = re.compile(r"^[a-z][a-z0-9]{1,15}$")
# Advisors work in twos or more (Gabriel, 7 Dec 2026). Four is the top.
MIN_ADVISORS = 2
MAX_ADVISORS = 4
TOO_MANY_LINE = "You can use up to four advisors. Pick a smaller set."
REPEAT_LINE = "Each advisor needs a different model. Pick another model."
ONE_ADVISOR_LINE = "Advisors work in twos or more. Pick one more advisor."
DEFAULT_FANOUT = "every_n:3"

# additionalContext from a Claude Code hook is capped at 10,000 characters.
# Past the cap Claude Code swaps the text for a file path + 2,000-char preview,
# so the notes block is always built to stay under it.
MAX_CONTEXT_CHARS = 9500

# With a time budget (see run_consult): the shortest try worth starting, and the
# longest wait before a retry.
_MIN_TRY_SEC = 10
_RETRY_WAIT_CAP = 30


# --------------------------------------------------------------------------- #
# Councils (presets)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Seat:
    cli: str
    model: str
    effort: Optional[str] = None

    @property
    def route(self) -> str:
        return f"{self.cli}/{self.model}"


@dataclass(frozen=True)
class Council:
    name: str
    worker: Seat
    advisors: tuple
    fanout: str = DEFAULT_FANOUT
    later: Optional[str] = None      # reason this council is not switched on yet
    source: str = "shipped"          # "shipped" (councils.yaml) or "yours" (my-councils.yaml)

    @property
    def enabled(self) -> bool:
        return self.later is None

    @property
    def fanout_kind(self) -> str:
        return parse_fanout(self.fanout)[0]

    @property
    def every_n(self) -> Optional[int]:
        return parse_fanout(self.fanout)[1]

    @property
    def host(self) -> str:
        """Which app the worker session runs in: 'claude' or 'antigravity'."""
        return self.worker.cli

    def describe(self) -> str:
        adv = " + ".join(f"{s.model} ({s.effort})" if s.effort else s.model for s in self.advisors)
        where = WORKER_HOST_NAMES.get(self.worker.cli, self.worker.cli)
        worker = (("the model Hermes is set to" if self.worker.cli == "hermes"
                   else "whatever model this session runs") if self.worker.model == ANY_MODEL
                  else self.worker.model)
        mine = " [yours]" if self.source == "yours" else ""
        return (f"{self.name}{mine}: worker {worker} (in {where}); "
                f"advisors {adv}; rhythm {self.fanout}")


def same_model(live: Optional[str], wanted: Optional[str]) -> bool:
    """Is the live session running the council's worker model? Tolerates a
    provider prefix (`anthropic/claude-fable-5-2`), a Claude Code alias
    (`fable`), a Gemini effort suffix and the Hermes `any`."""
    if not live or not wanted or wanted == ANY_MODEL:
        return True
    a, b = live.strip().lower(), wanted.strip().lower()
    a = a.rsplit("/", 1)[-1]
    if a == b:
        return True
    if "-" not in b:                         # an alias such as `fable` or `opus`
        return b in a.split("-")
    strip = re.compile(r"-(low|medium|high|xhigh)$")
    return strip.sub("", a) == strip.sub("", b)


def parse_fanout(value) -> tuple:
    """'user_turn' | 'every_n:N' | 'manual' -> (kind, N or None)."""
    text = str(value or "").strip()
    if text in ("user_turn", "manual"):
        return text, None
    m = _FANOUT_RE.match(text)
    if m and int(m.group(1)) >= 1:
        return "every_n", int(m.group(1))
    raise CouncilError(
        f"bad fanout {text!r}: use user_turn, every_n:N (N >= 1) or manual")


def _is_grok(seat: dict) -> bool:
    return "grok" in str(seat.get("cli", "")).lower() or "grok" in str(seat.get("model", "")).lower()


def _parse_seat(council: str, raw) -> tuple:
    if not isinstance(raw, dict):
        raise CouncilError(f"council {council}: each seat must be an inline {{ }} mapping, got {raw!r}")
    kind = str(raw.get("seat") or "").strip()
    cli = str(raw.get("cli") or "").strip()
    model = str(raw.get("model") or "").strip()
    if kind not in ("worker", "advisor"):
        raise CouncilError(f"council {council}: seat must be worker or advisor, got {kind!r}")
    if _is_grok(raw):
        raise CouncilError(
            f"council {council}: Grok is not allowed in consult councils "
            "(Gabriel's ruling, 28 Nov 2026)")
    allowed = WORKER_CLIS if kind == "worker" else CONSULT_CLIS
    if cli not in allowed:
        raise CouncilError(
            f"council {council}: unsupported cli {cli!r} for a consult {kind} seat "
            f"(allowed: {', '.join(allowed)})")
    if not model:
        raise CouncilError(f"council {council}: a {kind} seat has no model")
    if model == ANY_MODEL and kind != "worker":
        raise CouncilError(f"council {council}: model `{ANY_MODEL}` is only for the worker seat "
                           "(the main agent: whatever model the session you type into runs)")
    effort = raw.get("effort")
    if effort is not None and not _EFFORT_WORD_RE.match(str(effort)):
        raise CouncilError(f"council {council}: effort must be one word the app lists "
                           f"(like {', '.join(_EFFORTS)}), got {effort!r}")
    return kind, Seat(cli=cli, model=model, effort=str(effort) if effort else None)


def member_councils_path() -> Path:
    """The member's own councils file: ~/.llm-council/my-councils.yaml (or
    under $FUSION_ADVISORS_HOME). Same home the advisors' state uses."""
    base = os.environ.get("FUSION_ADVISORS_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".llm-council"
    return root / MEMBER_COUNCILS_FILE


def load_all_councils(shipped_path: Path, member_path: Optional[Path] = None) -> tuple:
    """The shipped councils plus the member's own (my-councils.yaml). A member
    council with a shipped name is refused loudly, never silently swapped.
    A broken member file is reported by name, so the member knows which file."""
    councils, defaults = load_councils(shipped_path)
    mine_path = member_path if member_path is not None else member_councils_path()
    if not mine_path.exists():
        return councils, defaults
    try:
        mine, _ = load_councils(mine_path, source="yours")
    except CouncilError as e:
        raise CouncilError(f"your own councils file {mine_path} has a problem: {e}") from None
    except Exception as e:                    # bad YAML shape
        raise CouncilError(f"your own councils file {mine_path} could not be read: {e}") from None
    clash = sorted(set(mine) & set(councils))
    if clash:
        raise CouncilError(
            f"your own councils file {mine_path} reuses a shipped name ({', '.join(clash)}). "
            "Rename it there, or pick again with `advisors pick`.")
    councils.update(mine)
    return councils, defaults


def load_councils(path: Path, source: str = "shipped") -> tuple:
    """Read councils.yaml -> ({name: Council}, defaults dict). Raises
    CouncilError with a plain reason on any bad preset."""
    if not path.exists():
        raise CouncilError(f"councils file not found at {path}")
    data = load_yaml(path)
    if not isinstance(data, dict):
        raise CouncilError(f"{path} is not a valid mapping")
    defaults = data.get("defaults") or {}
    overrides = data.get("fanout") or {}
    later = data.get("later") or {}
    for label, block in (("defaults", defaults), ("fanout", overrides), ("later", later)):
        if not isinstance(block, dict):
            raise CouncilError(f"{path.name}: '{label}:' must be a map")
    default_fanout = str(defaults.get("fanout") or DEFAULT_FANOUT)
    parse_fanout(default_fanout)

    councils: dict = {}
    for name, seats in data.items():
        if name in _RESERVED:
            continue
        if not _NAME_RE.match(str(name)):
            raise CouncilError(f"bad council name {name!r}: use lowercase letters, digits and dashes")
        if not isinstance(seats, list) or not seats:
            raise CouncilError(f"council {name}: needs a list of seats")
        workers, advisors = [], []
        for raw in seats:
            kind, seat = _parse_seat(name, raw)
            (workers if kind == "worker" else advisors).append(seat)
        if len(workers) != 1:
            raise CouncilError(f"council {name}: needs exactly one worker seat, has {len(workers)}")
        if not advisors:
            raise CouncilError(f"council {name}: needs at least one advisor seat")
        fanout = str(overrides.get(name) or default_fanout)
        parse_fanout(fanout)
        reason = later.get(name)
        if len(advisors) < MIN_ADVISORS:
            reason = ONE_ADVISOR_LINE           # loaded, so the file still works, but never switched on
        elif len(advisors) > MAX_ADVISORS:
            reason = TOO_MANY_LINE
        elif any(a.cli == b.cli and (same_model(a.model,b.model) or same_model(b.model,a.model))
                 for i,a in enumerate(advisors) for b in advisors[i+1:]):
            reason = REPEAT_LINE
        councils[name] = Council(
            name=name, worker=workers[0], advisors=tuple(advisors),
            fanout=fanout, later=str(reason) if reason else None, source=source)
    for name in list(overrides) + list(later):
        if name not in councils:
            raise CouncilError(f"{path.name}: '{name}' is named under fanout:/later: but is not a council")
    if not councils:
        raise CouncilError(f"{path} has no councils")
    return councils, defaults


def get_council(councils: dict, name: str) -> Council:
    council = councils.get(name)
    if council is None:
        live = ", ".join(n for n, c in councils.items() if c.enabled)
        raise CouncilError(f"no council named {name!r}. Councils you can use: {live}")
    if not council.enabled:
        if council.later in (ONE_ADVISOR_LINE, TOO_MANY_LINE, REPEAT_LINE):
            raise CouncilError(council.later)
        raise CouncilError(f"council {name!r} is not switched on yet: {council.later}")
    return council


def load_advisor_prompt(project_root: Path) -> str:
    f = project_root / "prompts" / "advisor_consult.md"
    if not f.exists():
        raise CouncilError("missing prompt template: prompts/advisor_consult.md")
    text = f.read_text(encoding="utf-8")
    if "{{PACKET}}" not in text:
        raise CouncilError("prompts/advisor_consult.md has no {{PACKET}} placeholder")
    return text


def advisor_specs(council: Council) -> list:
    """One AgentSpec per advisor seat. The name is only a private folder label;
    the worker never sees it."""
    return [
        AgentSpec(name=f"advisor-{i}-{seat.cli}", cli=seat.cli, model=seat.model,
                  role="-", effort=seat.effort)
        for i, seat in enumerate(council.advisors, 1)
    ]


# --------------------------------------------------------------------------- #
# One check-in
# --------------------------------------------------------------------------- #
@dataclass
class ConsultOutcome:
    council: Council
    paths: RunPaths
    notes: dict                       # letter -> note text (worker-facing)
    results: list                     # every AgentResult, in seat order
    wall_s: float = 0.0
    label: str = ""
    failed: list = field(default_factory=list)

    @property
    def arrived(self) -> int:
        return len(self.notes)

    @property
    def asked(self) -> int:
        return len(self.results)


def failure_reason(res: AgentResult) -> str:
    """The most useful one line about why a seat failed."""
    for blob in (res.stderr, res.raw):
        for line in (blob or "").splitlines():
            s = line.strip()
            if re.match(r"^(ERROR|error)\b[:\s]", s):
                return s[:240]
    try:
        data = json.loads(res.raw)
        if isinstance(data, dict):
            for key in ("error", "result"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip().splitlines()[0][:240]
    except Exception:
        pass
    return (res.error_detail or res.status.value)[:240]


def _safe(text: str, limit: int = 24) -> str:
    return (re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-")[:limit]) or "x"


def create_consult_folder(base: Path, council: str, label: str) -> RunPaths:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    stem = f"{stamp}-consult-{_safe(council)}-{_safe(label)}"
    run_dir, n = base / stem, 1
    while run_dir.exists():
        n += 1
        run_dir = base / f"{stem}-{n}"
    paths = RunPaths(run_dir)
    paths.answers.mkdir(parents=True, exist_ok=False)
    paths.private.mkdir(parents=True, exist_ok=True)
    (run_dir / "mode.txt").write_text("consult\n", encoding="utf-8")
    return paths


def _write_seat(agent_dir: Path, res: AgentResult) -> None:
    (agent_dir / "stdout.txt").write_text(res.raw, encoding="utf-8")
    (agent_dir / "stderr.txt").write_text(res.stderr, encoding="utf-8")
    (agent_dir / "result.json").write_text(json.dumps(res.to_dict(), indent=2), encoding="utf-8")
    if res.answer:
        (agent_dir / "answer.md").write_text(res.answer, encoding="utf-8")


async def run_consult(council: Council, packet: str, *, prompt_template: str,
                      runs_base: Path, login_path: Optional[str],
                      timeout: int = 240, retries: int = 1, label: str = "manual",
                      extra_meta: Optional[dict] = None, quiet: bool = False,
                      budget_sec: Optional[int] = None) -> ConsultOutcome:
    """Send the ONE shared advisor prompt + packet to every advisor in parallel.
    Never raises because an advisor failed: it returns what arrived and records
    who failed (loud, like Hermes `degraded_reference_policy: loud`).

    `budget_sec` is a hard limit for the WHOLE check-in. A hook that calls this
    is killed at its own timeout, and a killed hook hands the worker nothing. So
    with a budget no try runs past it, and a retry that would not fit is not
    started: that advisor is reported as failed instead."""
    packet = packet.strip()
    if not packet:
        raise CouncilError("the packet is empty; nothing to ask the advisors")
    runs_base.mkdir(parents=True, exist_ok=True)
    paths = create_consult_folder(runs_base, council.name, label)
    prompt = render(prompt_template, PACKET=packet)
    (paths.root / "packet.md").write_text(packet + "\n", encoding="utf-8")
    (paths.root / "prompt.md").write_text(prompt, encoding="utf-8")
    specs = advisor_specs(council)
    write_meta(paths, mode="consult", council=council.name, label=label, status="running",
               started=now_iso(), fanout=council.fanout,
               worker={"cli": council.worker.cli, "model": council.worker.model},
               advisors=[{"seat": s.name, "cli": s.cli, "model": s.model, "effort": s.effort}
                         for s in specs],
               packet_chars=len(packet), budget_sec=budget_sec, **(extra_meta or {}))
    if not quiet:
        print(f"  asking {len(specs)} advisors in parallel "
              f"[{', '.join(s.model for s in specs)}]...", file=sys.stderr, flush=True)

    deadline = (time.monotonic() + budget_sec) if budget_sec else None

    async def ask(adapter, spec: AgentSpec, agent_dir: Path) -> AgentResult:
        if deadline is None:
            return await _run_one_agent(
                adapter, prompt=prompt, model=spec.model, workdir=agent_dir,
                timeout=timeout, retries=retries, role_text=None, role_path=None)
        attempts = 0
        while True:
            attempts += 1
            left = max(deadline - time.monotonic(), _MIN_TRY_SEC)
            res = await _run_one_agent(
                adapter, prompt=prompt, model=spec.model, workdir=agent_dir,
                timeout=int(min(timeout, left)), retries=0, role_text=None, role_path=None)
            res.attempts = attempts
            if res.ok or attempts > retries or not res.status.is_retryable:
                return res
            wait = _parse_retry_after(res.stderr + res.raw)
            wait = min(wait if wait is not None else 2 ** attempts + 1, _RETRY_WAIT_CAP)
            if deadline - time.monotonic() - wait < _MIN_TRY_SEC:
                return res                  # no room left for another try
            await asyncio.sleep(wait)

    async def one(spec: AgentSpec) -> AgentResult:
        agent_dir = paths.agent_dir(spec.name)
        agent_dir.mkdir(parents=True, exist_ok=True)
        try:
            adapter = get_adapter(spec, login_path)
            res = await ask(adapter, spec, agent_dir)
        except Exception as e:  # one broken seat must not sink the others
            res = AgentResult(name=spec.name, cli=spec.cli, model=spec.model,
                              status=Status.ERROR, error_detail=f"{type(e).__name__}: {e}")
        _write_seat(agent_dir, res)
        if not quiet:
            mark = "✓" if res.ok else "✗"
            print(f"  {mark} {spec.cli}/{spec.model} → {res.status.value} ({res.duration_s}s)",
                  file=sys.stderr, flush=True)
        return res

    start = time.monotonic()
    had = os.environ.get(CHILD_ENV)
    os.environ[CHILD_ENV] = "1"       # inherited by every advisor child
    try:
        results = list(await asyncio.gather(*[one(s) for s in specs]))
    finally:
        if had is None:
            os.environ.pop(CHILD_ENV, None)
        else:
            os.environ[CHILD_ENV] = had
    wall = round(time.monotonic() - start, 2)

    ok = [r for r in results if r.ok]
    failed = [r for r in results if not r.ok]
    notes: dict = {}
    if ok:
        seed = int.from_bytes(hashlib.sha1(paths.root.name.encode()).digest()[:4], "big")
        notes = anonymize_and_write(ok, paths, seed, scrub=strip_self_identification)
    else:
        paths.mapping_file.write_text("{}", encoding="utf-8")
    outcome = ConsultOutcome(council=council, paths=paths, notes=notes, results=results,
                             wall_s=wall, label=label, failed=failed)
    (paths.root / "notes.md").write_text(format_notes(outcome), encoding="utf-8")
    write_meta(
        paths, ended=now_iso(), wall_s=wall,
        status="complete" if not failed else ("degraded" if ok else "failed"),
        notes_arrived=len(ok), notes_asked=len(results),
        seats=[{"seat": r.name, "cli": r.cli, "model": r.model, "status": r.status.value,
                "duration_s": r.duration_s, "attempts": r.attempts,
                "answer_chars": len(r.answer),
                "error": "" if r.ok else failure_reason(r)} for r in results],
        failed=[f"{r.cli}/{r.model}: {r.status.value} — {failure_reason(r)}" for r in failed])
    return outcome


# --------------------------------------------------------------------------- #
# What the worker (and the user) are shown
# --------------------------------------------------------------------------- #
def _fit(text: str, budget: int) -> str:
    text = text.strip()
    if len(text) <= budget:
        return text
    marker = "\n[... middle of this note cut to fit; the full note is saved in the check-in folder ...]\n"
    keep = max(budget - len(marker), 200)
    head = keep * 2 // 3
    return text[:head].rstrip() + marker + text[len(text) - (keep - head):].lstrip()


def format_notes(outcome: ConsultOutcome, *, max_chars: int = MAX_CONTEXT_CHARS,
                 extra_lines: Optional[list] = None) -> str:
    """The block the worker reads. Model names never appear in it: notes are
    lettered, and a failure is given as a count. Always under max_chars."""
    council = outcome.council
    head = [
        f"FUSION ADVISORS — check-in ({council.name} council, "
        f"{outcome.arrived} of {outcome.asked} notes arrived).",
        "These notes come from advisor models that read your work so far. They got the "
        "same brief, they cannot act, and they cannot see each other. Treat them as advice "
        "to weigh, not orders: take the strong points, cover what you had not thought of, "
        "drop what is wrong, and keep following the user's own instructions.",
    ]
    if outcome.failed:
        head.append(
            f"LOUD: {len(outcome.failed)} of {outcome.asked} advisors FAILED this check-in. "
            "Tell the user in one plain line that an advisor failed"
            + ("; you are working without advice until the next check-in."
               if not outcome.notes else "; the notes below are incomplete."))
    for line in extra_lines or []:
        head.append(line)
    header = "\n\n".join(head)
    if not outcome.notes:
        return header[:max_chars]
    n = len(outcome.notes)
    overhead = len(header) + n * 24 + 8
    budget = max((max_chars - overhead) // n, 300)
    parts = [header]
    for letter, text in outcome.notes.items():
        parts.append(f"### Advisor {letter}\n{_fit(text, budget)}")
    return "\n\n".join(parts)[:max_chars]


def failure_lines(outcome: ConsultOutcome) -> list:
    """For the USER (stderr / hook systemMessage): names the model that failed."""
    return [f"ADVISOR FAILED: {r.cli}/{r.model} — {r.status.value}: {failure_reason(r)}"
            for r in outcome.failed]


# --------------------------------------------------------------------------- #
# Keeper: ping the council's advisor routes for real
# --------------------------------------------------------------------------- #
async def ping_routes(council: Council, login_path: Optional[str], runs_base: Path,
                      timeout: int = 120) -> list:
    """One real 'reply READY' call per distinct advisor route. This is the
    keeper for model ids and sign-ins: it runs every time advisors are switched
    on, so a dead id or a signed-out CLI fails at that moment, not mid-job."""
    seen: dict = {}
    for spec in advisor_specs(council):
        seen.setdefault((spec.cli, spec.model), spec)

    async def one(spec: AgentSpec) -> AgentResult:
        wd = runs_base / ".doctor" / spec.cli / _safe(spec.model, 60)
        wd.mkdir(parents=True, exist_ok=True)
        try:
            adapter = get_adapter(spec, login_path)
            return await adapter.invoke("Reply with only the word READY.",
                                        model=spec.model, workdir=wd, timeout=timeout)
        except Exception as e:
            return AgentResult(name=spec.name, cli=spec.cli, model=spec.model,
                               status=Status.ERROR, error_detail=f"{type(e).__name__}: {e}")

    had = os.environ.get(CHILD_ENV)
    os.environ[CHILD_ENV] = "1"
    try:
        return list(await asyncio.gather(*[one(s) for s in seen.values()]))
    finally:
        if had is None:
            os.environ.pop(CHILD_ENV, None)
        else:
            os.environ[CHILD_ENV] = had


def print_ping(results: list) -> bool:
    all_ok = True
    for r in results:
        if r.ok:
            print(f"  ✓ {r.cli}/{r.model}: answered ({r.duration_s}s)")
        else:
            all_ok = False
            print(f"  ✗ {r.cli}/{r.model}: {r.status.value} — {failure_reason(r)}")
    return all_ok

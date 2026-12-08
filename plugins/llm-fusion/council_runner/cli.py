"""Command-line entry: `python -m council_runner --mode advise --brief "..."`,
plus `--doctor` readiness. Thin — real work is in flows/orchestrator."""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from .adapters import SUPPORTED_CLIS, get_adapter
from .core import AgentSpec, Status
from .model_catalog import BY_KEY, DEFAULT_MODEL_KEYS, MODEL_CHOICES, model_help, select_models
from .flows import run_advise, run_execute
from .orchestrator import (
    CouncilError,
    get_login_path,
    load_prompts,
    load_roster,
)

# repo root = parent of this package (holds agents.yaml, roles/, prompts/).
# Self-locating: works whether run from a git checkout or an installed plugin dir.
PKG_ROOT = Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    """Persistent, writable location for runs + member config. NOT the plugin
    dir — that's read-only and wiped on plugin update. Honors ${CLAUDE_PLUGIN_DATA}
    when set (Claude Code plugin host), else ~/.llm-council."""
    base = os.environ.get("CLAUDE_PLUGIN_DATA")
    return (Path(base) if base else Path.home() / ".llm-council")


def _load_local_env(path: Path) -> None:
    """Load KEY=VALUE lines from a gitignored .env.local into os.environ
    (setdefault — never overrides an explicitly-exported value). This is how
    CLAUDE_CODE_OAUTH_TOKEN (from `claude setup-token`) reaches the claude child
    without exporting it in the shell. The file never leaves the machine."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, val)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="council_runner",
        description="Sealed multi-model LLM council runner (advise / execute).",
    )
    p.add_argument("--mode", choices=["advise", "execute", "consult"],
                   help="advise = decision memo; execute = plan -> spec -> build; "
                        "consult = advisors read a packet and each send a note (MoA style)")
    p.add_argument("--council", default=None,
                   help="consult mode: the council preset from councils.yaml (e.g. daily)")
    p.add_argument("--packet-file", default=None,
                   help="consult mode: file holding the packet the advisors read ('-' = stdin)")
    p.add_argument("--councils", default=str(PKG_ROOT / "councils.yaml"),
                   help="consult mode: path to councils.yaml (your own ~/.llm-council/my-councils.yaml "
                        "is read as well)")
    p.add_argument("--list-councils", action="store_true",
                   help="show the consult councils (worker, advisors, rhythm), then exit")
    p.add_argument("--brief", help="the question (advise) or goal (execute)")
    p.add_argument("--judge", choices=["handoff", "auto"], default=None,
                   help="handoff = main session judges (default); auto = self-contained CLI judge")
    p.add_argument("--workspace", default=None,
                   help="execute mode: dir copied into the sandbox as the executor's writable root")
    p.add_argument("--agents", default=str(PKG_ROOT / "agents.yaml"),
                   help="path to agents.yaml")
    p.add_argument("--runs-dir", default=None,
                   help="where run folders are created (persistent, outside the plugin dir)")
    p.add_argument(
        "--model", dest="models", action="append",
        choices=list(BY_KEY),
        help="model to include; repeat to choose 3+ models. Default: all current models. " + model_help(),
    )
    p.add_argument("--list-models", action="store_true",
                   help="show selectable model labels and provider CLI IDs, then exit")
    p.add_argument("--doctor", action="store_true", help="report per-CLI readiness and exit")
    p.add_argument("--ping", action="store_true",
                   help="with --doctor: fire one real round-1 call per CLI to prove the live path")
    return p


def _doctor(roster, project_root: Path, login_path: str, runs_dir: Path, ping: bool) -> int:
    print("council doctor — per-CLI readiness\n")
    seen: dict[str, AgentSpec] = {}
    for a in roster.advise_agents + roster.execute_agents:
        seen.setdefault(a.cli, a)
    selected_routes: list[AgentSpec] = []
    all_specs = roster.advise_agents + roster.execute_agents
    for key in roster.selected_models:
        choice = BY_KEY[key]
        selected_routes.append(next(
            spec for spec in all_specs
            if (spec.cli, spec.model) == (choice.cli, choice.model)
        ))
    all_ready = True
    for cli in SUPPORTED_CLIS:
        spec = seen.get(cli) or AgentSpec(name=cli, cli=cli, model="?", role="-")
        adapter = get_adapter(spec, login_path)
        installed = adapter.installed()
        authed, detail = adapter.auth_check() if installed else (False, "not installed")
        ready = installed and authed
        in_roster = cli in seen
        mark = "✓" if ready else "✗"
        where = f" @ {adapter.binary}" if installed else ""
        roster_note = "" if in_roster else "  (not in roster)"
        print(f"  {mark} {cli:<12} installed={installed}  authed={authed}{where}")
        print(f"        {detail}{roster_note}")
        if ping and ready and in_roster:
            for route_spec in (s for s in selected_routes if s.cli == cli):
                res = asyncio.run(_ping_one(adapter, route_spec, runs_dir))
                pmark = "✓" if res.status == Status.OK else "✗"
                print(f"        {pmark} ping {route_spec.model}: {res.status.value}"
                      + (f" — {res.error_detail}" if res.status != Status.OK else f" ({res.duration_s}s)"))
                if res.status != Status.OK:
                    ready = False
        if in_roster and not ready:
            all_ready = False

    a_models = sorted({a.model for a in roster.advise_agents})
    e_models = sorted({a.model for a in roster.execute_agents})
    print(f"\n  advise council:  {len(roster.advise_agents)} agents / "
          f"{len(a_models)} models: {', '.join(a_models)}")
    print(f"  execute build-off: {len(roster.execute_agents)} agents / "
          f"{len(e_models)} models: {', '.join(e_models)}")
    print(f"  judge backend: {roster.judge.get('backend', 'handoff')}  "
          f"executor: {roster.executor.get('cli')}/{roster.executor.get('model')}")
    print(f"  selected models: {', '.join(roster.selected_models)}")
    print(f"\n  overall: {'READY' if all_ready else 'NOT READY — fix the ✗ rows above'}")
    return 0 if all_ready else 1


async def _ping_one(adapter, spec: AgentSpec, runs_dir: Path):
    safe_model = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in spec.model)
    wd = runs_dir / ".doctor" / spec.cli / safe_model
    wd.mkdir(parents=True, exist_ok=True)
    return await adapter.invoke("Reply with only the word READY.",
                                model=spec.model, workdir=wd, timeout=90)


def main(argv: list[str] | None = None) -> int:
    # persistent config home first (members keep their token here), then the
    # plugin/repo dir (dev convenience). setdefault => first one wins.
    _load_local_env(data_dir() / ".env.local")
    _load_local_env(PKG_ROOT / ".env.local")
    args = build_parser().parse_args(argv)
    agents_yaml = Path(args.agents).expanduser().resolve()
    project_root = agents_yaml.parent
    consult = args.mode == "consult" or args.list_councils or (args.doctor and args.council)
    if args.runs_dir:
        runs_dir = Path(args.runs_dir).expanduser().resolve()
    elif consult:
        from .advisors import runs_dir as advisors_runs_dir
        runs_dir = advisors_runs_dir()      # fixed home: hook and CLI must agree
    else:
        runs_dir = (data_dir() / "council-runs").expanduser().resolve()
    login_path = get_login_path()

    if consult:
        try:
            return _consult_main(args, project_root, login_path, runs_dir)
        except CouncilError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2

    if args.list_models:
        print("Selectable LLM Fusion models:\n")
        for choice in MODEL_CHOICES:
            default = "  [default]" if choice.key in DEFAULT_MODEL_KEYS else ""
            print(f"  {choice.key:<14} {choice.provider}: {choice.display} -> {choice.cli}/{choice.model}{default}")
        return 0

    try:
        roster = load_roster(agents_yaml)
        roster = select_models(roster, args.models)
        prompts = load_prompts(project_root)
    except (CouncilError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    if args.doctor:
        return _doctor(roster, project_root, login_path, runs_dir, args.ping)

    if not args.mode:
        print("error: --mode {advise|execute} is required (or use --doctor)", file=sys.stderr)
        return 2
    if not args.brief or not args.brief.strip():
        print("error: --brief is required", file=sys.stderr)
        return 2

    backend = args.judge or roster.judge.get("backend", "handoff")
    if backend == "auto" and not roster.judge.get("cli"):
        print("error: --judge auto requires selecting Fable 5.1 (the Claude judge seat)", file=sys.stderr)
        return 2
    if backend == "auto" and args.mode == "execute" and not roster.executor.get("cli"):
        print("error: auto execute requires selecting GPT-6 Astra (the codex executor seat)", file=sys.stderr)
        return 2
    if backend == "auto" and args.mode == "execute" and not roster.auditor.get("cli"):
        print("error: auto execute requires selecting Grok 4.6 for the independent audit", file=sys.stderr)
        return 2
    workspace = Path(args.workspace).expanduser().resolve() if args.workspace else None
    runs_dir.mkdir(parents=True, exist_ok=True)

    try:
        if args.mode == "advise":
            paths = asyncio.run(run_advise(roster, project_root, login_path, prompts,
                                           args.brief, runs_dir, backend))
        else:
            paths = asyncio.run(run_execute(roster, project_root, login_path, prompts,
                                            args.brief, runs_dir, backend, workspace))
    except CouncilError as e:
        print(f"\ncouncil aborted: {e}", file=sys.stderr)
        return 1

    _print_outcome(paths, backend, args.mode)
    return 0


def _consult_main(args, project_root: Path, login_path: str, runs_dir: Path) -> int:
    """--mode consult / --list-councils / --doctor --council <name>."""
    from . import consult as c
    councils, defaults = c.load_all_councils(Path(args.councils).expanduser().resolve())
    if args.list_councils:
        print("Fusion advisors — councils (worker + advisors, same brief for every advisor):\n")
        for council in councils.values():
            flag = "" if council.enabled else f"   [not switched on yet: {council.later}]"
            print(f"  {council.describe()}{flag}")
        return 0
    if not args.council:
        print("error: --council <name> is required for consult mode "
              "(see --list-councils)", file=sys.stderr)
        return 2
    council = c.get_council(councils, args.council)
    if args.doctor:
        print(f"council doctor — advisor routes of '{council.name}'\n  {council.describe()}")
        hook_ok = True
        if council.host == "antigravity":
            from .advisors import agy_plugin_check
            hook_ok, lines = agy_plugin_check(login_path)
            print("\n".join(lines))
        if not args.ping:
            for spec in c.advisor_specs(council):
                adapter = get_adapter(spec, login_path)
                mark = "✓" if adapter.installed() else "✗"
                print(f"  {mark} {spec.cli}/{spec.model} installed={adapter.installed()}"
                      "  (add --ping for one real call per route)")
            return 0 if hook_ok else 1
        ok = c.print_ping(asyncio.run(c.ping_routes(council, login_path, runs_dir))) and hook_ok
        print(f"\n  overall: {'READY' if ok else 'NOT READY — fix the ✗ rows above'}")
        return 0 if ok else 1
    if not args.packet_file:
        print("error: --packet-file <path> is required for consult mode", file=sys.stderr)
        return 2
    packet = (sys.stdin.read() if args.packet_file == "-"
              else Path(args.packet_file).expanduser().read_text(encoding="utf-8"))
    outcome = asyncio.run(c.run_consult(
        council, packet, prompt_template=c.load_advisor_prompt(project_root),
        runs_base=runs_dir, login_path=login_path,
        timeout=int(defaults.get("advisor_timeout_sec", 240)),
        retries=int(defaults.get("retries", 1)), label="manual"))
    for line in c.failure_lines(outcome):          # loud, on stderr, names the model
        print(line, file=sys.stderr)
    print(c.format_notes(outcome))                 # stdout: lettered notes, no model names
    print(f"\nrun: {outcome.paths.root}", file=sys.stderr)
    return 0 if outcome.notes else 1


def _print_outcome(paths, backend: str, mode: str) -> None:
    print(f"\nrun: {paths.root}")
    if backend == "auto":
        print(f"report: {paths.final_report}")
    else:
        print(f"answers: {paths.answers}")
        print(f"judge instructions: {paths.root / 'JUDGE_INSTRUCTIONS.md'}")
        print("status: awaiting-judge — the main session now synthesizes the verdict.")

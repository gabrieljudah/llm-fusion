# LLM Fusion — Sealed Multi-Model Council Runner

One prompt → **Claude Fable 5.1 + Codex GPT-6 Astra + Grok 4.6 answer independently** (sealed, no cross-talk) → answers anonymized → a **Judge** synthesizes. Two modes:

- **advise (council):** members give views → Judge → decision memo.
- **execute (fusion):** members each *plan* → Judge synthesizes one execution spec → it gets built (by you, or by a sandboxed executor) → audited.

The core value is the **seal**: in Round 1 no model sees another's answer and no prior run carries forward, so you get genuine independent multi-model judgment instead of one model's bias. Runs entirely on your local authenticated CLIs — no API keys, no OpenRouter.

## New in 1.7.1: one command that asks

In Claude Code, Hermes, Codex or Antigravity, type `/fusion-advisors` alone as the whole message (`/fusion-advisor` works too; in Codex type `fusion-advisors`, no slash). It asks one numbered question at a time, and the member answers with one number:

```text
Advisor 1: which model?
1  Gemini 4 Neon
2  Gemini 4 Carbon
3  GPT-6.2 Astra
4  Claude Opus 5.5
5  Claude Fable 5.2
Reply with one number.
Anything else you type goes to your main agent as usual.
```

- **Which model:** the models found on this machine, read from each app now. A model whose app is missing is listed as not available, with the reason.
- **How hard should it think:** only the levels that one model offers, read per model (Gemini tiers in the `agy models` ids, Codex `supported_reasoning_levels` from `codex debug models`, Claude `supportedEffortLevels` from Claude Code's own model list), under the app's own names. No default. A model whose levels cannot be read is listed as not available.
- **Advisor 2** the same way (a model already advising is left out), then `1 Switch on · 2 Add advisor 3` (or `2 Cancel` when nothing more can be added). Two to four advisors; it never switches on with one. The first time in each app, the switch-on question also carries a `Privacy:` line saying what the advisor apps will read.
- **Switch on** makes one real call per advisor, then prints two lines: who advises at which effort, and when notes arrive (start of each message from the next one, and after every third step). A failed advisor means nothing switches on.
- Used before in that app: `1 Same as last time` comes first. While on: `1 Switch off · 2 Ask now · 3 Change advisors`.
- In Claude Code and Hermes, a question with two to four choices is asked with the app's own picker (Claude Code's AskUserQuestion; Hermes' `ctx.ask_choice`). Longer lists, and Codex and Antigravity, use the numbered text.
- A reply that is not an answer goes to the main agent untouched, and the questions are dropped.
- Plain words still work: `/fusion-advisors Astra xhigh and Neon high`. So do the old lines (`on <name>`, `off`, `status`, `ask-now`).

The questions live in `council_runner/menu.py`. From a shell: `python3 -m council_runner.advisors menu --host <app> --session-id <id> [--answer <reply>] [--json]`.

## New in 1.7: Claude Code, Hermes or Codex as the main agent

```bash
python3 -m council_runner.advisors models                     # what Neon, Carbon, Astra, Fable and Opus are on this computer
python3 -m council_runner.advisors pick "Fable works, Astra xhigh and Neon high advise" --host claude
```

`pick` reads each model id from its own app (the newest here today) and writes the set to `~/.llm-council/my-councils.yaml`. Then type `/fusion-advisors` in that app and pick 1 (Same as last time). Codex hooks: `codex/`. Hermes plugin and skill: `hermes/`.

## New in 1.6: Fusion advisors

A second way to use the same runner, Mixture of Agents style: one model does the work, and other models read its progress and send it short notes. In Antigravity a Gemini model is the worker, and GPT-6.2 Astra (Codex) and Claude advise: councils `neon-max`, `carbon-max` and `neon-lead`. Setup and use: `antigravity/README.md`. The councils: `councils.yaml`.

## Install

```bash
cd /path/to/llm-fusion/plugins/llm-fusion
# zero runtime deps; Python 3.11+. (PyYAML optional — a bundled subset loader reads agents.yaml without it.)
python3 -m council_runner --doctor          # check all three CLIs are installed + authed
```

## Use

The council seats one frontier model per vendor. Omit the `--model` flags to run all three (the default and the minimum):

```bash
python3 -m council_runner --list-models
python3 -m council_runner --mode advise --judge handoff \
  --model fable-5.1 --model gpt-6-astra --model grok-4.6 \
  --brief "Should I do X or Y?"
```

The routes are Claude **Fable 5.1** (`claude-fable-5-1`), Codex **GPT-6 Astra** (`gpt-6-astra`, reasoning effort xhigh), and **Grok 4.6** (`grok-4.6`).

```bash
# Council (advise) — you (the calling session) are the Judge:
python3 -m council_runner --mode advise --judge handoff --brief "Should I do X or Y?"
#   -> runs sealed Round 1, anonymizes, exits 'awaiting-judge'. Read public/answers/*, write public/final_report.md.

# Council (advise) — fully unattended, runner judges itself:
python3 -m council_runner --mode advise --judge auto --brief "Should I do X or Y?"

# Fusion (execute) — plan with all models, then build:
python3 -m council_runner --mode execute --judge handoff --brief "Build a CSV-to-JSON converter" --workspace /path/to/repo
python3 -m council_runner --mode execute --judge auto    --brief "Build a CSV-to-JSON converter"   # sandboxed codex executor + grok auditor
```

From **Claude Code**, just use the skills: `/fusion-council "<question>"` and `/fusion-build "<goal>"`.

To update an existing installation, run all three steps:

```text
/plugin marketplace update fusion
/plugin update llm-fusion@fusion
/reload-plugins
```

Refreshing the marketplace alone does not replace the installed plugin cache.

## How the seal works

| Threat | Defense |
|---|---|
| One model herds toward another's answer | Each Round-1 agent is a separate process in its own `private/<agent>/` dir; no agent ever sees a sibling's answer. |
| Prior run carries forward | No session resume; **codex always runs `--ignore-user-config`** (its memory/supermemory would otherwise carry answers). |
| Judge biased by knowing who said what | Answers shuffled to anonymous letters; `mapping.json` kept at run root (never in `public/answers/`); self-references stripped. |
| Below 3 models = weak council | Preflight requires ≥3 distinct models; a runtime DIVERSITY WARNING fires if fewer survive. |
| Execute mode damages real files | Build runs in a copied, `git init`'d sandbox; the codex executor's writable roots are pinned, `/tmp`/`$TMPDIR` excluded, network off. **Proven by `tests/test_sandbox_escape.py`.** |

## Config — `agents.yaml`

The shipped roster has 7 advise agents and 3 execute planners across claude, codex, and grok. Per-agent `name/cli/model/role` (+ optional `path`). `defaults` (timeouts/retries/quorum), `judge` (handoff|auto + cli/model), `executor` (codex), `auditor` (grok — a different vendor). v1.5 accepts the three routes listed by `--list-models`; an unsupported custom route fails loudly instead of silently shrinking the council.

## Layout

`council_runner/` (core, orchestrator, flows, sandbox, cli, adapters/) · `roles/*.md` (perspectives) · `prompts/*.md` (templates) · `council-runs/` (gitignored artifacts) · `.claude/skills/` · `tests/`.

## Tests

```bash
python3 -m unittest discover -s tests                       # fast, no CLI calls
COUNCIL_LIVE_TESTS=1 python3 -m unittest discover -s tests -p 'test_sandbox_escape.py'   # live codex escape proof
```

v2 (deferred): web dashboard, MCP tool, claude/grok sandboxed executors.

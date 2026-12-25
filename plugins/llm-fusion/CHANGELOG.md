# Changelog

All notable changes to LLM Fusion.

## [1.7.2] — 2026-12-25

### Changed
- **Codex advisor and council seats no longer carry the skill, plugin and app listings.** These seats only read a packet and write a note, so the call now adds `-c skills.include_instructions=false --disable apps --disable plugins`. A Codex version that does not know one of those names refuses to start; the seat then runs once more without them. The sandboxed executor is unchanged.

## [1.7.1] — 2026-12-08

### Added
- **`/fusion-advisors` typed alone asks, one numbered question at a time** (`council_runner/menu.py`), in every app. `/fusion-advisor` (singular), `$fusion-advisor` and `/llm-fusion:fusion-advisors` work too; in Codex the member types `fusion-advisors` without the slash. The questions: `Same as last time (…)` / `Pick new advisors` when this app has a last set → `Advisor N: which model?` → `Advisor N: how hard should <model> think?` → after two advisors `1 Switch on · 2 Add advisor 3`. One number per answer, or the choice's own words. Four advisors at most; when nothing more can be added the choice is `1 Switch on · 2 Cancel` (Cancel sends nothing to any advisor). While advisors are on, the same command asks `1 Switch off · 2 Ask now · 3 Change advisors`.
- **Privacy line before the first switch-on in each app.** Until the member has once picked Switch on under it, every question that can switch advisors on in that app shows a `Privacy:` line saying what the advisor apps will read (Codex: from the next message on; the other apps: also the last few messages from before switch-on). Seen once per app (`advisors/privacy-seen-<app>.json`). Plain words with "works … advise" ask `Ready to switch on: … · 1 Switch on · 2 Cancel` under it the first time.
- **Only real choices.** The model question lists the models found on this machine (order: Neon, Carbon, Astra, Opus, Fable); a model whose app is missing or signed out, or whose effort levels cannot be read, stays on the screen as not available, with the reason. The effort question lists only the levels that one model offers, read per model, under the app's own names: the tiers in the `agy models` ids of the newest Gemini version, Codex's `supported_reasoning_levels` for that slug from `codex debug models`, and Claude's `supportedEffortLevels` from Claude Code's own model list (one stream-json `initialize` request with `--bare`: no model call, no sign-in read). `claude --help` is not used for levels: it lists what the `--effort` flag takes, not what a model has. No default effort.
- **The doors.** Claude Code: the `UserPromptSubmit` hook opens the question. Typed as the slash command, a question with two to four choices goes on to the skill, which asks it with Claude Code's own picker (AskUserQuestion) and records the pick with `hooks/advisors_menu.py`; anything else is blocked and shown as numbered text. Hermes: the plugin's `/fusion-advisors` command; a question with two to four choices goes to Hermes' own picker (`ctx.ask_choice`), else numbered text answered in the next message (`pre_llm_call`). Codex: the `UserPromptSubmit` hook answers the command and each number itself (the line is blocked and never reaches the model). Antigravity: the `PreInvocation` hook hands the question to the main agent to show word for word. The shell wrappers now also wake for an open question (`<session>.ask.json`) and for the singular command.
- `advisors menu --host <app> [--session-id] [--answer] [--json]`: the same questions from a shell. A reply that is not an answer prints `NOT-AN-ANSWER` and exits 3.
- Plain words after the command: `/fusion-advisors Astra xhigh and Neon high` (an effort word right after each model). A model without one is asked about; a level the model does not offer is refused, with the ones it does offer.
- Claude Code alias ids are remembered for 24 hours (`~/.llm-council/advisors/claude-models.json`), so the first question shows fast. The last set switched on per app: `advisors/last-<app>.json`. Sets picked by the questions are saved as `my-<app>-<model>-<effort>-…` in `my-councils.yaml`, with the main agent as `model: any` (whatever model the app runs).

### Changed
- **Advisors work in twos or more, four at most.** A saved set with one advisor still loads but never switches on, in every door ("Advisors work in twos or more. Pick one more advisor."). A machine with fewer than two advisor models ready says what is missing.
- Words on the question screens are "advisors" and "your main agent"; they never say council or worker. (`status` and `on <name>` still print the older words.)
- A reply that is not an answer goes to the main agent untouched and drops the questions. A question left open for an hour is forgotten.
- Effort words: any one word the app lists (`minimal` … `ultra`); the one real call at switch-on proves the app accepts it.
- `pick` with no effort word gives `high` and says so on screen. The 1.7.0 words `max` / `hardest` are still understood. `pick` now ends with "type /fusion-advisors … and pick 1 (Same as last time)".
- `model: any` is allowed for the worker seat of any app, not only Hermes.

### Tests
- `tests/test_menu.py` (32 tests: the questions, the effort lists, two to four advisors, not-an-answer, plain words, all four doors, the shell wrappers) and `tests/test_efforts_privacy_passthrough.py` (26 tests: effort levels per model, Claude's from its own model list, no effort filled in, the privacy line, messages that name a model or hold a number passing through). 255 tests in all, fake CLIs only (the live sandbox-escape test is skipped).

## [1.7.0] — 2026-12-08 (draft)

### Added
- **Pick your own advisors in plain words.** `python3 -m council_runner.advisors pick "Fable works, Astra and Neon advise" --host claude` turns the sentence into a council and writes it to the member's own file, `~/.llm-council/my-councils.yaml`. An update of llm-fusion never touches that file. Families: Gemini Neon and Gemini Carbon (Antigravity CLI), GPT Astra (Codex), Claude Fable and Claude Opus (Claude Code). "max" puts the advisors on their hardest setting. Unclear words ("Gemini" alone, two workers, no advisor) are refused with a plain question, never guessed. `advisors forget <name>` removes one.
- **Model ids are read, not typed.** `pick` and `advisors models` read the newest id of each family on the member's machine: `agy models` (lists ids, no model call), `codex debug models` (no model call), and Claude Code's own alias (`fable`, `opus`) resolved by one tiny READY call. So "the latest model" is true on their computer today; saying the same words again refreshes the ids.
- **Codex as the worker** (`codex/`): `UserPromptSubmit` + `PostToolUse` hooks for `~/.codex/hooks.json`. Notes at the start of each message and after every third tool call. Typing `fusion-advisors on <council>` (also with `/` or `$`) is handled by the hook itself and never reaches the model. Codex asks the member to trust the two hooks once in `/hooks`.
- **Hermes as the worker** (`hermes/`): a Hermes plugin on `pre_llm_call` (notes join the user's message) and `transform_tool_result` (notes join the third step's tool result), plus a `/fusion-advisors` command and a skill. The rhythm is kept by code. The runner works in a separate process; notes that finish after Hermes stops waiting are delivered at the next hook call, marked late. The skill also documents the command door (`--mode consult --packet-file`) for Hermes without the plugin.
- `scripts/install_fusion.py` in the member pack (outside this folder) installs for Claude Code (local marketplace `fusion-advisors`), Antigravity, Hermes and Codex, backing up every file it changes.
- `.claude-plugin/marketplace.json` so the llm-fusion folder itself can be added as a local Claude Code marketplace.

### Changed
- Gemini as an ADVISOR from Claude Code (`frontier`, `frontier-neon`, `daily`) is offered again: Google's Antigravity terms, section 6, updated 1 Dec 2026, permit calling the unmodified Antigravity CLI headless from another harness. The old "do not switch those three on" warning is gone.
- The worker can be Claude Code, Antigravity, Codex or Hermes (`hermes` worker seats may say `model: any`). Advisors stay claude, codex and antigravity.
- The worker-model note tolerates provider prefixes and Claude Code aliases (`same_model`).
- A check-in that runs long no longer overwrites a step count another hook call saved meanwhile.
- `astra-lead` stays parked with a new reason; members make their own Codex council with `pick`.

### Tests
- `tests/test_pick_and_hosts.py` (38 tests: words, ids read from fake CLIs, the member file, the Codex hook, the Hermes hook and plugin). Two 1.6 tests that pinned "Codex cannot be the worker" now pin the 1.7 rule. 197 tests, fake CLIs only.

## [1.6.0] — 2026-12-02 (draft)

### Added
- **Fusion advisors (consult mode), Mixture of Agents style.** One worker writes and acts; other models only read a packet of its progress and each send a short note (Next / Missed / Biggest risk). Every advisor gets the same brief (`prompts/advisor_consult.md`), and the notes come back lettered A/B so the worker reads them blind. One advisor failing returns the rest and says so loudly.
- **Councils as presets (`councils.yaml`)**: a council is a worker model, its advisor models and a rhythm (`user_turn`, `every_n:N` or `manual`; default `every_n:3`). No Grok in this mode.
- **A Gemini model as the worker, inside Antigravity**: `neon-max` and `carbon-max` (Gemini 4 Neon or Gemini 4 Carbon writes; GPT-6.2 Astra through Codex and Claude Fable 5.2 advise, both at `xhigh` effort) and `neon-lead` (Astra and Claude Opus 5.5 advise at their usual effort).
- **Antigravity plugin** (`antigravity/fusion-advisors/`): one `PreInvocation` hook (timeout 330 s), its shell wrapper (answers `{}` without starting Python unless advisors are on somewhere or the line mentions `fusion-advisors`) and a `/fusion-advisors` skill. Type `/fusion-advisors on <council> | off | status | ask-now` as the whole message. Antigravity runs the hook only when the `antigravity/` folder is listed in `~/.gemini/config/plugins.json` by its FULL path; a `~/` path loads the skill but not the hook (checked on agy 1.5.18).
- `effort` can be set per advisor seat for Claude as well as Codex.
- **Keepers**: `on` makes one real call to each advisor route and refuses to switch on if one fails. `python3 -m council_runner --doctor --council <name>` says whether Antigravity accepts the hook file and whether the plugin is registered (`--ping` adds one real call per advisor route). CLI version changes are reported at `on`.
- A check-in run by a hook has a hard time budget (290 s, under the 330 s hook timeout). A packet holds the request, each action as one line and a cut-down preview of each tool result (about 4,000 characters, start and end), capped at 60,000 characters, with a best-effort scrub of secret-shaped strings.
- Claude Code side: the same `/fusion-advisors` skill with `UserPromptSubmit` and `PostToolBatch` hooks, for councils whose worker is a Claude Code session.

### Changed
- `adapters/antigravity.py` passes `--output-format json` (agy 1.5.18 returns the answer in `response`).

### Tests
- `tests/test_consult.py` and `tests/test_consult_antigravity.py`. Fake CLIs only: no model is called.

## [1.5.0] — 2026-09-05

### Changed
- **Roster refreshed to one frontier model per vendor:** Claude **Fable 5.1** (`claude-fable-5-1`), Codex **GPT-6 Astra** (`gpt-6-astra`), and **Grok 4.6** (`grok-4.6`). `--list-models` shows exactly these three; no selection runs all three.
- Default judge → Fable 5.1; default sandboxed executor → GPT-6 Astra; independent auditor → Grok 4.6 (a third vendor, replacing the Antigravity/Gemini auditor).
- Codex seats now pass `model_reasoning_effort="xhigh"` explicitly — `--ignore-user-config` (the memory-off guard) also dropped the configured effort, so council seats were silently running at the model default.
- Advise roster stays 7 lenses (architect / pragmatist / skeptic / first-principles / operator / user-advocate / realist), now spread over the three models; build-off has one builder per model (3 seats).

### Removed
- Opus 4.8 and Gemini 3.1 (Antigravity) retired from the shipped catalog and roster. The antigravity and gemini adapters remain in the tree as latent fallbacks; re-listing a route is one `ModelChoice` line in `council_runner/model_catalog.py` plus roster seats.
- Antigravity (`agy`) is no longer a prerequisite — members need the `claude`, `codex`, and `grok` CLIs.

### Requires
- GPT-6 Astra needs Codex CLI ≥ 0.153 (older CLIs answer "requires a newer version of Codex"; upgrade with `npm install -g @openai/codex@latest`).

## [1.4.1] — 2026-08-13

### Fixed
- `--doctor --ping` now exercises every selected model route, including both Fable 5 and Opus 4.8 when both are selected, instead of deduplicating by provider CLI.
- Custom rosters now fail loudly if any requested model seat is absent from either the advise or execute roster; receipts can no longer record a model that did not run.
- Existing-member update instructions now include the required explicit `/plugin update llm-fusion@fusion` step after refreshing the marketplace.
- Python package/runtime version metadata now matches the plugin and marketplace manifests.
- Antigravity adapter tests now assert the verified `Gemini 3.1 Pro (High)` route rather than an obsolete preview identifier.

## [1.4.0] — 2026-08-13

### Added
- **Member-selectable model roster.** `/fusion-council` and `/fusion-build` now ask which models to use, then pass repeatable `--model` flags. The five exact visible choices are Claude **Fable 5**, Claude **Opus 4.8**, Codex **GPT5.6 sol**, **Gemini 3.1**, and **Grok 4.6**. No choice means all five; custom councils require at least three models across two providers.
- **Single model catalog.** Stable member labels are translated centrally to live-tested CLI identifiers: `claude-fable-5`, `claude-opus-4-8`, `gpt-5.6-sol`, `Gemini 3.1 Pro (High)`, and `grok-4.6`.
- `--list-models` exposes the available choices and exact provider routes. Selected model keys are saved into every run's `meta.json` receipt.
- Selection contract tests plus a successful manual three-model council run; all five provider routes passed the live `--doctor --ping` release check.

### Changed
- Default executor upgraded from GPT-5.5 to **GPT5.6 sol**.
- Full build-off now contains five model seats instead of four because Fable 5 and Opus 4.8 are independent Claude choices.
- Gemini's active Antigravity identifier updated to `Gemini 3.1 Pro (High)`; the previous preview slug is no longer accepted by current `agy`.
- Grok upgraded to **Grok 4.6**.

## [1.3.1] — 2026-06-30

### Added
- **Grok (xAI) as a 4th provider.** New `GrokAdapter` (`council_runner/adapters/grok.py`) drives the xAI Grok Build CLI (`grok`) in headless read-only mode (`-p … --output-format json --permission-mode plan --no-memory --no-subagents --verbatim --tools ""`), with a defensive extractor that tolerates json / streaming-json / plain-text output. Registered in the adapter registry; `roles/realist.md` adds the *realist* lens (live market/world reality, timing, data-grounded risk). Roster: `grok-realist` joins `advise_agents` (now 7 lenses across 5 models) and `grok-builder` joins `execute_agents` (4 models). Grok advises and plans only — it never executes; the autonomous executor stays codex-only. Verified live against `grok` 0.2.77 (`--doctor --ping`).
- **`GeminiAdapter` — a latent gemini-cli fallback for the Google seat** (`council_runner/adapters/gemini.py`). Registered but **not** wired into `agents.yaml` (antigravity/`agy` stays the active Google seat); a drop-in for environments where Antigravity isn't installed or the Gemini tier doesn't grant Antigravity quota — activate by swapping `cli: antigravity` → `cli: gemini` in the roster. The fallback uses `--approval-mode plan --sandbox` and keeps YOLO off.
- Seal hardened — anonymization patterns and the round-1 prompts now strip Grok/xAI self-references too.
- Test coverage for both new providers (argv construction, executor-guard refusal, self-reference stripping) + updated roster-count assertions.

### Changed
- Sonnet seat (`claude-firstprinciples`) pinned to **`claude-sonnet-5`** (released 2026-06-30, narrows the gap with Opus 4.8). If you'd rather the `sonnet` alias auto-track future releases, that's a one-line revert.
- Switched the Google provider surface from `gemini` CLI to `antigravity` CLI while keeping Gemini model names in the roster.
- Pointed the Antigravity provider at the installed `agy` executable.

## [1.2.0] — 2026-06-16

### Added
- **Packaged as a self-contained Claude Code plugin + marketplace.** The repo is now a marketplace (`.claude-plugin/marketplace.json`) hosting the `llm-fusion` plugin (`plugins/llm-fusion/`) — members `/plugin marketplace add` + `/plugin install`, no separate clone needed.
- Runs + member config moved to a **persistent home** (`~/.llm-council/`, or `${CLAUDE_PLUGIN_DATA}`), never the read-only plugin dir; skills self-locate the bundled runner via `${CLAUDE_PLUGIN_ROOT}` with a cache-glob fallback.

## [1.1.0] — 2026-06-16

### Added
- **Auth via `claude setup-token`** — runner auto-loads `CLAUDE_CODE_OAUTH_TOKEN` from a gitignored `.env.local`, so the claude seat works even when the macOS keychain token is stale.
- **Two rosters** in `agents.yaml`: `advise_agents` (6 diverse lenses across 4 models) and `execute_agents` (a build-off — one shared `builder` role per distinct model).
- **`roles/builder.md`** — the shared execution role for the execute build-off.
- **Live progress output** — per-agent fan-out + `✓/✗` completion lines to stderr.
- Retryable **`EMPTY`** status — gemini `INVALID_STREAM` / empty responses now retry instead of dropping a model.

### Changed
- Skills renamed: `/council-advise` → **`/fusion-council`**, `/council-execute` → **`/fusion-build`**.
- gemini model bumped `gemini-2.5-pro` → **`gemini-3.1-pro-preview`** (current flagship on the CLI).
- Execute mode is now a **model build-off** (same builder role, different models, judge fuses the best) instead of reusing the advise lenses.

## [1.0.0] — 2026-06-14

### Added
- Sealed multi-model council runner: `claude` + `codex` + `gemini` answer independently in parallel, anonymized A/B/C, fresh judge synthesizes.
- **Advise** mode (decision memo) and **execute** mode (plan → spec → sandboxed build → audit).
- Two judge backends: `handoff` (calling session judges) and `auto` (self-contained CLI judge).
- Hardened **codex sandbox executor** (pinned writable roots, tmp excluded, network off) — escape-proof, proven by `tests/test_sandbox_escape.py`.
- `--doctor` / `--doctor --ping` readiness checks; graceful degradation (quorum + diversity warning); zero runtime deps.

---
name: fusion-advisors
description: Pick and switch LLM Fusion advisors for this session (Mixture of Agents style) — you stay the one worker who writes and acts, while other real models the user picks (Gemini Neon or Carbon through the Antigravity CLI, GPT Astra through Codex, Claude Fable or Opus through Claude Code) read your progress and send short notes at the start of each user message and after every third step. Use when the user types "/fusion-advisors" or "/fusion-advisor" alone (it asks who should advise, one question at a time), "/fusion-advisors on <council>", "off", "status", "ask-now", or says "pick my advisors", "turn on the advisors", "fusion advisors" or "MoA mode". For a one-off sealed decision use /fusion-council; to build from a fused plan use /fusion-build.
argument-hint: "[on <council> | off | status | ask-now | who advises]"
allowed-tools: Bash(python3 "${CLAUDE_PLUGIN_ROOT}/hooks/advisors_menu.py" *)
---

# fusion-advisors — one worker, read-only advisors

**You are the worker.** You do all the writing and all the tool calls. The advisors are other models. They read a packet of your progress, they all get the same brief, they cannot act, and they cannot see each other. Their notes arrive on their own, as extra context labelled `FUSION ADVISORS — check-in`, with the notes lettered `Advisor A`, `Advisor B`.

A **council** is only: which model is the worker, and which models advise. The member never needs to know council names: `/fusion-advisors` on its own asks them.

The user's words after the command: `$ARGUMENTS`

## `/fusion-advisors` on its own: the questions

The member picks advisors by answering one question at a time: which model, how hard it should think, the next advisor, then switch on. They never type a model name or a council name. The singular `/fusion-advisor` is the same command.

The advisors hook answers most of this without you. A question with more than four choices, every number the member types as their message, and the old words (`on`, `off`, `status`, `ask-now`) are handled by the hook and never reach you. You are called when a question fits Claude Code's own picker. Then ask it with **AskUserQuestion**:

<!-- picker:start -->
**1. The open question.** If a `FUSION ADVISORS — open question` note came with this message, the hook has already opened the question: use the text and the `QUESTION-JSON` line in that note, and run nothing for this step. Otherwise open it:

    python3 "${CLAUDE_PLUGIN_ROOT}/hooks/advisors_menu.py" --session-id "${CLAUDE_SESSION_ID}" --json

**2. Read the `QUESTION-JSON` line.**
- `null`: no question is open. The text above it is the result: show it to the member as written and stop. If it starts with `FUSION ADVISORS — check-in`, those are notes for you (the member picked Ask now): use them as advice and tell the member in one line that they arrived.
- `"picker_fits": true`: call AskUserQuestion with ONE question: `question` as the question, `header` as the header, `multiSelect` false, and one option per entry in `options`, using its `label`, in the same order. Add no option, reword nothing, mark nothing as recommended. If `notes` has lines, say them in one short sentence before you ask.
- `"picker_fits": false`: show the member the text above the `QUESTION-JSON` line EXACTLY as written, numbers and all, and stop. Their number comes in their next message, and the hook answers it.

**3. Record the pick.** Take the `number` of the option they picked. If they typed their own words instead (Other), use their words as typed. Run this with a 10-minute timeout (switching on calls each advisor once; Ask now runs a whole check-in):

    python3 "${CLAUDE_PLUGIN_ROOT}/hooks/advisors_menu.py" --session-id "${CLAUDE_SESSION_ID}" --answer "<the number, or their words>" --json

Then go back to step 2 with what it printed. If it exits with 3 and prints `NOT-AN-ANSWER`, the questions are closed: treat what the member typed as a normal request.

**4. When the picker does not work.** If AskUserQuestion is not available in this session, fails, or the member dismisses it, show the numbered text EXACTLY as written and stop. A number in their next message still answers it.

Never answer a question for the member, never pick a default, and never switch advisors on any other way while a question is open.
<!-- picker:end -->

## When you see the old words (the hook did not run)

The hook does `on`, `off`, `status` and `ask-now` itself, so you only see them when it did not run. Then set these two lines first, in the same Bash call as the command:

```bash
PLUGIN="${CLAUDE_PLUGIN_ROOT}"; [ -d "$PLUGIN/council_runner" ] || PLUGIN="$HOME/llm-fusion"
SID="${CLAUDE_SESSION_ID}"; case "$SID" in ""|*CLAUDE_SESSION_ID*) SID="$CLAUDE_CODE_SESSION_ID";; esac
```

Then run the one that matches:

| The user said | Run |
|---|---|
| `on <council>` | `cd "$PLUGIN" && python3 -m council_runner.advisors on <council> --session-id "$SID"` |
| `off` | `cd "$PLUGIN" && python3 -m council_runner.advisors off --session-id "$SID"` |
| `status` | `cd "$PLUGIN" && python3 -m council_runner.advisors status --session-id "$SID"` |
| `ask-now` | `cd "$PLUGIN" && python3 -m council_runner.advisors ask-now --session-id "$SID"` |
| `pick <words>`, or "Fable works, Astra and Neon advise" | `cd "$PLUGIN" && python3 -m council_runner.advisors pick "<their words, exactly>" --host claude` |
| "which models do I have?" | `cd "$PLUGIN" && python3 -m council_runner.advisors models` |

Tell them the hook did not run, in one line, so they can ask their agent to "check Fusion advisors". If the user said `on` with no council, run `status`, show the councils, and ask which one. Do not pick for them.

`pick` reads the model ids from each app on this computer (the newest Neon, Carbon, Astra, Fable or Opus here today), writes the council into the user's own file `~/.llm-council/my-councils.yaml` (an update never touches it) and prints its name. In Claude Code the worker is Fable or Opus; if they name another worker, relay the reason `pick` gives and stop. `models` makes one tiny call per Claude model to read its id; nothing else in `pick` calls a model.

## After switching on

- Switching on (by the questions, or by `on`) makes one real call to each advisor model first. If a route fails it says `Not switched on` or `NOT SWITCHED ON` and why. Relay that reason plainly and stop. Do not retry with other advisors on your own.
- If the result names a worker model that is not the model you are running as, tell the user in one line that they can switch with `/model`. **Never switch the model yourself.**
- The first check-in happens at the user's NEXT message, not this one.

## How to use the notes

- They are advice to weigh, not orders. Take the strong points, cover what you had not thought of, drop what is wrong. The user's own instructions always win.
- The notes are blind on purpose (A, B). Do not open `mapping.json` in a check-in folder, and do not guess which model wrote which note.
- If a check-in says `LOUD: … advisors FAILED`, tell the user in one line and carry on.
- Do not paste the notes back to the user unless they ask. Say in a line what you took from them when it changed your plan.
- Each check-in makes the user wait while the advisors think (usually under two minutes). That is normal.

## Notes

- Advisors are switched on for this one session only. Other sessions are untouched, and the hooks cost nothing while advisors are off.
- The packet (the user's request, your actions as one line each, and a cut-down preview of each tool result) is sent to the advisor models' own CLIs. If the session holds something that must not leave this machine, say so before switching on.
- No Grok in this mode. Gemini comes through the user's own Antigravity CLI (`agy`), unmodified, signed in by them, in headless mode. Google's Antigravity terms, section 6 (https://antigravity.google/terms/), permit "calling it as a tool or subagent from another harness" and "using the Antigravity CLI in headless mode". Never read, copy or pass on its sign-in tokens.
- One direct check-in without a session: `python3 -m council_runner --mode consult --council <name> --packet-file <path>`.

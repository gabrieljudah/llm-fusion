---
name: fusion-advisor
description: The singular spelling of /fusion-advisors (LLM Fusion advisors). Typed alone it asks who should advise this session, one question at a time.
argument-hint: "[on <council> | off | status | ask-now | who advises]"
disable-model-invocation: true
allowed-tools: Bash(python3 "${CLAUDE_PLUGIN_ROOT}/hooks/advisors_menu.py" *)
---

# fusion-advisor — the same command as /fusion-advisors

The member typed the singular, `/fusion-advisor`. It is the same command as `/fusion-advisors`. Claude Code answers "Unknown command" for a name no skill has, so this small skill exists for the singular.

**You are the worker.** The advisors are other models that read your progress and send short notes. You do all the writing and all the tool calls.

The user's words after the command: `$ARGUMENTS`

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

If the member typed words after the command (`on <council>`, `off`, `status`, `ask-now`, or who should advise) and no `FUSION ADVISORS — open question` note came with this message, the hook did not run: use the `fusion-advisors` skill and do what it says for those words. For how to use the advisors' notes, see the `fusion-advisors` skill too.

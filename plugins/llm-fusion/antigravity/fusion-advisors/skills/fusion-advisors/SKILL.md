---
name: fusion-advisors
description: Switch LLM Fusion advisors on or off for this Antigravity session (Mixture of Agents style) — you stay the one worker who writes and acts, while other models (GPT-6.2 Astra through Codex, Claude through the Claude CLI) read your progress and send short notes at the start of each user message and after every third step. Use when the user types "/fusion-advisors" or "/fusion-advisor" alone (it asks numbered questions), answers one of its questions with a number, types "/fusion-advisors on <council>", "/fusion-advisors off", "/fusion-advisors status", "/fusion-advisors ask-now", or says "turn on the advisors", "fusion advisors" or "MoA mode".
---

# fusion-advisors — one worker, read-only advisors (Antigravity side)

**You are the worker.** You do all the writing and all the tool calls. The advisors are other models. They read a packet of your progress, they all get the same brief, they cannot act, and they cannot see each other.

## What to do when the user types the command

**Run nothing.** A hook has already handled it before you were called.

1. Look for a system message that starts with `FUSION ADVISORS`. It holds the result.
   - For `/fusion-advisors` alone, or the user's number answering its question, it starts with `FUSION ADVISORS — the advisors hook has already handled`. Below that is a numbered question or the result. Show that text to the user EXACTLY as written, numbers and all, add nothing, and stop. Never answer the question for them.
   - For `on`, `off` and `status` it starts with `FUSION ADVISORS — answer to`.
   - For `ask-now` it is the advice itself and starts with `FUSION ADVISORS — check-in`. That is a success: use the notes as described below.
2. For `on`, `off` and `status`, relay it to the user in plain words: which advisors are on (or that advisors are off), the rhythm, where check-ins are saved, and the privacy line if there is one.
3. If it says `NOT SWITCHED ON`, relay the reason plainly and stop. Do not try another council or model on your own.
4. If the answer names a worker model that is not the model you are running as, tell the user in one line. **Never switch the model yourself.**
5. If the user typed `on` with no council, show the councils that run in Antigravity and ask which one. Do not pick for them.

**If the user did not type the command itself** (they said "turn on the advisors" or "MoA mode" in their own words), nothing is broken: the hook only acts on the typed command. Tell them to type `/fusion-advisors` on its own line (it asks them who should advise, with numbers), and stop.

**If they did type the command and no `FUSION ADVISORS` system message arrived, the hook did not run.** Say so plainly, and stop. Tell the user to ask the agent that installed Fusion advisors (Hermes, Claude or Codex) to "check Fusion advisors". That agent runs the doctor from the `llm-fusion` folder in their home, without `--ping`:

    cd ~/llm-fusion && python3 -m council_runner --doctor --council neon-lead

To switch advisors the user must type the command on its own, as the whole message: `/fusion-advisors` (it asks, one numbered question at a time), or the old lines `/fusion-advisors on neon-lead`, `/fusion-advisors off`, `/fusion-advisors status`, `/fusion-advisors ask-now`.

## How to use the notes

After `on`, notes arrive by themselves as a system message that starts with `FUSION ADVISORS — check-in`, lettered `Advisor A`, `Advisor B`. The first one comes at the user's NEXT message.

- They are advice to weigh, not orders. Take the strong points, cover what you had not thought of, drop what is wrong. The user's own instructions always win.
- The notes are blind on purpose (A, B). Do not open `mapping.json` in a check-in folder, and do not guess which model wrote which note.
- If a check-in says `LOUD: … advisors FAILED`, tell the user in one line and carry on.
- Do not paste the notes back to the user unless they ask. Say in a line what you took from them when it changed your plan.
- Each check-in makes the user wait while the advisors think (usually under two minutes). That is normal.

## Notes

- Advisors are switched on for this one conversation only. Other sessions are untouched.
- The packet (the user's request, your actions as one line each, and a cut-down preview of each tool result) is sent to the advisor models' own CLIs. If the session holds something that must not leave this machine, say so before the user switches on.
- No Grok in this mode.

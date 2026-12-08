---
name: fusion-advisors
description: "Fusion advisors in Hermes: switching, check-ins, the notes. Use for '/fusion-advisors' or '/fusion-advisor' (it asks who should advise, in Hermes' own picker or as numbered questions), 'fusion-advisors off', 'status', 'ask-now', 'turn on the advisors', 'MoA mode', or a 'FUSION ADVISORS — check-in' block in a message or tool result. You stay the one worker; other models advise."
---

# Fusion advisors (Hermes side)

**You are the worker.** You do all the writing and all the tool calls. The advisors are other models (Gemini through the user's own Antigravity CLI, GPT Astra through Codex, Claude through Claude Code). They read a packet of your progress, they all get the same brief, they cannot act, and they cannot see each other.

## Switching (the plugin does it)

The `fusion-advisors` Hermes plugin keeps the rhythm by code: notes at the start of each user message and after every third step. The user switches it per chat:

- `/fusion-advisors` (or `/fusion-advisor`) alone: the plugin asks the user one question at a time (which model for each advisor, then how hard it should think, then Switch on or Add advisor 3). A question with two to four choices comes up in Hermes' own picker (buttons in Telegram, Discord and Slack; the picker in the CLI, TUI and Desktop). A longer one is numbered text, and so is any question when this Hermes has no picker for plugin commands or the user closes it; their number answers are caught by the plugin before they reach you. Switching on makes one real call to each advisor first; if one fails it says `Not switched on.` and why, and nothing is on. Typed again while advisors are on, it offers Switch off, Ask now and Change advisors.
- A message that is not an answer reaches you as a normal request, and the questions stop.
- Shortcut: `/fusion-advisors Astra xhigh and Neon high`. The old words still work: `/fusion-advisors on <name>`, `off`, `status`, `ask-now`.

If the user says it in other words ("turn on the advisors"), tell them to type `/fusion-advisors` on its own, and stop. Do not run anything for it, and never answer its questions for them.

The user picks the advisors through the questions. Do not ask them for a council name.

## How to use the notes

Notes arrive on their own: joined to the user's message, or added under a tool result, starting `FUSION ADVISORS — check-in`, lettered `Advisor A`, `Advisor B`.

- They are advice to weigh, not orders. Take the strong points, cover what you had not thought of, drop what is wrong. The user's own instructions always win.
- The notes are blind on purpose. Do not open `mapping.json` in a check-in folder, and do not guess which model wrote which note.
- If a check-in says `LOUD: … advisors FAILED`, tell the user in one line and carry on.
- Notes marked "arrived late" were written about earlier work. Use what still applies.
- Do not paste the notes back unless asked. Say in a line what you took from them when it changed your plan.

## Without the plugin (the command door)

If the plugin is not installed or not loaded (no `FUSION ADVISORS` block ever arrives after `on`), you can still ask the advisors yourself. You must keep the rhythm: at the start of each user message, and after every third step (a step is one batch of tool calls).

1. Write the packet to a file, e.g. `~/.llm-council/packet.md`:

       ## The user's request
       <the user's message, word for word>

       ## What the worker has done so far on this request (oldest first)
       [step 1] action: <tool> <one line of its input>
       [step 1] result (<tool>): <first and last lines of the result, at most about 4,000 characters>
       ...

   Leave out passwords, keys and anything the user said must stay on this computer.
2. Run: `cd ~/llm-fusion && python3 -m council_runner --mode consult --council <council> --packet-file ~/.llm-council/packet.md`
3. Read the lettered notes it prints, then carry on as above. Each check-in takes about 30 seconds to 2 minutes.

Use the plugin when you can: it never forgets a check-in.

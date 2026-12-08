# Codex side of Fusion advisors

Codex is the worker: GPT Astra (or the model Codex is set to) does the work, and
the advisors you picked read its progress and send short notes.

- `hooks.json`: two hooks, `UserPromptSubmit` (notes at the start of each message)
  and `PostToolUse` (notes after every third tool call). The member pack's installer
  merges them into `~/.codex/hooks.json` with the full path, keeping other hooks.
- `codex-hook.sh`: answers at once, without Python, unless advisors are on for some
  session or the line mentions `fusion-advisors`.

Codex asks you to trust new hooks once: type `/hooks` in Codex and trust the two
"Fusion advisors" hooks. Then, in a Codex session, type as the whole message,
without a slash:

    fusion-advisors

It asks one numbered question at a time: which model for advisor 1, how hard it
should think (only the levels that model offers), advisor 2 the same way, then
1 Switch on or 2 Add advisor 3. Answer each one with a number. The hook answers
the command and each number itself, so those lines never reach the model. A line
that is not an answer goes to Codex as usual. Shortcut: `fusion-advisors Astra
xhigh and Neon high`. The old words still work (`fusion-advisors on <name>`,
`off`, `status`, `ask-now`).

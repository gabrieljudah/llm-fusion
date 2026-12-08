# Antigravity side of Fusion advisors

This folder is for Google's Antigravity (`agy`), not for Claude Code.
It lets a Gemini model be the one worker while other models advise.

`fusion-advisors/` is an Antigravity plugin: one hook (`hooks.json`, runs before every
model call), its wrapper (`advisors-hook.sh`) and one skill (the `/fusion-advisors` doorbell).
All the real work is done by the runner two folders up:
`python3 -m council_runner.advisors agy-hook`. Keep this folder inside the `llm-fusion` folder.

## Councils that run here

- `neon-max`: Gemini 4 Neon writes. GPT-6.2 Astra (Codex) and Claude Fable 5.2 advise, both on xhigh.
- `carbon-max`: the same, with Gemini 4 Carbon writing.
- `neon-lead`: Gemini 4 Neon writes. Astra and Claude Opus 5.5 advise at their usual effort.
- Your own: say who works and who advises ("Neon works, Astra and Fable advise") and
  `python3 -m council_runner.advisors pick "<words>" --host antigravity` writes it to
  `~/.llm-council/my-councils.yaml`, with model ids read from `agy models`.

## Registering it (needed once per computer)

Antigravity only runs the hook when this folder is listed in
`~/.gemini/config/plugins.json`, with the path written IN FULL (it starts with `/`, no `~`):

    { "entries": [ { "path": "<full path of your llm-fusion folder>/antigravity" } ] }

Keep any entries that are already there. Checked on agy 1.5.18, 28 Nov 2026:

- Full path in `~/.gemini/config/plugins.json`: hook loads, in one-shot and interactive sessions.
- The same file with a `~/…` path: the skill loads but NO hook loads.
- A project's `.agents/plugins.json` pointing here: the skill loads but NO hook loads,
  unless the session was started with `--add-dir <this plugin's folder>`.

When the skill loads without the hook, `/fusion-advisors …` answers "the hook did not run".

Once registered, the hook runs before every model call of every Antigravity session on this
computer. It answers `{}` straight from the shell unless advisors are on somewhere or the line
mentions `fusion-advisors`.

## Check it

    cd ~/llm-fusion && python3 -m council_runner --doctor --council neon-max

Add `--ping` only when you want one real call to each advisor (it uses a little Claude and Codex usage).

## Use it

Start Antigravity on the Gemini model you want as your main agent (for example
`agy --model gemini-4-neon-high`), then type `/fusion-advisors` alone as a whole message.
The hook asks one numbered question at a time (which model for each advisor, then how hard
it should think, then Switch on or Add advisor 3), and Antigravity's main agent shows each
question word for word. Answer with a number. A line that is not an answer goes to the main
agent as usual. The old words still work: `/fusion-advisors on neon-max`, `off`, `status`,
`ask-now`. A new folder first asks "Do you trust this folder?": answer that, then type.

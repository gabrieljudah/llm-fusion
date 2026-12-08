# Hermes side of Fusion advisors

Hermes is the worker: whatever model Hermes is set to does the work, and the
advisors you picked read its progress and send short notes.

- `fusion-advisors/`: a Hermes plugin. `pre_llm_call` joins the notes to your message
  at the start of each message; `transform_tool_result` joins them to the tool result
  after every third step. Also a `/fusion-advisors` command (`/fusion-advisor` works
  too): typed alone, it asks one numbered question at a time (which model, then how
  hard it should think, for each advisor; then Switch on or Add advisor 3). A question
  with two to four choices comes up in Hermes' own picker; a longer one is numbered
  text, and you answer it in a normal message with a number. A message that is not an answer
  goes to Hermes as usual. The old words still work (on <name> | off | status |
  ask-now). The real work runs in the llm-fusion runner as a separate process.
- `skills/fusion-advisors/`: tells Hermes how to use the notes, and the command door
  (`--mode consult --packet-file`) for a Hermes without the plugin.

Install (the member pack's installer does all of this): copy `fusion-advisors/` to
`~/.hermes/plugins/`, write the llm-fusion folder's full path into its
`runner-root.txt`, `hermes plugins enable fusion-advisors`, and
`hermes config set plugins.hook_callback_timeout 300` (a check-in takes 30 s to
2 min; Hermes stops waiting for a hook after 30 s by default, and late notes then
arrive with the next tool result). Restart Hermes once.

#!/bin/sh
# Fusion advisors — Codex hook wrapper (UserPromptSubmit + PostToolUse).
#
# Costs almost nothing in sessions that do not use advisors: it exits without
# starting Python unless advisors are switched on for SOME session (a state
# file exists), a /fusion-advisors question is open (<session>.ask.json), or
# the line mentions "fusion-advisor(s)" (the user is typing the command).
# Exit 0 with no output = "carry on" for Codex.
#
# An advisor's own CLI call carries FUSION_ADVISOR_CHILD=1: exit at once, so an
# advisor can never start advisors of its own.
[ -n "$FUSION_ADVISOR_CHILD" ] && exit 0
input=$(cat)
dir="${FUSION_ADVISORS_HOME:-$HOME/.llm-council}/advisors/sessions"
wanted=0
set -- "$dir"/*.json
[ -e "$1" ] && wanted=1
case "$input" in *[Ff]usion[-\ ][Aa]dvisor*) wanted=1 ;; esac
[ "$wanted" = 1 ] || exit 0
# The runner lives one folder up (the llm-fusion folder). Fallback: ~/llm-fusion.
root="${FUSION_PLUGIN_ROOT:-$(cd "$(dirname "$0")/.." 2>/dev/null && pwd)}"
[ -d "$root/council_runner" ] || root="$HOME/llm-fusion"
[ -d "$root/council_runner" ] || exit 0
printf '%s' "$input" | PYTHONPATH="$root${PYTHONPATH:+:$PYTHONPATH}" python3 -m council_runner.advisors codex-hook
exit 0

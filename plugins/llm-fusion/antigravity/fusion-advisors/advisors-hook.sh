#!/bin/sh
# Fusion advisors — Antigravity hook wrapper (PreInvocation: before every model call).
#
# Antigravity wants a JSON object on stdout every time, so "do nothing" is {}.
# This must cost almost nothing in sessions that do not use advisors. It answers
# {} without starting Python unless:
#   - advisors are switched on for SOME session (a state file exists), or
#   - a question of /fusion-advisors is open (its <session>.ask.json), or
#   - the hook input mentions "fusion-advisor(s)" (the user is typing the command).
# The Python side then checks whether it is THIS conversation.
#
# An advisor's own CLI call carries FUSION_ADVISOR_CHILD=1: answer {} at once,
# so an advisor can never start advisors of its own.
[ -n "$FUSION_ADVISOR_CHILD" ] && { echo '{}'; exit 0; }
input=$(cat)
dir="${FUSION_ADVISORS_HOME:-$HOME/.llm-council}/advisors/sessions"
wanted=0
set -- "$dir"/*.json
[ -e "$1" ] && wanted=1
case "$input" in *[Ff]usion[-\ ][Aa]dvisor*) wanted=1 ;; esac
[ "$wanted" = 1 ] || { echo '{}'; exit 0; }
# The runner lives two folders up (the llm-fusion folder). If this plugin was
# copied somewhere else, fall back to ~/llm-fusion.
root="${FUSION_PLUGIN_ROOT:-$(cd "$(dirname "$0")/../.." 2>/dev/null && pwd)}"
[ -d "$root/council_runner" ] || root="$HOME/llm-fusion"
[ -d "$root/council_runner" ] || { echo '{}'; exit 0; }
printf '%s' "$input" | PYTHONPATH="$root${PYTHONPATH:+:$PYTHONPATH}" python3 -m council_runner.advisors agy-hook \
  || echo '{}'

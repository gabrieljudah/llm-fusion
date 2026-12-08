#!/bin/sh
# Fusion advisors hook (UserPromptSubmit + PostToolBatch).
#
# Fast exit, before Python even starts, in the cases that cover almost every call:
#   1. this process IS an advisor (an advisor must never start its own advisors)
#   2. advisors are not switched on for any session on this machine, no
#      /fusion-advisors question is open (<session>.ask.json), and the line
#      does not mention "fusion-advisor(s)" (the member typing the command)
# Otherwise hand the hook's JSON (stdin) to the runner, which checks THIS
# session's own files and exits at once if they are not there.
[ -n "$FUSION_ADVISOR_CHILD" ] && exit 0
input=$(cat)
dir="${FUSION_ADVISORS_HOME:-$HOME/.llm-council}/advisors/sessions"
wanted=0
set -- "$dir"/*.json
[ -e "$1" ] && wanted=1
case "$input" in *[Ff]usion[-\ ][Aa]dvisor*) wanted=1 ;; esac
[ "$wanted" = 1 ] || exit 0
root="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
printf '%s' "$input" | PYTHONPATH="$root${PYTHONPATH:+:$PYTHONPATH}" python3 -m council_runner.advisors hook
exit 0

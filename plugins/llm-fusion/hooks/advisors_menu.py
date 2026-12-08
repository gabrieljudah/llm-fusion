"""The /fusion-advisors questions, for Claude Code's fusion-advisors skill.

    python3 "${CLAUDE_PLUGIN_ROOT}/hooks/advisors_menu.py" --session-id <id> --json
    python3 "${CLAUDE_PLUGIN_ROOT}/hooks/advisors_menu.py" --session-id <id> --answer <number> --json

Same as `python3 -m council_runner.advisors menu --host claude ...` run from
the plugin folder, as ONE command line that the skill's `allowed-tools` can
pre-approve (no `cd`, no exec bit needed). Exit 3 = NOT-AN-ANSWER: the
questions are dropped and the member's words are a normal request.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from council_runner.advisors import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(["menu", "--host", "claude", *sys.argv[1:]]))

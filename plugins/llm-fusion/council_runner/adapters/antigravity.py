"""antigravity adapter using the `agy` executable (Google's Antigravity CLI;
this is the route to Gemini on a Google plan). Round-1 / judge / auditor /
consult seats are read-only through sandboxed print mode. Call shape checked on
agy 1.5.18 (28 Nov 2026): `agy --print <prompt> --model <id> --sandbox
--output-format json` returns one JSON object with `status` and `response`. Role text is prepended because agy's
print mode has no separate system-prompt flag. Stateless per process. Executor
(acting) deferred to v2 — antigravity has no proven OS-level fs sandbox flag in
this runner, so the autonomous executor is codex-only."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .base import Adapter, resolve_binary
from ..core import AgentResult, Status

# antigravity/gemini collapses several failures into exit 1; these subcodes are terminal.
_TERMINAL_EXIT = {42, 53}


class AntigravityAdapter(Adapter):
    cli_name = "antigravity"

    def __init__(self, spec, login_path: str | None = None):
        self.spec = spec
        self.login_path = login_path
        self.binary = resolve_binary("agy", spec.path, login_path)

    async def invoke(
        self, prompt, *, model, workdir, timeout,
        role_text=None, role_path=None, execute=False, sandbox=None,
    ) -> AgentResult:
        if not self.installed():
            return self._result(status=Status.NOT_INSTALLED, detail="agy not on PATH")
        if execute:
            return self._result(
                status=Status.ERROR,
                detail="antigravity executor deferred to v2 (no OS fs sandbox); use codex executor",
            )
        full_prompt = f"{role_text}\n\n{prompt}" if role_text else prompt
        argv = [
            self.binary,
            "--print", full_prompt,
            "--model", model,
            "--sandbox",
            "--output-format", "json",
        ]

        rc, out, err, dur, timed = await self._run(argv, cwd=workdir, timeout=timeout)
        status, detail = self._classify(rc, out, err, timed)

        # parse JSON answer
        answer = ""
        gerror = None
        if out.strip():
            try:
                data = json.loads(out)
                answer = (data.get("response") or "").strip()
                gerror = data.get("error")
            except json.JSONDecodeError:
                if rc == 0:
                    answer = out.strip()  # text fell through despite --output-format json

        if status == Status.OK and not answer:
            detail = "antigravity: empty response"
            if isinstance(gerror, dict):
                detail += f" ({gerror.get('type')}: {str(gerror.get('message', ''))[:120]})"
            # empty/INVALID_STREAM is a transient model hiccup -> retryable
            return self._result(status=Status.EMPTY, raw=out, stderr=err, duration=dur, detail=detail)
        if status != Status.OK:
            return self._result(status=status, raw=out, stderr=err, duration=dur, detail=detail)
        return self._result(status=Status.OK, answer=answer, raw=out, stderr=err, duration=dur)

    def auth_check(self) -> tuple[bool, str]:
        if not self.installed():
            return False, "not installed"
        if os.environ.get("ANTIGRAVITY_API_KEY"):
            return True, "ANTIGRAVITY_API_KEY set"
        if os.environ.get("GEMINI_API_KEY"):
            return True, "GEMINI_API_KEY set"
        if (Path.home() / ".antigravity" / "oauth_creds.json").exists():
            return True, "antigravity oauth_creds.json present"
        if (Path.home() / ".gemini" / "oauth_creds.json").exists():
            return True, "gemini oauth_creds.json present"
        return False, "no Antigravity auth found (run: agy, then /auth)"

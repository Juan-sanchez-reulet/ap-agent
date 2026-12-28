"""Structured output through the locally installed Claude Code (`claude -p`).

Uses the developer's own Claude plan, so evals run without an API key. Only for the
developer's own machine: Anthropic requires an API key for a product that serves others
(https://code.claude.com/docs/en/legal-and-compliance).
"""

import json
import os
import subprocess
import tempfile
from collections.abc import Sequence
from typing import Any

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import BaseMessage, SystemMessage
from langchain_core.runnables import Runnable, RunnableLambda
from pydantic import BaseModel

TIMEOUT_SECONDS = 180
# With either variable set, `claude` would bill the API instead of using the plan.
API_CREDENTIALS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


class ClaudeCodeError(RuntimeError):
    """Claude Code could not run: not installed, not signed in, or over its usage limit."""


class ClaudeCodeModel:
    def __init__(self, model: str, executable: str = "claude") -> None:
        self.model = model
        self.executable = executable

    def with_structured_output(self, schema: type[BaseModel]) -> Runnable[Any, Any]:
        def invoke(messages: Sequence[BaseMessage]) -> dict[str, Any]:
            return self._run(messages, schema)

        return RunnableLambda(invoke)

    def _run(self, messages: Sequence[BaseMessage], schema: type[BaseModel]) -> dict[str, Any]:
        system = "\n\n".join(str(m.content) for m in messages if isinstance(m, SystemMessage))
        prompt = "\n\n".join(str(m.content) for m in messages if not isinstance(m, SystemMessage))
        command = [
            self.executable,
            "--print",
            *("--model", self.model),
            *("--system-prompt", system),
            *("--json-schema", json.dumps(schema.model_json_schema())),
            *("--output-format", "json"),
            *("--tools", ""),  # an invoice is untrusted text: nothing it says can run a tool
            "--strict-mcp-config",
            "--safe-mode",
            "--no-session-persistence",
        ]
        env = {key: value for key, value in os.environ.items() if key not in API_CREDENTIALS}
        try:
            with tempfile.TemporaryDirectory() as empty_dir:
                done = subprocess.run(
                    command,
                    input=prompt,
                    capture_output=True,
                    text=True,
                    timeout=TIMEOUT_SECONDS,
                    cwd=empty_dir,
                    env=env,
                )
        except FileNotFoundError as exc:
            raise ClaudeCodeError(f"{self.executable!r} is not installed") from exc
        except subprocess.TimeoutExpired as exc:
            raise ClaudeCodeError(f"no answer after {TIMEOUT_SECONDS} s") from exc

        try:
            answer = json.loads(done.stdout)
        except json.JSONDecodeError as exc:
            detail = (done.stderr or done.stdout).strip()[:300]
            raise ClaudeCodeError(f"exit code {done.returncode}: {detail}") from exc
        if answer.get("is_error"):
            raise ClaudeCodeError(str(answer.get("result", "unknown error")))
        output = answer.get("structured_output")
        if not isinstance(output, dict):
            raise OutputParserException("the answer did not match the schema")
        return output

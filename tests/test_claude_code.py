import json
import stat
from pathlib import Path

import pytest
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import HumanMessage, SystemMessage

from apagent.claude_code import ClaudeCodeError, ClaudeCodeModel
from apagent.config import Settings
from apagent.extraction.extractor import InvoiceExtractor
from apagent.extraction.schema import ExtractedInvoice

MESSAGES = [SystemMessage("Extract."), HumanMessage("Invoice text:\n\nFACTURA A-1")]


def _fake_claude(tmp_path: Path, answer: str) -> str:
    """An executable that records how it was called and prints a canned answer."""
    (tmp_path / "answer").write_text(answer)
    script = tmp_path / "claude"
    script.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$@" > "{tmp_path}/args"\n'
        f'cat > "{tmp_path}/stdin"\n'
        f'echo "key=$ANTHROPIC_API_KEY" > "{tmp_path}/env"\n'
        f'cat "{tmp_path}/answer"\n'
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


def _invoke(executable: str) -> object:
    model = ClaudeCodeModel("claude-haiku-5-5", executable)
    return model.with_structured_output(ExtractedInvoice).invoke(MESSAGES)


def test_returns_the_structured_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    answer = {"is_error": False, "structured_output": {"invoice_number": "A-1"}}
    assert _invoke(_fake_claude(tmp_path, json.dumps(answer))) == {"invoice_number": "A-1"}
    args = (tmp_path / "args").read_text()
    assert "claude-haiku-5-5" in args and "--safe-mode" in args
    assert "FACTURA A-1" not in args  # other users could read it in the process list
    assert "FACTURA A-1" in (tmp_path / "stdin").read_text()
    assert (tmp_path / "env").read_text() == "key=\n"  # the plan is used, not the API key


def test_a_failed_run_is_not_an_answer(tmp_path: Path) -> None:
    answer = {"is_error": True, "subtype": "success", "result": "Not signed in"}
    with pytest.raises(ClaudeCodeError, match="Not signed in"):
        _invoke(_fake_claude(tmp_path, json.dumps(answer)))


def test_an_answer_outside_the_schema_can_be_retried(tmp_path: Path) -> None:
    with pytest.raises(OutputParserException):
        _invoke(_fake_claude(tmp_path, json.dumps({"is_error": False, "result": "Hello"})))


def test_a_crash_and_a_missing_program_are_reported(tmp_path: Path) -> None:
    with pytest.raises(ClaudeCodeError, match="exit code"):
        _invoke(_fake_claude(tmp_path, "boom"))
    with pytest.raises(ClaudeCodeError, match="not installed"):
        _invoke(str(tmp_path / "nothing-here"))


def test_the_plan_needs_no_api_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("APAGENT_MODEL", "claude_code:claude-haiku-5-5")
    monkeypatch.setenv("APAGENT_CACHE_DIR", str(tmp_path))
    assert InvoiceExtractor.from_settings(Settings(_env_file=None)).model_name.startswith(
        "claude_code:"
    )

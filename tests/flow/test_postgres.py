"""Real Postgres: state that outlives the process, and locks between processes.

Runs when TEST_DATABASE_URL is set, as in CI.
"""

import os
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from langgraph.checkpoint.postgres import PostgresSaver

from apagent import cli
from apagent.erp import FakeErp
from apagent.extraction.extractor import ExtractionResult
from apagent.flow import Action, Decision, InvoiceFlow, PostgresLock, Status
from tests.builders import TODAY, stationery, world

URL = os.environ.get("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL is not set")


class Reader:
    def extract_from_pdf(self, data: bytes) -> ExtractionResult:
        return ExtractionResult(stationery(invoice_number=None), None, None, 1, False, 0.0)


@pytest.fixture
def pdf(tmp_path: Path) -> bytes:
    return str(tmp_path).encode()  # a different "file", so a different case, on every run


def test_a_held_invoice_survives_a_restart(tmp_path: Path, pdf: bytes) -> None:
    erp = FakeErp(world())

    def process() -> Iterator[InvoiceFlow]:
        with PostgresSaver.from_conn_string(URL) as saver:
            saver.setup()
            yield InvoiceFlow(
                Reader(), erp, saver, PostgresLock(URL), tmp_path, today=lambda: TODAY
            )

    for flow in process():
        held = flow.submit(pdf)
        assert held.status is Status.NEEDS_REVIEW
    for flow in process():
        [case] = flow.cases()
        assert case == held
        decision = Decision(
            action=Action.EDIT,
            reviewer="Ana",
            token=case.token or "",
            reason="number read from the paper copy",
            invoice=stationery(),
        )
        assert flow.decide(case.id, decision).status is Status.DRAFTED
    assert len(erp.drafts) == 1


def test_the_lock_excludes_other_connections() -> None:
    order: list[str] = []
    inside = threading.Event()

    def second() -> None:
        inside.wait()
        with PostgresLock(URL)("bill:x"):
            order.append("second")

    worker = threading.Thread(target=second)
    worker.start()
    with PostgresLock(URL)("bill:x"):
        inside.set()
        worker.join(timeout=0.3)
        order.append("first")
    worker.join(timeout=5)
    assert order == ["first", "second"]


def test_command_line(
    tmp_path: Path, pdf: bytes, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(Path(__file__).parents[2])
    monkeypatch.setenv("APAGENT_DATABASE_URL", URL)
    monkeypatch.setenv("APAGENT_DOCUMENTS_DIR", str(tmp_path / "documents"))
    monkeypatch.setenv("APAGENT_MODEL", "claude_code:claude-haiku-5-5")
    monkeypatch.setattr(
        "apagent.extraction.extractor.InvoiceExtractor.from_settings", lambda settings: Reader()
    )
    file = tmp_path / "invoice.pdf"
    file.write_bytes(pdf)
    corrected = tmp_path / "corrected.json"
    corrected.write_text(stationery().model_dump_json())

    def apagent(*args: str) -> str:
        monkeypatch.setattr("sys.argv", ["apagent", *args])
        cli.main()
        return capsys.readouterr().out

    line = apagent("submit", str(file))
    case = line.split()[0]
    assert "needs_review" in line and "MISSING_FIELD" in line
    with pytest.raises(SystemExit):
        apagent("approve", case, "--by", "Ana")
    assert "blocker" in capsys.readouterr().err
    edit = ("edit", case, "--by", "Ana", "--reason", "x", "--invoice", str(corrected))
    assert "FAKE-1" in apagent(*edit)
    assert "drafted" in apagent("list")
    assert '"reviewer": "Ana"' in apagent("show", case)

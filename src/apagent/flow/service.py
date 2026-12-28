"""What a UI, an API or the command line may do with an invoice."""

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command

from apagent.domain import Invoice, Issue
from apagent.erp.base import Erp
from apagent.flow.graph import Deps, Extractor, build_graph, refusal
from apagent.flow.locks import NamedLock
from apagent.flow.state import Decision, FlowState


class ReviewError(ValueError):
    """The decision does not apply to the case as it is now."""


class Status(StrEnum):
    NEEDS_REVIEW = "needs_review"
    DRAFTED = "drafted"
    REJECTED = "rejected"
    STOPPED = "stopped"  # an error or a crash cut it short; `resume` continues it


@dataclass(frozen=True)
class Case:
    id: str
    status: Status
    invoice: Invoice | None
    issues: list[Issue]
    review_reasons: list[str]
    token: str | None
    bill_id: str | None
    audit: list[dict[str, Any]]


class InvoiceFlow:
    def __init__(
        self,
        extractor: Extractor,
        erp: Erp,
        checkpointer: BaseCheckpointSaver[Any],
        lock: NamedLock,
        documents: Path,
        today: Callable[[], date] = date.today,
        approval_limit: Decimal = Decimal("1000"),
    ) -> None:
        self.documents = documents
        self.lock = lock
        self.graph = build_graph(
            Deps(extractor, erp, erp, lock, self.read_document, today, approval_limit),
            checkpointer,
        )

    def _path(self, case_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", case_id):
            raise KeyError(case_id)
        return self.documents / f"{case_id}.pdf"

    def read_document(self, case_id: str) -> bytes:
        return self._path(case_id).read_bytes()

    def submit(self, pdf: bytes) -> Case:
        """Process a PDF. The same file again returns its case instead of a second one."""
        case_id = hashlib.sha256(pdf).hexdigest()
        with self.lock(f"case:{case_id}"):
            if self._state(case_id) is None:
                self.documents.mkdir(parents=True, exist_ok=True)
                self._path(case_id).write_bytes(pdf)
                self._run(case_id, {"case_id": case_id})
            return self.get(case_id)

    def decide(self, case_id: str, decision: Decision) -> Case:
        with self.lock(f"case:{case_id}"):
            case = self.get(case_id)
            if case.status is not Status.NEEDS_REVIEW or case.token is None:
                raise ReviewError(f"the case is {case.status}, not waiting for a decision")
            if (why := refusal(decision, case.token, case.issues)) is not None:
                raise ReviewError(why)
            self._run(case_id, Command(resume=decision.model_dump(mode="json")))
            return self.get(case_id)

    def resume(self, case_id: str) -> Case:
        """Continue a case that an error or a crash stopped, from its last saved step."""
        with self.lock(f"case:{case_id}"):
            if self.get(case_id).status is Status.STOPPED:
                self._run(case_id, None)
            return self.get(case_id)

    def get(self, case_id: str) -> Case:
        found = self._state(case_id)
        if found is None:
            raise KeyError(case_id)
        state, waiting = found
        if state.get("bill_id"):
            status = Status.DRAFTED
        elif state.get("rejected"):
            status = Status.REJECTED
        else:
            status = Status.NEEDS_REVIEW if waiting else Status.STOPPED
        invoice = state.get("invoice")
        return Case(
            id=case_id,
            status=status,
            invoice=Invoice.model_validate(invoice) if invoice else None,
            issues=[Issue.model_validate(issue) for issue in state.get("issues", [])],
            review_reasons=state.get("review_reasons", []),
            token=state.get("token"),
            bill_id=state.get("bill_id"),
            audit=state.get("audit", []),
        )

    def cases(self) -> list[Case]:
        ids = sorted(path.stem for path in self.documents.glob("*.pdf"))
        return [self.get(case_id) for case_id in ids if self._state(case_id) is not None]

    def _config(self, case_id: str) -> RunnableConfig:
        return {"configurable": {"thread_id": case_id}}

    def _run(self, case_id: str, payload: FlowState | Command[Any] | None) -> None:
        # "sync": a step is saved before the next one starts, so a crash repeats one at most.
        self.graph.invoke(payload, self._config(case_id), durability="sync")

    def _state(self, case_id: str) -> tuple[FlowState, bool] | None:
        self._path(case_id)
        snapshot = self.graph.get_state(self._config(case_id))
        if snapshot.created_at is None:
            return None
        return cast(FlowState, snapshot.values), bool(snapshot.interrupts)

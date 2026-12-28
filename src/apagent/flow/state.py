import hashlib
import json
from datetime import UTC, datetime
from enum import StrEnum
from operator import add
from typing import Annotated, Any, TypedDict

from pydantic import BaseModel, model_validator

from apagent.domain import Invoice, Issue


class Action(StrEnum):
    APPROVE = "approve"  # accept the warnings and register the draft
    EDIT = "edit"  # correct what was read from the document, then check again
    RECHECK = "recheck"  # the ERP was corrected (new vendor, new IBAN...); check again
    REJECT = "reject"


class Decision(BaseModel):
    action: Action
    reviewer: str
    token: str  # which version of the case the reviewer was looking at
    reason: str | None = None
    invoice: Invoice | None = None

    @model_validator(mode="after")
    def _complete(self) -> "Decision":
        if not self.reviewer.strip():
            raise ValueError("a decision needs the reviewer's name")
        if self.action in (Action.EDIT, Action.REJECT) and not (self.reason or "").strip():
            raise ValueError(f"{self.action} needs a reason")
        if (self.action is Action.EDIT) != (self.invoice is not None):
            raise ValueError("an invoice goes with edit, and only with edit")
        return self


class FlowState(TypedDict, total=False):
    """Checkpointed after every step. Plain JSON, so old cases survive model changes."""

    case_id: str  # SHA-256 of the PDF
    invoice: dict[str, Any] | None
    issues: list[dict[str, Any]]
    review_reasons: list[str]  # why a human must look even without issues
    token: str
    approved_token: str | None
    rejected: bool
    bill_id: str | None
    audit: Annotated[list[dict[str, Any]], add]


def review_token(invoice: Invoice | None, issues: list[Issue], reasons: list[str]) -> str:
    """Changes whenever the reviewer would see something different."""
    content = {
        "invoice": invoice.model_dump(mode="json") if invoice else None,
        "issues": [issue.model_dump(mode="json") for issue in issues],
        "reasons": reasons,
    }
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()[:16]


def audit(event: str, **details: Any) -> list[dict[str, Any]]:
    return [{"at": datetime.now(UTC).isoformat(timespec="seconds"), "event": event, **details}]

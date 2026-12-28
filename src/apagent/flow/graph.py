"""The invoice's path: extract → check → (human review) → draft.

Only `draft` can write to the ERP, and it runs every control again before doing so.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal, Protocol

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt

from apagent.controls import ControlResult, build_draft, run_controls
from apagent.domain import Invoice, Issue, Severity
from apagent.erp.base import ErpReader, ErpRejected, ErpTotalMismatch, ErpWriter
from apagent.extraction.extractor import ExtractionResult
from apagent.flow.locks import NamedLock
from apagent.flow.state import Action, Decision, FlowState, audit, review_token
from apagent.validation import codes
from apagent.validation.duplicates import normalize_invoice_number

AMOUNT_OVER_LIMIT = "AMOUNT_OVER_LIMIT"


class Extractor(Protocol):
    def extract_from_pdf(self, data: bytes) -> ExtractionResult: ...


@dataclass(frozen=True)
class Deps:
    extractor: Extractor
    reader: ErpReader
    writer: ErpWriter
    lock: NamedLock
    read_document: Callable[[str], bytes]
    today: Callable[[], date]
    approval_limit: Decimal


def has_blocker(issues: list[Issue]) -> bool:
    return any(issue.severity is Severity.BLOCKER for issue in issues)


def refusal(decision: Decision, token: str, issues: list[Issue]) -> str | None:
    """Why this decision cannot be accepted, or None."""
    if decision.token != token:
        return "the case changed after the reviewer opened it"
    if decision.action is Action.APPROVE and has_blocker(issues):
        return "a blocker cannot be approved: correct the data and check again, or reject"
    return None


def build_graph(
    deps: Deps, checkpointer: BaseCheckpointSaver[Any]
) -> CompiledStateGraph[FlowState, None, FlowState, FlowState]:
    def invoice_of(state: FlowState) -> Invoice | None:
        data = state.get("invoice")
        return None if data is None else Invoice.model_validate(data)

    def issues_of(state: FlowState) -> list[Issue]:
        return [Issue.model_validate(issue) for issue in state.get("issues", [])]

    def findings(invoice: Invoice | None, issues: list[Issue]) -> FlowState:
        reasons = []
        if invoice and invoice.total is not None and invoice.total > deps.approval_limit:
            reasons.append(AMOUNT_OVER_LIMIT)
        return {
            "issues": [issue.model_dump(mode="json") for issue in issues],
            "review_reasons": reasons,
            "token": review_token(invoice, issues, reasons),
        }

    def may_draft(state: FlowState) -> bool:
        issues = issues_of(state)
        if has_blocker(issues):
            return False
        clean = not issues and not state["review_reasons"]
        return clean or state.get("approved_token") == state["token"]

    def extract(state: FlowState) -> FlowState:
        result = deps.extractor.extract_from_pdf(deps.read_document(state["case_id"]))
        if result.invoice is not None:
            return {
                "invoice": result.invoice.model_dump(mode="json"),
                "audit": audit("extracted", llm_calls=result.llm_calls),
            }
        failed = Issue(
            code=codes.EXTRACTION_FAILED,
            severity=Severity.BLOCKER,
            message=result.error or "unknown error",
        )
        return {
            "invoice": None,
            "issues": [failed.model_dump(mode="json")],
            "audit": audit("extraction_failed", error=result.error),
        }

    def check(state: FlowState) -> Command[Literal["review", "draft"]]:
        invoice = invoice_of(state)
        if invoice is None:
            update = findings(None, issues_of(state))
        else:
            update = findings(invoice, run_controls(invoice, deps.reader, deps.today()).issues)
        update["audit"] = audit("checked", issues=[issue["code"] for issue in update["issues"]])
        return Command(update=update, goto="draft" if may_draft({**state, **update}) else "review")

    def review(state: FlowState) -> Command[Literal["review", "check", "draft", "__end__"]]:
        answer = interrupt({"token": state["token"]})
        decision = Decision.model_validate(answer)
        entry = {"reviewer": decision.reviewer, "reason": decision.reason}
        refused = refusal(decision, state["token"], issues_of(state))
        if refused is not None:
            return Command(update={"audit": audit("refused", why=refused, **entry)}, goto="review")
        if decision.action is Action.REJECT:
            return Command(
                update={"rejected": True, "audit": audit("rejected", **entry)}, goto="__end__"
            )
        if decision.action is Action.APPROVE:
            return Command(
                update={"approved_token": state["token"], "audit": audit("approved", **entry)},
                goto="draft",
            )
        if decision.invoice is None:
            return Command(update={"audit": audit("recheck", **entry)}, goto="check")
        return Command(
            update={
                "invoice": decision.invoice.model_dump(mode="json"),
                "audit": audit("edited", before=state.get("invoice"), **entry),
            },
            goto="check",
        )

    def draft(state: FlowState) -> Command[Literal["review", "__end__"]]:
        invoice = invoice_of(state)
        origin = f"apagent:{state['case_id']}"
        if invoice is None:
            raise RuntimeError("draft reached without an invoice")
        # Two files of the same invoice share this name, so the second waits for the first.
        number = normalize_invoice_number(invoice.invoice_number or "")
        with deps.lock(f"bill:{invoice.issuer_tax_id}:{number}"):
            vendor = deps.reader.vendor_by_tax_id(invoice.issuer_tax_id or "")
            mine = [b for b in deps.reader.bills(vendor.id) if b.origin == origin] if vendor else []
            if mine and mine[0].total == invoice.total:
                # A previous attempt created it and stopped before saving that it had.
                return Command(
                    update={"bill_id": mine[0].id, "audit": audit("draft_found", bill=mine[0].id)},
                    goto="__end__",
                )
            result: ControlResult = run_controls(invoice, deps.reader, deps.today())
            update = findings(invoice, result.issues)
            if not may_draft({**state, **update}):
                update["audit"] = audit(
                    "held_before_draft", issues=[issue.code for issue in result.issues]
                )
                return Command(update=update, goto="review")
            try:
                bill_id = deps.writer.create_draft_bill(build_draft(invoice, result, origin))
            except ErpRejected as exc:
                mismatch = isinstance(exc, ErpTotalMismatch)
                problem = Issue(
                    code=codes.ERP_TOTAL_MISMATCH if mismatch else codes.ERP_REJECTED,
                    severity=Severity.BLOCKER,
                    message=str(exc),
                )
                update = findings(invoice, [*result.issues, problem])
                update["audit"] = audit("erp_rejected", message=str(exc))
                return Command(update=update, goto="review")
        return Command(
            update={"bill_id": bill_id, "audit": audit("drafted", bill=bill_id)}, goto="__end__"
        )

    graph = StateGraph(FlowState)
    graph.add_node("extract", extract)
    graph.add_node("check", check)
    graph.add_node("review", review)
    graph.add_node("draft", draft)
    graph.add_edge(START, "extract")
    graph.add_edge("extract", "check")
    return graph.compile(checkpointer=checkpointer)

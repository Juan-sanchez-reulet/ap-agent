"""Command line for the whole flow, until the review screen exists.

apagent submit invoice.pdf
apagent list
apagent show <case>
apagent approve|recheck <case> --by Ana
apagent reject <case> --by Ana --reason "..."
apagent edit <case> --by Ana --reason "..." --invoice corrected.json
apagent resume <case>
"""

import argparse
import json
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from langgraph.checkpoint.postgres import PostgresSaver
from pydantic import TypeAdapter

from apagent.config import Settings
from apagent.domain import Invoice
from apagent.erp import Erp, FakeErp, OdooErp, VendorPolicy
from apagent.extraction.extractor import InvoiceExtractor
from apagent.flow import Action, Case, Decision, InvoiceFlow, PostgresLock
from apagent.world import load_world


def build_erp(settings: Settings) -> tuple[Erp, Callable[[], date]]:
    """The ERP and its idea of today: the fictional company lives on a fixed date."""
    if settings.erp == "fake":
        world = load_world(settings.world_path)
        store = settings.documents_dir.parent / "fake_erp.json"
        return FakeErp(world, store), lambda: world.as_of
    if settings.odoo_api_key is None:
        raise RuntimeError("APAGENT_ODOO_API_KEY is not set (see .env.example)")
    policies = TypeAdapter(dict[str, VendorPolicy]).validate_json(
        settings.vendor_policies_path.read_bytes()
    )
    key = settings.odoo_api_key.get_secret_value()
    return OdooErp(settings.odoo_url, settings.odoo_db, key, policies), date.today


@contextmanager
def open_flow(settings: Settings) -> Iterator[InvoiceFlow]:
    database_url = settings.database_url.get_secret_value()
    erp, today = build_erp(settings)
    with PostgresSaver.from_conn_string(database_url) as checkpointer:
        checkpointer.setup()
        yield InvoiceFlow(
            InvoiceExtractor.from_settings(settings),
            erp,
            checkpointer,
            PostgresLock(database_url),
            settings.documents_dir,
            today,
            settings.approval_limit,
        )


def _summary(case: Case) -> str:
    invoice = case.invoice
    who = f"{invoice.issuer_name} {invoice.invoice_number} {invoice.total}" if invoice else "unread"
    why = ", ".join([*(issue.code for issue in case.issues), *case.review_reasons])
    return f"{case.id[:12]}  {case.status:<12}  {who}  {case.bill_id or why}"


def _details(case: Case) -> str:
    lines = [_summary(case), ""]
    lines += [
        f"{i.severity.upper():<8} {i.code} [{i.field or '-'}] {i.message}" for i in case.issues
    ]
    if case.invoice is not None:
        lines += [
            "",
            json.dumps(case.invoice.model_dump(mode="json"), indent=2, ensure_ascii=False),
        ]
    lines += ["", *(json.dumps(entry, ensure_ascii=False) for entry in case.audit)]
    return "\n".join(lines)


def _find(flow: InvoiceFlow, prefix: str) -> Case:
    found = [case for case in flow.cases() if case.id.startswith(prefix)]
    if len(found) != 1:
        raise SystemExit(f"{len(found)} cases start with {prefix!r}")
    return found[0]


def _decide(flow: InvoiceFlow, args: argparse.Namespace) -> Case:
    case = _find(flow, args.case)
    invoice = Invoice.model_validate_json(args.invoice.read_bytes()) if args.invoice else None
    decision = Decision(
        action=Action(args.command),
        reviewer=args.by,
        token=args.token or case.token or "",
        reason=args.reason,
        invoice=invoice,
    )
    return flow.decide(case.id, decision)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="apagent")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("submit").add_argument("pdf", type=Path, nargs="+")
    commands.add_parser("list")
    for name in ("show", "resume"):
        commands.add_parser(name).add_argument("case")
    for action in Action:
        command = commands.add_parser(action.value)
        command.add_argument("case")
        command.add_argument("--by", required=True, help="who decides")
        command.add_argument("--reason")
        command.add_argument("--token", help="version reviewed; the current one by default")
        command.add_argument("--invoice", type=Path, help="corrected invoice as JSON (edit)")
    return parser


def run(flow: InvoiceFlow, args: argparse.Namespace) -> str:
    match args.command:
        case "submit":
            return "\n".join(_summary(flow.submit(pdf.read_bytes())) for pdf in args.pdf)
        case "list":
            return "\n".join(_summary(case) for case in flow.cases()) or "no invoices yet"
        case "show":
            return _details(_find(flow, args.case))
        case "resume":
            return _summary(flow.resume(_find(flow, args.case).id))
        case _:
            return _summary(_decide(flow, args))


def main() -> None:
    args = _parser().parse_args()
    try:
        with open_flow(Settings()) as flow:
            print(run(flow, args))
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

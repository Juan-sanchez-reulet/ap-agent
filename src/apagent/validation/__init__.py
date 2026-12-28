from apagent.domain import Invoice, Issue
from apagent.validation.arithmetic import check_arithmetic
from apagent.validation.context import ValidationContext
from apagent.validation.duplicates import check_duplicates
from apagent.validation.fiscal import check_fiscal
from apagent.validation.formal import check_formal
from apagent.validation.vendor import check_vendor


def validate_invoice(invoice: Invoice, context: ValidationContext) -> list[Issue]:
    """Run every offline validator.

    An empty list means every control ran and passed. A control that lacks the data it
    needs must report an issue, never skip silently.
    """
    return [
        *check_formal(invoice, context.company),
        *check_arithmetic(invoice),
        *check_fiscal(invoice, context.today),
        *check_vendor(invoice, context),
        *check_duplicates(invoice, context),
    ]


__all__ = ["ValidationContext", "validate_invoice"]

"""IBAN normalisation and ISO 13616 checksum (offline)."""

import re

_IBAN_RE = re.compile(r"^[A-Z]{2}\d{2}[A-Z0-9]{11,30}$")


def normalize_iban(raw: str) -> str:
    return re.sub(r"[\s.\-]", "", raw).upper()


def is_valid_iban(raw: str) -> bool:
    value = normalize_iban(raw)
    if not _IBAN_RE.match(value) or (value.startswith("ES") and len(value) != 24):
        return False
    rearranged = value[4:] + value[:4]
    return int("".join(str(int(char, 36)) for char in rearranged)) % 97 == 1

"""Deterministic payment-term extraction from document excerpts.

Only an exact, full line of the form ``Payment terms: net N days.`` is accepted.
Surrounding whitespace on each line is ignored; capitalization, wording,
spacing, and the final period are not normalized.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# PostgreSQL INTEGER is signed 32-bit. Values outside this range cannot be
# represented by the existing revision/schema domain and are excluded.
MAX_NET_DAYS = 2_147_483_647

_PAYMENT_TERM_PATTERN = re.compile(r"Payment terms: net ([1-9][0-9]*) days\.")


@dataclass(frozen=True, slots=True)
class ExtractedPaymentTerm:
    """One valid payment-term line and its parsed value."""

    evidence: str
    net_days: int


def extract_payment_terms(excerpt: str | None) -> tuple[ExtractedPaymentTerm, ...]:
    """Extract every valid payment-term line from an excerpt.

    Lines are split, trimmed, and matched independently with a full-line
    regex. Invalid lines are skipped; valid lines retain their original
    capitalization, wording, punctuation, and internal spacing (only
    surrounding whitespace is removed).
    """

    if not isinstance(excerpt, str) or not excerpt:
        return ()

    terms: list[ExtractedPaymentTerm] = []
    for raw_line in excerpt.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        match = _PAYMENT_TERM_PATTERN.fullmatch(line)
        if match is None:
            continue

        digits = match.group(1)
        # Avoid pathological integer conversion. PostgreSQL integers have at
        # most 10 decimal digits, so longer values are always out of range.
        if len(digits) > 10:
            continue
        try:
            net_days = int(digits)
        except ValueError:
            continue
        if net_days > MAX_NET_DAYS:
            continue

        terms.append(ExtractedPaymentTerm(evidence=line, net_days=net_days))

    return tuple(terms)

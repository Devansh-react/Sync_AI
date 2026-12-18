"""Unit tests for exact payment-term evidence extraction."""

from __future__ import annotations

import pytest

from app.services.payment_term_extractor import (
    MAX_NET_DAYS,
    ExtractedPaymentTerm,
    extract_payment_terms,
)


def test_extracts_exact_full_line_and_preserves_trimmed_evidence() -> None:
    terms = extract_payment_terms("  Payment terms: net 45 days.  ")

    assert terms == (
        ExtractedPaymentTerm(
            evidence="Payment terms: net 45 days.",
            net_days=45,
        ),
    )


@pytest.mark.parametrize(
    ("excerpt", "expected_days"),
    [
        ("Payment terms: net 1 days.", 1),
        ("Payment terms: net 10 days.", 10),
        ("Payment terms: net 999 days.", 999),
        ("Payment terms: net 2147483647 days.", 2147483647),
    ],
)
def test_accepts_positive_values_through_postgresql_integer_max(
    excerpt: str,
    expected_days: int,
) -> None:
    assert extract_payment_terms(excerpt) == (
        ExtractedPaymentTerm(evidence=excerpt, net_days=expected_days),
    )


def test_extracts_every_valid_line_in_order_and_skips_invalid_lines() -> None:
    excerpt = (
        "\n"
        "Payment terms: net 0 days.\n"
        "  Payment terms: net 30 days.  \n"
        "payment terms: net 30 days.\n"
        "Payment terms: net 45 days\n"
        "Payment terms: net 030 days.\n"
        "Payment terms: net 2147483648 days.\n"
        "\tPayment terms: net 45 days.\t\r\n"
        "Extra prefix Payment terms: net 90 days.\n"
        "Payment terms: net 60 days. suffix\n"
        "Payment terms:  net 60 days.\n"
        "\n"
    )

    terms = extract_payment_terms(excerpt)

    assert terms == (
        ExtractedPaymentTerm(
            evidence="Payment terms: net 30 days.", net_days=30
        ),
        ExtractedPaymentTerm(
            evidence="Payment terms: net 45 days.", net_days=45
        ),
    )


def test_extracts_multiple_valid_lines_independently_in_original_order() -> None:
    excerpt = (
        "Payment terms: net 45 days.\n"
        "Payment terms: net 30 days.\n"
        "Payment terms: net 45 days.\n"
    )

    assert extract_payment_terms(excerpt) == (
        ExtractedPaymentTerm(
            evidence="Payment terms: net 45 days.", net_days=45
        ),
        ExtractedPaymentTerm(
            evidence="Payment terms: net 30 days.", net_days=30
        ),
        ExtractedPaymentTerm(
            evidence="Payment terms: net 45 days.", net_days=45
        ),
    )


@pytest.mark.parametrize(
    "excerpt",
    [
        "",
        "   ",
        "\n\n",
        "Payment terms: net 30 days",
        "Payment terms: net 30 days..",
        "Payment terms: net 30 days!",
        "Payment Terms: net 30 days.",
        "PAYMENT TERMS: NET 30 DAYS.",
        "Payment terms: Net 30 days.",
        "Payment terms: net 30 Days.",
        "Payment terms: net 30 day.",
        "prefix Payment terms: net 30 days.",
        "Payment terms: net 30 days. suffix",
        "Payment terms: net 0 days.",
        "Payment terms: net 00 days.",
        "Payment terms: net 030 days.",
        "Payment terms: net -30 days.",
        "Payment terms: net +30 days.",
        "Payment terms: net 30.0 days.",
        "Payment terms: net 30, days.",
        "Payment terms: net 3 0 days.",
        "Payment terms: net  thirty days.",
        "Payment terms: net 2147483648 days.",
        "Payment terms: net 999999999999999999999999 days.",
        "Payment terms: net \u0663\u0660 days.",
        "Payment terms : net 30 days.",
        "Payment terms: net 30 days .",
    ],
)
def test_rejects_any_non_exact_or_out_of_range_line(excerpt: str) -> None:
    assert extract_payment_terms(excerpt) == ()


@pytest.mark.parametrize("excerpt", [None, 123, True, ["Payment terms: net 30 days."]])
def test_non_string_or_missing_excerpt_yields_no_evidence(excerpt: object) -> None:
    assert extract_payment_terms(excerpt) == ()  # type: ignore[arg-type]


def test_postgresql_integer_limit_constant_matches_signed_int32() -> None:
    assert MAX_NET_DAYS == 2_147_483_647

"""Tests for the four gates.

Each test names the production failure it stands in for. A test that only
proves the happy path works is a test that will pass on the day the pipeline
starts lying.
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from evcl.gates.classify_check import classify_check
from evcl.gates.reconcile import reconcile
from evcl.gates.source_pin import EndpointPin, PinViolation
from evcl.io.csvio import CsvContractError, count_records, read_rows
from evcl.normalize import CATCH_ALL, INVALID, UNKNOWN, VALID
from evcl.permute import permutations
from evcl.route import HOLD, READY, REJECT, decide


# --- Gate 2: counting ------------------------------------------------------

def test_line_count_lies_when_a_field_contains_newlines(tmp_path: Path):
    """The wc -l bug, demonstrated rather than asserted.

    Three records, one of which has a job description spanning four lines.
    A line-based count reports six. This is the failure that turns a 1,204-row
    file into a '4,000-row' deliverable.
    """
    p = tmp_path / "leads.csv"
    with p.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["email", "description"])
        w.writerow(["a@x.com", "single line"])
        w.writerow(["b@x.com", "line one\nline two\nline three"])
        w.writerow(["c@x.com", "another"])

    stats = count_records(p)
    physical = sum(1 for _ in p.open(encoding="utf-8"))

    assert stats.records == 3, "the parser must see three records"
    assert physical > stats.records + 1, "fixture no longer exercises the bug"
    assert stats.inflation == 2, "a line count would have over-reported by exactly 2"


def test_missing_required_column_raises_instead_of_yielding_none(tmp_path: Path):
    """A silently absent column produces a complete-looking file of nothing."""
    p = tmp_path / "leads.csv"
    p.write_text("email\na@x.com\n", encoding="utf-8")
    with pytest.raises(CsvContractError, match="domain"):
        list(read_rows(p, require=["email", "domain"]))


# --- Gate 1: source pinning ------------------------------------------------

def _pin(**over) -> EndpointPin:
    base = dict(
        provider="p", name="verify", method="POST", url="https://x/v1/verify",
        auth_header="X-Key", request_fields=["email"],
        response_fields=["email", "status"], label_field="status",
        doc_url="https://x/docs", doc_sha256="abc", pinned_on="2026-08-01",
    )
    base.update(over)
    return EndpointPin(**base)


def test_http_200_with_empty_body_is_a_violation_not_a_result():
    """The silent failure: 200, empty body, zero rows, no error."""
    with pytest.raises(PinViolation, match="empty body"):
        _pin().assert_response_shape({})


def test_renamed_response_field_is_caught():
    """Vendor renames `status` to `state`. Without the pin this reads as unknown."""
    with pytest.raises(PinViolation, match="missing pinned field"):
        _pin().assert_response_shape({"email": "a@x.com", "state": "valid"})


def test_stale_pin_refuses_to_call():
    with pytest.raises(PinViolation, match="pin is"):
        _pin(pinned_on="2020-01-01").assert_fresh()


# --- Gate 3: reconciliation -------------------------------------------------

def test_reconcile_fails_when_rows_reach_no_disposition():
    r = reconcile(input_rows=100, dispositions=["READY"] * 40 + ["REJECT"] * 30)
    assert not r.ok
    assert r.unaccounted == 30


def test_reconcile_passes_when_every_row_is_accounted_for():
    r = reconcile(input_rows=100, dispositions=["READY"] * 40 + ["REJECT"] * 55,
                  duplicates_dropped=5)
    assert r.ok and r.send_ready == 40 and r.excluded == 60


# --- Gate 4: classification -------------------------------------------------

def test_mislabelled_row_reconciles_but_fails_the_classify_gate():
    """The whole argument for two gates, in one test.

    Every row is present and counted, so reconciliation passes. Some of them
    are catch-alls sitting in READY. Only the re-check sees it.
    """
    ready = [f"u{i}@catchall.example" for i in range(100)]
    rec = reconcile(input_rows=100, dispositions=["READY"] * 100)
    assert rec.ok, "arithmetic is structurally blind to a wrong label"

    strict = {e: {"primary": VALID, "strict": CATCH_ALL} for e in ready}
    chk = classify_check(ready, strict, sample_rate=0.25, threshold=0.02)
    assert not chk.ok
    assert "catch_all counted as safe_to_send" in next(iter(chk.causes))


def test_rows_without_independent_evidence_are_not_counted_as_passing():
    ready = ["a@x.com", "b@x.com"]
    chk = classify_check(ready, {}, sample_rate=1.0, threshold=0.0)
    assert not chk.ok
    assert chk.causes.get("no_strict_evidence_available") == 2


# --- Routing ----------------------------------------------------------------

def test_catch_all_never_routes_ready_even_beside_a_valid():
    d = decide("a@x.com", {"p1": VALID, "p2": CATCH_ALL})
    assert d.disposition == HOLD and d.reason == "catch_all"


def test_provider_conflict_holds_rather_than_picking_a_side():
    d = decide("a@x.com", {"p1": VALID, "p2": INVALID})
    assert d.disposition == HOLD and d.needs_escalation


def test_unknown_is_not_treated_as_invalid():
    """An address nobody could resolve is unresolved, not dead."""
    d = decide("a@x.com", {"p1": UNKNOWN, "p2": UNKNOWN})
    assert d.disposition == HOLD and d.reason == "no_verdict"


def test_unanimous_valid_is_the_only_route_to_ready():
    assert decide("a@x.com", {"p1": VALID, "p2": VALID}).disposition == READY
    assert decide("a@x.com", {"p1": INVALID, "p2": INVALID}).disposition == REJECT


# --- Permutations -----------------------------------------------------------

def test_permutations_are_ordered_deduped_and_ascii_folded():
    out = permutations("José", "Núñez", "acme.com", max_variants=4)
    assert out[0] == "jose.nunez@acme.com"
    assert len(out) == len(set(out))
    assert all(c.isascii() for c in "".join(out))


def test_missing_surname_does_not_emit_duplicate_first_name_variants():
    out = permutations("jane", "", "acme.com")
    assert out == ["jane@acme.com"]


def test_lone_valid_beside_an_abstention_is_not_ready():
    """Regression from a measured false positive, 2026-08-15.

    On an address that had never existed, one provider returned valid while
    the only other returned unknown, having detected a forwarding setup and
    declined to probe. Dropping `unknown` before counting made that read as
    "unanimous valid" and routed a non-existent address to READY.
    """
    d = decide("ghost@x.com", {"p1": VALID, "p2": UNKNOWN})
    assert d.disposition == HOLD
    assert "uncorroborated_valid" in d.reason
    assert "p2" in d.reason


def test_single_provider_valid_still_ready_when_only_one_was_asked():
    """Not a regression: with one provider configured, its verdict is all
    there is. The corroboration rule applies only when a second opinion was
    actually solicited and withheld."""
    assert decide("a@x.com", {"p1": VALID}).disposition == READY


def test_two_valids_still_ready():
    assert decide("a@x.com", {"p1": VALID, "p2": VALID}).disposition == READY

"""Exit codes are the contract with CI.

A gate that prints FAIL and returns 0 is worse than no gate at all: automation
reads the exit code and never the prose, so a failing check becomes a green
build and nobody looks again.

Every one of these tests exists because the code did the wrong thing first.
"""

from __future__ import annotations

import pytest

from evcl.cli import main
from evcl.gates.reconcile import reconcile


def test_pins_check_exits_2_when_providers_are_unpinned(capsys):
    """Regression: printed 3 UNPINNED and still returned 0."""
    code = main(["pins", "--check"])
    out = capsys.readouterr().out
    assert "UNPINNED" in out, "fixture repo should ship real providers unpinned"
    assert code == 2, "unpinned providers must fail the build, not pass it"


def test_reconcile_rejects_double_counted_duplicates():
    """Regression: dedupe count was added on top of an already-deduped input.

    accounted then exceeded input_rows and `unaccounted` went negative, which
    reported as a generic failure instead of naming the real fault.
    """
    r = reconcile(input_rows=10, dispositions=["READY"] * 10, duplicates_dropped=3)
    assert not r.ok
    assert r.over_accounted == 3
    assert "double-counted" in r.render()


def test_reconcile_ok_when_duplicates_are_inside_the_input_count():
    """input_rows must be the PRE-dedupe candidate count."""
    r = reconcile(input_rows=13, dispositions=["READY"] * 10, duplicates_dropped=3)
    assert r.ok and r.send_ready == 10


def test_run_where_nothing_got_a_verdict_is_not_ok():
    """Regression: no API key -> every call failed -> "gates passed, exit 0".

    Every row lands in HOLD, so the arithmetic balances perfectly. A pipeline
    that answered nothing has not passed; it failed in the one way that
    happens to reconcile.
    """
    r = reconcile(input_rows=10, dispositions=["HOLD"] * 10, verdicts_obtained=0)
    assert not r.ok
    assert r.total_failure
    assert "reached a verdict" in r.render()


def test_partial_verdicts_still_reconcile():
    r = reconcile(input_rows=10, dispositions=["HOLD"] * 9 + ["READY"],
                  verdicts_obtained=1)
    assert r.ok and not r.total_failure


def test_missing_credential_exits_2_not_0(capsys, monkeypatch, tmp_path):
    """Regression: MissingCredential was retried, recorded as an error row,
    and the run reported success."""
    monkeypatch.delenv("MILLIONVERIFIER_API_KEY", raising=False)
    monkeypatch.setattr("evcl.cli._load_env", lambda: None)   # ignore any real .env

    src = tmp_path / "pilot.csv"
    src.write_text("email\nnobody@example.com\n", encoding="utf-8")

    code = main(["verify", str(src), "--live", "--providers", "millionverifier",
                 "--limit", "1"])
    assert code == 2
    assert "not set" in capsys.readouterr().err


def test_escalation_provider_may_not_also_be_a_primary():
    """Gate 4 needs a source the first pass did not use.

    Measured: this provider serves a cached domain-level verdict, so querying
    it twice can return the same answer wearing different clothes. See
    FINDINGS.md, Finding 2.
    """
    from evcl.io.ledger import Ledger
    from evcl.pipeline import run

    class Fake:
        def __init__(self, name): self.name = name

    with pytest.raises(ValueError, match="also a primary"):
        run([], [Fake("kitt")], Fake("kitt"), Ledger("runs/_t/ledger.jsonl"), None)

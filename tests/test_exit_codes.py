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

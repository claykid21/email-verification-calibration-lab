"""Gate 3 — count reconciliation.

input == send_ready + every exclusion reason, summed.

What this catches: rows vanishing. A join that dropped records, a filter that
silently ate a chunk, a dedupe that was more aggressive than intended.

What this does NOT catch, and the reason Gate 4 exists: a row with the wrong
label reconciles perfectly. It is present, it is counted, it is in a bucket.
It is in the wrong bucket. Arithmetic cannot see that. This is exactly the
Valcat example -- the count reconciled and 24 catch-alls were still sitting
in send_ready.

Counts come from evcl.io.csvio, which parses. Never from line counting.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field


@dataclass
class Reconciliation:
    input_rows: int
    disposition_counts: dict[str, int] = field(default_factory=dict)
    duplicates_dropped: int = 0
    verdicts_obtained: int = -1     # -1 = not supplied by the caller

    @property
    def accounted(self) -> int:
        return sum(self.disposition_counts.values()) + self.duplicates_dropped

    @property
    def unaccounted(self) -> int:
        """Rows that entered and reached no terminal bucket. Never negative."""
        return max(0, self.input_rows - self.accounted)

    @property
    def over_accounted(self) -> int:
        """Rows counted more than once. A different fault from losing them.

        `input_rows` must be the PRE-dedupe candidate count, because
        `duplicates_dropped` is one of the exclusion buckets. Passing an
        already-deduped count and then adding the dropped duplicates back in
        counts them twice, and the old code reported that as generic
        under-accounting via a negative number.
        """
        return max(0, self.accounted - self.input_rows)

    @property
    def total_failure(self) -> bool:
        """No address reached any verdict, on a run that had addresses.

        Every row lands in HOLD, every bucket balances, and the arithmetic is
        perfect -- so without this the gate reported ok on a run where nothing
        was verified at all. A pipeline that answered nothing has not passed;
        it has failed in the one way that happens to reconcile.
        """
        return self.verdicts_obtained == 0 and self.input_rows > 0

    @property
    def ok(self) -> bool:
        return self.accounted == self.input_rows and not self.total_failure

    @property
    def send_ready(self) -> int:
        return self.disposition_counts.get("READY", 0)

    @property
    def excluded(self) -> int:
        return self.accounted - self.send_ready

    def render(self) -> str:
        status = "ok  " if self.ok else "FAIL"
        head = (
            f"RECONCILE  {status}  input={self.input_rows:,}  "
            f"send_ready={self.send_ready:,}  excluded={self.excluded:,}"
        )
        lines = [head]
        for reason, n in sorted(self.disposition_counts.items(), key=lambda kv: -kv[1]):
            lines.append(f"{'':<22}{reason:<18} {n:,}")
        if self.duplicates_dropped:
            lines.append(f"{'':<22}{'duplicate':<18} {self.duplicates_dropped:,}")
        if self.unaccounted:
            lines.append(
                f"{'':<22}cause: {self.unaccounted:,} row(s) entered and reached no "
                f"terminal disposition"
            )
        if self.total_failure:
            lines.append(
                f"{'':<22}cause: 0 of {self.input_rows:,} address(es) reached a verdict. "
                f"Every provider call failed -- check credentials and connectivity."
            )
        if self.over_accounted:
            lines.append(
                f"{'':<22}cause: {self.over_accounted:,} row(s) double-counted. "
                f"input_rows must be the pre-dedupe candidate count."
            )
        return "\n".join(lines)


def reconcile(input_rows: int, dispositions: list[str], duplicates_dropped: int = 0,
              verdicts_obtained: int = -1) -> Reconciliation:
    """Every input row must appear in exactly one terminal bucket.

    `verdicts_obtained` is the number of addresses that got a real answer from
    at least one provider. Supplying it enables the total-failure check; pass
    -1 to skip it (the default, for callers that only have dispositions).
    """
    return Reconciliation(
        input_rows=input_rows,
        disposition_counts=dict(Counter(dispositions)),
        duplicates_dropped=duplicates_dropped,
        verdicts_obtained=verdicts_obtained,
    )

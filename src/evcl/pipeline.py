"""Orchestration: candidates -> primaries -> escalation -> gates -> report.

Order of operations, and why it is this order:

  1. Parse input with a real parser. Record both the record count and the
     physical line count, so the report can state what a naive count would
     have claimed.
  2. Run the primary providers. Every response lands on disk as it arrives.
  3. Route. READY / HOLD / REJECT.
  4. Escalate ONLY catch_all and provider_conflict rows to the paid third
     provider. Everything else is already decided, and paying to re-confirm a
     unanimous verdict is spending a client's money to feel better.
  5. Gate 3, reconcile. Gate 4, sampled re-classification.
  6. Exit 2 if either gate fails. The push is blocked; nothing is exported.

Step 4 is where the cost argument lives. Escalation is the expensive call, and
it fires on the minority of rows that are genuinely ambiguous.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .gates.classify_check import ClassifyCheck, classify_check, draw_sample
from .gates.reconcile import Reconciliation, reconcile
from .io.csvio import CsvStats, count_records, read_rows
from .io.ledger import Ledger
from .normalize import CATCH_ALL, ERROR, UNKNOWN, LabelMap
from .permute import permutations
from .providers.base import BudgetExceeded, Provider
from .route import HOLD, READY, Decision, decide


@dataclass
class RunResult:
    stats: CsvStats
    decisions: list[Decision]
    reconciliation: Reconciliation
    classify: ClassifyCheck
    ledger: Ledger
    escalated: int
    duplicates_dropped: int

    @property
    def blocked(self) -> bool:
        return not (self.reconciliation.ok and self.classify.ok)

    @property
    def exit_code(self) -> int:
        return 2 if self.blocked else 0


def candidates_from_csv(path: str | Path, *, max_variants: int | None = 3) -> tuple[list[str], int, CsvStats]:
    """Expand people rows into candidate addresses.

    Accepts either an `email` column (already-known addresses, used as-is) or
    first/last/domain (permutations generated locally at zero cost).
    """
    stats = count_records(path)
    seen: set[str] = set()
    out: list[str] = []
    dupes = 0

    for row in read_rows(path):
        direct = (row.get("email") or "").strip().lower()
        if direct:
            cands = [direct]
        else:
            cands = permutations(
                row.get("first_name", ""), row.get("last_name", ""),
                row.get("domain", ""), max_variants=max_variants,
            )
        for c in cands:
            if c in seen:
                dupes += 1
                continue
            seen.add(c)
            out.append(c)

    return out, dupes, stats


def run(
    emails: Iterable[str],
    primaries: list[Provider],
    escalation: Provider | None,
    ledger: Ledger,
    labels: LabelMap,
    *,
    sample_rate: float = 0.25,
    threshold: float = 0.02,
    duplicates_dropped: int = 0,
    stats: CsvStats | None = None,
) -> RunResult:
    emails = list(emails)

    # Gate 4's independence assumption, enforced rather than documented.
    #
    # Measured 2026-08-15: this provider serves a cached domain-level verdict.
    # Re-querying it minutes after the domain's real behaviour changed returned
    # the stale answer, including for addresses it had never seen. So a
    # same-provider re-check is not a second opinion -- it can be the first
    # answer served twice, and the gate would report agreement while proving
    # only that a cache is consistent with itself.
    if escalation is not None:
        clash = {p.name for p in primaries} & {escalation.name}
        if clash:
            raise ValueError(
                f"Escalation provider {clash} is also a primary. Gate 4 needs "
                f"evidence from a source the first pass did not use; the same "
                f"provider queried twice may return a cached verdict. See "
                f"FINDINGS.md, Finding 2."
            )

    # --- primaries ---------------------------------------------------------
    per_email: dict[str, dict[str, str]] = {}
    for email in emails:
        for p in primaries:
            try:
                rec = p.verify(email)
            except BudgetExceeded:
                # Not an error. The ceiling did its job; everything bought so
                # far is on disk and the gates still run over the partial set.
                break
            per_email.setdefault(email, {})[p.name] = rec.canonical

    decisions = [decide(e, per_email.get(e, {})) for e in emails]

    # --- escalation: ambiguous rows only ------------------------------------
    strict: dict[str, dict[str, str]] = {}
    escalated = 0
    if escalation is not None:
        for d in decisions:
            if not d.needs_escalation:
                continue
            try:
                rec = escalation.verify(d.email)
            except BudgetExceeded:
                break
            escalated += 1
            strict[d.email] = {**d.canonical_labels, escalation.name: rec.canonical}

    # Re-decide escalated rows with the extra evidence. A row the escalation
    # provider still calls catch_all stays on HOLD -- the vendor's own claimed
    # hit rate is not a licence to promote it, and this project measures that
    # claim rather than consuming it.
    final: list[Decision] = []
    for d in decisions:
        if d.email in strict:
            nd = decide(d.email, strict[d.email], escalated=True)
            if nd.disposition == READY and CATCH_ALL in d.canonical_labels.values():
                nd = Decision(d.email, HOLD, "catch_all_unconfirmed_by_escalation",
                              strict[d.email], escalated=True)
            final.append(nd)
        else:
            final.append(d)

    # --- Gate 4 pre-pass: buy independent evidence for a slice of READY -----
    # Escalation above only fires on ambiguous rows, which are by definition
    # NOT the rows routed READY. Without this pass, Gate 4 would re-decide
    # READY rows against the same primary labels that produced them and pass
    # every time -- confirming the code is deterministic and catching nothing.
    # The rows that need an independent opinion are precisely the confident
    # ones. That is the whole design.
    ready = [d.email for d in final if d.disposition == READY]
    sample = draw_sample(ready, sample_rate=sample_rate)
    if escalation is not None:
        for email in sample:
            if email in strict:
                continue
            try:
                rec = escalation.verify(email)
            except BudgetExceeded:
                break
            escalated += 1
            labels_seen = next((d.canonical_labels for d in final if d.email == email), {})
            strict[email] = {**labels_seen, escalation.name: rec.canonical}

    # --- gates -------------------------------------------------------------
    rec_gate = reconcile(
        # Pre-dedupe candidate count. `duplicates_dropped` is an exclusion
        # bucket, so it has to be inside the input total or it gets counted
        # twice -- once as an input that vanished, once as an exclusion.
        input_rows=len(emails) + duplicates_dropped,
        dispositions=[d.disposition for d in final],
        duplicates_dropped=duplicates_dropped,
        # Addresses where at least one provider actually answered. Without
        # this, a run in which every call failed reconciles perfectly (all
        # HOLD) and reports ok.
        verdicts_obtained=sum(
            1 for d in final
            if any(l not in {ERROR, UNKNOWN} for l in d.canonical_labels.values())
        ),
    )

    cls_gate = classify_check(ready, strict_for(final, strict, ledger),
                              sample=sample, threshold=threshold)

    return RunResult(
        stats=stats or CsvStats(len(emails), len(emails) + 1, []),
        decisions=final,
        reconciliation=rec_gate,
        classify=cls_gate,
        ledger=ledger,
        escalated=escalated,
        duplicates_dropped=duplicates_dropped,
    )


def strict_for(decisions, strict, ledger) -> dict[str, dict[str, str]]:
    """Stricter evidence for the re-check.

    Only evidence from a provider the first pass did NOT weigh counts. The
    ledger fallback exists for resumed runs, where a previous invocation
    already bought an escalation verdict, and it applies solely when the
    ledger holds a provider absent from that row's original decision.

    Rows left without independent evidence are deliberately omitted, so Gate 4
    reports them as `no_strict_evidence_available` instead of passing them.
    An unchecked row is not a clean row, and quietly treating it as one would
    hand back a gate that always says ok.
    """
    out = dict(strict)
    by_email = ledger.by_email()
    for d in decisions:
        if d.email in out:
            continue
        extra = {
            r["provider"]: r["canonical"]
            for r in by_email.get(d.email, [])
            if r["provider"] not in d.canonical_labels
        }
        if extra:
            out[d.email] = {**d.canonical_labels, **extra}
    return out

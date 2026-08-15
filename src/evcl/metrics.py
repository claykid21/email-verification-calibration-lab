"""Measurement, split by what the evidence can actually support.

The rule this module enforces in code rather than in a README
-------------------------------------------------------------
Accuracy is only computable against known truth. On a real client list nobody
knows the answer, so false-positive and false-negative rates are not merely
hard to obtain there -- they are undefined.

`accuracy_metrics()` therefore requires a truth ledger and raises without one.
`observational_metrics()` runs on any list and returns only what unlabelled
data can support: disagreement, coverage, cost, latency.

The temptation this closes off is real and specific: run the pipeline on 4,000
client rows, count READY, and describe the result as "94% accurate". That
number would be a measure of how often two providers agreed, which is not
accuracy and can be high precisely when both are wrong in the same direction.
"""

from __future__ import annotations

import statistics
from collections import Counter
from dataclasses import dataclass, field

from .normalize import CATCH_ALL, ERROR, UNKNOWN, VALID


class TruthUnavailable(Exception):
    """Accuracy was requested for addresses whose real status is unknown."""


@dataclass
class ObservationalMetrics:
    """Computable on any list, labelled or not."""

    addresses: int
    provider_calls: int
    # Two different questions, kept apart because collapsing them hid a
    # 7-of-7 divergence behind a reported 0.0%.
    #
    # conflict_rate:   providers returned contradictory VERDICTS
    #                  (valid vs invalid vs catch_all). Someone is wrong.
    # divergence_rate: providers returned different answers at all, counting
    #                  an abstention as an answer. One saying "safe to send"
    #                  while the only other says "I cannot tell" is not
    #                  agreement, and it is the case the routing rule exists
    #                  for -- so the metric must be able to see it.
    conflict_rate: float
    divergence_rate: float
    abstention_rate: float          # share of calls returning unknown/error
    catch_all_rate: float
    unknown_rate: float
    error_rate: float
    coverage: float                     # share reaching any non-unknown verdict
    cost_usd: float
    cost_per_completed_classification: float
    median_latency_ms: float
    p95_latency_ms: float
    dispositions: dict[str, int] = field(default_factory=dict)


@dataclass
class AccuracyMetrics:
    """Computable ONLY against controlled addresses with known truth."""

    labelled_addresses: int
    false_positives: int                # truth=invalid, called deliverable
    false_negatives: int                # truth=valid, rejected
    true_positives: int
    true_negatives: int
    catch_all_detected: int
    catch_all_missed: int
    unresolved: int                     # landed HOLD; neither right nor wrong

    @property
    def false_positive_rate(self) -> float:
        d = self.false_positives + self.true_negatives
        return self.false_positives / d if d else 0.0

    @property
    def false_negative_rate(self) -> float:
        d = self.false_negatives + self.true_positives
        return self.false_negatives / d if d else 0.0


def observational_metrics(ledger_records, decisions) -> ObservationalMetrics:
    by_email: dict[str, list[dict]] = {}
    for r in ledger_records:
        by_email.setdefault(r["email"], []).append(r)

    conflicted = 0
    diverged = 0
    catch_all = 0
    multi = 0
    for _, recs in by_email.items():
        all_labels = {r["canonical"] for r in recs}
        verdicts = {l for l in all_labels if l not in {ERROR, UNKNOWN}}
        if CATCH_ALL in all_labels:
            catch_all += 1
        if len(recs) > 1:
            multi += 1
            if len(verdicts) > 1:
                conflicted += 1
            if len(all_labels) > 1:
                diverged += 1

    all_recs = [r for rs in by_email.values() for r in rs]
    lat = [r["latency_ms"] for r in all_recs if r.get("ok")]
    cost = round(sum(r.get("cost_usd", 0.0) for r in all_recs), 6)

    n = len(by_email) or 1
    unknown = sum(1 for rs in by_email.values()
                  if all(r["canonical"] in {UNKNOWN, ERROR} for r in rs))
    errors = sum(1 for r in all_recs if not r.get("ok"))
    completed = len(by_email) - unknown

    return ObservationalMetrics(
        addresses=len(by_email),
        provider_calls=len(all_recs),
        # Denominator is addresses seen by >1 provider. Dividing by all
        # addresses would dilute the rate with rows that had no second opinion
        # and could not have disagreed.
        conflict_rate=conflicted / multi if multi else 0.0,
        divergence_rate=diverged / multi if multi else 0.0,
        abstention_rate=(sum(1 for r in all_recs
                             if r["canonical"] in {UNKNOWN, ERROR}) / len(all_recs)
                         if all_recs else 0.0),
        catch_all_rate=catch_all / n,
        unknown_rate=unknown / n,
        error_rate=errors / len(all_recs) if all_recs else 0.0,
        coverage=completed / n,
        cost_usd=cost,
        cost_per_completed_classification=round(cost / completed, 6) if completed else 0.0,
        median_latency_ms=statistics.median(lat) if lat else 0.0,
        p95_latency_ms=(statistics.quantiles(lat, n=20)[18] if len(lat) >= 20
                        else (max(lat) if lat else 0.0)),
        dispositions=dict(Counter(d.disposition for d in decisions)),
    )


def accuracy_metrics(decisions, truth: dict[str, str]) -> AccuracyMetrics:
    """`truth` maps email -> known status from the controlled domains.

    Addresses absent from `truth` are not scored and not silently assumed
    correct -- they raise. Quietly skipping them would inflate every rate here
    by dropping exactly the rows that are hardest to classify.
    """
    if not truth:
        raise TruthUnavailable(
            "accuracy_metrics() needs a controlled-truth ledger. On an unlabelled "
            "list, use observational_metrics(): disagreement and coverage are "
            "measurable there, accuracy is not."
        )

    scored = [d for d in decisions if d.email in truth]
    if not scored:
        raise TruthUnavailable("No decisions overlap the truth ledger; nothing to score.")

    fp = fn = tp = tn = ca_hit = ca_miss = unresolved = 0
    for d in scored:
        t = truth[d.email]
        called_sendable = d.disposition == "READY"

        if t == CATCH_ALL:
            if CATCH_ALL in d.canonical_labels.values():
                ca_hit += 1
            else:
                ca_miss += 1
            # A catch-all address routed READY is a false positive as well as
            # a missed detection. Both are counted; they are different faults.
            if called_sendable:
                fp += 1
            continue

        if d.disposition == "HOLD":
            unresolved += 1
            continue

        if t == VALID:
            tp += 1 if called_sendable else 0
            fn += 0 if called_sendable else 1
        else:
            fp += 1 if called_sendable else 0
            tn += 0 if called_sendable else 1

    return AccuracyMetrics(
        labelled_addresses=len(scored),
        false_positives=fp,
        false_negatives=fn,
        true_positives=tp,
        true_negatives=tn,
        catch_all_detected=ca_hit,
        catch_all_missed=ca_miss,
        unresolved=unresolved,
    )

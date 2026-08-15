"""Gate 4 — sampled re-classification.

This is the gate that earns its keep. Gate 3 proves nothing went missing;
this one assumes something got labelled wrong and goes looking.

A slice of everything routed READY is re-run through a stricter check. If the
two passes disagree beyond a threshold, the run fails and the push is blocked.

The two gates are not the same test and must not be collapsed:

    RECONCILE  ok    input=1,204  send_ready=412  excluded=792
    CLASSIFY   FAIL  agent_verified=412  recheck=388  delta=24
                     cause: status=catch_all counted as safe_to_send
    exit 2 -- push blocked

The count reconciled. A mislabelled row always reconciles, because it is
present and counted -- just filed wrong. Arithmetic is structurally blind to
it. Only re-deciding the row catches it.

`strict_labels` should come from a source the first pass did not use: a third
provider, or the controlled-truth ledger. Re-running the identical logic over
the identical data reproduces the identical mistake and proves only that the
code is deterministic.
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass, field

from ..route import READY, decide

DEFAULT_SAMPLE = 0.25
DEFAULT_THRESHOLD = 0.02   # 2% of the sample may disagree before the run fails


@dataclass
class ClassifyCheck:
    agent_verified: int
    sampled: int
    recheck_passed: int
    delta: int
    threshold: float
    causes: dict[str, int] = field(default_factory=dict)

    @property
    def delta_rate(self) -> float:
        return self.delta / self.sampled if self.sampled else 0.0

    @property
    def ok(self) -> bool:
        return self.delta_rate <= self.threshold

    MIN_SAMPLE_FOR_PROJECTION = 30

    def projected_range_at_full_volume(self) -> tuple[int, int] | None:
        """Wilson 95% interval for bad rows across the whole READY set.

        Returns None below MIN_SAMPLE_FOR_PROJECTION. Projecting a point
        estimate from 1 bad row in a sample of 6 is not defensible -- the true
        rate is somewhere between roughly 3% and 60%, and printing a single
        number implies a precision the sample cannot carry. Below the
        threshold the gate reports the raw counts and says nothing more.
        """
        n = self.sampled
        if n < self.MIN_SAMPLE_FOR_PROJECTION:
            return None
        p, z = self.delta_rate, 1.96
        denom = 1 + z**2 / n
        centre = (p + z**2 / (2 * n)) / denom
        half = z * ((p * (1 - p) / n + z**2 / (4 * n**2)) ** 0.5) / denom
        lo, hi = max(0.0, centre - half), min(1.0, centre + half)
        return round(lo * self.agent_verified), round(hi * self.agent_verified)

    def render(self) -> str:
        status = "ok  " if self.ok else "FAIL"
        # sampled and passed are both printed. Reporting only "recheck=5"
        # against "agent_verified=22" reads as 5 of 22 rechecked-and-passed,
        # when it was 5 of 6 sampled. Two different numbers, one label.
        lines = [
            f"CLASSIFY   {status}  agent_verified={self.agent_verified:,}  "
            f"sampled={self.sampled:,}  passed={self.recheck_passed:,}  delta={self.delta:,}"
        ]
        for cause, n in sorted(self.causes.items(), key=lambda kv: -kv[1]):
            lines.append(f"{'':<22}cause: {cause} ({n:,})")
        if not self.ok:
            lines.append(
                f"{'':<22}delta_rate={self.delta_rate:.1%} > threshold={self.threshold:.1%}"
            )
            rng = self.projected_range_at_full_volume()
            if rng:
                lines.append(
                    f"{'':<22}projected {rng[0]:,}-{rng[1]:,} bad rows across "
                    f"{self.agent_verified:,} READY (95% CI)"
                )
            else:
                lines.append(
                    f"{'':<22}sample of {self.sampled} too small to project a rate; "
                    f"counts only"
                )
        return "\n".join(lines)


def draw_sample(
    ready_emails: list[str],
    *,
    sample_rate: float = DEFAULT_SAMPLE,
    seed: int | None = 1337,
) -> list[str]:
    """Choose which READY rows get an independent second opinion.

    Drawn here rather than inside classify_check so the caller can go and BUY
    strict evidence for exactly these addresses first. Sampling twice -- once
    to spend, once to score -- would check rows nothing was purchased for.

    `seed` is fixed by default so a failing run is reproducible while it is
    being argued about. Pass seed=None for an independent draw.
    """
    if not ready_emails:
        return []
    rng = random.Random(seed)
    n = max(1, round(len(ready_emails) * sample_rate))
    return rng.sample(ready_emails, min(n, len(ready_emails)))


def classify_check(
    ready_emails: list[str],
    strict_labels: dict[str, dict[str, str]],
    *,
    sample: list[str] | None = None,
    sample_rate: float = DEFAULT_SAMPLE,
    threshold: float = DEFAULT_THRESHOLD,
    seed: int | None = 1337,
) -> ClassifyCheck:
    """Re-decide a sample of READY rows using stricter evidence.

    `strict_labels` must come from a source the first pass did not use.
    Passing the primaries' own labels back in makes this gate assert that the
    code is deterministic, which it is, and nothing else.
    """
    if not ready_emails:
        return ClassifyCheck(0, 0, 0, 0, threshold)

    sample = sample if sample is not None else draw_sample(
        ready_emails, sample_rate=sample_rate, seed=seed
    )

    passed = 0
    causes: Counter[str] = Counter()
    for email in sample:
        labels = strict_labels.get(email)
        if labels is None:
            causes["no_strict_evidence_available"] += 1
            continue
        d = decide(email, labels, escalated=True)
        if d.disposition == READY:
            passed += 1
        else:
            causes[f"{d.reason} counted as safe_to_send"] += 1

    return ClassifyCheck(
        agent_verified=len(ready_emails),
        sampled=len(sample),
        recheck_passed=passed,
        delta=len(sample) - passed,
        threshold=threshold,
        causes=dict(causes),
    )

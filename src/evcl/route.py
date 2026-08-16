"""READY / HOLD / REJECT.

The routing rule, and the reason for each branch:

  REJECT  every provider that returned a verdict says invalid, and at least
          one did. Sending here is a guaranteed bounce.

  HOLD    any of: providers disagree; any provider says catch_all; the only
          answers are unknown/error; or the escalation provider was called
          and could not resolve it. HOLD is not a soft REJECT -- it is
          "the evidence does not support a send", which is a different and
          honest claim.

  READY   at least one provider says valid, no provider contradicts it, and
          nothing is catch_all.

Design decision worth defending: catch_all NEVER becomes READY on the strength
of a primary verifier alone. A catch-all domain accepts mail addressed to
anything, including a local part nobody has ever used, so a positive result
against such a domain says something about the domain and nothing about the
mailbox. Treating those two statements as the same one is precisely how a
list arrives 90 bounces heavier than it was reported to be.

Escalation to a third provider (BounceBan) may move catch_all to READY or
REJECT, but only in the direction its measured accuracy on the controlled set
supports -- and that measurement is an output of this project, not an
assumption of it. Until a run has produced it, escalated rows stay on HOLD.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .normalize import CATCH_ALL, ERROR, INVALID, UNKNOWN, VALID

READY = "READY"
HOLD = "HOLD"
REJECT = "REJECT"


@dataclass
class Decision:
    email: str
    disposition: str
    reason: str
    canonical_labels: dict[str, str] = field(default_factory=dict)
    escalated: bool = False

    @property
    def needs_escalation(self) -> bool:
        """Only conflicts and catch-alls earn a paid third call."""
        return self.disposition == HOLD and self.reason in {"catch_all", "provider_conflict"}


def decide(email: str, labels: dict[str, str], *, escalated: bool = False) -> Decision:
    """`labels` maps provider name -> canonical label."""
    verdicts = {p: l for p, l in labels.items() if l not in {ERROR, UNKNOWN}}

    def out(disposition: str, reason: str) -> Decision:
        return Decision(email, disposition, reason, dict(labels), escalated)

    if not verdicts:
        return out(HOLD, "no_verdict")

    values = set(verdicts.values())

    if CATCH_ALL in values:
        # Checked before conflict, deliberately. A catch-all sitting next to a
        # valid is the single most dangerous combination in the whole set, and
        # labelling it "conflict" would understate what it is.
        return out(HOLD, "catch_all")

    if values == {INVALID}:
        return out(REJECT, "all_invalid")

    if VALID in values and INVALID in values:
        return out(HOLD, "provider_conflict")

    if values == {VALID}:
        # Corroboration requirement, added after a measured false positive.
        #
        # 2026-08-15: on an address that had never existed, MillionVerifier
        # returned `ok` while Reoon returned `unknown` with is_safe_to_send
        # false, having detected a forwarding setup and declined to probe.
        # The old rule dropped `unknown` before counting, so a single valid
        # beside an abstention read as "unanimous" and routed READY. Gate 4
        # then blocked the export (exit 2) and no send file was written, so
        # the non-existent address never left this layer.
        #
        # One provider saying yes while the only other says "I cannot tell"
        # is not agreement. It is one opinion. When more than one provider was
        # asked, at least two must actually answer.
        if len(labels) > 1 and len(verdicts) < 2:
            abstained = sorted(p for p, l in labels.items() if l in {ERROR, UNKNOWN})
            return out(HOLD, f"uncorroborated_valid (no verdict from {', '.join(abstained)})")
        return out(READY, "unanimous_valid")

    return out(HOLD, "insufficient_evidence")

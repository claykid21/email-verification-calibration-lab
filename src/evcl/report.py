"""Evidence report.

Written to survive a hostile read. Rules it follows:

  - Measured numbers and quoted numbers are labelled as such, separately.
  - Accuracy appears only in the controlled-set section. On unlabelled input
    there is a disagreement rate and a coverage rate, and no accuracy claim,
    because none is computable.
  - What the run could not determine gets its own section rather than a
    footnote. HOLD counts are a finding, not a gap in the finding.
"""

from __future__ import annotations

from .metrics import AccuracyMetrics, ObservationalMetrics


def render(
    *,
    obs: ObservationalMetrics,
    acc: AccuracyMetrics | None,
    reconciliation,
    classify,
    stats,
    escalated: int,
    unmapped: list[tuple[str, str]],
    blocked: bool,
    mode: str = "fixture",
) -> str:
    L: list[str] = []
    add = L.append

    add("# Email Verification Calibration Lab -- run report")
    add("")
    if mode != "live":
        add("> **OFFLINE FIXTURE DEMONSTRATION -- no provider was called.**")
        add("> Responses, latencies and costs below are replayed from")
        add("> `tests/fixtures/scenarios.yaml`, not measured. The control domains are")
        add("> RFC 2606 reserved names, not provisioned mail infrastructure. Nothing")
        add("> here describes any real provider's performance.")
        add("")
    add("## Verdict")
    add("")
    add("```")
    add(reconciliation.render())
    add(classify.render())
    add(f"exit {2 if blocked else 0}" + (" -- push blocked" if blocked else " -- gates passed"))
    add("```")
    add("")

    add("## Counting")
    add("")
    add(f"- Records (real CSV parser): **{stats.records:,}**")
    add(f"- Physical lines in file: {stats.physical_lines:,}")
    if stats.inflation:
        add(f"- **A line-based count (`wc -l`) would have over-reported by "
            f"{stats.inflation:,} rows.** Embedded newlines in free-text columns.")
    else:
        add("- No embedded newlines in this file; both counts agree. The parser is "
            "still what produced the number.")
    add("")

    add("## Observed on this run" if mode != "live" else "## Measured on this run")
    add("")
    if mode != "live":
        add("_Fixture values, not measurements. Replayed from recorded responses._")
        add("")
    add(f"- Addresses: {obs.addresses:,}")
    add(f"- Provider calls: {obs.provider_calls:,}")
    add(f"- Escalation calls (ambiguous rows + READY sample): {escalated:,}")
    add(f"- Provider **conflict** rate: **{obs.conflict_rate:.1%}** "
        f"(contradictory verdicts; someone is wrong)")
    add(f"- Provider **divergence** rate: **{obs.divergence_rate:.1%}** "
        f"(different answers at all, counting an abstention as an answer)")
    add(f"- Abstention rate: {obs.abstention_rate:.1%} "
        f"(calls returning unknown or error)")
    add("")
    add("_Both rates are over addresses seen by more than one provider. They are "
        "reported separately because one provider saying \"safe to send\" while "
        "the only other says \"I cannot tell\" is not agreement, and collapsing "
        "the two hid exactly that case behind a 0.0%._")
    add(f"- Catch-all rate: {obs.catch_all_rate:.1%}")
    add(f"- Unknown rate: {obs.unknown_rate:.1%}")
    add(f"- Transport/contract error rate: {obs.error_rate:.1%}")
    add(f"- Provider-verdict coverage (a provider answered): {obs.coverage:.1%}")
    add(f"- Estimated list-price cost: ${obs.cost_usd:.4f} "
        f"(${obs.cost_per_completed_classification:.5f} per completed classification)")
    add("  _Calculated as list price x call count. No provider has been observed "
        "decrementing a credit balance, so this is an estimate, not observed spend._")
    add(f"- Latency: median {obs.median_latency_ms:.0f} ms, p95 {obs.p95_latency_ms:.0f} ms")
    add("")
    add("Routing:")
    for k, v in sorted(obs.dispositions.items(), key=lambda kv: -kv[1]):
        add(f"- {k}: {v:,}")
    add("")

    if acc is not None:
        add("## Accuracy -- controlled addresses only")
        add("")
        add("Computable here and nowhere else: these addresses have known truth.")
        if mode != "live":
            add("")
            add("**These figures score the fixtures against themselves.** The faults "
                "below were planted by `tests/make_controlled_set.py` to prove the "
                "gates detect them. They are not a provider's error rate.")
        add("")
        add(f"- Labelled addresses scored: {acc.labelled_addresses:,}")
        add(f"- False positives (invalid or catch-all called sendable): "
            f"**{acc.false_positives:,}** ({acc.false_positive_rate:.1%})")
        add(f"- False negatives (valid rejected): {acc.false_negatives:,} "
            f"({acc.false_negative_rate:.1%})")
        add(f"- True positives: {acc.true_positives:,}")
        add(f"- True negatives: {acc.true_negatives:,}")
        add(f"- Catch-all correctly detected: {acc.catch_all_detected:,}")
        add(f"- Catch-all missed: **{acc.catch_all_missed:,}**")
        add(f"- Left unresolved on HOLD (neither right nor wrong): {acc.unresolved:,}")
    else:
        add("## Accuracy")
        add("")
        add("**Not computable on this input.** No truth ledger was supplied, so the "
            "real status of these addresses is unknown. Disagreement and coverage "
            "above are measured; accuracy is not, and is therefore not stated.")
    add("")

    add("## What this run does not establish")
    add("")
    add("- Catch-all domains accept mail addressed to anything, including local "
        "parts nobody has ever used. A positive result against such a domain is a "
        "statement about the domain, not about the mailbox. Those rows are HOLD.")
    add("- The escalation provider's published catch-all hit rate is a vendor claim. "
        "The figures above measure it against controlled truth rather than assuming it.")
    add("- Pattern ordering in the permutation generator is a prior about naming "
        "conventions, not a measurement.")
    add("- Provider pricing is quoted from vendor pages on the date in "
        "`config/providers.yaml`. The cost figures above are that list price "
        "multiplied by call count. Actual credits consumed have not been "
        "observed, so no cost figure here is measured spend.")
    if unmapped:
        add(f"- **{len(unmapped)} unmapped provider status value(s) seen** and routed to "
            f"`unknown`: {unmapped}. Add them to `config/label_map.yaml`.")
    add("")

    return "\n".join(L)

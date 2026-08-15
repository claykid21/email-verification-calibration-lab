---
name: email-verification-calibration
description: Verify and route an email list with two independent gates before any send, and measure verifier accuracy against controlled addresses with known truth. Use when the user asks to verify emails, clean or QA a lead list, check a list before sending, investigate a bounce rate, compare email verification providers, decide whether catch-all addresses are safe, reconcile campaign row counts, or price an enrichment run per row. Triggers on "verify this list", "is this list safe to send", "why did we bounce", "catch-all", "which verifier is better", "cost per row", "pre-send QA".
---

# Email Verification Calibration Lab

Route an email list to READY / HOLD / REJECT with evidence, and block the send
when the evidence does not support it.

## Before doing anything

Run `evcl pins --check`. If the provider you intend to call is UNPINNED, stop
and say so. Do not call it, and do not infer its endpoint or field names from
memory — that is the specific failure this skill exists to prevent. Ask the
user to open the vendor doc, or offer to fetch and read it with them, then fill
`config/endpoint_pins.yaml` and set `pinned_on` to today.

## Standing rules

These are not preferences. Breaking any of them silently produces a file that
looks complete and is not.

1. **Never count rows with `wc -l`, `wc -l`-equivalents, or line splitting.**
   Free-text columns contain newlines. Use `evcl.io.csvio.count_records`.
   Report the parser count, and report the inflation figure if it is non-zero.

2. **Never call an endpoint without a pin.** And never treat a 200 that lacks
   the pinned response fields as "no results" — it is a broken contract.

3. **Never let `catch_all` reach READY.** A catch-all domain accepts anything.
   A positive probe against it describes the domain, not the mailbox.

4. **Never map an unrecognised provider status to anything sendable.** Unknown
   statuses go to `unknown`, which routes HOLD.

5. **Never claim accuracy on a list without known truth.** On a client list you
   may report disagreement rate and coverage. False-positive and
   false-negative rates are undefined there. `accuracy_metrics()` raises
   rather than letting this one slip through.

6. **Write to disk as you go.** Never accumulate results in memory and flush at
   the end.

7. **Pilot before volume.** Ten rows, record cost and yield, then scale. Report
   cost per completed classification from the ledger, never an estimate.

8. **Check the ledger before buying.** An `(email, provider)` pair already
   purchased is never purchased again.

## Workflow

1. `evcl pins --check` — refuse to proceed on unpinned providers in play.
2. Parse input, report record count vs physical lines.
3. Expand to candidates locally (`permute.py`). Free.
4. Primaries → normalize → route.
5. Escalate **only** catch-all and conflict rows.
6. Draw the Gate 4 sample from READY rows and buy independent evidence for
   exactly those addresses. Sampling twice — once to spend, once to score —
   checks rows nothing was purchased for.
7. Gate 3 reconcile, Gate 4 classify. Exit 2 blocks the push.
8. Write the evidence report. State what the run does not establish.

## Reporting to a human

Lead with the verdict, then the number, then the evidence. If a gate failed,
say so in the first line and give the cause before anything else. If a
campaign underperformed, say that first, unprompted.

Say "I don't know, here is how I would find out" rather than producing a
number the data cannot support.

## Calibrating a new provider

1. Pin its endpoint from the live doc.
2. Add its status vocabulary to `config/label_map.yaml`. Map its catch-all
   equivalent to `catch_all` no matter what the vendor calls it — `valid_risk`,
   `accept_all`, `risky` are all the same thing wearing different names.
3. `evcl calibrate` and read false positives, false negatives, catch-all
   detection, cost per completed classification, latency.
4. A vendor's published hit rate is a claim to be measured, never an input to
   routing.

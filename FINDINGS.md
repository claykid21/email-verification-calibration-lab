# Findings

Measured results only. Everything here came from live API calls against a
domain whose true state was known and deliberately changed between rounds.

- **Provider:** MillionVerifier, single-email endpoint
- **Domain:** a live domain on Cloudflare Email Routing, three real forwarding
  addresses configured, everything else non-existent
- **Date:** 2026-08-15
- **Total spend:** ~$0.067 across 18 calls

Costs are the provider's list price multiplied by call count. The API returned
`credits: 500` on every call without visibly decrementing, so real credit
consumption is **not** confirmed. Do not quote a cost-per-row from this.

---

## Finding 1 — Cloudflare's catch-all "Drop" action accepts mail, then discards it

Round 1 ran with the domain's catch-all rule **Active, action = Drop**.

| address | true state | result |
|---|---|---|
| `ai.specialist@` | real | `catch_all` |
| `cloud@` | real | `catch_all` |
| `prithvigtm@` | real | `catch_all` |
| 4 invented local parts | do not exist | `catch_all` (all four) |

Seven addresses, three real and four not, **one identical verdict for all
seven**. Zero discriminative power.

"Drop" does not reject at the SMTP door. It accepts the message and bins it
afterwards, which is indistinguishable from a catch-all domain to any verifier.

**Consequence:** every domain on Cloudflare Email Routing with catch-all
enabled is unverifiable, regardless of how few real mailboxes it has. If a
pipeline treated `catch_all` as sendable here, **4 of 7 addresses (57%) would
have bounced.**

This is the failure the routing rule exists to prevent, reproduced on purpose
against known truth.

---

## Finding 2 — the verdict is not a pure function of the mailbox's current state

The catch-all rule was then toggled **off** and the same seven addresses re-run
minutes later.

| address | true state | round 1 | round 2 |
|---|---|---|---|
| `ai.specialist@` | real | `catch_all` | `ok` |
| `cloud@` | real | `catch_all` | `catch_all` |
| `prithvigtm@` | real | `catch_all` | `catch_all` |
| `zzq7x4mnb9wvk2@` | fake | `catch_all` | `invalid` / `no_mailbox` |
| `notarealuser8827@` | fake | `catch_all` | `invalid` / `no_mailbox` |
| `xkjqfake3391@` | fake | `catch_all` | `catch_all` |
| `doesnotexist5512@` | fake | `catch_all` | `catch_all` |

3 of 7 correct. Four returned verdicts identical to round 1.

A third round used four local parts the API had **never seen**. All four
returned `catch_all`.

Two facts constrain the explanation:

1. Round 2 produced two `no_mailbox` results. A verifier can only learn that by
   being rejected at SMTP — so the toggle demonstrably took effect and the
   domain now refuses unknown recipients.
2. Brand-new addresses at that same domain still return `catch_all`.

Both can only hold if the provider is serving a **cached domain-level
catch-all classification** instead of probing fresh.

**Stated as inference, not proof:** this is the reading most consistent with
the observations. The alternative — inconsistent state across probe nodes —
produces the same external behaviour and cannot be distinguished from outside.
Either way the operational conclusion is identical.

### Why this matters more than Finding 1

Gate 4 re-checks a sample of `READY` rows against a stricter source, on the
assumption that the second look is independent of the first.

**Against the same provider, it is not.** A re-check minutes later can return a
cached verdict — the first answer wearing a second answer's clothes. The gate
would report agreement and prove only that the cache is consistent with itself.

Corrected design rule, now enforced:

> Gate 4's stricter source must be a **different provider**, never the same one
> queried twice. Same-provider re-checks are excluded from independent evidence.

An `unknown` or a `catch_all` may therefore be a fact about the provider's
cache rather than about the mailbox, and no amount of re-querying that provider
will reveal which.

---

## Finding 3 — the published endpoint URL is wrong

The reference gives:

```
https://api.millionverifier.com/api/v3
```

The live server returns **HTTP 301** to `/api/v3/` for that exact URL. Pinned
as documented, every call failed and no address obtained a verdict.

Redirects are deliberately not followed. A 3xx means the pin no longer matches
the live endpoint, which is what the pin gate exists to surface; following it
silently would yield correct results today while the pin quietly rotted.

**Reading the vendor reference is necessary and not sufficient. A pin is
confirmed only once a real call returns a real body.**

---

## Finding 4 — query-parameter auth leaks credentials into logs

This provider authenticates by query parameter. `httpx` embeds the full request
URL in its exception messages, and those messages were being written to the run
ledger — so the API key reached a file on disk even though `.env` was
gitignored and never committed.

Found by reading a ledger after a failed run, not by a test. All error text and
evidence payloads now pass through a redactor; the affected run directory was
purged.

Header-based auth does not have this failure mode. Query-parameter auth needs
the redactor.

---

## What these findings do not establish

- **One provider, one domain.** Nothing here says other verifiers behave the
  same way, or that this one behaves the same on other infrastructure.
- **Corporate mail estates are not represented.** Microsoft 365, Google
  Workspace and security gateways behave differently from Cloudflare Email
  Routing, and one domain cannot stand in for them.
- **Sample sizes are single digits.** These are existence proofs — this can
  happen, and did — not rates. No percentage here should be extrapolated.
- **Cache duration is unmeasured.** How long the domain-level classification
  persists, and what invalidates it, is unknown. It was still being served
  minutes after the domain's behaviour changed.
- **Cost is unconfirmed.** See the note at the top.
- **No accuracy figure is offered for MillionVerifier.** With verdicts varying
  across identical queries, a single-run accuracy number would describe one
  draw, not the tool.

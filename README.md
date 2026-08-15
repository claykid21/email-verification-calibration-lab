# Email Verification Calibration Lab

A harness for measuring what an email verifier is actually worth on addresses
whose real status is known, and for blocking a send when the evidence does not
support it.

## Status

Two providers pinned and calling live: **MillionVerifier** and **Reoon**
(power mode). Three others ship deliberately unpinned. Full measured results in
[`FINDINGS.md`](FINDINGS.md).

Read this before any number below, because it bounds what the numbers mean:

- **Live results exist and are real.** Seven addresses on a domain whose true
  state we control, both providers, catch-all toggled between rounds.
- **Sample sizes are single digits.** Every result here is an existence proof —
  this happened, on ground truth — not a rate. Nothing should be extrapolated.
- **One domain, on Cloudflare Email Routing**, which forwards rather than
  hosting mailboxes. Corporate estates behind Microsoft 365, Google Workspace
  and security gateways are not represented.
- **Cost per row is not established.** MillionVerifier reported `credits: 500`
  on every call without visibly decrementing; Reoon ran on a free tier. The
  figure the pipeline prints is list price times call count, not measured spend.
- **No accuracy score is offered for either provider.** Verdicts varied across
  identical queries, so a single-run accuracy number would describe one draw.

The offline fixture path still exists and is the default. `evcl verify` runs on
recorded responses unless `--live` is passed, so every gate can be exercised,
including its failure modes, without spending anything.

## The headline result

An address invented for the test, which has never existed, reported as safe to
send:

| address | truth | MillionVerifier | Reoon (power) |
|---|---|---|---|
| `absent7106@…` | **does not exist** | **`ok` → valid** | `unknown` |

Outputs diverged on **7 of 7** addresses. Conflict was **0%** — the two never
contradicted each other, because Reoon issued no verdict at all. It detected a
forwarding setup (`is_forwarded: true`, `can_connect_smtp: null`) and declined
to guess.

Those two numbers have to be reported separately. Collapsing them reported
**0.0% disagreement** on a run where the providers differed on every single
address — a defect this repo shipped, then found, then fixed.

The false positive reached `READY` on the first run, because a lone `valid`
beside the only other provider's abstention counted as unanimous. That is now
`uncorroborated_valid`, and the reason string names who abstained.

## What a run looks like

```
RECONCILE  ok    input=7  send_ready=0  excluded=7
                      HOLD               7
CLASSIFY   ok    agent_verified=0  sampled=0  passed=0  delta=0
exit 0 -- gates passed

spend $0.0259  |  conflict 0.0%  |  divergence 100.0%
```

And on the fixture set, where faults are planted on purpose to prove the gates
fire:

```
RECONCILE  ok    input=50  send_ready=22  excluded=28
CLASSIFY   FAIL  agent_verified=22  sampled=6  passed=5  delta=1
                      cause: catch_all counted as safe_to_send (1)
exit 2 -- push blocked
```

The count reconciled perfectly and a catch-all was sitting in the send file
anyway. That is the reason there are two gates rather than one.

---

## The problem

Two email verifiers look at the same list and disagree. One of them is wrong.
Nothing in either tool's output tells you which.

Meanwhile "catch-all" gets quietly folded into "valid" somewhere in the
pipeline, because a catch-all domain accepts mail addressed to anything and a
probe against it comes back positive. That positive is a fact about the
domain. It is not a fact about the mailbox. Treating those as the same
statement is how a list arrives ninety bounces heavier than reported, and how
a client's sending domains end up frozen.

This project settles it by measurement instead of vendor claims: run every
provider against addresses whose real status is known, and count how often
each one is wrong and in which direction.

## How

```
known-truth addresses  (two controlled domains, one catch-all on, one off)
  -> generate permutations locally          zero API cost
  -> verify with Provider A and Provider B  verify endpoint, not find endpoint
  -> normalize their different vocabularies
  -> detect disagreements
  -> escalate ONLY catch-all + conflict rows to a third provider
  -> sample the READY rows and re-check them independently
  -> compare everything against known truth
  -> READY / HOLD / REJECT + evidence report
```

## The four gates

**Gate 1 — source pinning.** Nothing may be called until a human has read the
vendor's reference and pinned the endpoint, auth header, and exact request and
response field names, with the date. Every response is then checked against
those pinned fields. A 200 that does not contain them is raised as a broken
contract, not returned as "no result". That is what turns the classic silent
failure — HTTP 200, empty body, zero rows, no error — into something loud.

Two providers are pinned from their references. Three ship blank, and stay
blank until someone opens their docs:

```
$ evcl pins --check
millionverifier.verify   pinned     0d   https://developer.millionverifier.com/
reoon.verify             pinned     0d   https://www.reoon.com/articles/...
bounceban.verify         UNPINNED   -    https://bounceban.com/
kitt.verify              UNPINNED   -    https://trykitt.ai/
leadmagic.verify         UNPINNED   -    https://leadmagic.io/

3 endpoint(s) unpinned. Gate 1 will refuse to call them.
exit 2
```

Filling the blanks in from recall is exactly the failure this tool exists to
catch, so the gate refuses instead — and exits **2**, because a check that
prints FAIL and returns success is worse than no check. Their status vocabularies
in `label_map.yaml` are empty for the same reason; unmapped statuses become
`unknown`, so an unread doc costs coverage and can never cost deliverability.

Two things the live calls taught this gate that reading docs alone did not:

- **The reference can be wrong.** MillionVerifier's published endpoint returns
  HTTP 301 to a trailing-slash variant. Pinned exactly as documented, every
  call failed. Redirects are deliberately not followed — a 3xx means the pin is
  stale, which is the thing the gate is for. A pin is confirmed only once a
  real call returns a real body.
- **A provider can serve a weaker check than the one requested.** Reoon defaults
  to quick mode, which its own docs say marks "all emails including
  non-existing ones from that domain" as valid. So `verification_mode` is a
  pinned response field and the client refuses any verdict whose echoed mode
  differs from the one asked for.

**Gate 2 — counts come from a parser.** `wc -l` is banned. A free-text column
containing a newline turns one record into six lines, and the row count
inflates. Both numbers are kept, so the report can state exactly how far a
naive count would have been off. There is a test that builds such a file and
asserts the two disagree.

**Gate 3 — reconciliation.** `input == send_ready + every exclusion reason,
summed`. Catches rows going missing.

**Gate 4 — sampled re-classification.** A slice of everything routed READY is
re-checked against evidence the first pass did not use. Catches rows in the
wrong bucket.

The stricter source must be a **different provider**. Measured: re-querying the
same one returned a cached domain-level verdict minutes after the domain's real
behaviour had changed. A same-provider re-check is the first answer served
twice, and the gate would report agreement while proving only that a cache
agrees with itself. Configuring an escalation provider that is also a primary
now raises.

Gates 3 and 4 are not the same test, and that is the entire point. **A
mislabelled row reconciles perfectly** — it is present, it is counted, it is
just filed wrong. Arithmetic is structurally blind to it.

## Writes land as they happen

Every provider response is appended to a JSONL ledger and fsynced before the
call returns. A run that dies at record 300 keeps 1–299 and resumes. The
default shape a model reaches for — accumulate in a list, write once at the
end — turns a timeout at 95% into a total loss of the spend.

The ledger is also the dedupe key. An `(email, provider)` pair already bought
is never bought again, across runs, automatically.

## Spend control

- Permutations are generated locally. Free.
- Verify endpoints, not find-email endpoints.
- The escalation provider fires **only** on catch-all and conflict rows, plus
  the READY sample. Paying to re-confirm a unanimous verdict is spending a
  client's money to feel better.
- A hard budget ceiling stops the run rather than discovering the overspend
  afterwards.
- `cost_per_completed_classification` is computed from the ledger rather than
  estimated — but it multiplies a **list price**, and list price is not
  confirmed spend. See the status block.

## Run it

Offline, no key, no spend — every gate including its failure modes:

```bash
pip install -e ".[dev]"

python tests/make_controlled_set.py     # 50 synthetic cases, known truth
evcl pins --check                       # Gate 1 status; exit 2 if unpinned
evcl calibrate                          # fixture run + accuracy scoring
pytest -q
```

Live, against real providers. Fixture is the default; spending has to be asked
for explicitly, never done by a forgotten flag:

```bash
cp .env.example .env                    # add keys; .env is gitignored
evcl verify leads.csv --live --providers millionverifier reoon \
     --limit 10 --budget 0.05
```

`--limit` pilots before volume. `--budget` is a hard ceiling: the run stops
rather than discovering the overspend afterwards, and everything already bought
is on disk.

---

## Done, and not done

Done: generic pinned HTTP adapter with auth; `--live` / fixture switch
defaulting to fixture; two providers pinned from their own references; a
controlled domain with catch-all toggled between rounds; a live two-provider
run producing the results above.

Not done, and not claimed: a dedicated escalation provider measured against
controlled truth; a sample large enough to state rates rather than existence
proofs; confirmed cost per row; any domain that is not Cloudflare-forwarded.

## What this does not catch

The section that matters more than the one above it.

- **Sampling is sampling.** Gate 4 checks 25% of READY rows by default. On the
  fixture set, three catch-alls were routed READY and the sample caught one.
  One was enough to block the push, which is the design — but the gate reports
  a rate, not a list of every bad row. It tells you the file is wrong, not
  which rows are. Below a sample of 30 it declines to project a rate at all.

- **A provider's abstention is not safety.** Reoon returning `unknown` for
  every address on a forwarded domain means the run learned nothing about those
  mailboxes. Coverage went to zero and the pipeline correctly refused to
  export — but "nothing was sent" and "the list is clean" are different claims,
  and only the first is supported.

- **The pin proves a human read the doc on the pinned date.** It does not prove
  the doc was right — the MillionVerifier endpoint in its own reference returns
  a 301. `doc_sha256` makes drift detectable on a deliberate refresh; it is not
  checked per call. Pins expire at 90 days.

- **Cached provider verdicts can survive a change in reality.** Measured: a
  domain-level catch-all classification was still being served after the domain
  stopped behaving that way, including for addresses never queried before. An
  `unknown` or `catch_all` may be a fact about a provider's cache rather than
  about the mailbox, and re-querying that provider will not reveal which.

- **The tests are unit tests.** They cover routing, gates, parsing, exit codes
  and the corroboration rule. They do not make live HTTP calls, so a provider
  changing its contract is caught by Gate 1 at runtime, not by CI.

- **The pin proves a human read the doc on the pinned date.** It does not
  prove the doc was right, and it does not re-read it per call. `doc_sha256`
  makes drift detectable on a deliberate refresh; it is not checked on the hot
  path, because fetching a reference before every call is its own outage.
  Stale pins expire at 90 days.

- **Catch-all remains unresolved, by design.** This project does not claim to
  determine whether a mailbox behind a catch-all domain exists. It measures
  how well a third-party tool claims to, against known truth. Rows it cannot
  settle stay on HOLD. HOLD is not a soft REJECT — it is "the evidence does
  not support a send", which is a different and more honest claim.

- **Accuracy is not computable on a client list.** No truth, no accuracy.
  `accuracy_metrics()` raises without a truth ledger rather than returning a
  number that would really be an agreement rate. On unlabelled input you get
  conflict, divergence and coverage, and no accuracy claim appears in the
  report.

- **Controlled domains are not the open internet.** Corporate mail estates
  behind Microsoft 365, Google Workspace, and security gateways behave in ways
  two example domains cannot reproduce. Results here calibrate providers
  against each other; they do not predict an arbitrary domain.

- **Permutation ordering is a prior, not a measurement.** The pattern order is
  based on commonly reported naming conventions. A run against controlled
  addresses says whether it holds for a given domain. Nothing else does.

- **Cost per row is not established.** Figures in `config/providers.yaml` are
  vendor page claims with the date they were read, and one is explicitly marked
  UNVERIFIED. What the pipeline prints is list price times call count. Real
  spend was never confirmed: MillionVerifier reported `credits: 500` on every
  call without visibly decrementing, and Reoon ran on a free tier. Do not quote
  a cost per row from this repo.

- **The escalation provider's hit rate is a vendor claim.** It is an input to
  be measured here, never an input to routing.

## Credit

The starting method — pay the verify endpoint instead of the find endpoint,
and use a controlled domain to check whether a probe is telling the truth —
comes from Nilesh Patil's Clay Bootcamp session on email validation.

That session stops at catch-all, explicitly: *"I didn't have any solutions for
catch-all. I didn't even try to find it... so I just stay away from it."*

This project is the part after that sentence. Not a resolver — a harness for
finding out where a tool is wrong on addresses whose answer you already know,
and for holding back the rows it cannot settle.

The live runs caught one provider calling a non-existent address safe to send —
and three defects in this repo's own code that no test had found: a Gate 4
re-check that was not independent, a lone `valid` routed READY beside an
abstention, and a disagreement metric reporting 0.0% on a run that diverged on
every row. The second list is the one worth having.

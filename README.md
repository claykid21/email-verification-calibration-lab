# Email Verification Calibration Lab

A harness for measuring what an email verifier is actually worth on addresses
whose real status is known, and for blocking a send when the evidence does not
support it.

## Status: offline fixture demonstration. No provider has been called.

Read this before the numbers below, because it changes what they mean.

- The gates are built, tested and working.
- **No live provider adapter exists yet.** Both `calibrate` and `verify`
  currently load fixtures. `evcl verify leads.csv` does not verify a real list.
- `ctrl-nca.example` and `ctrl-ca.example` are RFC 2606 reserved names. They
  are not provisioned domains. Their truth labels and provider responses are
  assigned by `tests/make_controlled_set.py`.
- Latency is synthetic jitter. Spend is arithmetic over configured prices, not
  money that left an account.
- The disagreements, the catch-all misclassifications and the malformed
  response were **deliberately planted** to prove the gates catch them.

So no accuracy, disagreement, cost or latency figure here describes any real
provider's performance. Nothing in this repo has calibrated anything yet. What
it demonstrates is that the gates fire on injected faults.

## What the demonstration run produces

```
RECONCILE  ok    input=50  send_ready=22  excluded=28
                      READY              22
                      REJECT             14
                      HOLD               14
CLASSIFY   FAIL  agent_verified=22  sampled=6  passed=5  delta=1
                      cause: catch_all counted as safe_to_send (1)
                      delta_rate=16.7% > threshold=2.0%
                      sample of 6 too small to project a rate; counts only
exit 2 -- push blocked
```

50 synthetic cases. The count reconciled perfectly and a catch-all was sitting
in the send file anyway — which is the property worth showing, because it is
the reason two gates exist rather than one.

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

The real providers ship **unpinned on purpose**:

```
$ evcl pins --check
kitt.verify              UNPINNED   -    https://trykitt.ai/
leadmagic.verify         UNPINNED   -    https://leadmagic.io/
bounceban.verify         UNPINNED   -    https://bounceban.com/

3 endpoint(s) unpinned. Gate 1 will refuse to call them.
```

Filling those in from recall is exactly the failure this tool exists to catch.
So they are blank, and the gate refuses, and the pipeline runs on fixtures
until a person opens each doc. The refusal is the feature.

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
- `cost_per_completed_classification` is computed from the ledger, so it is
  measured, not estimated.

## Run it

```bash
pip install -e ".[dev]"

python tests/make_controlled_set.py     # 50 addresses, known truth
evcl pins --check                       # Gate 1 status
evcl calibrate                          # run + score accuracy
evcl verify leads.csv                   # real list: no accuracy claim
pytest -q
```

Runs offline against fixtures out of the box. No key required to see every
gate work, including the failures.

---

## Roadmap to a real measurement

In order. Each is a separate commit; none of the later claims are made before
its step lands.

1. One generic pinned HTTP provider adapter, with auth.
2. A `--live` / `--fixture` mode switch, defaulting to fixture.
3. Pin **one** provider's endpoint and status vocabulary from its own docs.
4. Provision two genuinely controlled domains — one catch-all on, one off.
5. Ten-address pilot. Record real cost, latency and outcomes.
6. Second provider. Only now is disagreement rate meaningful.
7. Escalation provider, measured against controlled truth.
8. Clay layer: table schema, conditional-run escalation, export reconciled
   against the CLI result.
9. Publish real numbers.

## What this does not catch

The section that matters more than the one above it.

- **Nothing here has been measured against a real provider.** See the status
  block at the top. Every figure in this repo today is fixture arithmetic.

- **Sampling is sampling.** Gate 4 checks 25% of READY rows by default. In the
  run shown above, three catch-alls were routed READY and the sample caught
  one. One was enough to block the push, which is the design — but the gate
  reports a rate, not a complete list of every bad row. It tells you the file
  is wrong. It does not tell you which rows. Below a sample of 30 it declines
  to project a rate at all.

- **The tests are unit tests.** They do not cover a live HTTP call, live/fixture
  mode selection, or any Clay reconciliation, because none of those exist yet.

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
  disagreement and coverage, and no accuracy claim appears in the report.

- **Controlled domains are not the open internet.** Corporate mail estates
  behind Microsoft 365, Google Workspace, and security gateways behave in ways
  two example domains cannot reproduce. Results here calibrate providers
  against each other; they do not predict an arbitrary domain.

- **Permutation ordering is a prior, not a measurement.** The pattern order is
  based on commonly reported naming conventions. A run against controlled
  addresses says whether it holds for a given domain. Nothing else does.

- **Provider pricing is quoted, not measured.** Figures in
  `config/providers.yaml` are vendor page claims with the date they were read.
  The only measured cost figure is cost per completed classification.

- **The escalation provider's hit rate is a vendor claim.** It is an input to
  be measured here, never an input to routing.

## Credit

The starting method — pay the verify endpoint instead of the find endpoint,
and use a controlled domain to check whether a probe is telling the truth —
comes from Nilesh Patil's Clay Bootcamp session on email validation.

That session stops at catch-all, explicitly: *"I didn't have any solutions for
catch-all. I didn't even try to find it... so I just stay away from it."*

This project is the part after that sentence. Not a resolver — a measurement
harness that says how wrong each tool is, and holds back the rows it cannot
settle.

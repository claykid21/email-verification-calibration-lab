"""CLI.

    python -m evcl calibrate            run the controlled set, score accuracy
    python -m evcl verify <input.csv>   run a real list (no accuracy claim)
    python -m evcl pins --check         Gate 1 status for every provider

Exit codes: 0 gates passed, 2 a gate failed and the push is blocked.
"""

from __future__ import annotations

import argparse
import csv
import datetime as _dt
import os
import sys
from pathlib import Path

import yaml

from .gates.source_pin import PinRegistry, PinViolation
from .io.csvio import count_records, read_rows
from .io.ledger import Ledger
from .metrics import TruthUnavailable, accuracy_metrics, observational_metrics
from .normalize import LabelMap
from .pipeline import candidates_from_csv, run
from .providers.base import EndpointContractBroken, MissingCredential, ProviderConfig
from .providers.fixture import FixtureProvider
from .providers.http import HttpProvider
from .report import render

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config"
RUNS = ROOT / "runs"


def _load_cfg() -> dict:
    return yaml.safe_load((CONFIG / "providers.yaml").read_text(encoding="utf-8")) or {}


def _load_env() -> None:
    """Read .env into the environment. Values are never printed or logged."""
    p = ROOT / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if v and k not in os.environ:
            os.environ[k] = v


def _live_stack(ledger: Ledger, labels: LabelMap, pins: PinRegistry,
                budget: float, names: list[str]):
    """Build real HTTP providers. Gate 1 refuses unpinned ones here, not later."""
    _load_env()
    cfg = _load_cfg()["providers"]
    built = []
    for name in names:
        c = cfg.get(name)
        if c is None:
            raise SystemExit(f"No config block for provider '{name}'.")
        if not c.get("enabled"):
            raise SystemExit(
                f"Provider '{name}' is not enabled. Pin its endpoint from the vendor "
                f"doc, fill config/label_map.yaml, then set enabled: true."
            )
        pins.get(name, "verify")        # raises PinViolation if unpinned/stale
        built.append(HttpProvider(
            ProviderConfig(name=name,
                           cost_per_call_usd=float(c["cost_per_call_usd"]),
                           charges_only_on_hit=bool(c.get("charges_only_on_hit", False)),
                           timeout_s=float(c.get("timeout_s", 20.0))),
            pins, labels, ledger, budget_usd=budget, env_var=c["env_var"],
            extra_params={k: str(v) for k, v in (c.get("extra_params") or {}).items()},
        ))
    return built


def _fixture_stack(ledger: Ledger, labels: LabelMap, pins: PinRegistry, budget: float):
    cfg = _load_cfg()["providers"]
    fx = ROOT / "tests" / "fixtures" / "scenarios.yaml"

    def mk(name: str) -> FixtureProvider:
        c = cfg[name]
        return FixtureProvider(
            ProviderConfig(name=name,
                           cost_per_call_usd=float(c["cost_per_call_usd"]),
                           charges_only_on_hit=bool(c.get("charges_only_on_hit", False))),
            pins, labels, ledger, budget_usd=budget, fixtures_path=fx,
        )

    primaries = [mk("fixture_a"), mk("fixture_b")]

    # Escalation replays under its own identity: its own pin (it answers with
    # `verdict`, not `status` or `result`), its own label map, its own price.
    esc = FixtureProvider(
        ProviderConfig(name="bounceban_strict", cost_per_call_usd=0.0080),
        pins, labels, ledger, budget_usd=budget, fixtures_path=fx,
    )
    return primaries, esc


def _emit(result, truth: dict[str, str] | None, labels: LabelMap, out_dir: Path,
          *, mode: str = "fixture") -> int:
    obs = observational_metrics(list(result.ledger.read()), result.decisions)
    acc = None
    if truth:
        try:
            acc = accuracy_metrics(result.decisions, truth)
        except TruthUnavailable as exc:
            print(f"[accuracy skipped] {exc}", file=sys.stderr)

    print()
    print(result.reconciliation.render())
    print(result.classify.render())
    print(f"exit {result.exit_code}" + (" -- push blocked" if result.blocked else " -- gates passed"))
    print()
    print(f"spend ${obs.cost_usd:.4f}  |  "
          f"cost/completed ${obs.cost_per_completed_classification:.5f}  |  "
          f"conflict {obs.conflict_rate:.1%}  |  divergence {obs.divergence_rate:.1%}")

    out_dir.mkdir(parents=True, exist_ok=True)
    md = render(obs=obs, acc=acc, reconciliation=result.reconciliation,
                classify=result.classify, stats=result.stats,
                escalated=result.escalated, unmapped=labels.unmapped_seen(),
                blocked=result.blocked, mode=mode)
    (out_dir / "report.md").write_text(md, encoding="utf-8")

    with (out_dir / "decisions.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["email", "disposition", "reason", "escalated", "labels"])
        for d in result.decisions:
            w.writerow([d.email, d.disposition, d.reason, d.escalated,
                        ";".join(f"{k}={v}" for k, v in sorted(d.canonical_labels.items()))])

    print(f"\nreport     {out_dir / 'report.md'}")
    print(f"decisions  {out_dir / 'decisions.csv'}")
    print(f"ledger     {result.ledger.path}")

    # Only READY rows are ever exported, and only when both gates passed.
    if result.blocked:
        print("\nNo send file written. Gates blocked the push.")
    else:
        ready = [d.email for d in result.decisions if d.disposition == "READY"]
        p = out_dir / "send_ready.csv"
        with p.open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["email"])
            w.writerows([[e] for e in ready])
        print(f"send file  {p} ({len(ready):,} rows)")

    return result.exit_code


def cmd_pins(args) -> int:
    try:
        reg = PinRegistry(CONFIG / "endpoint_pins.yaml")
    except PinViolation as exc:
        print(f"FAIL {exc}")
        return 2
    print(f"{'ENDPOINT':<28} {'STATUS':<10} {'AGE':<7} DOC")
    bad = 0
    for key, pin in sorted(reg.all().items()):
        try:
            pin.assert_fresh()
            status, age = "pinned", f"{pin.age_days()}d"
        except PinViolation:
            status, age, bad = "UNPINNED", "-", bad + 1
        print(f"{key:<28} {status:<10} {age:<7} {pin.doc_url}")
    if bad:
        print(f"\n{bad} endpoint(s) unpinned. Gate 1 will refuse to call them. "
              f"Read the reference, fill the pin, set pinned_on to "
              f"{_dt.date.today().isoformat()}.")
        # Exit 2, not 0. A gate that prints FAIL and returns success is worse
        # than no gate: CI reads the exit code, not the text, so "three
        # providers unpinned" silently becomes a green build.
        return 2
    return 0


def cmd_calibrate(args) -> int:
    truth_path = ROOT / "truth" / "controlled_addresses.csv"
    if not truth_path.exists():
        print(f"No controlled set at {truth_path}. Run: python tests/make_controlled_set.py")
        return 1

    truth = {r["email"]: r["truth"] for r in read_rows(truth_path, require=["email", "truth"])}
    stats = count_records(truth_path)

    pins = PinRegistry(CONFIG / "endpoint_pins.yaml")
    labels = LabelMap(CONFIG / "label_map.yaml")
    run_dir = RUNS / _dt.datetime.now().strftime("%Y%m%dT%H%M%S")
    ledger = Ledger(run_dir / "ledger.jsonl")

    cfg = _load_cfg()["run"]
    primaries, esc = _fixture_stack(ledger, labels, pins, float(cfg["budget_usd"]))

    result = run(list(truth), primaries, esc, ledger, labels,
                 sample_rate=float(cfg["classify_sample_rate"]),
                 threshold=float(cfg["classify_threshold"]),
                 stats=stats)
    return _emit(result, truth, labels, run_dir)


def cmd_verify(args) -> int:
    pins = PinRegistry(CONFIG / "endpoint_pins.yaml")
    labels = LabelMap(CONFIG / "label_map.yaml")
    emails, dupes, stats = candidates_from_csv(args.input, max_variants=args.max_variants)

    if args.limit:
        # Pilot before volume. Ten rows, priced, before four thousand.
        emails = emails[: args.limit]

    run_dir = RUNS / _dt.datetime.now().strftime("%Y%m%dT%H%M%S")
    ledger = Ledger(run_dir / "ledger.jsonl")
    cfg = _load_cfg()["run"]
    budget = args.budget if args.budget is not None else float(cfg["budget_usd"])

    if args.live:
        if not args.providers:
            raise SystemExit("--live requires --providers, e.g. --providers millionverifier")
        primaries = _live_stack(ledger, labels, pins, budget, args.providers)
        esc = None          # no escalation provider pinned yet
        mode = "live"
        est = len(emails) * len(primaries) * max(
            float(_load_cfg()["providers"][n]["cost_per_call_usd"]) for n in args.providers)
        print(f"LIVE run: {len(emails):,} address(es) x {len(primaries)} provider(s). "
              f"Budget ${budget:.4f}, worst-case estimate ${est:.4f}.")
        if len(primaries) < 2:
            print("NOTE: one provider only. Disagreement rate is not computable "
                  "with a single opinion, and Gate 4 has no independent source, "
                  "so it will report no_strict_evidence_available.")
    else:
        primaries, esc = _fixture_stack(ledger, labels, pins, budget)
        mode = "fixture"

    result = run(emails, primaries, esc, ledger, labels,
                 sample_rate=float(cfg["classify_sample_rate"]),
                 threshold=float(cfg["classify_threshold"]),
                 duplicates_dropped=dupes, stats=stats)
    return _emit(result, None, labels, run_dir, mode=mode)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="evcl", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("calibrate", help="run the controlled set and score accuracy")

    v = sub.add_parser("verify", help="run a real list (disagreement + coverage only)")
    v.add_argument("input")
    v.add_argument("--max-variants", type=int, default=3)
    # Fixture is the default on purpose. Spending money must be something you
    # asked for explicitly, never something a forgotten flag does for you.
    v.add_argument("--live", action="store_true",
                   help="call real provider APIs (spends credits)")
    v.add_argument("--providers", nargs="+", metavar="NAME",
                   help="provider names for --live, e.g. millionverifier")
    v.add_argument("--limit", type=int, default=None,
                   help="cap addresses; use --limit 10 to pilot before volume")
    v.add_argument("--budget", type=float, default=None,
                   help="hard spend ceiling in USD for this run")

    p = sub.add_parser("pins", help="Gate 1 status")
    p.add_argument("--check", action="store_true")

    args = ap.parse_args(argv)
    handler = {"calibrate": cmd_calibrate, "verify": cmd_verify, "pins": cmd_pins}[args.cmd]
    try:
        return handler(args)
    except (MissingCredential, EndpointContractBroken, PinViolation) as exc:
        # Config and contract faults get one clear line and exit 2, not a
        # traceback. They are expected failure modes with a known remedy, and
        # a stack trace buries the remedy under noise.
        print(f"\nBLOCKED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

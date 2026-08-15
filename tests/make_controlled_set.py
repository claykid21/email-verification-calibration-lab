"""Build the controlled set: 50 addresses with known truth, plus fixtures.

Two controlled configurations, per the corrected spec:

  ctrl-nca.example   catch-all DISABLED. Addresses here are individually
                     provisioned, so "valid" and "invalid" are both knowable.

  ctrl-ca.example    catch-all ENABLED. This domain can prove whether a
                     provider DETECTS catch-all behaviour. It cannot prove any
                     particular mailbox exists -- Cloudflare's catch-all rule
                     forwards every local part including misspellings, so a
                     positive result here is a statement about the domain.
                     Truth for these rows is therefore `catch_all`, never
                     `valid`.

Neither is a production sending domain. Nothing here touches a real client
list; the 11.2%-bounce campaign is the reason this exists, not its test data.

The fixtures encode three faults on purpose, because a harness only tested on
the happy path is decoration:

  1. A catch-all both primaries call deliverable  -> routes READY, Gate 4 catches
  2. Providers disagreeing on the same address    -> routes HOLD
  3. A 200 with an empty body                     -> Gate 1 catches
"""

from __future__ import annotations

import csv
import random
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
NCA = "ctrl-nca.example"
CA = "ctrl-ca.example"

NAMES = [
    ("jane", "doe"), ("john", "smith"), ("priya", "nair"), ("omar", "haddad"),
    ("lena", "kowalski"), ("tom", "byrne"), ("aiko", "tanaka"), ("marc", "dupont"),
    ("sara", "olsen"), ("ravi", "menon"), ("nina", "petrova"), ("carl", "weber"),
    ("maya", "iyer"), ("finn", "olsson"), ("zoe", "martin"), ("ali", "rahman"),
    ("greta", "hoff"), ("luis", "ortiz"), ("hana", "kim"), ("pete", "novak"),
    ("ines", "silva"), ("dan", "walsh"), ("yuki", "sato"), ("rosa", "gomez"),
    ("abel", "tesfaye"),
]


def build() -> tuple[list[dict], dict]:
    rng = random.Random(20260815)
    rows: list[dict] = []

    # --- ctrl-nca: 20 provisioned (valid), 15 never provisioned (invalid) ---
    for i, (f, l) in enumerate(NAMES[:20]):
        rows.append({"email": f"{f}.{l}@{NCA}", "truth": "valid",
                     "domain_config": "catch_all_disabled",
                     "note": "provisioned mailbox"})
    for i, (f, l) in enumerate(NAMES[:15]):
        rows.append({"email": f"{f}.{l}.{i}x@{NCA}", "truth": "invalid",
                     "domain_config": "catch_all_disabled",
                     "note": "never provisioned"})

    # --- ctrl-ca: 15 on the catch-all domain --------------------------------
    for i, (f, l) in enumerate(NAMES[:15]):
        rows.append({"email": f"{f}{l}@{CA}", "truth": "catch_all",
                     "domain_config": "catch_all_enabled",
                     "note": "domain accepts all; mailbox existence NOT provable here"})

    fixtures: dict = {"fixture_a": {}, "fixture_b": {}}

    # Rows 0-2 of the catch-all block are the trap: both primaries call them
    # deliverable. They route READY and only the strict re-check dissents.
    ca_rows = [r for r in rows if r["truth"] == "catch_all"]
    trap = {r["email"] for r in ca_rows[:3]}

    # Two addresses where the primaries flatly disagree.
    conflict = {rows[0]["email"], rows[21]["email"]}

    # One empty-body response, to exercise Gate 1 on the hot path.
    empty_body = rows[19]["email"]

    for r in rows:
        e, t = r["email"], r["truth"]

        if e == empty_body:
            fixtures["fixture_a"][e] = {"__empty_body__": True}
            fixtures["fixture_b"][e] = {"email": e, "result": "deliverable"}
            continue

        if e in conflict:
            fixtures["fixture_a"][e] = {"email": e, "status": "valid"}
            fixtures["fixture_b"][e] = {"email": e, "result": "undeliverable"}
            continue

        if t == "valid":
            fixtures["fixture_a"][e] = {"email": e, "status": "valid"}
            fixtures["fixture_b"][e] = {"email": e, "result": "deliverable"}
        elif t == "invalid":
            fixtures["fixture_a"][e] = {"email": e, "status": "invalid"}
            fixtures["fixture_b"][e] = {"email": e, "result": "undeliverable"}
        else:  # catch_all
            if e in trap:
                fixtures["fixture_a"][e] = {"email": e, "status": "valid"}
                fixtures["fixture_b"][e] = {"email": e, "result": "deliverable"}
            else:
                fixtures["fixture_a"][e] = {"email": e, "status": "valid_risk"}
                fixtures["fixture_b"][e] = {"email": e, "result": "accept_all"}

    # Escalation provider: sees catch-all behaviour for what it is.
    fixtures["bounceban_strict"] = {}
    for r in rows:
        e, t = r["email"], r["truth"]
        fixtures["bounceban_strict"][e] = {
            "email": e,
            "verdict": {"valid": "deliverable", "invalid": "undeliverable",
                        "catch_all": "risky"}[t],
        }

    rng.shuffle(rows)
    return rows, fixtures


def main() -> None:
    rows, fixtures = build()

    truth_path = ROOT / "truth" / "controlled_addresses.csv"
    truth_path.parent.mkdir(parents=True, exist_ok=True)
    with truth_path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["email", "truth", "domain_config", "note"])
        w.writeheader()
        w.writerows(rows)

    fx_path = ROOT / "tests" / "fixtures" / "scenarios.yaml"
    fx_path.parent.mkdir(parents=True, exist_ok=True)
    fx_path.write_text(yaml.safe_dump(fixtures, sort_keys=True), encoding="utf-8")

    counts: dict[str, int] = {}
    for r in rows:
        counts[r["truth"]] = counts.get(r["truth"], 0) + 1
    print(f"controlled set: {len(rows)} addresses -> {truth_path}")
    for k, v in sorted(counts.items()):
        print(f"  {k:<10} {v}")
    print(f"fixtures       -> {fx_path}")


if __name__ == "__main__":
    main()

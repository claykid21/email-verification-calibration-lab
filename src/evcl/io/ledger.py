"""Append-only run ledger.

Failure mode this module exists to prevent
-----------------------------------------
The shape a model reaches for by default is: loop, accumulate results in a
list, write the file at the end. A timeout, a 429 storm, or a laptop lid at
95% then costs the entire spend, because nothing was ever on disk.

Every provider response is appended here the moment it arrives and flushed
to the OS. A run that dies at record 300 keeps records 1-299 and resumes
from 300 on the next invocation.

The ledger is also the audit trail. `evidence` on each record holds the raw
provider payload, so a disputed classification can be re-read months later
without re-spending a credit to find out what the provider actually said.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterator


@dataclass
class LedgerRecord:
    """One provider verdict on one address. The atomic unit of spend."""

    key: str                       # dedupe key: f"{email}|{provider}"
    email: str
    provider: str
    raw_label: str                 # provider's own vocabulary, unchanged
    canonical: str                 # after normalize.py
    cost_usd: float
    latency_ms: int
    ok: bool                       # False = transport/contract failure, not a verdict
    error: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)


class Ledger:
    """JSONL, one record per line, fsynced. Resumable by construction."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._seen: set[str] = set()
        if self.path.exists():
            for rec in self.read():
                self._seen.add(rec["key"])

    def already_done(self, key: str) -> bool:
        """True if this exact (email, provider) pair was already paid for.

        Checked before every billable call. Valcat's phrasing: check what we
        already own before buying it again, as an automatic step rather than
        a good intention.
        """
        return key in self._seen

    def append(self, rec: LedgerRecord) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(asdict(rec), ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self._seen.add(rec.key)

    def read(self) -> Iterator[dict[str, Any]]:
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    # A partial trailing line means the process died mid-write.
                    # Skipping it is correct; the pair is simply not marked
                    # done and will be re-run. Never abort the whole read.
                    continue

    def total_cost(self) -> float:
        return round(sum(r.get("cost_usd", 0.0) for r in self.read()), 6)

    def by_email(self) -> dict[str, list[dict[str, Any]]]:
        """Regroup provider verdicts per address, for disagreement analysis."""
        out: dict[str, list[dict[str, Any]]] = {}
        for rec in self.read():
            out.setdefault(rec["email"], []).append(rec)
        return out

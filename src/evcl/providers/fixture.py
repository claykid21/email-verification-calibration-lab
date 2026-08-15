"""Fixture-backed provider: run every gate before spending a credit.

Two jobs.

1. Let the whole pipeline, both gates and the report run end to end offline,
   so the harness is proven correct before it is trusted with money. Valcat's
   phrasing: prove it on ten rows before you spend on four thousand. This is
   the rung below that -- prove it on zero.

2. Reproduce specific failures on demand. `scenarios.yaml` can hand back a
   200 with an empty body, a renamed field, or a catch-all dressed as valid,
   which is how the gates get tested against the faults they were built for
   rather than against the happy path.

The recorded payloads keep each provider's own vocabulary (Kitt's
`valid_risk`, LeadMagic's `catch_all`) so normalization is exercised too.
"""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

import yaml

from ..gates.source_pin import EndpointPin
from .base import Provider


class FixtureProvider(Provider):
    """Replays recorded or synthetic responses. Costs are still accounted."""

    def __init__(self, *args, fixtures_path: str | Path, jitter_ms: tuple[int, int] = (40, 260), **kw):
        super().__init__(*args, **kw)
        raw = yaml.safe_load(Path(fixtures_path).read_text(encoding="utf-8")) or {}
        self._responses: dict[str, dict[str, Any]] = raw.get(self.name, {})
        self._default: dict[str, Any] | None = raw.get(f"{self.name}__default")
        self._rng = random.Random(f"{self.name}-fixture")
        self._jitter = jitter_ms

    def _call(self, pin: EndpointPin, email: str) -> dict[str, Any]:
        import time

        lo, hi = self._jitter
        time.sleep(self._rng.uniform(lo, hi) / 1000.0)      # keeps latency stats meaningful

        entry = self._responses.get(email, self._default)
        if entry is None:
            # No fixture is not a verdict. Raising sends it down the retry
            # path and lands it as an explicit error, which is what a real
            # unreachable provider would produce.
            raise KeyError(f"no fixture for {email} under provider '{self.name}'")

        if entry.get("__http_error__"):
            raise RuntimeError(f"HTTP {entry['__http_error__']} from {pin.url}")

        if entry.get("__empty_body__"):
            return {}                                       # the 200-empty-body case

        return {k: v for k, v in entry.items() if not k.startswith("__")}

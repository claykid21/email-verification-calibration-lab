"""Gate 1 — source pinning.

Failure mode this module exists to prevent
-----------------------------------------
A model recalls an endpoint from training data. The vendor changed it, or
renamed a field, a year ago. The call returns HTTP 200 with an empty body.
Zero rows. No exception. The pipeline reports success and the file looks
complete.

Two halves, and the second is the one that does the work:

1. Nothing may be called unless a human-checked pin exists for it, naming
   the endpoint, the auth header, and the exact request and response field
   names, alongside the doc URL those came from.

2. Every response is checked against the pinned response fields. A 200 that
   does not contain them is raised as PinViolation, not returned as a
   verdict. This is what converts a silent failure into a loud one.

Honest scope, stated because it will be asked:
  - The pin proves a human read the reference at pin time. It does not prove
    the reference was correct, and it does not re-read the doc at call time.
  - `doc_sha256` is recorded so drift is detectable when the doc is re-fetched
    on purpose (`evcl pins --refresh`). It is not verified on the hot path;
    fetching a doc before every call would be its own outage.
  - `pinned_on` older than MAX_PIN_AGE_DAYS fails the gate. Staleness is the
    thing that actually bites, so it is enforced rather than warned about.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

MAX_PIN_AGE_DAYS = 90


class PinViolation(Exception):
    """A call was attempted, or a response returned, outside its pin."""


@dataclass(frozen=True)
class EndpointPin:
    provider: str
    name: str
    method: str
    url: str
    auth_header: str
    request_fields: list[str]
    response_fields: list[str]      # must ALL appear in a successful response
    label_field: str                # where the verdict itself lives
    doc_url: str
    doc_sha256: str
    pinned_on: str                  # ISO date, the day a human read the doc
    notes: str = ""

    def age_days(self, today: _dt.date | None = None) -> int:
        today = today or _dt.date.today()
        return (today - _dt.date.fromisoformat(self.pinned_on)).days

    def assert_fresh(self, today: _dt.date | None = None) -> None:
        age = self.age_days(today)
        if age > MAX_PIN_AGE_DAYS:
            raise PinViolation(
                f"{self.provider}.{self.name}: pin is {age}d old (max {MAX_PIN_AGE_DAYS}). "
                f"Re-read {self.doc_url}, then update pinned_on. Refusing to call."
            )

    def assert_response_shape(self, payload: Any) -> None:
        """The silent-failure catch.

        A 200 whose body is missing the pinned fields is treated as a broken
        contract, never as 'no result'. Empty body, empty dict, wrong nesting
        and renamed fields all land here.
        """
        if payload is None:
            raise PinViolation(
                f"{self.provider}.{self.name}: HTTP success with empty body. "
                f"Pinned fields {self.response_fields} absent. Endpoint or auth likely moved. "
                f"Doc: {self.doc_url}"
            )
        if not isinstance(payload, dict):
            raise PinViolation(
                f"{self.provider}.{self.name}: expected a JSON object, got {type(payload).__name__}. "
                f"Doc: {self.doc_url}"
            )
        if not payload:
            # `{}` and `None` are the same event wearing different clothes:
            # a success status carrying nothing. Reported as one thing so the
            # message names the actual fault rather than listing absent fields.
            raise PinViolation(
                f"{self.provider}.{self.name}: HTTP success with empty body. "
                f"Pinned fields {self.response_fields} absent. Endpoint or auth likely moved. "
                f"Doc: {self.doc_url}"
            )
        missing = [f for f in self.response_fields if f not in payload]
        if missing:
            raise PinViolation(
                f"{self.provider}.{self.name}: response missing pinned field(s) {missing}. "
                f"Got keys {sorted(payload)[:12]}. This is the 200-empty-body failure. "
                f"Doc: {self.doc_url}"
            )
        if self.label_field not in payload:
            raise PinViolation(
                f"{self.provider}.{self.name}: verdict field '{self.label_field}' absent. "
                f"Doc: {self.doc_url}"
            )


class PinRegistry:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        if not self.path.exists():
            raise PinViolation(
                f"No pin file at {self.path}. Nothing may be called until an endpoint "
                f"reference has been read and pinned. See README 'Gate 1'."
            )
        raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        self._pins: dict[str, EndpointPin] = {}
        for provider, endpoints in (raw.get("providers") or {}).items():
            for name, body in (endpoints or {}).items():
                pin = EndpointPin(provider=provider, name=name, **body)
                self._pins[f"{provider}.{name}"] = pin

    def get(self, provider: str, name: str) -> EndpointPin:
        key = f"{provider}.{name}"
        pin = self._pins.get(key)
        if pin is None:
            raise PinViolation(
                f"No pin for '{key}'. Read the vendor reference, add it to {self.path.name}, "
                f"then re-run. Refusing to guess an endpoint."
            )
        pin.assert_fresh()
        return pin

    def all(self) -> dict[str, EndpointPin]:
        return dict(self._pins)

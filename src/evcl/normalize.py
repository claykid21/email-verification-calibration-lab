"""Provider label -> canonical label.

Why this file exists
--------------------
Providers do not share a vocabulary, and the collisions are not cosmetic.

  - Kitt returns `valid_risk`, which is its name for a catch-all.
  - Several providers return `invalid` to mean "I could not determine this",
    not "this mailbox does not exist". Nilesh Patil's session makes the point
    directly: the same address comes back invalid from one provider and valid
    from another, because it is infrastructure disagreeing, not truth.

Collapsing `unknown` into `invalid` would be the whole bug in one line. An
address nobody could resolve is not a dead address; it is an unresolved one,
and it belongs on HOLD rather than in REJECT.

Canonical set, deliberately five:

  valid      evidence supports a real mailbox
  invalid    evidence supports no such mailbox
  catch_all  domain accepts everything; this address is NOT thereby confirmed
  unknown    provider could not determine (timeouts, greylisting, SEG)
  error      transport or contract failure; not a verdict at all
"""

from __future__ import annotations

from pathlib import Path

import yaml

VALID = "valid"
INVALID = "invalid"
CATCH_ALL = "catch_all"
UNKNOWN = "unknown"
ERROR = "error"

CANONICAL = {VALID, INVALID, CATCH_ALL, UNKNOWN, ERROR}

# Only these may ever be sent to. catch_all and unknown are explicitly not
# here; that omission is the single most load-bearing line in the project.
SENDABLE = {VALID}


class LabelMap:
    def __init__(self, path: str | Path):
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        self._map: dict[str, dict[str, str]] = raw.get("providers", {})
        self._unmapped: set[tuple[str, str]] = set()
        for provider, mapping in self._map.items():
            for src, dst in mapping.items():
                if dst not in CANONICAL:
                    raise ValueError(
                        f"label_map: {provider}.{src} -> '{dst}' is not a canonical label "
                        f"({sorted(CANONICAL)})"
                    )

    def to_canonical(self, provider: str, raw_label: str | None) -> str:
        """Unmapped labels become `unknown`, never `valid`.

        A provider adding a new status is a routine event. Defaulting an
        unrecognised status to anything sendable would turn a vendor release
        note into a bounce spike, so the failure direction is fixed here.
        """
        if raw_label is None:
            return UNKNOWN
        key = str(raw_label).strip().lower()
        mapped = self._map.get(provider, {}).get(key)
        if mapped is None:
            self._unmapped.add((provider, key))
            return UNKNOWN
        return mapped

    def unmapped_seen(self) -> list[tuple[str, str]]:
        """Surfaced in the evidence report so new statuses get noticed."""
        return sorted(self._unmapped)

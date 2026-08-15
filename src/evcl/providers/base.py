"""Provider client base: pinned calls, ledger-first writes, priced per call.

Every subclass gets, without having to remember to ask for it:

  - Gate 1 enforced. The pin is fetched before the request is built, and the
    response is shape-checked against it before any label is read.
  - Ledger dedupe. An (email, provider) pair already on disk is never bought
    twice, across runs, automatically.
  - Incremental persistence. The record is appended and fsynced as it arrives,
    so a death at record 300 keeps 1-299.
  - 429/5xx retry with backoff, and a hard budget ceiling that stops the run
    rather than discovering the overspend afterwards.

Cost figures live in config/providers.yaml and are quoted per call, so
cost-per-row is an output of the run and not an estimate written by hand.
"""

from __future__ import annotations

import abc
import time
from dataclasses import dataclass
from typing import Any

from ..gates.source_pin import EndpointPin, PinRegistry, PinViolation
from ..io.ledger import Ledger, LedgerRecord
from ..normalize import ERROR, LabelMap


class BudgetExceeded(Exception):
    """The run hit its spend ceiling and stopped on purpose."""


class MissingCredential(Exception):
    """No API key in the environment for a provider about to be called.

    Defined here rather than in http.py so base.verify() can special-case it
    without importing its own subclass.
    """


class EndpointContractBroken(Exception):
    """Contract violations crossed the threshold: treat as a moved endpoint.

    One response missing its pinned fields is a bad row. A run of them is an
    endpoint that changed, and every further call is spend against a contract
    that no longer holds. The two need different handling, so they get it:
    isolated violations are recorded per-row as errors, and the run aborts once
    they stop looking isolated.
    """


@dataclass
class ProviderConfig:
    name: str
    cost_per_call_usd: float
    charges_only_on_hit: bool = False   # LeadMagic-style billing
    max_retries: int = 3
    backoff_base_s: float = 1.5
    timeout_s: float = 20.0
    # Contract violations tolerated before the run is treated as an outage.
    max_contract_violations: int = 3
    max_consecutive_violations: int = 3


class Provider(abc.ABC):
    endpoint_name: str = "verify"

    def __init__(
        self,
        cfg: ProviderConfig,
        pins: PinRegistry,
        labels: LabelMap,
        ledger: Ledger,
        *,
        budget_usd: float | None = None,
    ):
        self.cfg = cfg
        self.pins = pins
        self.labels = labels
        self.ledger = ledger
        self.budget_usd = budget_usd
        self.contract_violations = 0
        self._consecutive_violations = 0

    @property
    def name(self) -> str:
        return self.cfg.name

    @abc.abstractmethod
    def _call(self, pin: EndpointPin, email: str) -> dict[str, Any]:
        """Perform the request and return the decoded JSON body."""

    def _assert_requested_mode(self, pin, payload: dict) -> None:
        """Catch a provider quietly serving a weaker check than the one asked for.

        Reoon defaults to `quick`, which its own docs say marks "all emails
        including non-existing ones from that domain" as valid. Asking for
        `power` and silently receiving `quick` would produce confident false
        positives at scale, and every downstream number would be wrong while
        every gate reported healthy.

        Only fires when the request asked for a mode and the response echoes
        one back, so providers without modes are unaffected.
        """
        requested = getattr(self, "extra_params", {}).get("mode")
        if not requested:
            return
        for field in ("verification_mode", "mode"):
            got = payload.get(field)
            if got is not None and str(got).strip().lower() != requested.lower():
                raise PinViolation(
                    f"{self.name}: requested mode={requested!r} but the response "
                    f"reports {field}={got!r}. The provider served a different "
                    f"check than the one asked for. Refusing the verdict."
                )
            if got is not None:
                return

    def _billable(self, canonical: str) -> float:
        """Some providers bill only when they resolve something."""
        if self.cfg.charges_only_on_hit and canonical in {ERROR, "unknown"}:
            return 0.0
        return self.cfg.cost_per_call_usd

    def verify(self, email: str) -> LedgerRecord:
        key = f"{email}|{self.name}"
        if self.ledger.already_done(key):
            for rec in self.ledger.read():
                if rec["key"] == key:
                    return LedgerRecord(**rec)

        if self.budget_usd is not None:
            spent = self.ledger.total_cost()
            if spent + self.cfg.cost_per_call_usd > self.budget_usd:
                raise BudgetExceeded(
                    f"Budget ${self.budget_usd:.4f} would be exceeded "
                    f"(spent ${spent:.4f}, next call ${self.cfg.cost_per_call_usd:.4f}). "
                    f"Stopping. {self.ledger.path} holds everything bought so far."
                )

        pin = self.pins.get(self.name, self.endpoint_name)

        last_err: str | None = None
        for attempt in range(self.cfg.max_retries + 1):
            started = time.perf_counter()
            try:
                payload = self._call(pin, email)
                pin.assert_response_shape(payload)          # the silent-200 catch
                self._assert_requested_mode(pin, payload)   # the silent-downgrade catch
                raw = payload.get(pin.label_field)
                canonical = self.labels.to_canonical(self.name, raw)
                rec = LedgerRecord(
                    key=key,
                    email=email,
                    provider=self.name,
                    raw_label=str(raw),
                    canonical=canonical,
                    cost_usd=self._billable(canonical),
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    ok=True,
                    evidence=payload,
                )
                self.ledger.append(rec)                     # on disk before returning
                self._consecutive_violations = 0
                return rec

            except MissingCredential:
                # A config error, not a transient one. Retrying with backoff
                # would burn the retry budget and then record an error row,
                # which the gates read as "no verdict" -- so a run with no key
                # at all reported gates passed, exit 0. Abort instead.
                raise

            except PinViolation as exc:
                # Never retried. Hammering an endpoint that moved just spends
                # the retry budget on the same 200.
                self.contract_violations += 1
                self._consecutive_violations += 1
                last_err = f"PinViolation: {exc}"

                if (self._consecutive_violations >= self.cfg.max_consecutive_violations
                        or self.contract_violations >= self.cfg.max_contract_violations):
                    raise EndpointContractBroken(
                        f"{self.name}: {self.contract_violations} contract violation(s), "
                        f"{self._consecutive_violations} consecutive. Treating as a moved "
                        f"endpoint and stopping rather than spending against a contract "
                        f"that no longer holds. Last: {exc}"
                    ) from exc

                break   # record this row as an error, keep the run alive

            except Exception as exc:                        # noqa: BLE001
                last_err = f"{type(exc).__name__}: {exc}"
                if attempt < self.cfg.max_retries:
                    time.sleep(self.cfg.backoff_base_s ** (attempt + 1))
                    continue

        # Exhausted. Recorded as an explicit error verdict, not dropped --
        # a row that vanishes here is a row Gate 3 would report as missing
        # without ever saying why.
        rec = LedgerRecord(
            key=key,
            email=email,
            provider=self.name,
            raw_label="",
            canonical=ERROR,
            cost_usd=0.0,
            latency_ms=0,
            ok=False,
            error=last_err,
        )
        self.ledger.append(rec)
        return rec

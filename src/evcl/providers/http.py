"""Generic pinned HTTP provider.

One adapter for every vendor. The differences between providers live in
config/endpoint_pins.yaml and config/label_map.yaml, not in code, so adding a
provider means reading its docs and filling in two YAML blocks -- never writing
a new client and never touching this file.

Gate 1 is enforced by construction here:

  - The request is built from `pin.request_fields`. A field the pin does not
    name is not sent.
  - The auth header name comes from `pin.auth_header`, read from the vendor
    doc, rather than assumed to be `Authorization: Bearer`.
  - The response passes `pin.assert_response_shape` in the base class before
    any label is read, so HTTP 200 with an empty or renamed body raises.

Secrets are read from the environment. The key is never logged, never written
to the ledger, and never included in an evidence payload.
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from ..gates.source_pin import EndpointPin, PinViolation
from .base import MissingCredential, Provider


class HttpProvider(Provider):
    """Calls a real vendor endpoint, strictly within its pin."""

    def __init__(self, *args, env_var: str, extra_params: dict[str, str] | None = None, **kw):
        super().__init__(*args, **kw)
        self.env_var = env_var
        self.extra_params = extra_params or {}
        self._client = httpx.Client(timeout=self.cfg.timeout_s)

    def _key(self) -> str:
        key = os.environ.get(self.env_var, "").strip()
        if not key:
            raise MissingCredential(
                f"{self.name}: {self.env_var} is not set. Put it in .env "
                f"(gitignored) or export it. Refusing to call without credentials."
            )
        return key

    def _redact(self, text: str) -> str:
        """Strip the credential from anything that might be stored or printed.

        Providers that authenticate by query parameter put the key in the URL,
        and httpx puts the URL in its exception messages. Those messages are
        written to the run ledger, so without this the key lands in a file on
        disk -- which is how a secret escapes even when .env is gitignored.
        Every error string and evidence payload passes through here.
        """
        key = os.environ.get(self.env_var, "").strip()
        if key and key in text:
            text = text.replace(key, "***REDACTED***")
        return text

    def _call(self, pin: EndpointPin, email: str) -> dict[str, Any]:
        key = self._key()
        method = (pin.method or "GET").upper()

        # Only pinned request fields are sent. `email` is the one value this
        # project ever supplies; anything else must come from extra_params and
        # must appear in the pin.
        payload = {f: email for f in pin.request_fields if f in {"email", "query", "address"}}
        for k, v in self.extra_params.items():
            if k in pin.request_fields:
                payload[k] = v

        headers = {"Accept": "application/json"}
        params: dict[str, str] = {}

        # Some verifiers take the key as a header, others as a query parameter.
        # Which one is a fact from the doc, recorded in the pin, not a guess:
        # a pin whose auth_header names a request field means query auth.
        if pin.auth_header in pin.request_fields:
            params[pin.auth_header] = key
        else:
            headers[pin.auth_header] = key

        try:
            if method == "GET":
                resp = self._client.get(pin.url, params={**params, **payload}, headers=headers)
            else:
                resp = self._client.request(method, pin.url, params=params,
                                            json=payload, headers=headers)
        except Exception as exc:
            raise type(exc)(self._redact(str(exc))) from None

        # Redirects are NOT followed, and that is deliberate. A 3xx means the
        # pinned URL is not the real one, which is a stale pin -- exactly what
        # Gate 1 is for. Following it silently would produce correct results
        # today while the pin quietly rotted, and hide the day the redirect
        # stops pointing somewhere benign. Fail loudly and name the fix.
        if resp.is_redirect:
            target = resp.headers.get("location", "?")
            raise PinViolation(
                f"{self.name}.{self.endpoint_name}: pinned URL {pin.url} returned "
                f"HTTP {resp.status_code} redirecting to {self._redact(target)!r}. "
                f"The pin does not match the live endpoint. Update `url` in "
                f"endpoint_pins.yaml and re-read {pin.doc_url}."
            )

        # 429 and 5xx raise so the base class retries with backoff. Other 4xx
        # raise too; the base class exhausts retries and records an explicit
        # error row rather than dropping the address.
        try:
            resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise httpx.HTTPStatusError(
                self._redact(str(exc)), request=exc.request, response=exc.response
            ) from None

        try:
            body = resp.json()
        except ValueError as exc:
            # A 200 carrying HTML is a login wall or an error page. Surfacing
            # it as a decode failure rather than an empty verdict keeps it out
            # of the "no result" bucket where it would look like a clean miss.
            raise ValueError(
                self._redact(
                    f"{self.name}: HTTP {resp.status_code} with non-JSON body "
                    f"({resp.headers.get('content-type', 'unknown')}). "
                    f"First 200 chars: {resp.text[:200]!r}"
                )
            ) from exc

        return body

    def close(self) -> None:
        self._client.close()

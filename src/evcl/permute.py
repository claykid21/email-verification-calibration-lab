"""Local permutation generator. Zero API cost.

The arbitrage the recording is built on: a find-email endpoint costs several
times a verify endpoint, and a large part of what the find endpoint does is
generate name permutations and probe them. Generating them locally and paying
only the verify price moves that work off the invoice.

Ordering is deliberate and not cosmetic. Every permutation tried is a paid
call, so the highest-yield patterns go first and `max_variants` truncates the
tail. The default order reflects commonly reported corporate conventions; it
is a prior, not a measurement, and a run against the controlled set will say
whether it holds for a given domain.
"""

from __future__ import annotations

import re
import unicodedata

DEFAULT_PATTERNS: list[str] = [
    "{f}.{l}",      # jane.doe
    "{f}",          # jane
    "{fi}{l}",      # jdoe
    "{f}{l}",       # janedoe
    "{f}_{l}",      # jane_doe
    "{fi}.{l}",     # j.doe
    "{l}.{f}",      # doe.jane
    "{f}{li}",      # janed
    "{l}{fi}",      # doej
    "{fi}{li}",     # jd
]


def _slug(part: str) -> str:
    """Fold accents, strip anything not a-z0-9.

    José -> jose. Mailbox local parts are overwhelmingly ASCII even when the
    person's name is not, and an un-folded accent yields a permutation that
    can only ever be spent and never hit.
    """
    decomposed = unicodedata.normalize("NFKD", part)
    ascii_only = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", ascii_only.lower())


def permutations(
    first: str,
    last: str,
    domain: str,
    *,
    patterns: list[str] | None = None,
    max_variants: int | None = None,
) -> list[str]:
    """Ordered, de-duplicated candidate addresses. Order is priority order."""
    f, l = _slug(first), _slug(last)
    domain = domain.strip().lower().lstrip("@")
    if not f or not domain:
        return []

    out: list[str] = []
    seen: set[str] = set()
    for pat in (patterns or DEFAULT_PATTERNS):
        try:
            local = pat.format(f=f, l=l, fi=f[:1], li=l[:1] if l else "")
        except (IndexError, KeyError):
            continue
        # A pattern needing a surname degrades into junk when there isn't one:
        # "{f}.{l}" collapses to a duplicate of "{f}", and "{fi}{li}" collapses
        # to a bare initial. Both would be billed as real candidates. Every
        # surname-dependent token has to be checked, not just "{l}" -- missing
        # "{li}" here is what emitted "j@acme.com" and cost a call for it.
        if not local or (not l and ("{l}" in pat or "{li}" in pat)):
            continue
        addr = f"{local}@{domain}"
        if addr not in seen:
            seen.add(addr)
            out.append(addr)

    return out[:max_variants] if max_variants else out

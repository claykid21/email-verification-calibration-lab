"""CSV reading and counting.

Failure mode this module exists to prevent
-----------------------------------------
A free-text column (job description, company blurb) contains a literal
newline. Line-based counting sees one record as several lines, so the row
count inflates. The count is then reported to a client as a record count.

`wc -l`, `sum(1 for _ in open(...))`, and `len(text.splitlines())` are all
the same bug wearing different clothes. Counting happens here, through a
real parser that understands RFC 4180 quoting, or it does not happen.

There is a test in tests/test_csvio.py that builds such a file and asserts
the line count and the record count disagree. If that test ever passes
trivially, the fixture has stopped exercising the bug.
"""

from __future__ import annotations

import csv
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

# Long free-text fields are normal in GTM exports. The stdlib default
# (131072) raises _csv.Error on a single oversized field and takes the whole
# run down at an arbitrary row.
csv.field_size_limit(min(sys.maxsize, 2**31 - 1))


class CsvContractError(Exception):
    """The file does not match the column contract it was promised to match."""


@dataclass(frozen=True)
class CsvStats:
    """What a real parser saw, next to what a line counter would have seen."""

    records: int
    physical_lines: int
    columns: list[str]

    @property
    def inflation(self) -> int:
        """Rows a line-based count would have hallucinated. 0 is normal."""
        # -1 for the header line, which is not a record either way.
        return max(0, (self.physical_lines - 1) - self.records)


def read_rows(path: str | Path, *, require: list[str] | None = None) -> Iterator[dict[str, str]]:
    """Stream records as dicts.

    `require` is the column contract. A missing column raises immediately
    rather than yielding rows full of None, because a silently absent
    column is how a pipeline produces a complete-looking file of nothing.
    """
    path = Path(path)
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        header = reader.fieldnames or []
        if require:
            missing = [c for c in require if c not in header]
            if missing:
                raise CsvContractError(
                    f"{path.name}: missing required column(s) {missing}. Present: {header}"
                )
        for row in reader:
            yield row


def count_records(path: str | Path) -> CsvStats:
    """Count records with the parser, and physical lines, and keep both.

    Both numbers are kept on purpose. The gap between them is evidence:
    it is the exact quantity by which a naive count would have lied, and
    it belongs in the evidence report rather than in a footnote.
    """
    path = Path(path)

    records = 0
    columns: list[str] = []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        columns = list(reader.fieldnames or [])
        for _ in reader:
            records += 1

    physical_lines = 0
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        for _ in fh:
            physical_lines += 1

    return CsvStats(records=records, physical_lines=physical_lines, columns=columns)

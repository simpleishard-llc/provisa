# Copyright (c) 2026 Kenneth Stott
# Canary: a10eedf5-24e3-4109-9fcb-5f3feb2c8c55
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Write provisa/security/data/words.txt.gz: the English words a credential is classed by (REQ-2087).

Source: the lemma and inflection tables of the installed lemminflect (MIT; its notice is kept beside
the list in ``THIRD_PARTY_NOTICES``), which provisa.core.inflection reads too. The list is the
product's own file because what registers a credential also runs where lemminflect is not installed:
a data quality checker's own environment.

Usage: python scripts/gen_credential_words.py

Every word of either table, in lower case, of three letters or more (its shorter entries are
abbreviations) and no letter outside a to z, sorted, one a line."""

from __future__ import annotations

import gzip
import re
from importlib.util import find_spec
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "provisa/security/data/words.txt.gz"


def words() -> list[str]:
    spec = find_spec("lemminflect")
    assert spec is not None and spec.origin is not None, "lemminflect is not installed"
    tables = Path(spec.origin).parent / "resources"
    listed: set[str] = set()
    for table in ("lemma_lu.csv.gz", "infl_lu.csv.gz"):
        with gzip.open(tables / table, "rt", encoding="utf-8") as rows:
            listed.update(row.partition(",")[0].lower() for row in rows)
    return sorted(word for word in listed if re.fullmatch("[a-z]{3,}", word))


if __name__ == "__main__":
    OUT.parent.mkdir(exist_ok=True)
    # No time in the header, so the same words are the same file.
    OUT.write_bytes(gzip.compress("\n".join(words()).encode("ascii"), mtime=0))

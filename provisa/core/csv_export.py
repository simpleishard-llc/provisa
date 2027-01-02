# Copyright (c) 2027 Kenneth Stott
# Canary: 5c0e7a92-3b64-4f1d-8e27-c91d60ab74f3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An export written as CSV for a person to open: each text cell stays text in a spreadsheet."""

# Requirements: REQ-1174

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Sequence
from typing import Any

#: What a spreadsheet reads the start of a formula in, the full-width forms included.
_FORMULA = ("=", "+", "-", "@", "\t", "\r", "\n", "＝", "＋", "－", "＠")


def _cell(value: Any) -> Any:
    """``value``, a text a spreadsheet would run led by the apostrophe that marks it as text. A
    number is a number."""
    return f"'{value}" if isinstance(value, str) and value.startswith(_FORMULA) else value


def csv_export(columns: Sequence[str], rows: Iterable[Iterable[Any]]) -> str:
    """``rows`` under the header ``columns``."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(columns)
    writer.writerows([_cell(value) for value in row] for row in rows)
    return out.getvalue()

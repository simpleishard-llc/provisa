# Copyright (c) 2026 Kenneth Stott
# Canary: 8c3f6a21-47d9-4e0b-9a15-3b7e2d6c4f80
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""person_name(given, middle, family, suffix) (REQ-2281): Provisa's built-in function for a person's
name in its standard form, "Given Middle Family Suffix". Each part is trimmed; a part that is NULL or
empty after trimming is dropped; the parts that remain are joined by single spaces. All four parts
NULL or empty answers the empty text. It is no PostgreSQL function, so every dialect of the grid,
PostgreSQL's among them, has a form: one statement of the function, each dialect's engine writing
the concatenation its own way."""

# Requirements: REQ-2281, REQ-2236

from __future__ import annotations

from provisa.transpiler.polyfill.grid import DIALECTS, Feature, Rule, Side

FAMILY = "person names"


def _part(hole: str, spaced: str) -> str:
    """A part with its trailing space, or nothing where it is NULL or empty once trimmed."""
    return (
        # REQ-913: template the parts' rule form of constant holes, authored at import
        f"CASE WHEN TRIM({hole}) IS NULL OR TRIM({hole}) = '' THEN '' "
        f"ELSE {spaced.format(hole=hole)} END"
    )


_HOLES = ("$g", "$m", "$f", "$s")
_CALLS = "TRIM(CONCAT({}))".format(", ".join(_part(h, "CONCAT(TRIM({hole}), ' ')") for h in _HOLES))
#: Oracle's and Redshift's CONCAT takes two arguments, and Db2's and SAP HANA's is refused by their
#: dialects as no PostgreSQL answer: their operator joins the four parts. (Oracle holds the empty
#: text as NULL, which its operator reads as empty, and a NULL part is caught by IS NULL.)
_JOINED = "TRIM({hole}) || ' '"
_OPERATOR = "TRIM({})".format(" || ".join("(" + _part(h, _JOINED) + ")" for h in _HOLES))
_OPERATOR_DIALECTS = ("db2", "saphana", "oracle", "redshift")
_FORMS = {dialect: _OPERATOR if dialect in _OPERATOR_DIALECTS else _CALLS for dialect in DIALECTS}

PERSON_NAME = Feature(
    "person_name",
    FAMILY,
    "A person's name as Given Middle Family Suffix: parts trimmed, empty and NULL parts dropped, "
    "single spaces between the rest.",
    read=Side(rules=(Rule("person_name($g, $m, $f, $s)", _FORMS),)),
)

#: The family's place in the grid (polyfill.GRID).
ORDER = 390
FEATURES: tuple[Feature, ...] = (PERSON_NAME,)

# Copyright (c) 2026 Kenneth Stott
# Canary: 8fc6ff92-4212-464d-9ea3-1b77a3b8fbd5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2372: name matches weighted by how common the name is, as probabilistic record linkage
(Fellegi-Sunter) weights agreement. REQ-2282: the same similarity corrects a search's word to a
name Provisa holds (:data:`CORRECTION_SIMILARITY`).

Two rows agreeing on a name are compared in bands. ``exact``: equal normalized names (an alias
matched as the name it stands for). A near band: names that differ, by their Levenshtein
similarity (``1 - distance / longer length``). Each band has an m probability (that two rows of
one instance agree in it) and a u probability (that two rows of different instances do), and its
match weight is ``log2(m / u)`` bits; a pair's score is ``m / (m + u)``.

* u is the name's frequency among the entity's sources: the share of its name rows holding the
  normalized name (a near band takes the candidate hub row's name). A rare name agreeing is
  strong evidence, a common one weak.
* m is estimated from the entity's confirmed pairs, the rows sharing an identifier value: the
  share of them whose names agree, with :data:`DECLARED_M` as a prior worth
  :data:`PRIOR_PAIRS` pairs, so an entity with no such pairs uses the declared value. A near band
  takes its share of m (:data:`NEAR_BANDS`).
* An exact name more frequent than the entity's name frequency threshold never merges its rows:
  it is written as a scored candidate of each other hub row holding it. A near match never merges.

:func:`explain` states a pair's bands and weights from the same constants the build's SQL uses.
"""

# Requirements: REQ-2372, REQ-2282

from __future__ import annotations

import math
from dataclasses import dataclass

from sqlglot import exp

from provisa.entities.sql_tree import case, cast, col, div, func, gte, num, paren

#: REQ-2372: the m probability of an exact name agreement the entity is given before (and, with no
#: confirmed pairs, instead of) its own estimate.
DECLARED_M = 0.9
#: REQ-2372: how many confirmed pairs :data:`DECLARED_M` counts as, as a prior: an entity's own
#: pairs move its m away from the declared value as they outnumber it.
PRIOR_PAIRS = 10
#: REQ-2372: the near (Levenshtein similarity) bands, highest first: name, lowest similarity, and
#: the share of the exact band's m a pair in it takes.
NEAR_BANDS: tuple[tuple[str, float, float], ...] = (
    ("near_90", 0.9, 0.5),
    ("near_80", 0.8, 0.2),
    ("far", 0.0, 0.05),
)
EXACT_BAND = "exact"
#: REQ-2282 (KEYWORD SEARCH): the least Levenshtein similarity (:func:`similarity`) at which a word
#: of a search's question is corrected to a name Provisa holds. One stated number, chosen on these
#: cases (tests/unit/test_text_search_name_correction.py): one edit is corrected from four letters
#: (acmee to acme, 0.8; globx to globex, 0.83) and a swapped pair from seven (hubspto to hubspot,
#: 0.71; mircosoft to microsoft, 0.78); a three-letter word one edit off is not (ibn to ibm, 0.67),
#: nor a six-letter word two edits off (globus to globex, 0.67; stirpe to stripe, 0.67).
CORRECTION_SIMILARITY = 0.7


def m_expr(agree: exp.Expr, pairs: exp.Expr) -> exp.Expr:
    """The m estimate from the confirmed pairs' count of agreeing names and their count."""
    return div(
        paren(
            exp.Add(this=cast(agree, "DOUBLE PRECISION"), expression=num(DECLARED_M * PRIOR_PAIRS))
        ),
        paren(exp.Add(this=cast(pairs, "DOUBLE PRECISION"), expression=num(float(PRIOR_PAIRS)))),
    )


def weight_expr(m: exp.Expr, u: exp.Expr) -> exp.Expr:
    """A band's match weight in bits, ``log2(m / u)``. The divisor is the logarithm of a double:
    PostgreSQL's ln(numeric) has no ClickHouse form."""
    ratio = func("ln", div(paren(m.copy()), paren(u.copy())))
    return paren(div(ratio, func("ln", cast(num(2.0), "DOUBLE PRECISION"))))


def score_expr(m: exp.Expr, u: exp.Expr) -> exp.Expr:
    """A pair's score, ``m / (m + u)``."""
    total = exp.Add(this=paren(m.copy()), expression=paren(u.copy()))
    return paren(div(paren(m.copy()), paren(total)))


def similarity_expr(a: exp.Expr, b: exp.Expr) -> exp.Expr:
    """The Levenshtein similarity of two names."""
    distance = cast(func("levenshtein", a.copy(), b.copy()), "DOUBLE PRECISION")
    longer = func("greatest", func("length", a.copy()), func("length", b.copy()))
    return paren(exp.Sub(this=num(1.0), expression=div(distance, longer)))


def near_share_expr(similarity: exp.Expr) -> exp.Expr:
    """The share of m the near band of ``similarity`` takes."""
    whens = [
        (gte(similarity.copy(), num(low)), num(share)) for _band, low, share in NEAR_BANDS[:-1]
    ]
    return case(whens, num(NEAR_BANDS[-1][2]))


def near_score_expr(similarity: exp.Expr, m: exp.Expr, u: exp.Expr) -> exp.Expr:
    """A near pair's score: its band's share of m against the candidate name's frequency."""
    banded = exp.Mul(this=paren(m.copy()), expression=paren(near_share_expr(similarity)))
    return score_expr(banded, u)


def pair_score_expr(similarity: exp.Expr, held: str) -> exp.Expr:
    """A pair's score, where ``held`` aliases the weights row of the candidate's name: its exact
    band's score where the names are equal, else its near band's."""
    near = near_score_expr(similarity, col("m", held), col("frequency", held))
    return case([(gte(similarity.copy(), num(1)), col("score", held))], near)


@dataclass(frozen=True)
class NameWeight:
    """A normalized name's weight as a refresh computed it: the rows holding it among the
    entity's name rows, its frequency, the entity's m and the confirmed pairs it was estimated
    from, its exact band's weight and score, and whether an exact agreement on it merges."""

    norm_value: str
    rows: int
    total: int
    frequency: float
    m: float
    m_pairs: int
    weight: float
    score: float
    merges: bool


def levenshtein(a: str, b: str) -> int:
    """The edit distance the engines' ``levenshtein`` computes."""
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def similarity(a: str, b: str) -> float:
    return 1.0 - levenshtein(a, b) / max(len(a), len(b))


def near_band(sim: float) -> tuple[str, float]:
    """The near band ``sim`` falls in and the share of m it takes."""
    for band, low, share in NEAR_BANDS:
        if sim >= low:
            return band, share
    raise AssertionError("the last near band starts at 0")


def explain(a: str, b: str, held: NameWeight) -> dict:
    """REQ-2372: the explanation of a pair of normalized names ``a`` and ``b``, where ``held``
    is the weight of ``b`` (the candidate hub row's name): the band they agree in, the frequency
    used as u, m, the band's weight and the pair's score, and whether the pair merges."""
    base = {
        "a": a,
        "b": b,
        "frequency": held.frequency,
        "rows": held.rows,
        "total": held.total,
        "m_declared": DECLARED_M,
        "m_pairs": held.m_pairs,
    }
    if a == b:
        return {
            **base,
            "band": EXACT_BAND,
            "similarity": 1.0,
            "m": held.m,
            "weight": held.weight,
            "score": held.score,
            "merges": held.merges,
        }
    sim = similarity(a, b)
    band, share = near_band(sim)
    m = held.m * share
    return {
        **base,
        "band": band,
        "similarity": sim,
        "m": m,
        "weight": math.log2(m / held.frequency),
        "score": m / (m + held.frequency),
        "merges": False,
    }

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
(Fellegi-Sunter) weights agreement.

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

# Requirements: REQ-2372

from __future__ import annotations

import math
from dataclasses import dataclass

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


def m_sql(agree: str, pairs: str) -> str:
    """The m estimate as SQL from the confirmed pairs' count of agreeing names and their count."""
    return (
        f"(CAST({agree} AS DOUBLE PRECISION) + {DECLARED_M * PRIOR_PAIRS!r}) "
        f"/ (CAST({pairs} AS DOUBLE PRECISION) + {float(PRIOR_PAIRS)!r})"
    )


def weight_sql(m: str, u: str) -> str:
    """A band's match weight in bits, ``log2(m / u)``, as SQL."""
    return f"(LN(({m}) / ({u})) / LN(2.0))"


def score_sql(m: str, u: str) -> str:
    """A pair's score, ``m / (m + u)``, as SQL."""
    return f"(({m}) / (({m}) + ({u})))"


def similarity_sql(a: str, b: str) -> str:
    """The Levenshtein similarity of two names, as SQL."""
    return (
        f"(1.0 - CAST(levenshtein({a}, {b}) AS DOUBLE PRECISION) "
        f"/ GREATEST(length({a}), length({b})))"
    )


def near_share_sql(similarity: str) -> str:
    """The share of m the near band of ``similarity`` takes, as SQL."""
    whens = " ".join(
        f"WHEN {similarity} >= {low!r} THEN {share!r}" for _band, low, share in NEAR_BANDS[:-1]
    )
    return f"CASE {whens} ELSE {NEAR_BANDS[-1][2]!r} END"


def near_score_sql(similarity: str, m: str, u: str) -> str:
    """A near pair's score: its band's share of m against the candidate name's frequency."""
    banded = f"({m}) * ({near_share_sql(similarity)})"
    return score_sql(banded, u)


def pair_score_sql(similarity: str, held: str) -> str:
    """A pair's score as SQL, where ``held`` aliases the weights row of the candidate's name:
    its exact band's score where the names are equal, else its near band's."""
    near = near_score_sql(similarity, f"{held}.m", f"{held}.frequency")
    return f"CASE WHEN {similarity} >= 1 THEN {held}.score ELSE {near} END"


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

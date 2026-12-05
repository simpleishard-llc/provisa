# Copyright (c) 2026 Kenneth Stott
# Canary: fa98065e-baf8-45f7-b621-6b8f0d440fb8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 NORMALIZATION: the rules an entity declares once, applied before values are compared.

A rule is a name; its meaning is one SQL expression, written once here in PostgreSQL form and run
on the serving engine (transpiled as every other statement is), so a value normalizes the same way
on every engine. Rules apply in one canonical order whatever order they were declared in, so two
declarations of the same set are the same normalization.

A column may add FORMATTING rules (what its values carry around the identifier: spaces,
punctuation) but never a MEANING rule (what counts as the same identifier: case, the E.164 form):
the meaning is the entity's, which every column that joins it accepts.

A value that normalizes to the empty string matches nothing: it is NULL, never a key.
"""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Callable, Iterable

from sqlglot import exp


#: Formatting rules: what a column may add.
FORMATTING_RULES: frozenset[str] = frozenset(
    {"trim", "collapse_whitespace", "strip_punctuation", "digits_only"}
)
#: Meaning rules: the entity's alone. ``fold_name`` is what a name means for comparison
#: (REQ-2281, amended 2026-12-01): case, punctuation and whitespace folded and a trailing legal
#: suffix such as Inc or LLC dropped.
MEANING_RULES: frozenset[str] = frozenset({"e164", "lowercase", "uppercase", "fold_name"})
RULES: frozenset[str] = FORMATTING_RULES | MEANING_RULES

# One order for every declaration: formatting first, then meaning.
_ORDER: tuple[str, ...] = (
    "trim",
    "collapse_whitespace",
    "strip_punctuation",
    "digits_only",
    "e164",
    "lowercase",
    "uppercase",
    "fold_name",
)

#: Rules that cannot hold together: each states the case its values compare in.
_EXCLUSIVE: tuple[frozenset[str], ...] = (frozenset({"lowercase", "uppercase"}),)

#: The legal suffixes a name drops for comparison (REQ-2281, amended 2026-12-01: "legal suffixes
#: such as Inc and LLC").
LEGAL_SUFFIXES: tuple[str, ...] = (
    "inc",
    "incorporated",
    "llc",
    "ltd",
    "limited",
    "corp",
    "corporation",
    "co",
    "company",
    "plc",
    "gmbh",
    "ag",
    "sa",
    "nv",
    "bv",
    "lp",
    "llp",
)


def _e164(x: str) -> str:
    # E.164: a leading + and a country code, 8 to 15 digits. A national number with no + is not
    # one, so it normalizes to NULL and matches nothing rather than a guessed country.
    digits = f"regexp_replace({x}, '[^0-9]', '', 'g')"
    return (
        f"CASE WHEN trim({x}) LIKE '+%' AND length({digits}) BETWEEN 8 AND 15 "
        f"THEN '+' || {digits} END"
    )


def _fold_name(x: str) -> str:
    folded = f"regexp_replace(lower({x}), '[^a-z0-9 ]', '', 'g')"
    spaced = f"trim(regexp_replace({folded}, '\\s+', ' ', 'g'))"
    suffixes = "|".join(LEGAL_SUFFIXES)
    return f"trim(regexp_replace({spaced}, ' ({suffixes})$', '', 'g'))"


_SQL: dict[str, Callable[[str], str]] = {
    "trim": lambda x: f"trim({x})",
    "collapse_whitespace": lambda x: f"regexp_replace({x}, '\\s+', ' ', 'g')",
    "strip_punctuation": lambda x: f"regexp_replace({x}, '[^A-Za-z0-9]', '', 'g')",
    "digits_only": lambda x: f"regexp_replace({x}, '[^0-9]', '', 'g')",
    "e164": _e164,
    "lowercase": lambda x: f"lower({x})",
    "uppercase": lambda x: f"upper({x})",
    "fold_name": _fold_name,
}

#: REQ-2281 (amended 2026-12-01): "names folding case, whitespace, punctuation and legal
#: suffixes such as Inc and LLC for comparison" -- the name role's rules, stated by the
#: requirement, which an entity's own name rules replace.
NAME_RULES: tuple[str, ...] = ("trim", "fold_name")
#: REQ-2281 (amended 2026-12-01): "an LEI uppercased, an email lowercased" -- the identifier kinds
#: whose rules the requirement states, which an entity's own rules for the kind replace. Every
#: other kind's rules are the entity's to declare.
IDENTIFIER_KIND_RULES: dict[str, tuple[str, ...]] = {
    "lei": ("strip_punctuation", "uppercase"),
    "email_address": ("trim", "lowercase"),
}


class UnknownRule(ValueError):
    """A normalization rule that is not one of :data:`RULES`, or a meaning rule a column
    declared. ``code`` names the refusal for the API."""

    def __init__(self, message: str, code: str, rule: str) -> None:
        super().__init__(message)
        self.code = code
        self.rule = rule


def validate_rules(rules: Iterable[str]) -> tuple[str, ...]:
    """``rules`` in canonical order, each known; an unknown one is refused by name."""
    listed = list(rules)
    for rule in listed:
        if rule not in RULES:
            raise UnknownRule(
                f"Unknown normalization rule {rule!r}: it must be one of {', '.join(sorted(RULES))}",
                "entity.unknown_rule",
                rule,
            )
    chosen = set(listed)
    for exclusive in _EXCLUSIVE:
        if exclusive <= chosen:
            raise UnknownRule(
                f"Rules {', '.join(sorted(exclusive))} cannot hold together",
                "entity.conflicting_rules",
                sorted(exclusive)[0],
            )
    return tuple(r for r in _ORDER if r in chosen)


def effective_rules(entity_rules: Iterable[str], column_rules: Iterable[str]) -> tuple[str, ...]:
    """The rules a column's values are normalized by: the entity's, with the formatting rules the
    column adds. A column declaring a meaning rule is refused: meaning is the entity's."""
    added = validate_rules(column_rules)
    for rule in added:
        if rule in MEANING_RULES:
            raise UnknownRule(
                f"A column may add formatting rules only; {rule!r} is a meaning rule, which is "
                "the entity's to declare",
                "entity.column_meaning_rule",
                rule,
            )
    return validate_rules([*validate_rules(entity_rules), *added])


def normalize_sql(expr: str, rules: Iterable[str], *, dialect: str = "postgres") -> str:
    """The SQL expression normalizing ``expr`` by ``rules``, in ``dialect``."""
    out = expr
    for rule in validate_rules(rules):
        out = _SQL[rule](out)
    out = f"NULLIF({out}, '')"
    if dialect == "postgres":
        return out
    from provisa.transpiler.transpile import transpile

    # Provisa's transpiler, not sqlglot's: PostgreSQL's regexp_replace flag is no other engine's.
    return transpile(out, dialect, generated=False)


# -- REQ-913: the rules as trees -----------------------------------------------------------------
# The same expressions as :data:`_SQL`, built as the SQLGlot nodes their PostgreSQL text reads as,
# for a statement handed to the engine seam as a tree (``EntityStore.run_tree``). Each function
# call is built as the PostgreSQL parser builds it (``exp.func``); no text is read.


def _call(name: str, *args: exp.Expr) -> exp.Expr:
    return exp.func(name, *args, dialect="postgres")


def _s(value: str) -> exp.Literal:
    return exp.Literal.string(value)


def _replace(x: exp.Expr, pattern: str, replacement: str) -> exp.Expr:
    return _call("regexp_replace", x, _s(pattern), _s(replacement), _s("g"))


def _e164_expr(x: exp.Expr) -> exp.Expr:
    def digits() -> exp.Expr:
        return _replace(x.copy(), "[^0-9]", "")

    test = exp.And(
        this=exp.Like(this=exp.Trim(this=x.copy()), expression=_s("+%")),
        expression=exp.Between(
            this=_call("length", digits()),
            low=exp.Literal.number(8),
            high=exp.Literal.number(15),
        ),
    )
    plus = exp.DPipe(this=_s("+"), expression=digits(), safe=True)
    return exp.Case(ifs=[exp.If(this=test, true=plus)])


def _fold_name_expr(x: exp.Expr) -> exp.Expr:
    folded = _replace(_call("lower", x), "[^a-z0-9 ]", "")
    spaced = exp.Trim(this=_replace(folded, "\\s+", " "))
    suffixes = "|".join(LEGAL_SUFFIXES)
    return exp.Trim(this=_replace(spaced, f" ({suffixes})$", ""))


_TREE: dict[str, Callable[[exp.Expr], exp.Expr]] = {
    "trim": lambda x: exp.Trim(this=x),
    "collapse_whitespace": lambda x: _replace(x, "\\s+", " "),
    "strip_punctuation": lambda x: _replace(x, "[^A-Za-z0-9]", ""),
    "digits_only": lambda x: _replace(x, "[^0-9]", ""),
    "e164": _e164_expr,
    "lowercase": lambda x: _call("lower", x),
    "uppercase": lambda x: _call("upper", x),
    "fold_name": _fold_name_expr,
}


def normalize_expr(value: exp.Expr, rules: Iterable[str]) -> exp.Expr:
    """:func:`normalize_sql` as a PostgreSQL-dialect node: ``value`` normalized by ``rules``
    (REQ-913)."""
    out = value
    for rule in validate_rules(rules):
        out = _TREE[rule](out)
    return _call("nullif", out, _s(""))

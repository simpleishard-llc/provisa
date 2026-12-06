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
#: suffix such as Inc or LLC dropped. Letters of every script are kept, and accented Latin
#: letters fold to their plain letter, so a name not written in ASCII is still a name.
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


#: Letters a name folds to two letters, before the one-for-one table below.
_FOLD_DIGRAPHS: tuple[tuple[str, str], ...] = (
    ("\u00df", "ss"),  # ß
    ("\u00e6", "ae"),  # æ
    ("\u0153", "oe"),  # œ
    ("\u0133", "ij"),  # ĳ
    ("\u00fe", "th"),  # þ
)
#: Accented Latin letters (lowercase: the fold lowercases first) and the letter each folds to, so a
#: name compares the same written with or without its accents.
_FOLD_ACCENTED = (
    "\u00e0\u00e1\u00e2\u00e3\u00e4\u00e5\u0101\u0103\u0105"
    "\u00e7\u0107\u0109\u010b\u010d"
    "\u010f\u0111\u00f0"
    "\u00e8\u00e9\u00ea\u00eb\u0113\u0115\u0117\u0119\u011b"
    "\u011d\u011f\u0121\u0123"
    "\u0125\u0127"
    "\u00ec\u00ed\u00ee\u00ef\u0129\u012b\u012d\u012f\u0131"
    "\u0135\u0137"
    "\u013a\u013c\u013e\u0140\u0142"
    "\u00f1\u0144\u0146\u0148"
    "\u00f2\u00f3\u00f4\u00f5\u00f6\u00f8\u014d\u014f\u0151"
    "\u0155\u0157\u0159"
    "\u015b\u015d\u015f\u0161\u0219"
    "\u0163\u0165\u0167\u021b"
    "\u00f9\u00fa\u00fb\u00fc\u0169\u016b\u016d\u016f\u0171\u0173"
    "\u0175"
    "\u00fd\u00ff\u0177"
    "\u017a\u017c\u017e"
)
_FOLD_PLAIN = (
    "aaaaaaaaacccccdddeeeeeeeeegggghhiiiiiiiiijklllllnnnnooooooooorrrsssssttttuuuuuuuuuuwyyyzzz"
)
#: Spaces other than the ASCII ones: no-break, the typographic spaces and the ideographic space.
_FOLD_SPACES = "\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000"
#: What a name drops for comparison: ASCII punctuation and symbols, Latin-1 punctuation and signs,
#: the general punctuation block, CJK punctuation and brackets, and their fullwidth forms. Listed
#: rather than "everything but letters and digits": no character class means "a letter of any
#: script" on every engine, and a name in any script must keep its letters.
_FOLD_DROPPED = (
    "!-/:-@\\[-`{-~"
    "\u00a1-\u00bf\u00d7\u00f7"
    "\u2010-\u2027\u2030-\u205e"
    "\u3001-\u3003\u3008-\u3011\u3014-\u301f\u30fb"
    "\uff01-\uff0f\uff1a-\uff20\uff3b-\uff40\uff5b-\uff65"
)
#: Combining accents, which a decomposed name carries after its base letter.
_FOLD_COMBINING = "\u0300-\u036f"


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


# -- REQ-913: the rules as trees -----------------------------------------------------------------
# Each rule's expression built as the SQLGlot nodes its PostgreSQL text reads as, for a statement
# handed to the engine seam as a tree (``EntityStore.run``) or to the control plane. Each function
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
    out = _call("lower", x)
    for letter, plain in _FOLD_DIGRAPHS:
        out = _call("replace", out, _s(letter), _s(plain))
    out = _call("translate", out, _s(_FOLD_ACCENTED), _s(_FOLD_PLAIN))
    out = _replace(out, f"[{_FOLD_COMBINING}]", "")
    out = _replace(out, f"[{_FOLD_SPACES}]", " ")
    out = _replace(out, f"[{_FOLD_DROPPED}]", "")
    spaced = exp.Trim(this=_replace(out, "\\s+", " "))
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
    """``value`` normalized by ``rules``, as a PostgreSQL-dialect node (REQ-913); a value that
    normalizes to the empty string is NULL."""
    out = value
    for rule in validate_rules(rules):
        out = _TREE[rule](out)
    return _call("nullif", out, _s(""))


def normalized_select(rules: Iterable[str]) -> exp.Select:
    """``SELECT`` of the one parameter ``$1``, as text, normalized by ``rules``: the control
    plane's normalization of a value it is handed (REQ-2014: the control plane is PostgreSQL)."""
    value = exp.Cast(this=exp.Parameter(this=exp.Literal.number(1)), to=exp.DataType.build("TEXT"))
    return exp.Select(expressions=[normalize_expr(value, rules)])

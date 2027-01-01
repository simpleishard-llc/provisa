# Copyright (c) 2026 Kenneth Stott
# Canary: b7bce409-d3d8-4af3-ab89-736afc6e6837
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The one tokenizer of PostgreSQL text (REQ-913).

Every reader of PostgreSQL text tokenizes it here: Provisa's ``postgres`` dialect, which parses
statements (provisa.transpiler.dialects), and each check that reads a statement's tokens alone
(:func:`pg_tokens`). sqlglot's own takes ``$1,$`` for a dollar quote's opening, so a check that
read by it refused ``IN ($1,$2)``, which the parse had read. It stands in the catalog core because a
code host's image reads PostgreSQL text too, and carries no other Provisa module that could hold it
(provisa.codesource.image_build.PROTOCOL_MODULES)."""

# Requirements: REQ-913, REQ-2100, REQ-2242

from __future__ import annotations

from sqlglot.dialects.postgres import Postgres
from sqlglot.tokenizer_core import TokenizerCore
from sqlglot.tokens import Token

from provisa.pgcatalog_core.dollar_quotes import ProvisaPostgresTokenizerCore


class ProvisaPostgresTokenizer(Postgres.Tokenizer):  # type: ignore[name-defined,misc]
    """PostgreSQL's tokenizer on :class:`ProvisaPostgresTokenizerCore`."""

    def _init_core(self) -> TokenizerCore:
        # sqlglot's Tokenizer._init_core, the core built as Provisa's subclass.
        return ProvisaPostgresTokenizerCore(
            single_tokens=self.SINGLE_TOKENS,
            keywords=self.KEYWORDS,
            quotes=self._QUOTES,
            format_strings=self._FORMAT_STRINGS,
            identifiers=self._IDENTIFIERS,
            comments=self._COMMENTS,
            string_escapes=self._STRING_ESCAPES,
            byte_string_escapes=self._BYTE_STRING_ESCAPES,
            identifier_escapes=self._IDENTIFIER_ESCAPES,
            commands=self.COMMANDS,
            command_prefix_tokens=self.COMMAND_PREFIX_TOKENS,
            nested_comments=self.NESTED_COMMENTS,
            dash_comment_requires_boundary=self.DASH_COMMENT_REQUIRES_BOUNDARY,
            comments_terminate_at_newline_only=self.COMMENTS_TERMINATE_AT_NEWLINE_ONLY,
            hint_start=self.HINT_START,
            tokens_preceding_hint=self.TOKENS_PRECEDING_HINT,
            has_bit_strings=bool(self.BIT_STRINGS),
            has_hex_strings=bool(self.HEX_STRINGS),
            numeric_literals=self.NUMERIC_LITERALS,
            var_single_tokens=self.VAR_SINGLE_TOKENS,
            string_escapes_allowed_in_raw_strings=self.STRING_ESCAPES_ALLOWED_IN_RAW_STRINGS,
            heredoc_tag_is_identifier=self.HEREDOC_TAG_IS_IDENTIFIER,
            heredoc_string_alternative=self.HEREDOC_STRING_ALTERNATIVE,
            keyword_trie=self._KEYWORD_TRIE,
            numbers_can_be_underscore_separated=self.dialect.NUMBERS_CAN_BE_UNDERSCORE_SEPARATED,
            numbers_can_have_decimals=self.NUMBERS_CAN_HAVE_DECIMALS,
            identifiers_can_start_with_digit=self.dialect.IDENTIFIERS_CAN_START_WITH_DIGIT,
            unescaped_sequences=self.dialect.UNESCAPED_SEQUENCES,
            numeric_escapes=self.NUMERIC_ESCAPES,
            drop_unknown_escapes=self.DROP_UNKNOWN_ESCAPES,
            numeric_escapes_are_bytes=self.NUMERIC_ESCAPES_ARE_BYTES,
            byte_strings_are_bytes=self.dialect.BYTE_STRING_IS_BYTES_TYPE,
            lone_surrogate_replacement=self.LONE_SURROGATE_REPLACEMENT,
        )


class PostgresText(Postgres):
    """sqlglot's PostgreSQL on Provisa's tokenizer, for a reader that has no other Provisa dialect
    (a code host's image). It is passed by class: sqlglot's ``postgres`` is not replaced here."""

    Tokenizer = ProvisaPostgresTokenizer


def pg_tokens(sql: str) -> list[Token]:
    """``sql``'s tokens, as PostgreSQL reads its text."""
    return ProvisaPostgresTokenizer(dialect=Postgres()).tokenize(sql)

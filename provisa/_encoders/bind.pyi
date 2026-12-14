# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2404: provisa._encoders.bind (rust/ops/bind), binding a kept statement's values.

from collections.abc import Callable, Sequence
from typing import Any, Literal, final

#: ``type`` is the variable's declared type: Boolean, Int, Float, String, ID, or Scalar for any
#: other.
_Slot = (
    tuple[Literal["constant"], object]
    | tuple[Literal["variable"], str, Sequence[str], str]
    | tuple[Literal["session", "session_list"], str]
)

@final
class Style:
    """A bind style by the name provisa/transpiler/bind_style.py gives it; ValueError for a name
    it has not."""

    def __new__(cls, name: str) -> Style: ...
    @staticmethod
    def names() -> list[str]: ...
    @property
    def name(self) -> str: ...
    @property
    def positional(self) -> bool: ...
    @property
    def writes_values(self) -> bool: ...

@final
class Written:
    """A statement written once for ``count`` values. ``pieces`` are the text around each of
    ``holes``, the index of the value written there. ``order`` is, for a positional style, the
    index of the value each placeholder binds, in the order the text holds them.

    A style that writes its values has its own writer of ``$n``, ``write(n, value)``. With
    ``compiled`` it is asked only for a value the binder has no literal for. ``quoting`` is how an
    ``inline`` statement's dialect writes one: NULL, TRUE, FALSE, what opens and closes a string,
    and each character written as other than itself inside it."""

    def __new__(
        cls,
        pieces: Sequence[str],
        holes: Sequence[int],
        style: str,
        count: int,
        *,
        order: Sequence[int] | None = None,
        quoting: tuple[tuple[str, str, str, str, str], Sequence[tuple[str, str]]] | None = None,
        compiled: bool = False,
        write: Callable[[int, Any], str] | None = None,
    ) -> Written: ...
    def bind(self, values: tuple[object, ...]) -> tuple[str, tuple[object, ...]]:
        """The text with ``values`` (``$1`` first), and those the driver is sent beside it, in the
        order it binds them. ParametersDoNotFit for another number of them than ``count``."""

    @property
    def count(self) -> int: ...

@final
class Template:
    """A kept plan's statement, and where each of its values comes from, ``$1`` first."""

    def __new__(cls, written: Written, slots: Sequence[_Slot]) -> Template: ...
    def bind(
        self, variables: dict[str, object], session: dict[str, str]
    ) -> tuple[str, tuple[object, ...]] | None:
        """As :meth:`Written.bind`, for a request's variables and its caller's session values.
        None when the binder cannot say (a variable missing, or not of its declared type), and
        the request is Python's."""

def postgres_wire(
    values: tuple[object, ...],
) -> tuple[list[bytes | None], list[int], list[int]] | None:
    """What the compiled execute sends PostgreSQL for ``values``, as ``pgexec.Session.run`` takes
    it: each value's bytes, its type and its format (1 is binary), the same psycopg gives it on a
    UTF-8 connection. None for a value psycopg refuses or the binder does not hold, and the
    request is Python's."""

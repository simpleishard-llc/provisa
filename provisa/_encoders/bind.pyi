# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2404: provisa._encoders.bind (rust/ops/bind), binding a kept statement's values.

from typing import final

@final
class Style:
    """A bind style by the name provisa/transpiler/bind_style.py gives it; ValueError for a name
    it has not."""

    def __new__(cls, name: str) -> Style: ...
    @property
    def name(self) -> str: ...
    @property
    def positional(self) -> bool: ...
    @property
    def writes_values(self) -> bool: ...

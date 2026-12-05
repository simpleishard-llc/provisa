# Copyright (c) 2026 Kenneth Stott
# Canary: 8a1db1cd-abd8-4b30-832a-c00c1ff9e286
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The PostgreSQL catalog core both catalog hosts read (REQ-532): Provisa's catalog
(provisa/pgwire/catalog*) and a code host's (provisa/codehost/pgcatalog.py).

It holds what PostgreSQL itself fixes -- the static PostgreSQL 17 catalog (``pg17*``), its types
(``types``), its relations as DuckDB tables (``relations``), and catalog-statement detection and
addressing (``statements``) -- and imports nothing beyond the standard library and sqlglot, so a
built code-host image carries it. Each host supplies only its own objects. This file stays empty:
a built image gives the package an empty ``__init__`` of its own.
"""

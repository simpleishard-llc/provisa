# Copyright (c) 2026 Kenneth Stott
# Canary: 8490bda3-d117-4eaf-84a1-9e5f444f014d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Looker read for its metadata (REQ-2495).

A Looker source is the OpenAPI source's ``looker`` brand (provisa.openapi.brands): its LookML
models, explores, looks and dashboards are its GET tables, governed as any source's. This package
reads what discovery takes from it: each explore's views, fields and joins (``metadata``), and the
query history of System Activity as a log of kind query (``history``), over the source's own
address and API key pair (``api``).
"""

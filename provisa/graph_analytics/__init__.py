# Copyright (c) 2026 Kenneth Stott
# Canary: 253d44cb-baf0-43fa-a0dd-469663e0bc2b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Network analysis over the governed graph (REQ-2448): the Graph Data Science procedures under
their Neo4j names. A named projection is read from Cypher as the caller (:mod:`.projection`),
held in the caller's catalog for its graph session (:mod:`.catalog`), and analysed by the
algorithms in :mod:`.algorithms`; :mod:`.procedures` are the built-in commands that answer them."""

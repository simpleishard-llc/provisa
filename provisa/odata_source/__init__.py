# Copyright (c) 2026 Kenneth Stott
# Canary: d4ecaee7-4d30-48bb-9066-05a1323a4959
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The generic OData source (REQ-2192), a built-in code source (REQ-2267): a URI interpreter over
the service's $metadata (:mod:`.metadata`, V2's :mod:`.metadata_v2`, :mod:`.uri`), reads with
filters and paging (:mod:`.reader`), and the code source that serves them (:mod:`.code_source`).
OData V4 and V2."""

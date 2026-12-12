# Copyright (c) 2026 Kenneth Stott
# Canary: 4e910d48-0222-4cd2-afce-b5420394c0db
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the Search page of the Context group is told before it searches (REQ-2282).

``GET /admin/context/search`` -- whether a vector model is set, whether anything the caller reads
is tagged ``natural_language``, and the columns it may search
(:func:`provisa.vector.text_runtime.search_scope`). It searches nothing: the page's results are
the rows of the command ``provisa.search_text``, called in SQL as the caller.

Gated on ``catalog_read``, which brings the reach of the ``meta`` domain that admits a call of the
command (``security.mutation_authz.command_reachable``).
"""

# Requirements: REQ-2282

from __future__ import annotations

from fastapi import APIRouter, Request

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin._platform_guard import _require_right
from provisa.security.rights import Capability

router = APIRouter(prefix="/admin/context/search", tags=["context"])


@router.get("")
async def search_scope(request: Request) -> dict:
    _require_right(request, Capability.CATALOG_READ.value)
    require_active_org_id(request)
    from provisa.api.admin.capabilities import acting_role_of_request
    from provisa.api.app import state
    from provisa.vector import text_runtime

    return await text_runtime.search_scope(state, acting_role_of_request(request))

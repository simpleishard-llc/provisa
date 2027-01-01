# Copyright (c) 2026 Kenneth Stott
# Canary: 7fa4921d-4e44-4148-abed-f99cc0ddb260
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""JSON:API pagination helpers."""

# Requirements: REQ-257, REQ-1197

from __future__ import annotations


DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 1000
PAGE_TOTAL_PARAM = "page[total]"
PAGE_OFFSET_PARAM = "page[offset]"


def parse_page_params(params: dict[str, str]) -> dict[str, int]:  # REQ-257
    """Parse page[number] and page[size] from query params.

    Returns {"number": page_number, "size": page_size}. page_number is 1-based.
    """
    page_number = 1
    page_size = DEFAULT_PAGE_SIZE

    raw_number = params.get("page[number]")
    if raw_number is not None:
        try:
            page_number = max(1, int(raw_number))
        except (ValueError, TypeError):
            page_number = 1

    raw_size = params.get("page[size]")
    if raw_size is not None:
        try:
            page_size = max(1, min(int(raw_size), MAX_PAGE_SIZE))
        except (ValueError, TypeError):
            page_size = DEFAULT_PAGE_SIZE

    return {"number": page_number, "size": page_size}


def page_to_limit_offset(page: dict[str, int]) -> tuple[int, int]:  # REQ-257
    """Convert page dict {"number": N, "size": S} to (limit, offset)."""
    page_number = page["number"]
    page_size = page["size"]
    offset = (page_number - 1) * page_size
    return page_size, offset


def parse_page_offset(params: dict[str, str]) -> int:  # REQ-1929
    """The rows skipped before the first page: ``page[offset]``, a whole number; 0 when absent.
    The pages, and the total of the rows they hold, are of the rows that follow. Any other value
    is an error."""
    raw = params.get(PAGE_OFFSET_PARAM)
    if raw is None:
        return 0
    if not (raw.isascii() and raw.isdigit()):
        raise ValueError(f"{PAGE_OFFSET_PARAM} accepts only a whole number of rows, got {raw!r}")
    return int(raw)


def parse_page_total(params: dict[str, str]) -> bool:  # REQ-1197
    """Whether the request asks for the total: ``page[total]=true``. Absent or ``false`` is no;
    any other value is an error, never read as one of the two."""
    raw = params.get(PAGE_TOTAL_PARAM)
    if raw is None or raw == "false":
        return False
    if raw == "true":
        return True
    raise ValueError(f"{PAGE_TOTAL_PARAM} accepts only 'true' or 'false', got {raw!r}")

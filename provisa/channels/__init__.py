# Copyright (c) 2026 Kenneth Stott
# Canary: 166503f9-86de-441e-98b9-ceab6e00ea3e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Shared channels (REQ-2411): conversations members of one org share on the MCP server and in
Polly. ``store`` keeps channels, members, invitations and posts in the org's model store;
``notices`` is what every MCP result carries until it is acted on; ``reading`` runs each post as a
new request under the reader's own rights."""

# Requirements: REQ-2411

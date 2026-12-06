# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
#
# The demo image (REQ-2006): the release's app image with that build's demo bundles baked in, which
# the sandbox and regions tiers run, so a node fetches no bundle at run time. Code and demos cannot
# drift: they are one image, and a rollback runs the previous image.
#
# The bundles are staged first, outside the build, by scripts/demo_image.py stage (for each
# published demo the tiers offer, the bundle built from this commit or an ancestor of it) and
# handed in as the demo-bundles build context. They total about 23 MB compressed (67 MB unpacked,
# 2026-12-05), one layer above the app image's.
#
#   python scripts/demo_image.py stage --commit "$(git rev-parse HEAD)" --out dist/demo-image
#   docker build -f docker/demo.Dockerfile \
#     --build-arg APP_IMAGE=provisa/provisa:ci \
#     --build-context demo-bundles=dist/demo-image \
#     -t provisa/provisa-demo:ci .
#
# The build's last step verifies every bundle inside the image, under the image's own code
# (python -m provisa.core.demo_image verify): one this Provisa cannot read, or whose config.yaml it
# refuses, fails the build, never a running server.

ARG APP_IMAGE
FROM ${APP_IMAGE}

COPY --from=demo-bundles . /opt/provisa/demo-image/

RUN python -m provisa.core.demo_image verify /opt/provisa/demo-image

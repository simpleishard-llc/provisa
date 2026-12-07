# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
#
# The demo image (REQ-2006): the release's app image with that build's demo bundles baked in and
# each demo template already prepared, which the sandbox and regions tiers run, so a node fetches
# nothing and prepares nothing at run time. Code and demos cannot drift: they are one image, and a
# rollback runs the previous image.
#
# Both are made first, outside the build, and handed in as build contexts:
#   demo-bundles    scripts/demo_image.py stage: for each published demo the tiers offer, the
#                   bundle built from this commit or an ancestor of it, with demo-image.json. About
#                   23 MB compressed (67 MB unpacked, 2026-12-05).
#   demo-templates  scripts/demo_image.py prepare: each template the sandbox tier serves, prepared
#                   by the app image itself against a throwaway control plane and exported
#                   (provisa/core/template_export.py). A template that fails to prepare fails that
#                   job, and so this image.
#
#   python scripts/demo_image.py stage --commit "$(git rev-parse HEAD)" --out dist/demo-image
#   python scripts/demo_image.py prepare --staged dist/demo-image --image provisa/provisa:ci \
#     --work dist/demo-prepare --out dist/demo-templates
#   docker build -f docker/demo.Dockerfile \
#     --build-arg APP_IMAGE=provisa/provisa:ci \
#     --build-context demo-bundles=dist/demo-image \
#     --build-context demo-templates=dist/demo-templates \
#     -t provisa/provisa-demo:ci .
#
# Each stage verifies what it copied inside the image, under the image's own code: a bundle this
# Provisa cannot read, or whose config.yaml it refuses, fails the build; so does a template not
# prepared for the staged version by this release under this code's DDL, which the tier would
# refuse at every start (python -m provisa.core.demo_image verify, verify-templates).

ARG APP_IMAGE
FROM ${APP_IMAGE} AS bundles

COPY --from=demo-bundles . /opt/provisa/demo-image/

RUN python -m provisa.core.demo_image verify /opt/provisa/demo-image

# The second stage: the prepared templates, which the tier imports at its start with a file copy
# and a row insert (provisa/api/demo_templates.py import_prepared). A layer of their own above the
# bundles'.
FROM bundles

COPY --from=demo-templates . /opt/provisa/demo-image/templates/

ENV PROVISA_DEMO_TEMPLATES=/opt/provisa/demo-image/templates

RUN python -m provisa.core.demo_image verify-templates /opt/provisa/demo-image

# Copyright (c) 2026 Kenneth Stott
# Canary: f1a2b3c4-d5e6-7890-abcd-ef1234567890
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holders.

"""REQ-2006: _control_plane raises PrepareError — not CalledProcessError — when the embedded
control-plane process fails, surfacing its stderr so the build log names the cause.

A CalledProcessError propagating out of _control_plane bypasses main()'s except-PrepareError
handler, prints a raw traceback to stderr, and exits with the wrong exit code — the behaviour that
produced the opaque failure on CI run 47655850085."""

# Requirements: REQ-2006

from __future__ import annotations

import subprocess
from unittest.mock import patch

import pytest

from provisa.api.demo_template_prepare import PrepareError, _control_plane

pytestmark = pytest.mark.unit


def test_control_plane_raises_prepare_error_with_stderr_when_subprocess_fails(tmp_path):
    """When control_plane_pg start exits non-zero, _control_plane raises PrepareError whose
    message includes the subprocess's stderr, not a bare CalledProcessError."""
    err = subprocess.CalledProcessError(1, ["python", "-m", "provisa.core.control_plane_pg"])
    err.stderr = (
        "initdb: could not get current user name: no password entry for effective user id 1001"
    )
    with patch("subprocess.run", side_effect=err):
        with pytest.raises(PrepareError) as exc:
            _control_plane(tmp_path, tmp_path / "init.sql")
    assert "initdb: could not get current user name" in str(exc.value)
    assert "no password entry" in str(exc.value)


def test_control_plane_prepare_error_is_not_a_called_process_error(tmp_path):
    """The exception is PrepareError, so main()'s except-PrepareError handler catches it."""
    err = subprocess.CalledProcessError(1, ["python"])
    err.stderr = "some failure detail"
    with patch("subprocess.run", side_effect=err):
        raised = None
        try:
            _control_plane(tmp_path, tmp_path / "init.sql")
        except Exception as e:
            raised = e
    assert isinstance(raised, PrepareError), f"expected PrepareError, got {type(raised).__name__}"
    assert not isinstance(raised, subprocess.CalledProcessError)


def test_control_plane_prepare_error_includes_empty_stderr_gracefully(tmp_path):
    """When stderr is empty, the error still names the exit code so the cause is diagnosable."""
    err = subprocess.CalledProcessError(1, ["python"])
    err.stderr = ""
    with patch("subprocess.run", side_effect=err):
        with pytest.raises(PrepareError) as exc:
            _control_plane(tmp_path, tmp_path / "init.sql")
    assert "exit" in str(exc.value).lower() or "1" in str(exc.value)

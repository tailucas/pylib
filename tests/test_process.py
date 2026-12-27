from unittest.mock import patch

import pytest


def test_exec_cmd_success():
    """Test exec_cmd returns stdout, stderr, and return code for a successful command."""
    from tailucas_pylib.process import exec_cmd

    out, err, rc = exec_cmd(["echo", "hello"])
    assert rc == 0
    assert b"hello" in out


def test_exec_cmd_failure():
    """Test exec_cmd returns non-zero return code for a failing command."""
    from tailucas_pylib.process import exec_cmd

    out, err, rc = exec_cmd(["ls", "/nonexistent/path/should/fail"])
    assert rc != 0


def test_exec_cmd_log(caplog):
    """Test exec_cmd_log calls exec_cmd and logs structured fields."""
    from tailucas_pylib.process import exec_cmd_log

    with caplog.at_level("DEBUG"):
        exec_cmd_log(["echo", "log-test"])
    assert any(
        getattr(record, "exit_code", None) == 0
        and "log-test" in getattr(record, "stdout", "")
        for record in caplog.records
    )


def test_exec_cmd_captures_stderr():
    """exec_cmd must capture stderr so callers (e.g. bluetooth) can decode it."""
    from tailucas_pylib.process import exec_cmd

    out, err, rc = exec_cmd(["sh", "-c", "echo oops 1>&2; exit 3"])
    assert rc == 3
    assert b"oops" in (err or b"")


def test_exec_cmd_timeout():
    """exec_cmd honours an optional timeout and returns a sentinel code."""
    from tailucas_pylib.process import exec_cmd

    out, err, rc = exec_cmd(["sleep", "5"], timeout=0.1)
    assert rc == -1
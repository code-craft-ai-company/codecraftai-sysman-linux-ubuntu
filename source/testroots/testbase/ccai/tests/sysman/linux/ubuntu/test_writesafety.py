"""
    Tests for the shared write guards in
    :mod:`ccai.sysman.linux.ubuntu.writesafety`.

    The helpers are pure functions; the only collaborator is a tiny
    runner stand-in that returns one pre-seeded :class:`RunResult`.
"""

from dataclasses import dataclass, field

from ccai import testbase

from ccai.interfaces.icommandrunner import RunResult

from ccai.sysman.linux.ubuntu.writesafety import (
    find_config_token_problem,
    find_config_value_problem,
    find_path_component_problem,
    read_failure_means_missing,
    read_for_write,
)


@dataclass
class _OneResultRunner:
    """
        Runner stand-in that records its calls and always returns the
        same :class:`RunResult`.
    """

    result: RunResult
    calls: list = field(default_factory=list)

    def run(self, args, *, elevated: bool = False, **kwargs) -> RunResult:
        self.calls.append({"args": list(args), "elevated": elevated})
        rtnval = self.result
        return rtnval


# ----------------------------------------------------------------------
# read_failure_means_missing / read_for_write
# ----------------------------------------------------------------------


def test_missing_file_diagnostic_means_missing():
    """
        ``No such file or directory`` and a silent failure both count
        as a missing file.
    """
    no_such_file = RunResult(
        exit_code=1,
        stdout="",
        stderr="cat: /etc/x: No such file or directory",
    )
    silent = RunResult(exit_code=1, stdout="", stderr="")

    testbase.assert_equal(
        read_failure_means_missing(run_result=no_such_file), True,
    )
    testbase.assert_equal(
        read_failure_means_missing(run_result=silent), True,
    )
    return


def test_other_read_failures_do_not_mean_missing():
    """
        Permission denied, an I/O error and a timed-out read leave the
        file content unknown.
    """
    denied = RunResult(
        exit_code=1, stdout="", stderr="cat: /etc/x: Permission denied",
    )
    io_error = RunResult(
        exit_code=1, stdout="", stderr="cat: /etc/x: Input/output error",
    )
    timed_out = RunResult(
        exit_code=-1, stdout="", stderr="", timed_out=True,
    )

    testbase.assert_equal(
        read_failure_means_missing(run_result=denied), False,
    )
    testbase.assert_equal(
        read_failure_means_missing(run_result=io_error), False,
    )
    testbase.assert_equal(
        read_failure_means_missing(run_result=timed_out), False,
    )
    return


def test_read_for_write_returns_content_missing_or_failure():
    """
        read_for_write reads with ``cat`` and tells the three outcomes
        apart.
    """
    present = _OneResultRunner(
        result=RunResult(exit_code=0, stdout="a=1\n", stderr=""),
    )
    missing = _OneResultRunner(
        result=RunResult(exit_code=1, stdout="", stderr="No such file"),
    )
    denied_result = RunResult(
        exit_code=1, stdout="", stderr="Permission denied",
    )
    denied = _OneResultRunner(result=denied_result)

    testbase.assert_equal(
        read_for_write(runner=present, path="/etc/x", elevated=False),
        ("a=1\n", None),
    )
    testbase.assert_equal(
        read_for_write(runner=missing, path="/etc/x", elevated=False),
        (None, None),
    )
    content, failure = read_for_write(
        runner=denied, path="/etc/x", elevated=False,
    )
    testbase.assert_equal(content, None)
    testbase.assert_true(failure is denied_result)
    testbase.assert_equal(
        present.calls, [{"args": ["cat", "/etc/x"], "elevated": False}],
    )
    return


def test_read_for_write_runs_with_the_write_elevation():
    """
        The read feeds a write, so it runs with the elevation the
        caller passes (the write's ``config.elevated``).
    """
    runner = _OneResultRunner(
        result=RunResult(exit_code=0, stdout="a=1\n", stderr=""),
    )

    read_for_write(runner=runner, path="/etc/x", elevated=True)

    testbase.assert_equal(
        runner.calls, [{"args": ["cat", "/etc/x"], "elevated": True}],
    )
    return


# ----------------------------------------------------------------------
# Value validators
# ----------------------------------------------------------------------


def test_config_value_rejects_line_breaks_and_forbidden_characters():
    """
        A one-line value may hold spaces but no control characters and
        none of the characters the caller forbids.
    """
    testbase.assert_equal(
        find_config_value_problem(field="comment", value="Public share"),
        None,
    )
    testbase.assert_equal(
        find_config_value_problem(field="comment", value=None), None,
    )
    testbase.assert_true(
        find_config_value_problem(field="comment", value="a\nb") is not None
    )
    testbase.assert_true(
        find_config_value_problem(field="comment", value="a\rb") is not None
    )
    testbase.assert_true(
        find_config_value_problem(field="comment", value="a\x00b")
        is not None
    )
    testbase.assert_true(
        find_config_value_problem(
            field="file", value='a"b', forbidden='"',
        ) is not None
    )
    testbase.assert_true(
        find_config_value_problem(field="comment", value=5) is not None
    )
    return


def test_config_token_also_rejects_whitespace():
    """
        A token is a one-line value without whitespace.
    """
    testbase.assert_equal(
        find_config_token_problem(field="host", value="logs.example.com"),
        None,
    )
    testbase.assert_true(
        find_config_token_problem(field="host", value="a b") is not None
    )
    testbase.assert_true(
        find_config_token_problem(field="host", value="a\tb") is not None
    )
    return


def test_path_component_accepts_names_and_rejects_traversal():
    """
        An identifier used as a file name cannot contain a separator,
        be ``..`` or start like an option.
    """
    for good in ("example.com", "10.in-addr.arpa", "app_1", "collector-2"):
        testbase.assert_equal(
            find_path_component_problem(field="id", value=good), None,
        )
    for bad in ("", "..", ".hidden", "-rf", "a/b", "../x", "a b", "a\n"):
        testbase.assert_true(
            find_path_component_problem(field="id", value=bad) is not None
        )
    return

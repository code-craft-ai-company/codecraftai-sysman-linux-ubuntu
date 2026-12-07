"""
    Tests for :class:`UbuntuLocalCommandRunner`.

    Tests use the real :mod:`subprocess` against harmless commands
    (``/bin/true``, ``/bin/false``, ``echo``, ``cat``).  Where a
    deterministic outcome is hard to achieve in real subprocess (timeout,
    aspect ordering), :func:`unittest.mock.patch` is used instead.
"""

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from unittest import mock

from ccai import testbase

from ccai.errors.exceptions import SkipError

from ccai.interfaces.icommandrunner import (
    RunnerCapabilities,
    SecretArg,
    runner_capabilities,
)

from ccai.sysman.linux.ubuntu.runners.aspects.base import IUbuntuExecutionAspect
from ccai.sysman.linux.ubuntu.runners.aspects.persistence import (
    UbuntuPersistenceAspect,
    UbuntuPersistenceAspectConfig,
)
from ccai.sysman.linux.ubuntu.runners.local import (
    UbuntuLocalCommandRunner,
    UbuntuLocalRunnerConfig,
)
from ccai.sysman.linux.ubuntu.runners.models import (
    UbuntuExecutionContext,
    UbuntuRunResult,
)


def _resolve_binary(*candidates: str) -> str:
    """
        Pick the first executable path from ``candidates`` that exists
        on the current host, or return an empty string when none are
        available.  This lets tests run identically on Linux (where
        ``/bin/true`` / ``/bin/false`` exist) and macOS (where they
        live under ``/usr/bin``).
    """
    for path in candidates:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return ""


_ECHO = _resolve_binary("/bin/echo", "/usr/bin/echo")
_TRUE = _resolve_binary("/bin/true", "/usr/bin/true")
_FALSE = _resolve_binary("/bin/false", "/usr/bin/false")
_CAT = _resolve_binary("/bin/cat", "/usr/bin/cat")


def _has_binary(path: str) -> bool:
    """
        Return True when ``path`` is an executable file on disk.
    """
    if path is None or len(path) == 0:
        return False
    rtnval = os.path.isfile(path) and os.access(path, os.X_OK)
    return rtnval


def test_run_success_returns_zero_exit():
    """
        A command that exits zero must produce a result with
        ``exit_code == 0`` and ``success == True``.
    """
    if not _has_binary(_TRUE):
        return
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    result = runner.run([_TRUE])
    testbase.assert_equal(result.exit_code, 0)
    testbase.assert_true(result.success)
    testbase.assert_equal(result.transport, "local")
    return


def test_run_failure_returns_nonzero_exit():
    """
        A command that exits non-zero must produce a result with a
        non-zero exit code and ``success == False``.
    """
    if not _has_binary(_FALSE):
        return
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    result = runner.run([_FALSE])
    testbase.assert_false(result.exit_code == 0)
    testbase.assert_false(result.success)
    return


def test_run_captures_stdout_and_stderr():
    """
        Stdout written by the child must appear in
        :attr:`UbuntuRunResult.stdout`.
    """
    if not _has_binary(_ECHO):
        return
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    result = runner.run([_ECHO, "hello-ubuntu"])
    testbase.assert_true("hello-ubuntu" in result.stdout)
    testbase.assert_equal(result.stderr, "")
    return


def test_run_with_env_passes_env():
    """
        Caller-supplied env values must be visible to the child
        process when the runner merges with :data:`os.environ`.
    """
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    completed = subprocess.CompletedProcess(
        args=["env"], returncode=0, stdout="UBUNTU_TEST_VAR=42\n", stderr="",
    )
    with mock.patch("subprocess.run", return_value=completed) as run_mock:
        runner.run(["env"], env={"UBUNTU_TEST_VAR": "42"})
    env_passed = run_mock.call_args.kwargs["env"]
    testbase.assert_equal(env_passed["UBUNTU_TEST_VAR"], "42")
    return


def test_run_with_cwd_uses_cwd():
    """
        The cwd argument must be forwarded to :func:`subprocess.run`.
    """
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    completed = subprocess.CompletedProcess(
        args=["pwd"], returncode=0, stdout="/tmp\n", stderr="",
    )
    with mock.patch("subprocess.run", return_value=completed) as run_mock:
        runner.run(["pwd"], cwd="/tmp")
    testbase.assert_equal(run_mock.call_args.kwargs["cwd"], "/tmp")
    return


def test_run_with_stdin_passes_stdin():
    """
        Stdin payload must be piped to the child.
    """
    if not _has_binary(_CAT):
        return
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    result = runner.run([_CAT], stdin="ubuntu-stdin-payload")
    testbase.assert_equal(result.exit_code, 0)
    testbase.assert_true("ubuntu-stdin-payload" in result.stdout)
    return


def test_run_with_elevated_prepends_sudo():
    """
        ``elevated=True`` must prepend ``sudo -n`` to the argv.
    """
    runner = UbuntuLocalCommandRunner(
        UbuntuLocalRunnerConfig(sudo_path="/usr/bin/sudo"),
    )
    completed = subprocess.CompletedProcess(
        args=["/usr/bin/sudo", "-n", "ls"], returncode=0, stdout="", stderr="",
    )
    with mock.patch("subprocess.run", return_value=completed) as run_mock:
        runner.run(["ls"], elevated=True)
    actual_args = run_mock.call_args.args[0]
    testbase.assert_equal(actual_args[0], "/usr/bin/sudo")
    testbase.assert_equal(actual_args[1], "-n")
    testbase.assert_equal(actual_args[2], "ls")
    return


def test_run_with_elevated_and_env_preserves_the_named_variables():
    """
        ``elevated=True`` together with an explicit env must prepend
        ``sudo -n --preserve-env=<names>`` (D69: sudo-rs, Ubuntu's sudo
        since 25.10, ignores ``-E``).
    """
    runner = UbuntuLocalCommandRunner(
        UbuntuLocalRunnerConfig(sudo_path="/usr/bin/sudo"),
    )
    completed = subprocess.CompletedProcess(
        args=["/usr/bin/sudo", "-n", "--preserve-env=FOO,BAR_2", "ls"], returncode=0, stdout="", stderr="",
    )
    with mock.patch("subprocess.run", return_value=completed) as run_mock:
        runner.run(["ls"], elevated=True, env={"FOO": "bar", "BAR_2": "x"})
    actual_args = run_mock.call_args.args[0]
    testbase.assert_equal(actual_args[0], "/usr/bin/sudo")
    testbase.assert_equal(actual_args[1], "-n")
    testbase.assert_equal(actual_args[2], "--preserve-env=FOO,BAR_2")
    testbase.assert_equal(actual_args[3], "ls")
    return


def test_run_with_timeout_returns_timed_out_true():
    """
        A subprocess timeout must surface as
        ``timed_out=True`` and ``exit_code=-1``.
    """
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    expired = subprocess.TimeoutExpired(cmd=["sleep", "10"], timeout=1.0)
    with mock.patch("subprocess.run", side_effect=expired):
        result = runner.run(["sleep", "10"], timeout=1.0)
    testbase.assert_true(result.timed_out)
    testbase.assert_equal(result.exit_code, -1)
    testbase.assert_false(result.success)
    return


def test_run_with_on_output_callback_streams():
    """
        The ``on_output`` callback must receive the captured stdout.
    """
    chunks_out: list = []
    chunks_err: list = []
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    completed = subprocess.CompletedProcess(
        args=["echo"], returncode=0, stdout="hi", stderr="warn",
    )
    with mock.patch("subprocess.run", return_value=completed):
        runner.run(
            ["echo"],
            on_output=chunks_out.append,
            on_error=chunks_err.append,
        )
    testbase.assert_equal(chunks_out, ["hi"])
    testbase.assert_equal(chunks_err, ["warn"])
    return


def test_run_without_capture_does_not_collect():
    """
        ``capture_output=False`` must not raise and must produce a
        result; ``stdout`` and ``stderr`` are empty under capture-off
        because the child writes to the parent's tty.
    """
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    completed = subprocess.CompletedProcess(
        args=["echo"], returncode=0, stdout=None, stderr=None,
    )
    with mock.patch("subprocess.run", return_value=completed) as run_mock:
        result = runner.run(["echo", "off"], capture_output=False)
    testbase.assert_equal(result.exit_code, 0)
    testbase.assert_equal(result.stdout, "")
    testbase.assert_equal(result.stderr, "")
    testbase.assert_equal(run_mock.call_args.kwargs["capture_output"], False)
    return


def test_run_missing_executable_returns_nonzero():
    """
        A missing executable must produce a non-zero result rather
        than raising.
    """
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    result = runner.run(["/no/such/binary/zzz"])
    testbase.assert_false(result.exit_code == 0)
    testbase.assert_false(result.success)
    return


def test_run_dry_run_skips_subprocess():
    """
        Dry-run mode must not invoke :func:`subprocess.run`.
    """
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig(dry_run=True))
    with mock.patch("subprocess.run") as run_mock:
        result = runner.run(["rm", "-rf", "/tmp/junk"])
    testbase.assert_true(result.dry_run)
    testbase.assert_equal(result.exit_code, 0)
    run_mock.assert_not_called()
    return


def test_metrics_track_success_and_failure():
    """
        Successful and failed runs must each increment the
        appropriate metrics counter.
    """
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    ok = subprocess.CompletedProcess(
        args=["t"], returncode=0, stdout="", stderr="",
    )
    bad = subprocess.CompletedProcess(
        args=["f"], returncode=1, stdout="", stderr="bad",
    )
    with mock.patch("subprocess.run", side_effect=[ok, bad]):
        runner.run(["t"])
        runner.run(["f"])
    metrics = runner.get_metrics()
    testbase.assert_equal(metrics.success_count, 1)
    testbase.assert_equal(metrics.failure_count, 1)
    testbase.assert_equal(metrics.last_error, "bad")
    return


def test_aspect_invocation_order():
    """
        Aspects must run before-execute in registration order and
        after-execute in reverse.
    """
    events: list = []

    class _Recorder:
        enabled = True

        def __init__(self, name: str) -> None:
            self._name = name
            return

        def before_execute(self, context: UbuntuExecutionContext) -> None:
            events.append(("before", self._name))
            return

        def after_execute(
            self,
            context: UbuntuExecutionContext,
            result: UbuntuRunResult,
        ) -> UbuntuRunResult:
            events.append(("after", self._name))
            return result

    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    aspect_a = _Recorder(name="A")
    aspect_b = _Recorder(name="B")
    runner.add_aspect(aspect_a)
    runner.add_aspect(aspect_b)

    completed = subprocess.CompletedProcess(
        args=["echo"], returncode=0, stdout="", stderr="",
    )
    with mock.patch("subprocess.run", return_value=completed):
        runner.run(["echo"])

    expected = [
        ("before", "A"),
        ("before", "B"),
        ("after", "B"),
        ("after", "A"),
    ]
    testbase.assert_equal(events, expected)
    testbase.assert_true(isinstance(aspect_a, IUbuntuExecutionAspect))
    return


# --------------------------------------------------------------------
# foundations 1.4.0 runner capabilities
# --------------------------------------------------------------------

_SECRET_VALUE = "s3cr3t-ubuntu-arg-value"
_STDIN_SECRET = "s3cr3t-ubuntu-stdin-payload"


class _ListSink:
    """
        In-memory replacement for a JSON-line file sink.
    """

    def __init__(self) -> None:
        self.lines: list[str] = []
        return

    def write(self, line: str) -> None:
        self.lines.append(line)
        return


class _FailingSink:
    """
        A sink whose writes fail, so the persistence aspect logs.
    """

    def write(self, line: str) -> None:
        raise OSError("sink is full")


class _LogCollector(logging.Handler):
    """
        Logging handler that keeps every formatted record.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []
        return

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))
        return


class _ContextRecorder:
    """
        Aspect that keeps the repr of every context and result it sees.
    """

    enabled = True

    def __init__(self) -> None:
        self.seen: list[str] = []
        return

    def before_execute(self, context: UbuntuExecutionContext) -> None:
        self.seen.append(repr(context))
        return

    def after_execute(
        self,
        context: UbuntuExecutionContext,
        result: UbuntuRunResult,
    ) -> UbuntuRunResult:
        self.seen.append(repr(context))
        self.seen.append(repr(result))
        return result


def _python_argv(code: str) -> list[str]:
    """
        Argv that runs ``code`` with the current interpreter, so the
        test runs the same way on Linux, macOS and Windows.
    """
    rtnval = [sys.executable, "-B", "-c", code]
    return rtnval


def _collect_logs() -> _LogCollector:
    """
        Attach a DEBUG collector to the root logger.
    """
    collector = _LogCollector()
    root = logging.getLogger()
    root.addHandler(collector)
    collector.previous_level = root.level
    root.setLevel(logging.DEBUG)
    return collector


def _release_logs(collector: _LogCollector) -> None:
    """
        Detach a collector attached by :func:`_collect_logs`.
    """
    root = logging.getLogger()
    root.removeHandler(collector)
    root.setLevel(collector.previous_level)
    return


def test_capabilities_declares_every_flag():
    """
        The local runner declares all four foundations capabilities.
    """
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    declared = runner_capabilities(runner)
    testbase.assert_true(isinstance(runner.capabilities, RunnerCapabilities))
    testbase.assert_true(declared.private_stdin)
    testbase.assert_true(declared.binary_stdin)
    testbase.assert_true(declared.streaming_output)
    testbase.assert_true(declared.secret_args)
    return


def test_text_path_call_is_unchanged():
    """
        With ``str`` stdin and no new keywords, ``subprocess.run`` gets
        the same text-mode call as before and ``stdout_bytes`` stays
        ``None``.
    """
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    completed = subprocess.CompletedProcess(
        args=["cat"], returncode=0, stdout="payload", stderr="",
    )
    with mock.patch("subprocess.run", return_value=completed) as run_mock:
        result = runner.run(["cat"], stdin="payload")
    testbase.assert_equal(run_mock.call_args.kwargs["text"], True)
    testbase.assert_equal(run_mock.call_args.kwargs["input"], "payload")
    testbase.assert_equal(result.stdout, "payload")
    testbase.assert_equal(result.stdout_bytes, None)
    return


def test_bytes_stdin_round_trips_through_a_real_process():
    """
        Every byte value sent as ``bytes`` stdin comes back unchanged in
        ``stdout_bytes`` when ``capture_bytes=True``.
    """
    payload = bytes(range(256)) * 4
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    result = runner.run(
        _python_argv("import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"),
        stdin=payload,
        capture_bytes=True,
    )
    testbase.assert_equal(result.exit_code, 0)
    testbase.assert_equal(result.stdout_bytes, payload)
    testbase.assert_true(isinstance(result.stdout, str))
    return


def test_bytes_stdin_reaches_the_process_without_capture_bytes():
    """
        ``bytes`` stdin works without ``capture_bytes``; ``stdout`` holds
        the decoded text and ``stdout_bytes`` stays ``None``.
    """
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    result = runner.run(
        _python_argv("import sys; print(len(sys.stdin.buffer.read()))"),
        stdin=b"\x00\xff\x10abc",
    )
    testbase.assert_equal(result.exit_code, 0)
    testbase.assert_equal(result.stdout.strip(), "6")
    testbase.assert_equal(result.stdout_bytes, None)
    return


def test_capture_bytes_keeps_text_stdout_decoded():
    """
        With ``capture_bytes=True`` and ``str`` stdin, ``stdout`` is the
        text a text-mode run gives (``\\r\\n`` turned into ``\\n``) and
        ``stdout_bytes`` is the raw output.
    """
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    code = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read() + b'\\r\\nend')"
    result = runner.run(_python_argv(code), stdin="line", capture_bytes=True)
    testbase.assert_equal(result.exit_code, 0)
    testbase.assert_equal(result.stdout, "line\nend")
    testbase.assert_equal(result.stdout_bytes, b"line\r\nend")
    return


def test_capture_bytes_tolerates_undecodable_output():
    """
        Output that is not text does not raise under ``capture_bytes``.
    """
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    result = runner.run(
        _python_argv("import sys; sys.stdout.buffer.write(b'\\xff\\xfe\\x80')"),
        capture_bytes=True,
    )
    testbase.assert_equal(result.exit_code, 0)
    testbase.assert_equal(result.stdout_bytes, b"\xff\xfe\x80")
    return


def test_capture_bytes_in_dry_run_is_empty():
    """
        A dry run with ``capture_bytes=True`` gives empty raw output.
    """
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig(dry_run=True))
    result = runner.run(["cat"], stdin=b"\x00", capture_bytes=True)
    testbase.assert_true(result.dry_run)
    testbase.assert_equal(result.stdout_bytes, b"")
    return


def test_stream_output_delivers_chunks_before_completion():
    """
        With ``stream_output=True`` the first chunk reaches ``on_output``
        while the command is still running: the child waits for a file
        that only the callback creates, so it can print ``done`` only if
        the chunk arrived before it finished.
    """
    work_dir = tempfile.mkdtemp(prefix="ubuntu-stream-")
    try:
        flag_path = os.path.join(work_dir, "seen")
        code = (
            "import os, sys, time\n"
            "print('ready', flush=True)\n"
            "deadline = time.monotonic() + 20\n"
            "while not os.path.exists(sys.argv[1]) and time.monotonic() < deadline:\n"
            "    time.sleep(0.02)\n"
            "print('done' if os.path.exists(sys.argv[1]) else 'late', flush=True)\n"
        )
        chunks: list = []

        def on_output(text: str) -> None:
            chunks.append(text)
            if "ready" in "".join(chunks) and not os.path.exists(flag_path):
                with open(flag_path, "w") as flag_file:
                    flag_file.write("1")
            return

        runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
        result = runner.run(
            _python_argv(code) + [flag_path],
            on_output=on_output,
            stream_output=True,
            timeout=60.0,
        )
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    testbase.assert_equal(result.exit_code, 0)
    testbase.assert_true("done" in result.stdout)
    testbase.assert_equal("".join(chunks), result.stdout)
    testbase.assert_equal(result.stdout, "ready\ndone\n")
    return


def test_stream_output_streams_stderr_and_keeps_full_result():
    """
        ``on_error`` gets the stderr chunks, the result holds the full
        stdout and stderr, and stdin still reaches the process.
    """
    out_chunks: list = []
    err_chunks: list = []
    code = (
        "import sys\n"
        "data = sys.stdin.read()\n"
        "sys.stderr.write('warn-' + str(len(data)))\n"
        "sys.stdout.write(data[:5])\n"
    )
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    result = runner.run(
        _python_argv(code),
        stdin="abcde" * 200000,
        on_output=out_chunks.append,
        on_error=err_chunks.append,
        stream_output=True,
    )
    testbase.assert_equal(result.exit_code, 0)
    testbase.assert_equal(result.stdout, "abcde")
    testbase.assert_equal(result.stderr, "warn-1000000")
    testbase.assert_equal("".join(out_chunks), "abcde")
    testbase.assert_equal("".join(err_chunks), "warn-1000000")
    testbase.assert_equal(result.stdout_bytes, None)
    return


def test_stream_output_with_capture_bytes_fills_stdout_bytes():
    """
        ``stream_output`` and ``capture_bytes`` together give the raw
        output in ``stdout_bytes``.
    """
    payload = bytes(range(256))
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    result = runner.run(
        _python_argv("import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"),
        stdin=payload,
        capture_bytes=True,
        stream_output=True,
        on_output=lambda text: None,
    )
    testbase.assert_equal(result.exit_code, 0)
    testbase.assert_equal(result.stdout_bytes, payload)
    return


def test_stream_output_timeout_stops_the_command_and_joins_threads():
    """
        A streaming run that passes its timeout is killed, reports
        ``timed_out=True`` with the output captured so far, and leaves
        no pipe thread running.
    """
    chunks: list = []
    code = "import time; print('started', flush=True); time.sleep(30)"
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    started = time.monotonic()
    result = runner.run(
        _python_argv(code),
        on_output=chunks.append,
        stream_output=True,
        timeout=1.0,
    )
    elapsed = time.monotonic() - started

    testbase.assert_true(result.timed_out)
    testbase.assert_equal(result.exit_code, -1)
    testbase.assert_true("started" in result.stdout)
    testbase.assert_true("started" in "".join(chunks))
    testbase.assert_lessthan(elapsed, 15.0)
    leftover = [t for t in threading.enumerate() if t.name.startswith("ubuntu-local-runner-")]
    testbase.assert_equal(leftover, [])
    testbase.assert_equal(runner.get_metrics().timeout_count, 1)
    return


def test_stream_output_callback_error_is_raised():
    """
        An exception raised by a streaming callback is raised again by
        ``run`` once the command has finished.
    """
    def on_output(text: str) -> None:
        raise ValueError("callback failed")

    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    raised = False
    try:
        runner.run(
            _python_argv("print('x' * 200000)"),
            on_output=on_output,
            stream_output=True,
            timeout=60.0,
        )
    except ValueError:
        raised = True
    testbase.assert_true(raised)
    return


def test_stream_output_missing_executable_returns_127():
    """
        A missing executable gives the same exit-code-127 result when
        streaming.
    """
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    result = runner.run(["/no/such/binary/zzz"], stream_output=True)
    testbase.assert_equal(result.exit_code, 127)
    testbase.assert_false(result.success)
    return


def test_stdin_never_appears_in_argv_records_logs_or_results():
    """
        ``private_stdin``: the stdin payload reaches the process but is
        absent from the argv, the persistence record, the log records,
        the aspect contexts and the result.
    """
    sink = _ListSink()
    recorder = _ContextRecorder()
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    runner.add_aspect(UbuntuPersistenceAspect(UbuntuPersistenceAspectConfig(sink=sink)))
    runner.add_aspect(UbuntuPersistenceAspect(UbuntuPersistenceAspectConfig(sink=_FailingSink())))
    runner.add_aspect(recorder)

    code = "import sys; print(len(sys.stdin.read()))"
    collector = _collect_logs()
    try:
        results = [
            runner.run(_python_argv(code), stdin=_STDIN_SECRET),
            runner.run(_python_argv(code), stdin=_STDIN_SECRET.encode(), capture_bytes=True),
            runner.run(_python_argv(code), stdin=_STDIN_SECRET, stream_output=True),
        ]
    finally:
        _release_logs(collector)

    for result in results:
        testbase.assert_equal(result.exit_code, 0)
        testbase.assert_equal(result.stdout.strip(), str(len(_STDIN_SECRET)))
        testbase.assert_false(_STDIN_SECRET in repr(result))
        testbase.assert_false(_STDIN_SECRET in " ".join(result.command))

    testbase.assert_equal(len(sink.lines), 3)
    testbase.assert_true(len(collector.lines) > 0)
    for line in sink.lines + collector.lines + recorder.seen:
        testbase.assert_false(_STDIN_SECRET in line)
    testbase.assert_false(_STDIN_SECRET in repr(runner.get_metrics()))
    return


def test_secret_arg_reaches_the_process_and_is_redacted_everywhere():
    """
        ``secret_args``: the process receives the real value, while the
        persistence record, the log records, the aspect contexts and
        the result repr show only the placeholder.  ``command`` keeps
        the :class:`SecretArg` element.
    """
    sink = _ListSink()
    recorder = _ContextRecorder()
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    runner.add_aspect(UbuntuPersistenceAspect(UbuntuPersistenceAspectConfig(sink=sink)))
    runner.add_aspect(UbuntuPersistenceAspect(UbuntuPersistenceAspectConfig(sink=_FailingSink())))
    runner.add_aspect(recorder)

    code = "import sys; print(len(sys.argv[1]))"
    collector = _collect_logs()
    try:
        plain = runner.run(_python_argv(code) + [SecretArg(_SECRET_VALUE)])
        streamed = runner.run(
            _python_argv(code) + [SecretArg(_SECRET_VALUE)],
            stream_output=True,
        )
    finally:
        _release_logs(collector)

    for result in (plain, streamed):
        testbase.assert_equal(result.exit_code, 0)
        testbase.assert_equal(result.stdout.strip(), str(len(_SECRET_VALUE)))
        testbase.assert_true(isinstance(result.command[-1], SecretArg))
        testbase.assert_false(_SECRET_VALUE in repr(result))

    testbase.assert_equal(len(sink.lines), 2)
    for line in sink.lines:
        record = json.loads(line)
        testbase.assert_equal(record["command"][-1], "***")
    for line in sink.lines + collector.lines + recorder.seen:
        testbase.assert_false(_SECRET_VALUE in line)
    return


def test_secret_arg_is_masked_in_missing_executable_message():
    """
        The exit-code-127 message for a missing executable does not
        show a :class:`SecretArg` value.
    """
    secret_path = "/no/such/" + _SECRET_VALUE
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig())
    for stream_output in (False, True):
        result = runner.run([SecretArg(secret_path)], stream_output=stream_output)
        testbase.assert_equal(result.exit_code, 127)
        testbase.assert_false(_SECRET_VALUE in result.stderr)
        testbase.assert_false(_SECRET_VALUE in repr(result))
    return


def test_elevated_run_with_env_reaches_the_command_through_real_sudo():
    """
        D69: with a real sudo (sudo-rs on Ubuntu 25.10+, classic sudo
        elsewhere) the variables given in ``env`` reach the elevated command.
        Runs where sudo needs no password (the GitHub runners).
    """
    sudo_path = shutil.which("sudo")
    if os.name != "posix" or sudo_path is None:
        raise SkipError("The real sudo check needs a POSIX host with sudo.")
    if subprocess.run([sudo_path, "-n", "true"], capture_output=True).returncode != 0:
        raise SkipError("The real sudo check needs sudo without a password.")
    runner = UbuntuLocalCommandRunner(UbuntuLocalRunnerConfig(sudo_path=sudo_path))
    program = "import os; print(os.geteuid()); print(os.environ.get('CCAI_D69'))"
    result = runner.run([sys.executable, "-c", program], elevated=True, env={"CCAI_D69": "kept"})
    testbase.assert_equal(result.exit_code, 0, repr(result))
    testbase.assert_equal(result.stdout.split(), ["0", "kept"], repr(result))
    return

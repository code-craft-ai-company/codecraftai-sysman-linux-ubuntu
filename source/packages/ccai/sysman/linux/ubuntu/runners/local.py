"""
    Local command runner for Ubuntu.

    :class:`UbuntuLocalCommandRunner` implements
    :class:`ccai.interfaces.icommandrunner.ICommandRunner` using
    Python's :mod:`subprocess` module.  Elevation is provided by
    prepending ``sudo -n`` (and ``--preserve-env=<names>`` when an explicit env is supplied)
    to the argv vector before dispatch, matching the Ubuntu sysman
    contract.

    The runner supports the standard aspect-composition hooks
    (``add_aspect`` / ``remove_aspect``) and tracks per-instance
    reliability metrics for parity with
    :class:`UbuntuSshCommandRunner`.

    It declares every foundations runner capability
    (:class:`ccai.interfaces.icommandrunner.RunnerCapabilities`):

    - ``private_stdin``: ``stdin`` goes to the child's standard input
      through a pipe and is never put in argv, a record, an aspect
      context or an error message.
    - ``binary_stdin``: ``stdin`` may be ``bytes``; ``capture_bytes=True``
      fills :attr:`UbuntuRunResult.stdout_bytes`.
    - ``streaming_output``: ``stream_output=True`` delivers output
      chunks to ``on_output`` / ``on_error`` as they arrive, using
      reader threads (the same code on Linux, macOS and Windows).
    - ``secret_args``: every record and error message the runner or
      its aspects produce shows argv through
      :func:`ccai.interfaces.icommandrunner.redact_argv`.
"""

import codecs
import errno
import io
import locale
import os
import subprocess
import threading
import time

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional, Union

from ccai.interfaces.icommandrunner import (
    DEFAULT_REDACTION_PLACEHOLDER,
    RunnerCapabilities,
    SecretArg,
)

from ccai.sysman.linux.ubuntu.runners.models import (
    UbuntuExecutionContext,
    UbuntuRunResult,
    UbuntuSshReliabilityMetrics,
)


if TYPE_CHECKING:
    from ccai.sysman.linux.ubuntu.runners.aspects.base import IUbuntuExecutionAspect


__all__ = [
    "UbuntuLocalCommandRunner",
    "UbuntuLocalRunnerConfig",
]


#: The capabilities :class:`UbuntuLocalCommandRunner` declares.
_LOCAL_RUNNER_CAPABILITIES = RunnerCapabilities(
    private_stdin=True,
    binary_stdin=True,
    streaming_output=True,
    secret_args=True,
)

#: Largest chunk a streaming reader thread takes from a pipe at once.
_STREAM_CHUNK_SIZE = 65536

#: Seconds to wait for the pipe threads after a timed-out child has
#: been killed.  A grandchild that inherited the pipes can keep them
#: open after the child is gone; the threads are daemons, so a run
#: never hangs on one.
_STREAM_JOIN_GRACE_SECONDS = 5.0

_TIMEOUT_STDERR = "Command timed out"


@dataclass
class UbuntuLocalRunnerConfig:
    """
        Configuration for :class:`UbuntuLocalCommandRunner`.

        :param dry_run: When True, no subprocess is spawned and a
                        synthetic success result is returned.
        :param sudo_path: Path to the sudo binary used for elevation.
        :param merge_env_with_process: When True (the default), an
                                       explicit ``env`` is merged with
                                       :data:`os.environ`.  When False,
                                       ``env`` replaces the process
                                       env entirely (the standard
                                       :func:`subprocess.run` semantic).
    """

    dry_run: bool = False
    sudo_path: str = "/usr/bin/sudo"
    merge_env_with_process: bool = True


class UbuntuLocalCommandRunner:
    """
        ``ICommandRunner`` implementation that runs commands locally
        via :func:`subprocess.run` (or :class:`subprocess.Popen` with
        reader threads when ``stream_output=True``).

        :attr:`capabilities` declares ``private_stdin``,
        ``binary_stdin``, ``streaming_output`` and ``secret_args``.
    """

    capabilities: RunnerCapabilities = _LOCAL_RUNNER_CAPABILITIES

    def __init__(
        self,
        config: Optional[UbuntuLocalRunnerConfig] = None,
    ) -> None:
        """
            :param config: Runner configuration.  Defaults are used
                           when ``None`` is supplied.
        """
        if config is None:
            config = UbuntuLocalRunnerConfig()

        self._config: UbuntuLocalRunnerConfig = config
        self._aspects: list["IUbuntuExecutionAspect"] = []
        self._metrics: UbuntuSshReliabilityMetrics = UbuntuSshReliabilityMetrics()
        return

    @property
    def config(self) -> UbuntuLocalRunnerConfig:
        """
            The active :class:`UbuntuLocalRunnerConfig`.
        """
        return self._config

    @property
    def aspects(self) -> list["IUbuntuExecutionAspect"]:
        """
            Snapshot of registered aspects in registration order.
        """
        rtnval = list(self._aspects)
        return rtnval

    def add_aspect(self, aspect: "IUbuntuExecutionAspect") -> None:
        """
            Register an aspect to participate in subsequent executions.
        """
        self._aspects.append(aspect)
        return

    def remove_aspect(self, aspect: "IUbuntuExecutionAspect") -> None:
        """
            Unregister a previously registered aspect.  Silent when
            the aspect was not registered.
        """
        if aspect in self._aspects:
            self._aspects.remove(aspect)
        return

    def get_metrics(self) -> Optional[UbuntuSshReliabilityMetrics]:
        """
            Return the accumulated execution metrics for this runner.
        """
        return self._metrics

    def reset_metrics(self) -> None:
        """
            Reset all execution counters.
        """
        self._metrics = UbuntuSshReliabilityMetrics()
        return

    def run(
        self,
        args: list[str],
        *,
        elevated: bool = False,
        cwd: Optional[str] = None,
        env: Optional[dict[str, str]] = None,
        stdin: Optional[Union[str, bytes]] = None,
        timeout: Optional[float] = None,
        on_output: Optional[Callable[[str], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        capture_output: bool = True,
        capture_bytes: bool = False,
        stream_output: bool = False,
    ) -> UbuntuRunResult:
        """
            Execute a single command locally.

            :param args: Argument vector for the command.
            :param elevated: When True, prepend ``sudo -n`` to the argv
                             (and ``--preserve-env=<names>`` when ``env`` is supplied).
            :param cwd: Working directory for the command.
            :param env: Environment overrides.  Behaviour controlled by
                        :attr:`UbuntuLocalRunnerConfig.merge_env_with_process`.
            :param stdin: Optional stdin payload, ``str`` or ``bytes``.
                          It is written to the child's standard input
                          through a pipe and never appears in argv, a
                          record or an error message.  ``bytes`` are
                          sent unchanged; ``str`` is encoded the way
                          :func:`subprocess.run` encodes text input.
            :param timeout: Timeout in seconds; ``None`` means no
                            timeout.
            :param on_output: Callback invoked with the captured stdout
                              (once, after completion, unless
                              ``stream_output`` is True).
            :param on_error: Callback invoked with the captured stderr
                             (once, after completion, unless
                             ``stream_output`` is True).
            :param capture_output: When False, stdout/stderr are
                                   inherited from the parent process and
                                   the callbacks receive nothing.
            :param capture_bytes: When True (and ``capture_output`` is
                                  True), :attr:`UbuntuRunResult.stdout_bytes`
                                  holds the raw standard output.
                                  ``stdout`` still holds the text, in
                                  the locale encoding with universal
                                  newlines; undecodable bytes become
                                  U+FFFD instead of raising.
            :param stream_output: When True (and ``capture_output`` is
                                  True), ``on_output`` / ``on_error``
                                  receive text chunks as they arrive
                                  and are not called again at the end.
                                  The result still holds the complete
                                  output, and the timeout still stops
                                  the command.

            :returns: A :class:`UbuntuRunResult`.
        """
        context = UbuntuExecutionContext(
            args=list(args),
            elevated=elevated,
            cwd=cwd,
            env=env,
            timeout=timeout,
            transport="local",
            dry_run=self._config.dry_run,
        )

        self._apply_before_aspects(context=context)

        if context.dry_run is True:
            dry_stdout_bytes: Optional[bytes] = None
            if capture_bytes is True and capture_output is True:
                dry_stdout_bytes = b""
            dry_result = UbuntuRunResult(
                exit_code=0,
                stdout="",
                stderr="",
                command=list(context.args),
                dry_run=True,
                transport="local",
                stdout_bytes=dry_stdout_bytes,
            )
            final_dry = self._apply_after_aspects(context=context, result=dry_result)
            return final_dry

        invocation_args = list(context.args)
        if context.elevated is True:
            sudo_prefix = [self._config.sudo_path, "-n"]
            if context.env is not None and len(context.env) > 0:
                # sudo resets the environment; --preserve-env=<names> keeps the
                # caller's variables.  sudo-rs (Ubuntu's sudo since 25.10)
                # ignores -E, so -E is not used (D69).
                sudo_prefix.append("--preserve-env={}".format(",".join(context.env.keys())))
            invocation_args = sudo_prefix + invocation_args

        invocation_env = self._compose_env(env=context.env)

        start_monotonic = time.monotonic()
        if stream_output is True and capture_output is True:
            invocation_result = self._invoke_streaming(
                args=invocation_args,
                cwd=context.cwd,
                env=invocation_env,
                timeout=context.timeout,
                on_output=on_output,
                on_error=on_error,
                stdin=stdin,
                capture_bytes=capture_bytes,
            )
        else:
            invocation_result = self._invoke_subprocess(
                args=invocation_args,
                cwd=context.cwd,
                env=invocation_env,
                timeout=context.timeout,
                capture_output=capture_output,
                on_output=on_output,
                on_error=on_error,
                stdin=stdin,
                capture_bytes=capture_bytes,
            )
        end_monotonic = time.monotonic()

        invocation_result.duration_ms = (end_monotonic - start_monotonic) * 1000.0
        self._update_metrics(result=invocation_result)
        final_result = self._apply_after_aspects(
            context=context,
            result=invocation_result,
        )
        return final_result

    def _compose_env(
        self,
        *,
        env: Optional[dict[str, str]],
    ) -> Optional[dict[str, str]]:
        """
            Compose the environment dict that will be handed to
            :func:`subprocess.run`.

            :param env: Caller-supplied env overrides.

            :returns: ``None`` when ``env`` is ``None`` (subprocess
                      inherits the parent env), or a dict assembled per
                      the runner's merge policy.
        """
        if env is None:
            return None

        if self._config.merge_env_with_process is True:
            merged_env = dict(os.environ)
            merged_env.update(env)
            return merged_env

        replacement_env = dict(env)
        return replacement_env

    def _update_metrics(self, *, result: UbuntuRunResult) -> None:
        """
            Update the cumulative metrics based on a single subprocess
            invocation outcome.
        """
        if result.exit_code == 0 and result.timed_out is False:
            self._metrics.success_count = self._metrics.success_count + 1
        else:
            self._metrics.failure_count = self._metrics.failure_count + 1

        if result.timed_out is True:
            self._metrics.timeout_count = self._metrics.timeout_count + 1

        if len(result.stderr) > 0 and result.exit_code != 0:
            self._metrics.last_error = result.stderr

        if result.duration_ms is not None:
            self._metrics.total_duration_ms = (
                self._metrics.total_duration_ms + result.duration_ms
            )
            if self._metrics.min_duration_ms is None:
                self._metrics.min_duration_ms = result.duration_ms
            elif result.duration_ms < self._metrics.min_duration_ms:
                self._metrics.min_duration_ms = result.duration_ms
            if self._metrics.max_duration_ms is None:
                self._metrics.max_duration_ms = result.duration_ms
            elif result.duration_ms > self._metrics.max_duration_ms:
                self._metrics.max_duration_ms = result.duration_ms
            total_count = self._metrics.success_count + self._metrics.failure_count
            if total_count > 0:
                self._metrics.avg_duration_ms = (
                    self._metrics.total_duration_ms / total_count
                )
        return

    def _apply_before_aspects(
        self,
        *,
        context: UbuntuExecutionContext,
    ) -> None:
        """
            Invoke ``before_execute`` on every enabled aspect in
            registration order.
        """
        for aspect in self._aspects:
            if aspect.enabled is True:
                aspect.before_execute(context)
        return

    def _apply_after_aspects(
        self,
        *,
        context: UbuntuExecutionContext,
        result: UbuntuRunResult,
    ) -> UbuntuRunResult:
        """
            Invoke ``after_execute`` on every enabled aspect in
            reverse registration order, threading the result through
            each.
        """
        current = result
        for aspect in reversed(self._aspects):
            if aspect.enabled is True:
                current = aspect.after_execute(context, current)
        return current

    def _invoke_subprocess(
        self,
        *,
        args: list[str],
        cwd: Optional[str],
        env: Optional[dict[str, str]],
        timeout: Optional[float],
        capture_output: bool,
        on_output: Optional[Callable[[str], None]],
        on_error: Optional[Callable[[str], None]],
        stdin: Optional[Union[str, bytes]],
        capture_bytes: bool = False,
    ) -> UbuntuRunResult:
        """
            Invoke :func:`subprocess.run` and map the outcome to a
            :class:`UbuntuRunResult`.

            With ``str`` (or no) stdin and ``capture_bytes`` False the
            call is the text-mode call this runner has always made.
            With ``bytes`` stdin or ``capture_bytes`` True the pipes
            are binary and the output is decoded here (see
            :func:`_decode_output`).
        """
        binary_mode = isinstance(stdin, (bytes, bytearray)) or capture_bytes is True

        run_input: Optional[Union[str, bytes]] = stdin
        if binary_mode is True:
            run_input = _encode_stdin(stdin=stdin)

        try:
            proc = subprocess.run(
                args,
                cwd=cwd,
                env=env,
                timeout=timeout,
                capture_output=capture_output,
                text=not binary_mode,
                input=run_input,
            )
        except subprocess.TimeoutExpired as te:
            partial_stdout: str = ""
            partial_stderr: str = _TIMEOUT_STDERR
            if te.stdout is not None:
                if isinstance(te.stdout, bytes):
                    partial_stdout = te.stdout.decode(errors="replace")
                else:
                    partial_stdout = te.stdout
            if te.stderr is not None:
                if isinstance(te.stderr, bytes):
                    partial_stderr = te.stderr.decode(errors="replace")
                else:
                    partial_stderr = te.stderr

            partial_stdout_bytes: Optional[bytes] = None
            if capture_bytes is True and capture_output is True:
                partial_stdout_bytes = b""
                if isinstance(te.stdout, bytes):
                    partial_stdout_bytes = te.stdout

            timeout_result = UbuntuRunResult(
                exit_code=-1,
                stdout=partial_stdout,
                stderr=partial_stderr,
                command=list(args),
                timed_out=True,
                transport="local",
                stdout_bytes=partial_stdout_bytes,
            )
            return timeout_result
        except FileNotFoundError as fnf:
            missing_result = self._missing_executable_result(args=args, error=fnf)
            return missing_result

        stdout_text = ""
        stderr_text = ""
        stdout_raw: Optional[bytes] = None
        if binary_mode is True:
            if proc.stdout is not None:
                stdout_raw = proc.stdout
                stdout_text = _decode_output(data=proc.stdout)
            if proc.stderr is not None:
                stderr_text = _decode_output(data=proc.stderr)
        else:
            if proc.stdout is not None:
                stdout_text = proc.stdout
            if proc.stderr is not None:
                stderr_text = proc.stderr

        if on_output is not None and len(stdout_text) > 0:
            on_output(stdout_text)
        if on_error is not None and len(stderr_text) > 0:
            on_error(stderr_text)

        result_stdout_bytes: Optional[bytes] = None
        if capture_bytes is True and capture_output is True:
            result_stdout_bytes = b""
            if stdout_raw is not None:
                result_stdout_bytes = stdout_raw

        subprocess_result = UbuntuRunResult(
            exit_code=proc.returncode,
            stdout=stdout_text,
            stderr=stderr_text,
            command=list(args),
            transport="local",
            stdout_bytes=result_stdout_bytes,
        )
        return subprocess_result

    def _invoke_streaming(
        self,
        *,
        args: list[str],
        cwd: Optional[str],
        env: Optional[dict[str, str]],
        timeout: Optional[float],
        on_output: Optional[Callable[[str], None]],
        on_error: Optional[Callable[[str], None]],
        stdin: Optional[Union[str, bytes]],
        capture_bytes: bool,
    ) -> UbuntuRunResult:
        """
            Run the command with :class:`subprocess.Popen` and one
            thread per pipe, so ``on_output`` / ``on_error`` receive
            text chunks while the command runs.

            The child is killed when ``timeout`` passes (counted from
            the start, including the time spent draining the pipes),
            and the pipe threads are then joined.  An exception raised
            by a callback stops further calls to that callback (the
            pipe keeps being drained so the child cannot block) and is
            raised again, unchanged, once the command has finished.
        """
        stdin_payload: Optional[bytes] = None
        if stdin is not None:
            stdin_payload = _encode_stdin(stdin=stdin)

        stdin_mode: Optional[int] = None
        if stdin_payload is not None:
            stdin_mode = subprocess.PIPE

        try:
            proc = subprocess.Popen(
                args,
                cwd=cwd,
                env=env,
                stdin=stdin_mode,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except FileNotFoundError as fnf:
            missing_result = self._missing_executable_result(args=args, error=fnf)
            return missing_result

        deadline: Optional[float] = None
        if timeout is not None:
            deadline = time.monotonic() + timeout

        stdout_chunks: list[bytes] = []
        stderr_chunks: list[bytes] = []
        raised: list[BaseException] = []

        threads: list[threading.Thread] = []
        threads.append(threading.Thread(
            target=_pump_pipe,
            kwargs={"pipe": proc.stdout, "chunks": stdout_chunks, "callback": on_output, "raised": raised},
            name="ubuntu-local-runner-stdout",
            daemon=True,
        ))
        threads.append(threading.Thread(
            target=_pump_pipe,
            kwargs={"pipe": proc.stderr, "chunks": stderr_chunks, "callback": on_error, "raised": raised},
            name="ubuntu-local-runner-stderr",
            daemon=True,
        ))
        if stdin_payload is not None:
            threads.append(threading.Thread(
                target=_feed_stdin,
                kwargs={"pipe": proc.stdin, "payload": stdin_payload},
                name="ubuntu-local-runner-stdin",
                daemon=True,
            ))
        for nxt_thread in threads:
            nxt_thread.start()

        timed_out = False
        try:
            proc.wait(timeout=_remaining(deadline=deadline))
        except subprocess.TimeoutExpired:
            timed_out = True

        if timed_out is False:
            # The child has exited; the pipes reach EOF unless a
            # grandchild still holds them, which counts against the
            # same timeout.
            for nxt_thread in threads:
                nxt_thread.join(timeout=_remaining(deadline=deadline))
                if nxt_thread.is_alive():
                    timed_out = True
                    break

        if timed_out is True:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            for nxt_thread in threads:
                nxt_thread.join(timeout=_STREAM_JOIN_GRACE_SECONDS)

        if len(raised) > 0:
            raise raised[0]

        stdout_raw = b"".join(stdout_chunks)
        stderr_raw = b"".join(stderr_chunks)
        stdout_text = _decode_output(data=stdout_raw)
        stderr_text = _decode_output(data=stderr_raw)

        result_stdout_bytes: Optional[bytes] = None
        if capture_bytes is True:
            result_stdout_bytes = stdout_raw

        if timed_out is True:
            if len(stderr_text) == 0:
                stderr_text = _TIMEOUT_STDERR
            timeout_result = UbuntuRunResult(
                exit_code=-1,
                stdout=stdout_text,
                stderr=stderr_text,
                command=list(args),
                timed_out=True,
                transport="local",
                stdout_bytes=result_stdout_bytes,
            )
            return timeout_result

        streaming_result = UbuntuRunResult(
            exit_code=proc.returncode,
            stdout=stdout_text,
            stderr=stderr_text,
            command=list(args),
            transport="local",
            stdout_bytes=result_stdout_bytes,
        )
        return streaming_result

    def _missing_executable_result(
        self,
        *,
        args: list[str],
        error: FileNotFoundError,
    ) -> UbuntuRunResult:
        """
            Map a :class:`FileNotFoundError` from process creation to
            the exit-code-127 result this runner has always returned.
            The value of any :class:`SecretArg` in ``args`` is masked
            in the message.
        """
        message = _mask_secret_values(text=str(error), args=args)
        missing_result = UbuntuRunResult(
            exit_code=127,
            stdout="",
            stderr=message,
            command=list(args),
            transport="local",
        )
        return missing_result


def _text_encoding() -> str:
    """
        The encoding :func:`subprocess.run` uses for ``text=True``
        pipes: UTF-8 in Python's UTF-8 mode, the locale encoding
        otherwise.
    """
    rtnval = locale.getpreferredencoding(False)
    return rtnval


def _encode_stdin(*, stdin: Optional[Union[str, bytes]]) -> Optional[bytes]:
    """
        Turn a stdin payload into the bytes written to the child:
        ``bytes`` unchanged, ``str`` encoded the way text-mode
        :func:`subprocess.run` encodes it.
    """
    if stdin is None:
        return None

    if isinstance(stdin, (bytes, bytearray)):
        rtnval = bytes(stdin)
    else:
        rtnval = stdin.encode(_text_encoding())
    return rtnval


def _decode_output(*, data: bytes) -> str:
    """
        Decode captured output the way text-mode :func:`subprocess.run`
        does (the same encoding, ``\\r\\n`` and ``\\r`` turned into
        ``\\n``), except that undecodable bytes become U+FFFD: the
        binary paths exist for output that may not be text.
    """
    text = data.decode(_text_encoding(), errors="replace")
    rtnval = text.replace("\r\n", "\n").replace("\r", "\n")
    return rtnval


def _remaining(*, deadline: Optional[float]) -> Optional[float]:
    """
        Seconds left until ``deadline`` (never negative), or ``None``
        when there is no deadline.
    """
    if deadline is None:
        return None

    rtnval = max(0.0, deadline - time.monotonic())
    return rtnval


def _pump_pipe(
    *,
    pipe: Any,
    chunks: list[bytes],
    callback: Optional[Callable[[str], None]],
    raised: list[BaseException],
) -> None:
    """
        Reader-thread body: read ``pipe`` until EOF, keep every chunk,
        and hand each decoded chunk to ``callback``.

        Decoding uses the same incremental newline decoder as a text
        pipe, so a multi-byte character or a ``\\r\\n`` split across
        two reads is delivered once, whole.  When ``callback`` raises,
        the exception is put in ``raised`` for the calling thread to
        raise again, and the pipe is still drained.
    """
    decoder = io.IncrementalNewlineDecoder(
        codecs.getincrementaldecoder(_text_encoding())(errors="replace"),
        translate=True,
    )
    active_callback = callback

    try:
        while True:
            chunk = pipe.read1(_STREAM_CHUNK_SIZE)
            if len(chunk) == 0:
                break
            chunks.append(chunk)
            if active_callback is not None:
                text = decoder.decode(chunk)
                if len(text) > 0:
                    try:
                        active_callback(text)
                    except BaseException as cb_err:
                        # Carried to the calling thread and raised there
                        # unchanged; never handled here.
                        raised.append(cb_err)
                        active_callback = None

        if active_callback is not None:
            tail = decoder.decode(b"", final=True)
            if len(tail) > 0:
                try:
                    active_callback(tail)
                except BaseException as cb_err:
                    raised.append(cb_err)
    finally:
        pipe.close()

    return


def _feed_stdin(*, pipe: Any, payload: bytes) -> None:
    """
        Writer-thread body: write ``payload`` to the child's stdin and
        close it.  A child that exits without reading all of its input
        is not an error, which is also how :meth:`subprocess.Popen.communicate`
        treats it (``BrokenPipeError``, or ``EINVAL`` on Windows).
    """
    try:
        pipe.write(payload)
    except BrokenPipeError:
        pass
    except OSError as os_err:
        if os_err.errno != errno.EINVAL:
            raise

    try:
        pipe.close()
    except BrokenPipeError:
        pass
    except OSError as os_err:
        if os_err.errno != errno.EINVAL:
            raise

    return


def _mask_secret_values(*, text: str, args: list[str]) -> str:
    """
        Replace the value of every :class:`SecretArg` in ``args`` that
        occurs in ``text`` with the redaction placeholder.  Used for
        messages built by the operating system (which quote the
        executable path) rather than from a redacted argv.
    """
    rtnval = text
    for arg in args:
        if isinstance(arg, SecretArg) and len(arg) > 0:
            rtnval = rtnval.replace(arg, DEFAULT_REDACTION_PLACEHOLDER)
    return rtnval

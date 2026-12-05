"""
    Shared guards for the Ubuntu feature managers that rewrite
    configuration files through the injected :class:`ICommandRunner`.

    Two families of helpers live here so that every manager applies the
    same rule:

    * Read classification.  A verb that reads a file with ``cat``,
      edits the text and writes the whole file back with ``tee`` must
      know *why* a read failed.  Only "the file does not exist" may be
      treated as an empty starting point; any other failure (permission
      denied, I/O error, a timed-out or broken transport) leaves the
      current content unknown, and writing a freshly rendered file over
      it would destroy whatever the file holds.
      :func:`read_failure_means_missing` makes that distinction.

    * Value validation.  Caller-supplied strings (host names, zone
      names, share names, paths, option tokens) are interpolated into
      line-oriented daemon configuration and into file names.  A value
      carrying a line break adds directives of its own; an identifier
      carrying a path separator moves the write outside the managed
      directory.  The ``find_*`` helpers return an error message for
      such a value (``None`` when it is acceptable) so each manager can
      report it through its own result type before rendering.
"""

import re

from typing import Optional


__all__ = [
    "find_config_token_problem",
    "find_config_value_problem",
    "find_path_component_problem",
    "read_failure_means_missing",
    "read_for_write",
    "READ_FAILED_MESSAGE",
]


# Message placed on the ``FAILED`` result of a write verb whose read of
# the current file content failed.
READ_FAILED_MESSAGE = (
    "could not read the current file content; nothing was written"
)


# C0 control characters (including CR, LF and TAB), DEL and the Unicode
# line / paragraph separators.  None of them belongs in a single-line
# configuration value.
_CONTROL_CHARACTER_PATTERN = re.compile(r"[\x00-\x1f\x7f\u0085\u2028\u2029]")

# Identifiers that become a file name: letters, digits and ``._-`` with
# a leading letter, digit or underscore (so neither ``.``, ``..`` nor an
# option-looking ``-name`` is accepted).
_PATH_COMPONENT_PATTERN = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*\Z")


def read_failure_means_missing(*, run_result) -> bool:
    """
        Decide whether a failed ``cat`` means the file does not exist.

        ``cat`` reports a missing file as ``No such file or
        directory``.  A failure with any other diagnostic (permission
        denied, I/O error) or a timed-out / broken transport leaves the
        content unknown, and the caller must not treat it as an empty
        file.  A failure with no diagnostic at all is taken as
        "missing": that is what a runner that captures no stderr
        reports, and ``cat`` itself never fails silently.

        :param run_result: The ``RunResult`` of the failed read.

        :returns: True when the file can be treated as missing.
    """
    if getattr(run_result, "timed_out", False):
        rtnval = False
        return rtnval
    if run_result.exit_code is None:
        rtnval = False
        return rtnval

    stderr_text = (run_result.stderr or "").strip().lower()
    if len(stderr_text) == 0:
        rtnval = True
        return rtnval

    rtnval = "no such file" in stderr_text
    return rtnval


def read_for_write(*, runner, path: str, elevated: bool) -> tuple:
    """
        Read, with ``cat``, a file that a write verb is about to
        rewrite in full.  The read feeds the write, so it runs with the
        write's elevation (a root-only file is otherwise unreadable to
        a non-root operator); read verbs never elevate and do not use
        this helper.

        :param runner: The manager's ``ICommandRunner``.
        :param path: The absolute path to read.
        :param elevated: The elevation of the write the read feeds
                         (the manager's ``config.elevated``).

        :returns: ``(content, failure)``.  ``content`` is the file
                  text, or ``None`` when the file does not exist.
                  ``failure`` is the failed ``RunResult`` when the
                  current content could not be determined (the caller
                  must then write nothing), else ``None``.
    """
    command = ["cat", path]
    run_result = runner.run(list(command), elevated=elevated)
    if run_result.exit_code == 0:
        rtnval = (run_result.stdout, None)
        return rtnval
    if read_failure_means_missing(run_result=run_result):
        rtnval = (None, None)
        return rtnval
    rtnval = (None, run_result)
    return rtnval


def find_config_value_problem(
    *,
    field: str,
    value: Optional[str],
    forbidden: str = "",
) -> Optional[str]:
    """
        Check a free-form value that is written on one line of a
        configuration file (a comment, a path, a description).

        :param field: Name of the field, used in the error message.
        :param value: The value to check.  ``None`` is accepted (the
                      caller decides whether the field is required).
        :param forbidden: Additional characters the target syntax does
                          not allow in this value (for example ``'"'``
                          for a value rendered inside double quotes).

        :returns: ``None`` when the value is acceptable; otherwise an
                  error message naming the field.
    """
    if value is None:
        rtnval: Optional[str] = None
        return rtnval

    if not isinstance(value, str):
        rtnval = "{} must be a string".format(field)
        return rtnval

    if _CONTROL_CHARACTER_PATTERN.search(value) is not None:
        rtnval = (
            "{} must not contain line breaks or control characters"
            .format(field)
        )
        return rtnval

    for character in forbidden:
        if character in value:
            rtnval = "{} must not contain {!r}".format(field, character)
            return rtnval

    rtnval = None
    return rtnval


def find_config_token_problem(
    *,
    field: str,
    value: Optional[str],
    forbidden: str = "",
) -> Optional[str]:
    """
        Check a value that must be a single token of a configuration
        line (a host name, a zone name, an option list): the rules of
        :func:`find_config_value_problem` plus no whitespace.

        :param field: Name of the field, used in the error message.
        :param value: The value to check.  ``None`` is accepted.
        :param forbidden: Additional characters the target syntax does
                          not allow in this token.

        :returns: ``None`` when the value is acceptable; otherwise an
                  error message naming the field.
    """
    problem = find_config_value_problem(
        field=field, value=value, forbidden=forbidden,
    )
    if problem is not None:
        rtnval: Optional[str] = problem
        return rtnval

    if value is not None:
        for character in value:
            if character.isspace():
                rtnval = "{} must not contain whitespace".format(field)
                return rtnval

    rtnval = None
    return rtnval


def find_path_component_problem(
    *,
    field: str,
    value: Optional[str],
) -> Optional[str]:
    """
        Check an identifier that is used as (part of) a file name under
        a managed directory.  Only letters, digits, ``.``, ``_`` and
        ``-`` are accepted, and the first character must not be ``.``
        or ``-``; path separators and ``..`` are therefore impossible.

        :param field: Name of the field, used in the error message.
        :param value: The identifier to check.  ``None`` is accepted.

        :returns: ``None`` when the identifier is acceptable; otherwise
                  an error message naming the field.
    """
    if value is None:
        rtnval: Optional[str] = None
        return rtnval

    if not isinstance(value, str):
        rtnval = "{} must be a string".format(field)
        return rtnval

    if _PATH_COMPONENT_PATTERN.match(value) is None:
        rtnval = (
            "{} may contain only letters, digits, '.', '_' and '-' "
            "and must not start with '.' or '-'".format(field)
        )
        return rtnval

    rtnval = None
    return rtnval

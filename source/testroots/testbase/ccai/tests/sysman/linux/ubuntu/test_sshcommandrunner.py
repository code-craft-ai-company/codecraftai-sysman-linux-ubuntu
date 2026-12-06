"""
    Tests for :class:`UbuntuSshCommandRunner`.

    The SSH runner is a skeleton whose dispatch raises
    :class:`NotImplementedError`, so it declares no foundations runner
    capability.
"""

from ccai import testbase

from ccai.interfaces.icommandrunner import runner_capabilities

from ccai.sysman.linux.ubuntu.runners.ssh import (
    UbuntuSshCommandRunner,
    UbuntuSshRunnerConfig,
)


def test_skeleton_declares_no_capabilities():
    """
        Every capability flag of the skeleton SSH runner is False.
    """
    runner = UbuntuSshCommandRunner(UbuntuSshRunnerConfig(host="example.invalid"))
    declared = runner_capabilities(runner)
    testbase.assert_false(declared.private_stdin)
    testbase.assert_false(declared.binary_stdin)
    testbase.assert_false(declared.streaming_output)
    testbase.assert_false(declared.secret_args)
    return

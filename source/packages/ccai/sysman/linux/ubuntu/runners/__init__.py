"""
    Command runner implementations for the Ubuntu sysman package.

    Public surface:

    - :class:`UbuntuLocalCommandRunner` -- subprocess-backed local
      runner that satisfies
      :class:`ccai.interfaces.icommandrunner.ICommandRunner`.
    - :class:`UbuntuSshCommandRunner` -- SSH runner with the public
      surface of the local runner, backed by codecraftai-interop's
      ``SshAgent`` (either interop SSH backend).
    - :class:`UbuntuRunResult` -- the runner result dataclass.
    - The aspect classes for retry, timeout, and persistence.
"""

from ccai.sysman.linux.ubuntu.runners.aspects import (
    IUbuntuExecutionAspect,
    UbuntuPersistenceAspect,
    UbuntuPersistenceAspectConfig,
    UbuntuRetryAspect,
    UbuntuRetryAspectConfig,
    UbuntuRetryDecision,
    UbuntuTimeoutAspect,
    UbuntuTimeoutAspectConfig,
)
from ccai.sysman.linux.ubuntu.runners.local import (
    UbuntuLocalCommandRunner,
    UbuntuLocalRunnerConfig,
)
from ccai.sysman.linux.ubuntu.runners.models import (
    RunResult,
    UbuntuExecutionContext,
    UbuntuRunRecord,
    UbuntuRunResult,
    UbuntuSshErrorType,
    UbuntuSshReliabilityMetrics,
)
from ccai.sysman.linux.ubuntu.runners.ssh import (
    UbuntuSshCommandRunner,
    UbuntuSshRunnerConfig,
)


__all__ = [
    "IUbuntuExecutionAspect",
    "RunResult",
    "UbuntuExecutionContext",
    "UbuntuLocalCommandRunner",
    "UbuntuLocalRunnerConfig",
    "UbuntuPersistenceAspect",
    "UbuntuPersistenceAspectConfig",
    "UbuntuRetryAspect",
    "UbuntuRetryAspectConfig",
    "UbuntuRetryDecision",
    "UbuntuRunRecord",
    "UbuntuRunResult",
    "UbuntuSshCommandRunner",
    "UbuntuSshErrorType",
    "UbuntuSshReliabilityMetrics",
    "UbuntuSshRunnerConfig",
    "UbuntuTimeoutAspect",
    "UbuntuTimeoutAspectConfig",
]

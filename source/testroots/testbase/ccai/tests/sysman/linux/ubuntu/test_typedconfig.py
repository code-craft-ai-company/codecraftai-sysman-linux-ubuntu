"""
    Tests for :func:`ccai.sysman.linux.ubuntu.typedconfig.resolve_typed_config`,
    the rule every Ubuntu manager uses to turn the config it was handed
    into its own config type.
"""

from dataclasses import dataclass

from ccai import testbase

from ccai.sysman.common.featurebase import FeatureConfig

from ccai.sysman.linux.ubuntu.typedconfig import resolve_typed_config


@dataclass
class _SampleConfig(FeatureConfig):
    """
        A manager config with one field of its own.
    """

    target_dir: str = "/etc/sample.d"


def test_resolve_typed_config_defaults_upgrades_and_keeps():
    """
        ``None`` gives the typed default, a base config is upgraded
        with its ``dry_run`` / ``elevated`` values, and a typed config
        is returned as it is.
    """
    from_none = resolve_typed_config(
        config=None, config_class=_SampleConfig,
    )
    testbase.assert_true(isinstance(from_none, _SampleConfig))
    testbase.assert_equal(from_none.target_dir, "/etc/sample.d")
    testbase.assert_equal(from_none.elevated, False)

    upgraded = resolve_typed_config(
        config=FeatureConfig(dry_run=True, elevated=True),
        config_class=_SampleConfig,
    )
    testbase.assert_true(isinstance(upgraded, _SampleConfig))
    testbase.assert_equal(upgraded.dry_run, True)
    testbase.assert_equal(upgraded.elevated, True)
    testbase.assert_equal(upgraded.target_dir, "/etc/sample.d")

    typed = _SampleConfig(target_dir="/srv/sample.d")
    kept = resolve_typed_config(config=typed, config_class=_SampleConfig)
    testbase.assert_true(kept is typed)
    return

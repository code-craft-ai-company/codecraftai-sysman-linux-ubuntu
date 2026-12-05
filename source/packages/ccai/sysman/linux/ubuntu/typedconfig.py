"""
    Resolution of the configuration object a feature manager works
    with.

    :class:`BaseFeatureManager` documents its ``config`` argument as
    optional and falls back to a plain :class:`FeatureConfig`.  The
    Ubuntu managers read fields that exist only on their own config
    dataclass (paths, tool names, option lists), so a manager built
    without a config, or with the shared base config a coordinator
    hands to every manager, would fail with ``AttributeError`` on the
    first verb.  :func:`resolve_typed_config` gives every manager the
    same rule for turning what it was handed into its own config type.
"""

import dataclasses

from typing import Optional

from ccai.sysman.common.featurebase import FeatureConfig


__all__ = [
    "resolve_typed_config",
]


def resolve_typed_config(
    *,
    config: Optional[FeatureConfig],
    config_class: type,
) -> FeatureConfig:
    """
        Return a ``config_class`` instance for a manager.

        * ``None`` yields ``config_class()`` (every field at its
          default).
        * An instance of ``config_class`` is returned as it is.
        * Any other :class:`FeatureConfig` is upgraded: the base
          fields it carries (``dry_run``, ``elevated``) are copied
          onto a new ``config_class`` whose own fields keep their
          defaults.

        :param config: The config the caller passed, or ``None``.
        :param config_class: The manager's own config dataclass, a
                             subclass of :class:`FeatureConfig` whose
                             fields all have defaults.

        :returns: The config the manager stores.
    """
    if config is None:
        rtnval = config_class()
        return rtnval

    if isinstance(config, config_class):
        rtnval = config
        return rtnval

    base_values: dict = {}
    for base_field in dataclasses.fields(FeatureConfig):
        if hasattr(config, base_field.name):
            base_values[base_field.name] = getattr(config, base_field.name)

    rtnval = config_class(**base_values)
    return rtnval

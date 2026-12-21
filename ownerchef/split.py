"""Compatibility alias for ownerchef.visual.split."""
import sys

from .visual import split as _implementation

sys.modules[__name__] = _implementation

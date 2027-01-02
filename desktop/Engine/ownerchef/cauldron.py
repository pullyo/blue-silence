"""Compatibility alias for ownerchef.visual.cauldron."""
import sys

from .visual import cauldron as _implementation

sys.modules[__name__] = _implementation

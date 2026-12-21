"""Compatibility alias for ownerchef.visual.ui."""
import sys

from .visual import ui as _implementation

sys.modules[__name__] = _implementation

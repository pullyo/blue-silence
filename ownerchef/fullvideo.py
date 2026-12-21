"""Compatibility alias for ownerchef.visual.fullvideo."""
import sys

from .visual import fullvideo as _implementation

sys.modules[__name__] = _implementation

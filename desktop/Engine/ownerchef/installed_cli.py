"""Console entry point for isolated package installations."""
from pathlib import Path
import sys


def main():
    """Use user-owned state rather than an install directory or current project."""
    sys.dont_write_bytecode = True
    from .__main__ import main as cli

    return cli(default_state=str(Path.home() / '.blue-silence-state'))

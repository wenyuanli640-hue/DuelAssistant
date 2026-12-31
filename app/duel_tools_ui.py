"""Compatibility import for ui/duel_tools_ui.py."""
import sys
from ui import duel_tools_ui as implementation
sys.modules[__name__] = implementation

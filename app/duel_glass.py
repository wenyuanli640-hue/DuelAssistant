"""Compatibility import for ui/duel_glass.py."""
import sys
from ui import duel_glass as implementation
sys.modules[__name__] = implementation

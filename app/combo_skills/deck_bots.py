"""Compatibility import for engine/deck_bots.py."""
import sys
from engine import deck_bots as implementation
sys.modules[__name__] = implementation

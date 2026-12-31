"""Compatibility import for ui/bot_library.py."""
import sys
from ui import bot_library as implementation
sys.modules[__name__] = implementation

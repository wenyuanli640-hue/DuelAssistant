"""Compatibility import for ai/side_advisor.py."""
import sys
from ai import side_advisor as implementation
sys.modules[__name__] = implementation

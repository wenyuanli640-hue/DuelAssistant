"""Compatibility import for ai/llm_advisor.py."""
import sys
from ai import llm_advisor as implementation
sys.modules[__name__] = implementation

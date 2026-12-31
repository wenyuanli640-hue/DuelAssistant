"""Legacy imports."""
from bot_profiles import policy
_module = policy("bot_chaos_mitsu")
def __getattr__(key):
    return getattr(_module,key)

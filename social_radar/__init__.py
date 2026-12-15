"""Social Lead Radar: a read-only collector that finds businesses on social platforms,
scores them with Qwen and writes a personal comment / DM draft for a human to send.

The package never posts, likes, follows, comments, sends or connects. Every browser
command passes through ``safety.guard_cdp_call`` (an allowlist); see README.md.
"""

__version__ = "0.1.0"

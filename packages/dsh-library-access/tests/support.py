"""Import lib/agent.py for tests that open no browser.

agent.py imports Playwright at module level for its browser ops. Where
Playwright is not installed (CI), a stand-in module takes its place; its
`Error` is a class of its own so a test still notices a handler that catches
more than Playwright errors.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

LIB = Path(__file__).resolve().parent.parent / "lib"
sys.path.insert(0, str(LIB))

try:
    import playwright.sync_api  # noqa: F401
except ImportError:
    stand_in = types.ModuleType("playwright.sync_api")
    stand_in.Error = type("Error", (Exception,), {})
    stand_in.sync_playwright = None
    sys.modules["playwright"] = types.ModuleType("playwright")
    sys.modules["playwright.sync_api"] = stand_in

import agent  # noqa: E402
import credentials  # noqa: E402

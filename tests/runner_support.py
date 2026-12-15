"""Skip tests whose test runner is missing, unless CI says it must be there.

With GUARDIAN_REQUIRE_RUNNERS=1, a missing pytest, Node, Vitest, Playwright,
or Chrome fails the test run instead of skipping, so CI cannot pass by quietly
running fewer tests.
"""

import importlib.util
import os
import shutil
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODE_FIXTURE = ROOT / "tests" / "fixtures" / "node-app"

HAS_PYTEST = importlib.util.find_spec("pytest") is not None
HAS_NODE_TOOLS = shutil.which("node") is not None and all(
    (NODE_FIXTURE / "node_modules" / ".bin" / tool).exists() for tool in ("vitest", "playwright")
)
# Playwright's "chrome" channel uses the installed Google Chrome; nothing is downloaded.
HAS_CHROME = bool(shutil.which("google-chrome") or shutil.which("google-chrome-stable")) or Path(
    "/opt/google/chrome/chrome"
).exists()


def requires(available: bool, reason: str):
    """Skip the decorated tests when a runner is missing, or fail when CI requires it."""
    if available:
        return lambda item: item
    if os.environ.get("GUARDIAN_REQUIRE_RUNNERS") == "1":
        raise RuntimeError(f"GUARDIAN_REQUIRE_RUNNERS is set, but these tests {reason}.")
    return unittest.skip(reason)

"""AI Sandbox Factory: isolated Pi development environments."""
__version__ = "0.2.0a1"

import sys
if sys.platform == "win32":
    raise SystemExit(
        "Run Factory inside Ubuntu on WSL2. If Ubuntu is missing, run this in PowerShell as Administrator:\n"
        "wsl --install -d Ubuntu-26.04\n"
        "Then install Factory inside Ubuntu. https://github.com/kyuz0/ai-sandbox-factory/blob/main/docs/platforms.md#windows")

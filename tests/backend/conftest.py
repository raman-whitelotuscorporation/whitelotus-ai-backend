from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Keep chat first because each microservice has a top-level `package` Python
# package; backend unit tests import the chat-owned agent modules explicitly.
SERVICE_PATHS = [ROOT / "chat", ROOT / "sharedlib", ROOT / "user", ROOT / "session"]
for entry in reversed(SERVICE_PATHS):
    rendered = str(entry)
    if rendered in sys.path:
        sys.path.remove(rendered)
    sys.path.insert(0, rendered)

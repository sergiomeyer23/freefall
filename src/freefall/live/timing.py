"""One line per Live stage with its milliseconds, to see where time goes.

Only stage names and numbers: never what was said, typed or shown.
"""

from __future__ import annotations

import time
from contextlib import suppress
from pathlib import Path


class Timing:
    def __init__(self, path: str = ""):
        self.path = Path(path).expanduser() if path else None
        self.turn = 0

    def line(self, stage: str, seconds: float, note: str = "") -> None:
        if self.path is None:
            return
        text = f"{time.strftime('%Y-%m-%d %H:%M:%S')} fala {self.turn} · {stage} {seconds * 1000:.0f} ms"
        with suppress(OSError):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(text + (f" ({note})" if note else "") + "\n")

"""Artifact storage. Raw screenshots are not kept unless explicitly saved."""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any


class ArtifactManager:
    def __init__(self, data_dir: Path) -> None:
        self.root = Path(data_dir) / "artifacts"
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _safe_name(name: str) -> str:
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", name or "artifact").strip("._") or "artifact"
        return name[:80]

    def save_image(self, image: Any, name: str = "screenshot", redact: Any = None) -> Path:
        """Save an explicit user-reviewed screenshot artifact."""
        if redact is not None:
            image = redact(image)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = self.root / f"{stamp}-{self._safe_name(name)}.png"
        image.save(path, "PNG")
        return path

    def save_text(self, text: str, name: str = "note") -> Path:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = self.root / f"{stamp}-{self._safe_name(name)}.txt"
        path.write_text(text, encoding="utf-8")
        return path

    def list_artifacts(self) -> list[Path]:
        return sorted(self.root.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)

    def delete_older_than(self, days: int) -> int:
        if days <= 0:
            return 0
        cutoff = time.time() - days * 86400
        removed = 0
        for path in self.root.glob("*"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except OSError:
                pass
        return removed

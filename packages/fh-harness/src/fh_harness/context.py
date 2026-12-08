"""Context engineering: filesystem offloading, head/tail compaction, and session handoffs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fh_core.idempotency import canonical_json


class WorkspaceContextManager:
    """Manages offloaded tool payloads and structured session handoffs on disk."""

    def __init__(self, root_dir: Path, max_inline_chars: int = 1200) -> None:
        self._root = root_dir
        self._max_inline = max_inline_chars

    def _run_dir(self, run_id: str) -> Path:
        path = self._root / run_id
        (path / "artifacts").mkdir(parents=True, exist_ok=True)
        return path

    def offload_if_large(self, run_id: str, label: str, payload: Any) -> dict[str, Any]:
        """Keep small payloads inline; offload large payloads to disk with head/tail preview."""
        serialized = canonical_json(payload)
        if len(serialized) <= self._max_inline:
            return {"inline": True, "data": payload}

        safe_label = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in label)
        artifact_path = self._run_dir(run_id) / "artifacts" / f"{safe_label}.json"
        artifact_path.write_text(serialized, encoding="utf-8")

        head_len = self._max_inline // 3
        tail_len = self._max_inline // 4
        return {
            "inline": False,
            "artifact_path": str(artifact_path),
            "total_chars": len(serialized),
            "preview_head": serialized[:head_len],
            "preview_tail": serialized[-tail_len:],
        }

    def write_handoff(self, run_id: str, handoff: dict[str, Any]) -> Path:
        """Persist structured state handoff for multi-session continuity."""
        path = self._run_dir(run_id) / "handoff.json"
        path.write_text(json.dumps(handoff, indent=2, default=str), encoding="utf-8")
        return path

    def read_handoff(self, run_id: str) -> dict[str, Any] | None:
        """Load prior session handoff if present."""
        path = self._run_dir(run_id) / "handoff.json"
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))  # type: ignore[no-any-return]

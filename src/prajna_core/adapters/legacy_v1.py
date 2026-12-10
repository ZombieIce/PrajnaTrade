"""The sole V2 bridge to public V1 capabilities."""

import json
import tempfile
from pathlib import Path


def read_full_build(data_root: Path, build_id: str) -> tuple[dict, dict]:
    """Verify a pinned Build and export the complete interval, never seal/split it."""
    from prajnatrade.local_data import export_snapshot

    with tempfile.TemporaryDirectory(prefix="prajna-full-build-") as directory:
        path = Path(directory) / "snapshot.json"
        receipt = export_snapshot(data_root, path, build_id=build_id)
        return receipt, json.loads(path.read_bytes())

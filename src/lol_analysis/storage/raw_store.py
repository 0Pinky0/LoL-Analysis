"""Bronze layer: append-safe sharded Zstandard-compressed JSONL match archive.

Zstandard supports multi-frame concatenation natively, so appending compressed batches
to `.jsonl.zst` shards avoids rewriting existing data while preventing thousands of
tiny JSON files on Windows NTFS.
"""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import zstandard as zstd

from lol_analysis.storage.state_db import StateDB


class RawShardWriter:
    """Manages buffered writes of raw Match-V5 JSON payloads into `.jsonl.zst` shards."""

    def __init__(
        self,
        raw_dir: Path,
        state_db: StateDB,
        max_records_per_shard: int = 500,
        compression_level: int = 3,
    ) -> None:
        self.raw_dir = raw_dir
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.state_db = state_db
        self.max_records_per_shard = max_records_per_shard
        self._compressor = zstd.ZstdCompressor(level=compression_level)

    def _allocate_shard(self, platform: str, patch: str) -> str:
        """Return relative shard path under raw_dir with room for more records."""
        active = self.state_db.get_active_shard(platform, patch, self.max_records_per_shard)
        if active is not None:
            return active[0]

        existing_count = self.state_db.count_shards_for_partition(platform, patch)
        shard_idx = existing_count + 1
        rel_path = f"riot/{platform}/patch={patch}/arena_matches_{shard_idx:04d}.jsonl.zst"
        # Ensure we never collide with an untracked file on disk
        while (self.raw_dir / rel_path).exists():
            shard_idx += 1
            rel_path = f"riot/{platform}/patch={patch}/arena_matches_{shard_idx:04d}.jsonl.zst"
        return rel_path

    def append_batch(
        self,
        platform: str,
        patch: str,
        payloads: list[dict[str, Any]],
    ) -> list[tuple[str, str]]:
        """Append raw match dicts to partition shard(s).

        Returns list of `(match_id, relative_shard_path)` in input order.
        """
        if not payloads:
            return []

        results: list[tuple[str, str]] = []
        idx = 0
        while idx < len(payloads):
            active = self.state_db.get_active_shard(platform, patch, self.max_records_per_shard)
            if active is not None:
                rel_path, cur_count = active
                capacity = self.max_records_per_shard - cur_count
            else:
                rel_path = self._allocate_shard(platform, patch)
                capacity = self.max_records_per_shard

            chunk = payloads[idx : idx + capacity]
            abs_path = self.raw_dir / rel_path
            abs_path.parent.mkdir(parents=True, exist_ok=True)

            lines = "".join(
                json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n"
                for item in chunk
            ).encode("utf-8")
            compressed_frame = self._compressor.compress(lines)

            with abs_path.open("ab") as fh:
                fh.write(compressed_frame)

            self.state_db.record_shard_append(
                shard_path=rel_path,
                platform=platform,
                patch=patch,
                added_count=len(chunk),
            )

            for item in chunk:
                mid = str(item.get("metadata", {}).get("matchId", ""))
                results.append((mid, rel_path))

            idx += len(chunk)

        return results


def iter_raw_shard(shard_path: Path) -> Iterator[dict[str, Any]]:
    """Stream-decompress a (possibly multi-frame) `.jsonl.zst` file yielding JSON objects.

    Handles concurrent appends gracefully by stopping cleanly if a trailing frame is
    mid-write during a live background crawl.
    """
    dctx = zstd.ZstdDecompressor()
    with shard_path.open("rb") as raw_fh, dctx.stream_reader(
        raw_fh, read_across_frames=True
    ) as reader:
        text_stream = io.TextIOWrapper(reader, encoding="utf-8")
        try:
            for line in text_stream:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    break
        except zstd.ZstdError:
            return


def find_raw_shards(raw_dir: Path, patch: str | None = None) -> list[Path]:
    """Locate all `.jsonl.zst` shards under `raw_dir`, optionally filtered by patch."""
    if not raw_dir.exists():
        return []
    shards = sorted(raw_dir.rglob("*.jsonl.zst"))
    if patch:
        marker = f"patch={patch}"
        shards = [p for p in shards if marker in p.parts]
    return shards

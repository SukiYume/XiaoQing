"""磁盘缓存的容量、有效期和淘汰顺序。"""

import os
import time

from core.bounded_file_cache import BoundedFileCache, FileCacheLimits


def test_bounded_file_cache_enforces_lru_ttl_entry_and_byte_limits(tmp_path):
    entry_cache = BoundedFileCache(
        tmp_path / "entries",
        FileCacheLimits(max_entries=2, max_bytes=100, ttl_seconds=60),
    )
    first  = entry_cache.put("first.jpg", b"1")
    second = entry_cache.put("second.jpg", b"2")
    assert first is not None and second is not None
    old = time.time() - 10
    os.utime(first, (old, old))
    os.utime(second, (old + 1, old + 1))
    assert entry_cache.get_any(("first.jpg",)) == first
    assert entry_cache.put("third.jpg", b"3") is not None
    assert first.exists()
    assert not second.exists()

    ttl_cache = BoundedFileCache(
        tmp_path / "ttl",
        FileCacheLimits(max_entries=5, max_bytes=100, ttl_seconds=1),
    )
    stale = ttl_cache.put("stale.png", b"old")
    assert stale is not None
    expired = time.time() - 5
    os.utime(stale, (expired, expired))
    ttl_cache.prune()
    assert not stale.exists()

    byte_cache = BoundedFileCache(
        tmp_path / "bytes",
        FileCacheLimits(max_entries=5, max_bytes=5, ttl_seconds=60),
    )
    assert byte_cache.put("a.webp", b"aaa") is not None
    assert byte_cache.put("b.webp", b"bbb") is not None
    assert sum(path.stat().st_size for path in (tmp_path / "bytes").glob("*.*")) <= 5
    assert byte_cache.put("oversized.webp", b"123456") is None

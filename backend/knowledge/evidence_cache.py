"""检索证据缓存（EvidenceCache，企业形态：命中跳过检索/重排）。

- key 绑定 owner+repo，条目记录 repo 索引指纹（updated_at），索引更新即失效；
- 双通道命中：规范化精确键 + query 向量余弦相似（阈值可配）；
- 实现：InMemoryEvidenceCache（默认/测试/无 Redis 降级）与
  RedisEvidenceCache（运行时共享缓存，多实例一致）。
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import OrderedDict
from typing import Any

_WS = re.compile(r"\s+")


def _canonical(query: str) -> str:
    return _WS.sub("", query or "").strip().lower()


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def _entry(
    query: str,
    vector: list[float],
    fingerprint: str,
    hits: list[dict],
) -> dict:
    return {
        "q": _canonical(query),
        "v": vector,
        "fp": fingerprint,
        "hits": hits,
        "ts": time.time(),
    }


class EvidenceCache:
    def lookup(
        self,
        owner: str,
        repo: str,
        query: str,
        *,
        fingerprint: str,
        query_vector: list[float] | None = None,
        threshold: float = 0.93,
    ) -> list[dict] | None:
        raise NotImplementedError

    def put(
        self,
        owner: str,
        repo: str,
        query: str,
        *,
        fingerprint: str,
        query_vector: list[float],
        hits: list[dict],
    ) -> None:
        raise NotImplementedError

    def invalidate_repo(self, owner: str, repo: str) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError


class InMemoryEvidenceCache(EvidenceCache):
    def __init__(self, max_entries: int = 256) -> None:
        self._entries: OrderedDict[tuple[str, str, str], dict] = OrderedDict()
        self._max = max_entries
        self._hits = 0
        self._misses = 0

    def _record_hit(self) -> list[dict]:
        self._hits += 1
        return []

    def lookup(
        self,
        owner: str,
        repo: str,
        query: str,
        *,
        fingerprint: str,
        query_vector: list[float] | None = None,
        threshold: float = 0.93,
    ) -> list[dict] | None:
        canonical = _canonical(query)
        exact = self._entries.get((owner, repo, canonical))
        if exact is not None and exact["fp"] == fingerprint:
            self._entries.move_to_end((owner, repo, canonical))
            self._hits += 1
            return list(exact["hits"])
        if query_vector is not None:
            best: tuple[float, dict] | None = None
            for key, entry in self._entries.items():
                if key[0] != owner or key[1] != repo or entry["fp"] != fingerprint:
                    continue
                score = _cosine(query_vector, entry["v"])
                if best is None or score > best[0]:
                    best = (score, entry)
            if best is not None and best[0] >= threshold:
                self._hits += 1
                return list(best[1]["hits"])
            self._misses += 1
        return None

    def put(
        self,
        owner: str,
        repo: str,
        query: str,
        *,
        fingerprint: str,
        query_vector: list[float],
        hits: list[dict],
    ) -> None:
        key = (owner, repo, _canonical(query))
        self._entries[key] = _entry(query, query_vector, fingerprint, hits)
        self._entries.move_to_end(key)
        while len(self._entries) > self._max:
            self._entries.popitem(last=False)

    def invalidate_repo(self, owner: str, repo: str) -> None:
        for key in [key for key in self._entries if key[0] == owner and key[1] == repo]:
            self._entries.pop(key, None)

    def stats(self) -> dict:
        return {
            "backend": "memory",
            "hits": self._hits,
            "misses": self._misses,
            "entries": len(self._entries),
        }


class RedisEvidenceCache(EvidenceCache):
    PREFIX = "codeforge:evidence"

    def __init__(self, redis_url: str) -> None:
        import redis

        self._client: Any = redis.Redis.from_url(
            redis_url, decode_responses=True, socket_connect_timeout=2
        )
        self._disabled = False
        self._hits = 0
        self._misses = 0

    def _key(self, owner: str, repo: str) -> str:
        return f"{self.PREFIX}:{owner}:{repo}"

    def _field(self, query: str) -> str:
        return hashlib.sha256(_canonical(query)[:200].encode("utf-8")).hexdigest()[:20]

    def _safe(self, fn, fallback=None):
        if self._disabled:
            return fallback
        try:
            return fn()
        except Exception:  # noqa: BLE001 - Redis 不可用降级为 miss
            self._disabled = True
            return fallback

    def lookup(
        self,
        owner: str,
        repo: str,
        query: str,
        *,
        fingerprint: str,
        query_vector: list[float] | None = None,
        threshold: float = 0.93,
    ) -> list[dict] | None:
        key = self._key(owner, repo)
        field = self._field(query)

        def _load() -> list[dict] | None:
            raw = self._client.hget(key, field)
            if raw:
                entry = json.loads(raw)
                if entry["fp"] == fingerprint:
                    self._hits += 1
                    return entry["hits"]
            if query_vector is not None:
                rows = self._client.hgetall(key) or {}
                best: tuple[float, dict] | None = None
                for value in rows.values():
                    entry = json.loads(value)
                    if entry["fp"] != fingerprint:
                        continue
                    score = _cosine(query_vector, entry["v"])
                    if best is None or score > best[0]:
                        best = (score, entry)
                if best is not None and best[0] >= threshold:
                    self._hits += 1
                    return best[1]["hits"]
                self._misses += 1
            return None

        return self._safe(_load)

    def put(
        self,
        owner: str,
        repo: str,
        query: str,
        *,
        fingerprint: str,
        query_vector: list[float],
        hits: list[dict],
    ) -> None:
        entry = _entry(query, query_vector, fingerprint, hits)
        key = self._key(owner, repo)

        def _write() -> None:
            self._client.hset(
                key,
                self._field(query),
                json.dumps(entry),
            )
            self._client.expire(key, 24 * 3600)

        self._safe(_write)

    def invalidate_repo(self, owner: str, repo: str) -> None:
        self._safe(lambda: self._client.delete(self._key(owner, repo)))

    def stats(self) -> dict:
        stats = {
            "backend": "redis",
            "hits": self._hits,
            "misses": self._misses,
            "disabled": self._disabled,
        }
        return stats


__all__ = [
    "EvidenceCache",
    "InMemoryEvidenceCache",
    "RedisEvidenceCache",
]

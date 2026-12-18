"""Redis distributed locking, token-bucket rate limit, SSE PubSub, and local in-memory fallbacks."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator


class InMemoryDistributedLock:
    """Single-process asyncio lock map for local dev & tests."""

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    @asynccontextmanager
    async def acquire(self, lock_key: str, ttl_seconds: int = 30) -> AsyncIterator[bool]:
        lock = self._locks[lock_key]
        if lock.locked():
            yield False
            return
        await lock.acquire()
        try:
            yield True
        finally:
            lock.release()


class RedisDistributedLock:
    """Atomic Redis SET NX EX lock preventing concurrent HITL double-resumes across replicas."""

    def __init__(self, redis_client: Any) -> None:
        self.redis = redis_client

    @asynccontextmanager
    async def acquire(self, lock_key: str, ttl_seconds: int = 30) -> AsyncIterator[bool]:
        token = uuid.uuid4().hex
        acquired = await self.redis.set(lock_key, token, nx=True, ex=ttl_seconds)
        if not acquired:
            yield False
            return
        try:
            yield True
        finally:
            # Release only if we still own the lock token
            lua = """
            if redis.call("get", KEYS[1]) == ARGV[1] then
                return redis.call("del", KEYS[1])
            else
                return 0
            end
            """
            try:
                await self.redis.eval(lua, 1, lock_key, token)
            except Exception:
                pass


class InMemoryEventBus:
    """Local pub/sub channel buffering per-thread SSE updates."""

    def __init__(self) -> None:
        self._queues: dict[str, list[asyncio.Queue[dict[str, Any]]]] = defaultdict(list)
        self._history: dict[str, list[dict[str, Any]]] = defaultdict(list)

    async def publish(self, thread_id: str, event: dict[str, Any]) -> None:
        self._history[thread_id].append(event)
        for q in list(self._queues.get(thread_id, [])):
            await q.put(event)

    async def subscribe(self, thread_id: str) -> AsyncIterator[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._queues[thread_id].append(q)
        try:
            # Replay buffered events first so late SSE subscribers never miss early nodes
            for past in list(self._history.get(thread_id, [])):
                yield past
                if past.get("event") in {"paused", "completed", "error"}:
                    return
            while True:
                ev = await q.get()
                yield ev
                if ev.get("event") in {"paused", "completed", "error"}:
                    return
        finally:
            if q in self._queues.get(thread_id, []):
                self._queues[thread_id].remove(q)


class RedisEventBus:
    """Redis Pub/Sub SSE event relay across separate worker & API replicas."""

    def __init__(self, redis_client: Any) -> None:
        self.redis = redis_client

    async def publish(self, thread_id: str, event: dict[str, Any]) -> None:
        payload = json.dumps(event, default=str)
        # Keep brief replay list (5m TTL) + live pubsub channel
        hist_key = f"audit:events:hist:{thread_id}"
        await self.redis.rpush(hist_key, payload)
        await self.redis.expire(hist_key, 300)
        await self.redis.publish(f"audit:events:{thread_id}", payload)

    async def subscribe(self, thread_id: str) -> AsyncIterator[dict[str, Any]]:
        pubsub = self.redis.pubsub()
        channel = f"audit:events:{thread_id}"
        await pubsub.subscribe(channel)
        try:
            hist = await self.redis.lrange(f"audit:events:hist:{thread_id}", 0, -1)
            for raw in hist:
                ev = json.loads(raw)
                yield ev
                if ev.get("event") in {"paused", "completed", "error"}:
                    return
            async for msg in pubsub.listen():
                if msg.get("type") != "message":
                    continue
                ev = json.loads(msg["data"])
                yield ev
                if ev.get("event") in {"paused", "completed", "error"}:
                    return
        finally:
            await pubsub.unsubscribe(channel)
            await pubsub.close()

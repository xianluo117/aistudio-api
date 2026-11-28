"""Process-local, bounded affinity for opt-in Gemini conversations."""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter, OrderedDict
from collections.abc import Sequence

from aistudio_api.api.schemas import GeminiContent, GeminiGenerateContentRequest

SessionKey = tuple[str, str]
TextTurn = tuple[str, str]
MAX_HISTORY_CHARS = 128 * 1024


def _plain_text(content: GeminiContent) -> str | None:
    pieces = []
    for part in content.parts:
        if (
            part.text is None
            or part.thought is True
            or any(
                value is not None
                for name, value in vars(part).items()
                if name not in {"text", "thought", "thoughtSignature"}
            )
        ):
            return None
        pieces.append(part.text)
    return "".join(pieces) or None


def text_history(
    req: GeminiGenerateContentRequest,
) -> tuple[str, list[TextTurn]] | None:
    if not req.contents or len(req.contents) > 256 or req.cachedContent:
        return None
    instruction = _plain_text(req.systemInstruction) if req.systemInstruction else ""
    if instruction is None:
        return None
    size = len(instruction)
    turns: list[TextTurn] = []
    for i, item in enumerate(req.contents):
        role = "user" if i % 2 == 0 else "model"
        if (item.role or "user") != role:
            return None
        text = _plain_text(item)
        if text is None:
            return None
        size += len(text)
        if size > MAX_HISTORY_CHARS:
            return None
        turns.append((role, text))
    return (instruction, turns) if turns[-1][0] == "user" else None


def history_digest(
    scope: str, instruction: str, turns: Sequence[TextTurn]
) -> SessionKey:
    data = json.dumps((instruction, turns), ensure_ascii=True, separators=(",", ":"))
    return scope, hashlib.sha256(data.encode()).hexdigest()


class SessionBindings:
    """Only called synchronously on the API event loop; selection is atomic."""

    def __init__(self, ttl: float = 1800, capacity: int = 4096) -> None:
        self.ttl = ttl
        self.capacity = capacity
        self._bindings: OrderedDict[SessionKey, tuple[str, float]] = OrderedDict()
        self._inflight: Counter[str] = Counter()
        self._history: OrderedDict[SessionKey, tuple[SessionKey | None, float]] = (
            OrderedDict()
        )

    def _expire(self, now: float) -> None:
        while self._bindings:
            key, (_, touched) = next(iter(self._bindings.items()))
            if now - touched < self.ttl:
                break
            del self._bindings[key]

    def _prune_history(self, now: float) -> None:
        while self._history:
            digest, (_, added) = next(iter(self._history.items()))
            if now - added < self.ttl:
                break
            del self._history[digest]

    def match(self, digest: SessionKey) -> SessionKey | None:
        now = time.monotonic()
        self._expire(now)
        self._prune_history(now)
        key, _ = self._history.get(digest, (None, 0.0))
        return key if key in self._bindings else None

    def remember(
        self, digest: SessionKey, key: SessionKey, account: str, *, new: bool
    ) -> None:
        now = time.monotonic()
        self._prune_history(now)
        prior = self._history.get(digest)
        resolved = key if prior is None or prior[0] == key else None
        self._history[digest] = (resolved, now)
        self._history.move_to_end(digest)
        if len(self._history) > self.capacity:
            self._history.popitem(last=False)
        if new and resolved is not None:
            self._touch(key, account, now)

    def _touch(self, key: SessionKey, account: str, now: float) -> None:
        self._bindings[key] = (account, now)
        self._bindings.move_to_end(key)
        if len(self._bindings) > self.capacity:
            self._bindings.popitem(last=False)

    def acquire(
        self,
        key: SessionKey | None,
        candidates: dict[str, float],
        *,
        by_load: bool = False,
    ) -> str:
        now = time.monotonic()
        self._expire(now)
        existing = self._bindings.get(key) if key is not None else None
        if existing is not None and existing[0] in candidates:
            account = existing[0]
        elif by_load:
            account = min(
                candidates,
                key=lambda item: (self._inflight[item], candidates[item], item),
            )
        else:
            counts = Counter(account for account, _ in self._bindings.values())
            account = min(
                candidates,
                key=lambda item: (
                    counts[item],
                    self._inflight[item],
                    candidates[item],
                    item,
                ),
            )
        if key is not None:
            self._touch(key, account, now)
        self._inflight[account] += 1
        return account

    def release(self, key: SessionKey | None, account: str) -> None:
        self._inflight[account] -= 1
        if self._inflight[account] <= 0:
            del self._inflight[account]
        # A late completion for an old account must not restore an old binding.
        binding = self._bindings.get(key) if key is not None else None
        if key is not None and binding is not None and binding[0] == account:
            self._bindings[key] = (account, time.monotonic())
            self._bindings.move_to_end(key)

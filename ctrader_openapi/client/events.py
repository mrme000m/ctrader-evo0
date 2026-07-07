"""Typed event bus for decoupling real-time producers and consumers.

The :class:`AsyncEventBus` provides fan-out dispatch keyed by event type.
Handlers are dispatched concurrently with per-handler exception isolation
so a slow or failing consumer cannot block or crash others.

Backpressure is enforced via an :class:`asyncio.Semaphore` that caps the
number of concurrently-running handler tasks.  This prevents unbounded
``asyncio.Task`` creation during high-frequency tick streams.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

EventT = Any
HandlerT = Callable[[EventT], Awaitable[None]]


@dataclass(slots=True)
class Signal:
    """A strategy signal produced by indicator/condition evaluation."""

    symbol_id: int
    symbol_name: str
    timeframe: str
    condition_name: str
    direction: str  # "long" | "short" | "exit_long" | "exit_short"
    metadata: dict = field(default_factory=dict)


@dataclass(slots=True)
class DeadLetterEntry:
    """Record of a handler that failed during event dispatch."""

    handler_name: str
    event_type: str
    error: str
    timestamp: float


class AsyncEventBus:
    """Fan-out event bus keyed by event type.

    Handlers are dispatched concurrently so a slow consumer cannot block
    others.  A semaphore caps concurrent handler tasks to prevent memory
    exhaustion during high-frequency event streams.

    Example
    -------
    .. code-block:: python

        bus = AsyncEventBus(max_concurrent_handlers=100)
        bus.subscribe(SpotTick, on_tick)
        await bus.publish(SpotTick(...))
    """

    def __init__(self, max_concurrent_handlers: int = 100) -> None:
        self._subscribers: dict[type, list[HandlerT]] = defaultdict(list)
        self._semaphore = asyncio.Semaphore(max_concurrent_handlers)
        self._dead_letters: list[DeadLetterEntry] = []
        self._max_dead_letters: int = 500

    def subscribe(self, event_type: type, handler: HandlerT) -> None:
        """Register an async handler for ``event_type``."""
        self._subscribers[event_type].append(handler)

    def unsubscribe(self, event_type: type, handler: HandlerT) -> None:
        """Remove a previously registered handler."""
        try:
            self._subscribers[event_type].remove(handler)
        except ValueError:
            pass

    async def publish(self, event: EventT) -> None:
        """Publish an event to all handlers of its exact type.

        Each handler runs in its own task with semaphore-bounded concurrency.
        Exceptions are caught, logged, and recorded in the dead-letter queue.
        """
        handlers = list(self._subscribers.get(type(event), []))
        if not handlers:
            return

        tasks = [self._dispatch(h, event) for h in handlers]
        await asyncio.gather(*tasks, return_exceptions=True)

    async def publish_safe(self, event: EventT) -> None:
        """Publish with sequential per-handler execution and logging.

        Slower than :meth:`publish` but guarantees handlers run one at a time,
        which is useful for debugging handler ordering issues.
        """
        handlers = list(self._subscribers.get(type(event), []))
        for handler in handlers:
            try:
                await handler(event)
            except Exception:
                self._record_dead_letter(handler, event)
                logger.exception(
                    "Handler %s failed for event %s",
                    handler,
                    type(event).__name__,
                )

    async def _dispatch(self, handler: HandlerT, event: EventT) -> None:
        """Run a single handler with semaphore-bounded concurrency."""
        async with self._semaphore:
            try:
                await handler(event)
            except Exception:
                self._record_dead_letter(handler, event)
                logger.exception(
                    "Handler %s failed for event %s",
                    handler,
                    type(event).__name__,
                )

    def _record_dead_letter(self, handler: HandlerT, event: EventT) -> None:
        """Record a failed handler invocation in the dead-letter queue."""
        entry = DeadLetterEntry(
            handler_name=getattr(handler, "__name__", str(handler)),
            event_type=type(event).__name__,
            error="handler raised exception",
            timestamp=time.time(),
        )
        self._dead_letters.append(entry)
        if len(self._dead_letters) > self._max_dead_letters:
            self._dead_letters = self._dead_letters[-self._max_dead_letters :]

    def handler_count(self, event_type: type) -> int:
        """Return the number of subscribers for ``event_type``."""
        return len(self._subscribers.get(event_type, []))

    @property
    def dead_letters(self) -> list[DeadLetterEntry]:
        """Return a copy of the dead-letter queue."""
        return list(self._dead_letters)

    def clear_dead_letters(self) -> None:
        """Clear the dead-letter queue."""
        self._dead_letters.clear()

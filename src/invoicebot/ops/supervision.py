"""What the supervisor saw of each background task, for ``/health`` (BR-O01, BR-O06, BR-O07).

``_supervise`` restarts a task that raised or returned. A task that ends again and again keeps the
process up while its alerts never fire, so ``/health`` must say so: an alert would go through the
outbox, which may be the very task that is failing. The record is in memory and starts empty.
"""

import time
from collections import defaultdict, deque
from collections.abc import Callable

#: Ends of one task within :data:`WINDOW_S` that make it "restarting in a loop".
LOOP_AFTER = 3

#: How far back an end still counts: a one-off failure is forgotten after this.
WINDOW_S = 3600.0

#: The tasks whose silence hides an alert or a delivery; ``/health`` is 503 when one is looping.
CRITICAL = frozenset({"selfcheck", "daily", "outbox"})


class Supervision:
    """The times each supervised task ended (raised or returned), newest last."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._ends: defaultdict[str, deque[float]] = defaultdict(deque)

    def ended(self, name: str) -> None:
        """Note that ``name`` ended and will be restarted."""
        self._ends[name].append(self._clock())

    def looping(self, names: frozenset[str] = CRITICAL) -> list[str]:
        """The sorted ``names`` that ended :data:`LOOP_AFTER` times or more within :data:`WINDOW_S`."""
        now = self._clock()
        found = []
        for name in sorted(names):
            ends = self._ends.get(name)
            while ends and now - ends[0] > WINDOW_S:
                ends.popleft()
            if ends and len(ends) >= LOOP_AFTER:
                found.append(name)
        return found

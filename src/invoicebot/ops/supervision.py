"""What the supervisor saw of each background task, for ``/health`` and ``/salud`` (BR-O01, BR-O06, BR-O07).

``_supervise`` restarts a task that raised or returned. A task that ends again and again keeps the
process up while its alerts never fire, so ``/health`` must say so (503; ``/salud`` names the task): an
alert would go through the outbox, which may be the very task that is failing. The record is in memory
and starts empty.
"""

import time
from collections import defaultdict, deque
from collections.abc import Callable

#: Ends of one task within :data:`WINDOW_S` that make it "restarting in a loop".
LOOP_AFTER = 3

#: How far back an end still counts: a one-off failure is forgotten after this.
WINDOW_S = 3600.0

#: The tasks whose silence hides an alert or a delivery; ``/health`` is 503 when one is looping.
CRITICAL = frozenset({"selfcheck", "daily", "outbox", "reevaluate", "menus", "worker"})


class Supervision:
    """The last :data:`LOOP_AFTER` times each supervised task ended (raised or returned), newest last."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._ends: defaultdict[str, deque[float]] = defaultdict(lambda: deque(maxlen=LOOP_AFTER))

    def ended(self, name: str) -> None:
        """Note that ``name`` ended and will be restarted."""
        self._ends[name].append(self._clock())

    def looping(self) -> list[str]:
        """The sorted critical tasks that ended :data:`LOOP_AFTER` times within :data:`WINDOW_S`."""
        now = self._clock()
        found = []
        for name in sorted(CRITICAL):
            ends = self._ends.get(name)
            if ends is not None and len(ends) == LOOP_AFTER and now - ends[0] <= WINDOW_S:
                found.append(name)
        return found

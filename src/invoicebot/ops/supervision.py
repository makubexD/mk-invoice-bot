"""What the supervisor saw of each background task, for ``/health`` and ``/salud`` (BR-O01, BR-O06, BR-O07).

``_supervise`` restarts a task that raised or returned. A task that ends again and again keeps the
process up while its alerts never fire, so ``/health`` must say so (503; ``/salud`` names the task): an
alert would go through the outbox, which may be the very task that is failing. The record is in memory
and starts empty.
"""

import time
from collections import defaultdict, deque
from collections.abc import Callable

from invoicebot.ops.daily import StuckHook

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


class FailingTasks:
    """The periodic tasks failing several runs in a row now, for ``/salud`` (R-9.14)."""

    # shortcut: a loop restarted while listed starts at 0 failures and never reports 0, so its
    # name stays until it fails three more times and recovers, or the process restarts; rare, as
    # ``repeat`` catches every run's error.

    def __init__(self) -> None:
        self._names: set[str] = set()

    def watch(self, alert: StuckHook) -> StuckHook:
        """Return a hook that notes ``name`` while it fails and passes the failures to ``alert``.

        A failure count of 0 means the task works again: the name is dropped and ``alert`` is not called.
        """

        async def watched(name: str, failures: int) -> None:
            if failures > 0:
                self._names.add(name)
                await alert(name, failures)
            else:
                self._names.discard(name)

        return watched

    def names(self) -> list[str]:
        """The sorted names of the periodic tasks failing now."""
        return sorted(self._names)

"""A fixed or banked clock for model players. Only the referee can grant time."""

import threading
import time

from .hand import bb


def bank_rules(bank):
    return (f"Each turn has {bank['time_increment_ms'] / 1000:g} fresh seconds plus your bank. "
            f"The bank starts at {bank['time_bank_ms'] / 1000:g} seconds and holds up to "
            f"{bank['time_bank_cap_ms'] / 1000:g}. Save {bank['time_keep_pct']}% of unused fresh time. "
            "Going over the fresh allowance costs one bank second per second.")


class TurnExpired(Exception):
    """Finish this turn without giving up the game."""


class TurnClock:
    def __init__(self, hand, seconds):
        self.write = hand.write
        self.end_line = f"END {hand.state.round}"
        # TIME can be less than the scheduled clock. Leave a little room
        # for scheduling and the pipe to the referee, even on a short clock.
        budget = min(seconds, hand.state.time_ms / 1000)
        self.deadline = hand._turn_start + budget - min(0.5, budget / 10)
        self.ended = None
        self.lock = threading.Lock()
        self.timer = threading.Timer(self.left(), self.end)
        self.timer.daemon = True
        self.timer.start()

    def left(self):
        return max(0, self.deadline - time.monotonic())

    def bound(self, seconds):
        left = self.left()
        if not left or self.ended is not None:
            raise TurnExpired
        return min(seconds, left)

    def end(self):
        # The main thread may be blocked on a provider or an offline program.
        with self.lock:
            if self.ended is None:
                self.ended = time.monotonic()
                self.timer.cancel()
                try:
                    self.write(self.end_line)
                except bb.GameOver:
                    pass  # The referee has already closed the pipe.

    def send(self, line):
        if line == self.end_line:
            return self.end()
        # Serialize individual writes with END, including orders in a batch.
        # Never hold this lock while waiting for an order's reply.
        with self.lock:
            if self.ended is not None or not self.left():
                raise TurnExpired
            self.write(line)

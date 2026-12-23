"""Offline comparison for R0.5. No agent, model, shell tool or project DB is used."""
import argparse
from contextlib import closing
import json
import math
import os
from pathlib import Path
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def wait(event):
    check(event.wait(5), "worker did not reach barrier")


class Control:
    """One target. A drains at checkpoints, B also drains on a control thread."""

    def __init__(self, mode, db=None):
        self.cv = threading.Condition()
        self.inbox = []
        self.notes = []
        self.decisions = []
        self.calls = []
        self.results = {}
        self.state = "running"
        self.db = db
        self.times = {}
        self.stopped = threading.Event()
        self.closing = False
        self.thread = None
        if db:
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("CREATE TABLE IF NOT EXISTS snapshot (id INTEGER PRIMARY KEY, data TEXT)")
                row = conn.execute("SELECT data FROM snapshot WHERE id=1").fetchone()
                if row:
                    self.state, self.calls, self.results = json.loads(row[0])
        if mode == "B":
            self.thread = threading.Thread(target=self.listen, daemon=True)
            self.thread.start()

    def save(self):
        if self.db:
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute("INSERT OR REPLACE INTO snapshot VALUES (1,?)",
                             (json.dumps([self.state, self.calls, self.results]),))

    def listen(self):
        with self.cv:
            while self.cv.wait_for(lambda: self.inbox or self.closing):
                self.drain()
                if self.closing:
                    return

    def submit(self, *items):
        start = time.perf_counter_ns()
        with self.cv:
            self.times.setdefault("submit", start)
            self.inbox.extend(items)
            self.times.setdefault("received", time.perf_counter_ns())
            self.cv.notify()

    def drain(self):
        # Called with the same lock that protects the simulated acceptance boundary.
        if not self.inbox:
            return
        controls = [item for item in self.inbox if item in ("pause", "cancel")]
        if controls:
            self.times.setdefault("ack", time.perf_counter_ns())
            target = "cancelled" if "cancel" in controls else "paused"
            if self.state != "cancelled" and target != self.state:
                self.state = target
                self.decisions.append(target)
                self.save()
            self.times.setdefault("blocked", time.perf_counter_ns())
            self.stopped.set()
        self.notes.extend(x for x in self.inbox if x not in ("pause", "cancel"))
        self.inbox.clear()

    def accept(self, action):
        with self.cv:
            self.drain()
            if self.state != "running":
                self.results[action] = "skipped"
                return False
            self.calls.append(action)
            self.results[action] = "unknown"
            self.save()
            return True

    def complete(self, action, receipt):
        with self.cv:
            check(action in self.calls, "receipt without acceptance")
            self.results[action] = receipt
            self.save()

    def close(self):
        with self.cv:
            self.closing = True
            self.cv.notify()
        if self.thread:
            self.thread.join(5)
            check(not self.thread.is_alive(), "listener leaked")


def trial(mode, phase, delay_ms):
    control = Control(mode)
    ready, release = threading.Event(), threading.Event()
    errors = []

    def serial_executor():
        try:
            if phase in ("tool", "returned"):
                check(control.accept("first"), "first call unexpectedly skipped")
            if phase == "returned":
                control.complete("first", "receipt-42")
            ready.set()
            wait(release)  # the model, foreground confirmation, or tool is blocked
            if phase in ("model", "confirm"):
                control.accept("first")
            control.accept("second")
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=serial_executor, daemon=True)
    worker.start()
    try:
        wait(ready)
        control.submit("note", "pause", "correction", "pause")
        time.sleep(delay_ms / 1000)
        released = time.perf_counter_ns()
        release.set()
        worker.join(5)
        check(not worker.is_alive() and not errors, repr(errors))
        expected = {"model": "skipped", "confirm": "skipped",
                    "tool": "unknown", "returned": "receipt-42"}[phase]
        check(control.results == {"first": expected, "second": "skipped"}, "V19")
        check(control.calls == (["first"] if phase in ("tool", "returned") else []), "V23")
        check(control.notes == ["note", "correction"] and control.decisions == ["paused"], "V22")
        t = control.times
        return {"mode": mode, "phase": phase, "hold_ms": delay_ms,
                "before_release": t["blocked"] < released,
                "receipt_ms": (t["received"] - t["submit"]) / 1e6,
                "ack_ms": (t["ack"] - t["submit"]) / 1e6,
                "block_ms": (t["blocked"] - t["received"]) / 1e6,
                "actual_hold_ms": (released - t["received"]) / 1e6,
                "accepted": list(control.calls), "results": dict(control.results)}
    finally:
        release.set()
        control.close()


def crash_writer(mode, db, command):
    c = Control(mode, db)
    check(c.accept("first"), "cannot start simulated action")
    c.submit(command)
    if mode == "A":
        with c.cv:
            c.drain()
    wait(c.stopped)
    os._exit(23)  # abrupt process exit after durable acknowledgement, no cleanup


def recover(mode, command):
    with tempfile.TemporaryDirectory() as tmp:
        db = str(Path(tmp) / "control.db")
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()),
                                 "--writer", mode, db, command], timeout=10)
        check(result.returncode == 23, "unexpected writer exit")
        c = Control(mode, db)
        try:
            expected = "paused" if command == "pause" else "cancelled"
            check(c.state == expected and c.results == {"first": "unknown"}, "V24 state")
            check(not c.accept("second"), "V24 dispatched after restart")
            c.complete("first", "receipt-42")
            c.complete("first", "receipt-42")
            check(c.calls == ["first"] and c.state == expected, "V24 repeated action")
        finally:
            c.close()


def stats(rows, key):
    values = sorted(r[key] for r in rows)
    return [round(x, 3) for x in (statistics.median(values),
            values[math.ceil(len(values) * .95) - 1], values[-1])]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--writer", nargs=3, help=argparse.SUPPRESS)
    parser.add_argument("--samples", type=int, default=30)
    parser.add_argument("--output", type=Path, help="new JSON file for all observations")
    args = parser.parse_args()
    if args.writer:
        crash_writer(*args.writer)
    check(args.samples > 0, "positive sample count required")
    rows = []
    for mode in "AB":
        for command in ("pause", "cancel"):
            recover(mode, command)
    print("V24: 4 restart checks passed")
    for delay in (50, 250):
        for phase in ("model", "confirm", "tool", "returned"):
            for i in range(args.samples):
                for mode in ("AB" if i % 2 == 0 else "BA"):
                    rows.append(trial(mode, phase, delay))
            for mode in "AB":
                group = [r for r in rows if (r["mode"], r["phase"], r["hold_ms"])
                         == (mode, phase, delay)]
                print(mode, phase, delay, sum(r["before_release"] for r in group),
                      "of", len(group), "receipt/ack/block median,p95,max ms",
                      *(stats(group, k) for k in ("receipt_ms", "ack_ms", "block_ms")),
                      flush=True)
    print("V19/V22/V23 invariant checks passed:", len(rows))
    if args.output:
        with args.output.open("x", encoding="utf8") as out:
            json.dump(rows, out, indent=2)


if __name__ == "__main__":
    main()

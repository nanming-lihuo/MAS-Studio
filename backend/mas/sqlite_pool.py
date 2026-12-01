"""Exclusive SQLite checkouts with a bounded, nonblocking idle cache."""

from collections import deque
import sqlite3
from threading import Lock


class Connections:
    def __init__(self, path, max_idle=0):
        if type(max_idle) is not int or not 0 <= max_idle <= 16:
            raise ValueError('SQLite idle connection limit must be 0–16')
        self.path = path
        self.max_idle = max_idle
        self.idle = deque()
        self.lock = Lock()
        self.closed = False

    def take(self):
        with self.lock:
            if self.closed:
                raise RuntimeError('SQLite store is closed')
            if self.idle:
                return self.idle.pop()
        # Do not wait for another checkout: nested operations must not deadlock.
        return sqlite3.connect(self.path, timeout=20, check_same_thread=False)

    def release(self, db, reusable):
        if reusable:
            with self.lock:
                if not self.closed and len(self.idle) < self.max_idle:
                    self.idle.append(db)
                    return
        db.close()

    def close(self):
        with self.lock:
            self.closed = True
            idle = list(self.idle)
            self.idle.clear()
        for db in idle:
            db.close()

import threading
import time
from contextlib import contextmanager

import psycopg
from psycopg.pq import TransactionStatus


class Database:
    def __init__(self, url, max_size=10, wait_timeout=30.0):
        self.url = url
        self.max_size = max_size
        self.wait_timeout = wait_timeout
        self._available = threading.Condition()
        self._idle = []
        self._created = 0

    def _connect(self):
        return psycopg.connect(self.url, connect_timeout=10, prepare_threshold=None)

    def _take(self):
        deadline = time.monotonic() + self.wait_timeout
        stale = []
        with self._available:
            while True:
                while self._idle:
                    con = self._idle.pop()
                    if not con.closed and not con.broken and con.info.transaction_status == TransactionStatus.IDLE:
                        return con
                    self._created -= 1
                    stale.append(con)
                if self._created < self.max_size:
                    self._created += 1
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError("connection pool exhausted")
                self._available.wait(remaining)
        for con in stale:
            try:
                con.close()
            except Exception:
                pass
        try:
            return self._connect()
        except BaseException:
            with self._available:
                self._created -= 1
                self._available.notify()
            raise

    def _put(self, con, broken):
        try:
            if not broken and not con.closed and not con.broken:
                if con.info.transaction_status != TransactionStatus.IDLE:
                    con.rollback()
                healthy = not con.closed and not con.broken
            else:
                healthy = False
        except Exception:
            healthy = False
        if healthy:
            with self._available:
                self._idle.append(con)
                self._available.notify()
            return
        try:
            con.close()
        except Exception:
            pass
        with self._available:
            self._created -= 1
            self._available.notify()

    @contextmanager
    def connection(self):
        con = self._take()
        broken = False
        try:
            yield con
            if not con.closed and not con.broken:
                con.commit()
        except BaseException as exc:
            try:
                if not con.closed:
                    con.rollback()
            except Exception:
                broken = True
            if isinstance(exc, (psycopg.OperationalError, psycopg.InterfaceError)):
                broken = True
            raise
        finally:
            self._put(con, broken)

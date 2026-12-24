import psycopg
import pytest

from db import Database


def test_соединение_возвращается_после_ошибки(database_url):
    db = Database(database_url, max_size=1)
    with db.connection() as con:
        pid = con.execute("select pg_backend_pid()").fetchone()[0]
    with pytest.raises(psycopg.errors.DivisionByZero):
        with db.connection() as con:
            con.execute("select 1 / 0")
    with db.connection() as con:
        assert con.execute("select pg_backend_pid()").fetchone()[0] == pid
        assert con.execute("select 1").fetchone()[0] == 1


def test_пул_ждёт_освобождения_единственного_соединения(database_url):
    import threading
    import time

    db = Database(database_url, max_size=1)
    order = []

    def first():
        with db.connection() as con:
            order.append("first-in")
            time.sleep(0.1)
            con.execute("select 1")
            order.append("first-out")

    def second():
        time.sleep(0.02)
        with db.connection() as con:
            order.append("second-in")
            con.execute("select 1")

    t1 = threading.Thread(target=first)
    t2 = threading.Thread(target=second)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert order == ["first-in", "first-out", "second-in"]

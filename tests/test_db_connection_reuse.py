"""Repeated queries must reuse one connection per worker thread."""
from types import SimpleNamespace

import db


class FakeCursor:
    def __init__(self):
        self.statements = []

    def execute(self, statement, params=()):
        self.statements.append(statement)

    def fetchone(self):
        return (1,)

    def fetchall(self):
        return [(1,)]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeConnection:
    def __init__(self):
        self.closed = False
        self.cursor_obj = FakeCursor()

    def cursor(self):
        return self.cursor_obj

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_db_exec_reuses_one_connection(monkeypatch):
    db._reset_connection()
    connections = []

    def fake_connect(dsn):
        conn = FakeConnection()
        connections.append(conn)
        return conn

    monkeypatch.setattr(db, "_use_db", True)
    monkeypatch.setattr(db, "_psycopg", SimpleNamespace(connect=fake_connect))
    monkeypatch.setattr(db, "DATABASE_URL", "fake-dsn")

    first = db._db_exec("SELECT 1", fetch="one")
    second = db._db_exec("SELECT 2", fetch="one")

    assert first == (1,)
    assert second == (1,)
    assert len(connections) == 1
    assert connections[0].closed is False
    assert connections[0].cursor_obj.statements == ["SELECT 1", "SELECT 2"]

    db._reset_connection()
    assert connections[0].closed is True

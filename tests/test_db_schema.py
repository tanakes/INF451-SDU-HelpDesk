"""Schema setup must reuse one DB connection instead of one per DDL statement."""
from types import SimpleNamespace

import db


class FakeCursor:
    def __init__(self):
        self.statements = []

    def execute(self, statement, params=()):
        self.statements.append(statement)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeConnection:
    def __init__(self):
        self.autocommit = False
        self.cursor_obj = FakeCursor()
        self.closed = False

    def cursor(self):
        return self.cursor_obj

    def close(self):
        self.closed = True


def test_init_schema_uses_one_connection(monkeypatch):
    connections = []

    def fake_connect(dsn):
        conn = FakeConnection()
        connections.append(conn)
        return conn

    monkeypatch.setattr(db, "_use_db", True)
    monkeypatch.setattr(db, "_psycopg", SimpleNamespace(connect=fake_connect))
    monkeypatch.setattr(db, "DATABASE_URL", "fake-dsn")

    db.init_schema()

    assert len(connections) == 1
    assert connections[0].autocommit is True
    assert connections[0].closed is True
    statements = connections[0].cursor_obj.statements
    assert any("CREATE TABLE IF NOT EXISTS query_log" in s for s in statements)
    assert any("CREATE TABLE IF NOT EXISTS deadlines" in s for s in statements)

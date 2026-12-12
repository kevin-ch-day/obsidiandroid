"""Live vendor inspection must not silently connect to a local database."""

import pytest


def test_vendor_inspection_requires_explicit_target(monkeypatch):
    from scripts.diagnostics import inspect_vendor_missing_patterns as tool

    monkeypatch.setattr(tool.mysql.connector, "connect", lambda **kw: pytest.fail("unexpected connection"))
    with pytest.raises(TypeError):
        tool.run_inspection()


def test_vendor_inspection_rejects_option_file_without_transport(tmp_path, monkeypatch):
    from scripts.diagnostics import inspect_vendor_missing_patterns as tool

    options = tmp_path / "client.cnf"
    options.write_text("[client]\nuser=synthetic\n", encoding="utf-8")
    options.chmod(0o600)
    monkeypatch.setattr(tool.mysql.connector, "connect", lambda **kw: pytest.fail("unexpected connection"))
    with pytest.raises(ValueError, match="explicit host or socket"):
        tool.run_inspection(options, "synthetic_schema")


def test_vendor_inspection_starts_read_only_session(tmp_path, monkeypatch):
    from scripts.diagnostics import inspect_vendor_missing_patterns as tool

    options = tmp_path / "client.cnf"
    options.write_text("[client]\nuser=synthetic\nhost=db.invalid\n", encoding="utf-8")
    options.chmod(0o600)
    statements = []

    class FakeCursor:
        def execute(self, statement):
            statements.append(statement)

        def fetchall(self):
            return []

        def close(self):
            pass

    class FakeConnection:
        def cursor(self):
            return FakeCursor()

        def close(self):
            pass

    monkeypatch.setattr(tool.mysql.connector, "connect", lambda **kw: FakeConnection())
    assert tool.run_inspection(options, "synthetic_schema").empty
    assert statements[0] == "SET SESSION TRANSACTION READ ONLY"
    assert all(statement.lstrip().upper().startswith("SELECT") for statement in statements[1:])

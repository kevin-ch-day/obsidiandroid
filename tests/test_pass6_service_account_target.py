"""Service-account grants require an explicit, verified target."""

import sys

import pytest

from scripts.core_migration import apply_service_accounts as tool


def test_service_accounts_apply_refuses_unconfirmed_target(tmp_path, monkeypatch):
    option = tmp_path / "admin.cnf"
    option.write_text("[client]\nuser=synthetic\nhost=db.invalid\n", encoding="utf-8")
    option.chmod(0o600)
    monkeypatch.setattr(sys, "argv", ["accounts", "--apply", "--option-file", str(option), "--receipt", str(tmp_path / "receipt")])
    monkeypatch.setattr(tool, "_connect", lambda *_args, **_kw: pytest.fail("unexpected connection"))
    with pytest.raises(SystemExit) as exc:
        tool.main()
    assert exc.value.code == 2


def test_service_account_server_check_refuses_mismatch_before_grants():
    statements = []

    class Cursor:
        def execute(self, sql):
            statements.append(sql)

        def fetchone(self):
            return ("other-server", 3306)

    with pytest.raises(ValueError, match="server identity"):
        tool._verify_server_identity(Cursor(), "expected-server:3306")
    assert statements == ["SELECT @@hostname,@@port"]


def test_service_account_option_file_rejects_connection_side_effects(tmp_path):
    option = tmp_path / "admin.cnf"
    option.write_text("[client]\nuser=synthetic\nhost=db.invalid\ninit_command=SELECT 1\n", encoding="utf-8")
    option.chmod(0o600)
    with pytest.raises(ValueError, match="unsupported"):
        tool._validate_admin_client(option)
    option.write_text("[client]\nuser=synthetic\nhost=db.invalid\n[connector_python]\nhost=other.invalid\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported"):
        tool._validate_admin_client(option)


def test_service_account_checks_accept_explicit_matching_target(tmp_path):
    option = tmp_path / "admin.cnf"
    option.write_text("[client]\nuser=synthetic\nhost=db.invalid\n", encoding="utf-8")
    option.chmod(0o600)
    tool._validate_admin_client(option)

    class Cursor:
        def execute(self, sql):
            assert sql == "SELECT @@hostname,@@port"

        def fetchone(self):
            return ("synthetic-server", 3306)

    tool._verify_server_identity(Cursor(), "synthetic-server:3306")

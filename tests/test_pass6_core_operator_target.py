"""Core migration operator commands must not infer database targets."""

import sys
from pathlib import Path

import pytest

from scripts.core_migration import provision_core_schema, upgrade_core_schema


@pytest.mark.parametrize(
    ("module", "extra"),
    [
        (provision_core_schema, ["--approve-production-schema"]),
        (upgrade_core_schema, ["--approved-current-user", "synthetic"]),
    ],
)
def test_core_operator_requires_explicit_target(module, extra, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["operator", "--receipt", str(tmp_path / "receipt"), *extra])
    monkeypatch.setattr(Path, "is_file", lambda self: False)
    monkeypatch.setattr(module, "_connect", lambda *args, **kwargs: pytest.fail("unexpected connection"))
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert exc.value.code == 2


@pytest.mark.parametrize(
    ("module", "extra"),
    [
        (provision_core_schema, ["--approve-production-schema", "--confirm-target", provision_core_schema.TARGET]),
        (upgrade_core_schema, ["--approved-current-user", "synthetic", "--target-database", "synthetic_schema"]),
    ],
)
def test_core_operator_rejects_option_file_without_transport(module, extra, tmp_path, monkeypatch):
    option = tmp_path / "client.cnf"
    option.write_text("[client]\nuser=synthetic\n", encoding="utf-8")
    option.chmod(0o600)
    monkeypatch.setattr(sys, "argv", ["operator", "--option-file", str(option), "--receipt", str(tmp_path / "receipt"), *extra])
    monkeypatch.setattr(module, "_connect", lambda *args, **kwargs: pytest.fail("unexpected connection"))
    with pytest.raises(ValueError, match="explicit host or socket"):
        module.main()


def test_core_provision_rejects_wrong_schema_before_connection(tmp_path, monkeypatch):
    option = tmp_path / "client.cnf"
    option.write_text("[client]\nuser=synthetic\nhost=db.invalid\n", encoding="utf-8")
    option.chmod(0o600)
    monkeypatch.setattr(
        sys, "argv",
        ["operator", "--approve-production-schema", "--option-file", str(option),
         "--confirm-target", "wrong_schema", "--receipt", str(tmp_path / "receipt")],
    )
    monkeypatch.setattr(provision_core_schema, "_assert_empty_target", lambda *_: pytest.fail("unexpected connection"))
    with pytest.raises(SystemExit) as exc:
        provision_core_schema.main()
    assert exc.value.code == 2

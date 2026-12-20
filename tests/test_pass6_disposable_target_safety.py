"""Disposable rehearsal commands must not silently choose a host client file."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("module_name", "destination_flag"),
    [
        ("scripts.core_migration.validate_phase2b_disposable", "--receipt"),
        ("scripts.core_migration.rehearse_core_migrations_disposable", "--receipt"),
        ("scripts.core_migration.rehearse_partial_0004_incident", "--receipt-dir"),
    ],
)
def test_disposable_cli_requires_explicit_client_target(module_name, destination_flag, tmp_path, monkeypatch):
    module = importlib.import_module(module_name)
    monkeypatch.setattr(sys, "argv", ["rehearsal", destination_flag, str(tmp_path / "receipt")])
    monkeypatch.setattr(Path, "is_file", lambda self: False)
    monkeypatch.setattr(module, "_connect", lambda *a, **kw: pytest.fail("unexpected connection"))
    if hasattr(module, "_contains_target_reference"):
        monkeypatch.setattr(module, "_contains_target_reference", lambda _: False)
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert exc.value.code == 2


@pytest.mark.parametrize(
    "module_name",
    [
        "scripts.core_migration.rehearse_core_migrations_disposable",
        "scripts.core_migration.rehearse_partial_0004_incident",
    ],
)
def test_rehearsal_option_file_must_name_transport(module_name, tmp_path, monkeypatch):
    module = importlib.import_module(module_name)
    path = tmp_path / "synthetic.cnf"
    path.write_text("[client]\nuser=synthetic\n", encoding="utf-8")
    path.chmod(0o600)
    calls = []
    monkeypatch.setattr(module.mysql.connector, "connect", lambda **kw: calls.append(kw))
    with pytest.raises(ValueError, match="explicit host or socket"):
        module._connect(path)
    assert not calls
    path.write_text("[client]\nuser=synthetic\nhost=127.0.0.1\n", encoding="utf-8")
    module._connect(path)
    assert len(calls) == 1


def test_phase2b_requires_explicit_socket_even_with_option_file(tmp_path, monkeypatch):
    module = importlib.import_module("scripts.core_migration.validate_phase2b_disposable")
    option_file = tmp_path / "synthetic.cnf"
    option_file.write_text("[client]\nuser=synthetic\n", encoding="utf-8")
    monkeypatch.setattr(
        sys, "argv", ["rehearsal", "--receipt", str(tmp_path / "receipt"), "--option-file", str(option_file)]
    )
    monkeypatch.setattr(module, "_connect", lambda *a, **kw: pytest.fail("unexpected connection"))
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert exc.value.code == 2

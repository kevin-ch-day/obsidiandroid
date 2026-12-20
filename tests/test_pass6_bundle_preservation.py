from pathlib import Path

import pytest

from obsidiandroid.common.preserve_directory import publish_staged_directory
from obsidiandroid.pipeline.permission_trends import bundle_io


def test_latest_copy_failure_preserves_previous_bundle(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "new.txt").write_text("new", encoding="utf-8")
    root = tmp_path / "bundles"
    latest = root / "latest" / "permission_trends"
    latest.mkdir(parents=True)
    old = latest / "old.txt"
    old.write_text("old", encoding="utf-8")
    monkeypatch.setattr(bundle_io.app_config, "ENABLE_PERMISSION_TRENDS_LATEST_MIRROR", True)
    monkeypatch.setattr(bundle_io.output_paths, "bundles_root", lambda: root)

    def fail_copy(_source, destination, **_kwargs):
        (destination / "partial.txt").write_text("partial", encoding="utf-8")
        raise OSError("synthetic copy failure")

    monkeypatch.setattr(bundle_io.shutil, "copytree", fail_copy)
    assert bundle_io.copy_permission_bundle_to_latest(source) is None
    assert old.read_text(encoding="utf-8") == "old"
    stages = list(latest.parent.glob(".permission_trends.staging-*"))
    assert len(stages) == 1 and (stages[0] / "partial.txt").read_text() == "partial"


def test_failed_switch_restores_previous_directory(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "latest"
    target.mkdir()
    (target / "old.txt").write_text("old", encoding="utf-8")
    stage = tmp_path / "stage"
    stage.mkdir()
    original_rename = Path.rename

    def fail_stage(self, destination):
        if self == stage:
            raise OSError("synthetic publish failure")
        return original_rename(self, destination)

    monkeypatch.setattr(Path, "rename", fail_stage)
    with pytest.raises(OSError, match="synthetic publish"):
        publish_staged_directory(stage, target)
    assert (target / "old.txt").read_text(encoding="utf-8") == "old"


def test_successful_switch_keeps_recovery_copy(tmp_path: Path) -> None:
    target = tmp_path / "latest"
    target.mkdir()
    (target / "old.txt").write_text("old", encoding="utf-8")
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "new.txt").write_text("new", encoding="utf-8")
    previous = publish_staged_directory(stage, target)
    assert previous is not None
    assert (previous / "old.txt").read_text(encoding="utf-8") == "old"
    assert (target / "new.txt").read_text(encoding="utf-8") == "new"

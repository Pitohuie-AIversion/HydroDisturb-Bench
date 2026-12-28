"""Offline coverage of atomic directory publication for field samples and sequences."""

import os
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from hydro_disturb_bench import field_sampling as sampling


def _denied(code):
    error = PermissionError("simulated rename failure")
    error.winerror = code
    return error


@pytest.fixture
def publication(tmp_path, monkeypatch):
    stage = tmp_path / "临时目录📁"
    stage.mkdir()
    (stage / "report.json").write_bytes(b"verified")
    rename = Mock()
    wait = Mock()
    monkeypatch.setattr(sampling, "os", SimpleNamespace(name="nt", rename=rename))
    monkeypatch.setattr(sampling, "time", SimpleNamespace(sleep=wait))
    return stage, tmp_path / "output", rename, wait


@pytest.mark.parametrize("code", [5, 32, 33])
def test_temporary_windows_conflicts_retry_only_rename_under_the_same_lock(
    publication, monkeypatch, code
):
    stage, target, rename, wait = publication
    events = []

    @contextmanager
    def lock(path):
        assert path == target.parent / ".locks" / "output.lock"
        events.append("acquired")
        yield
        events.append("released")

    def attempt(src, dst):
        events.append("rename")
        if rename.call_count < 3:
            raise _denied(code)
        os.rename(src, dst)

    monkeypatch.setattr(sampling.bridge, "file_publish_lock", lock)
    rename.side_effect = attempt
    sampling._publish_directory(stage, target)
    assert events == ["acquired", "rename", "rename", "rename", "released"]
    assert rename.call_args_list == [call(stage, target)] * 3
    assert wait.call_args_list == [call(0.01), call(0.02)]
    assert not stage.exists() and (target / "report.json").read_bytes() == b"verified"


@pytest.mark.parametrize(
    ("failure", "attempts"),
    [
        (_denied(5), 5),
        (_denied(87), 1),
        (PermissionError("no Windows error code"), 1),
        (FileExistsError("destination raced"), 1),
        (FileNotFoundError("source disappeared"), 1),
    ],
)
def test_permanent_failure_keeps_staging_and_original_error(publication, failure, attempts):
    stage, target, rename, wait = publication
    rename.side_effect = failure
    with pytest.raises(type(failure)) as error:
        sampling._publish_directory(stage, target)
    assert error.value is failure
    assert rename.call_count == attempts and wait.call_count == attempts - 1
    assert not target.exists() and (stage / "report.json").read_bytes() == b"verified"


def test_concurrent_destination_created_during_backoff_is_preserved(publication):
    stage, target, rename, wait = publication
    rename.side_effect = _denied(32)
    wait.side_effect = lambda _: target.mkdir()
    with pytest.raises(FileExistsError):
        sampling._publish_directory(stage, target)
    rename.assert_called_once_with(stage, target)
    assert not list(target.iterdir()) and (stage / "report.json").is_file()


def test_posix_uses_atomic_noreplace_without_windows_retries(publication, monkeypatch):
    stage, target, rename, wait = publication
    monkeypatch.setattr(sampling.os, "name", "posix")
    publish = Mock(side_effect=_denied(5))
    monkeypatch.setattr(sampling.bridge, "_posix_rename_noreplace", publish)
    with pytest.raises(PermissionError):
        sampling._publish_directory(stage, target)
    publish.assert_called_once_with(stage, target)
    rename.assert_not_called()
    wait.assert_not_called()

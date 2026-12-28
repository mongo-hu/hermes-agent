"""A scalar digest is re-read from the project at each publication boundary."""

from dataclasses import replace
import hashlib
import os

import pytest

from tools.dfm.contracts import ArtifactRecord
from tools.dfm.errors import DFMError
from tools.dfm.runtime.jobs import JobManager


def descriptor(path, project):
    return ArtifactRecord(
        "field-a", "scalar_field", path.relative_to(project).as_posix(),
        "application/json", "now", run_id="run-a", logical_id="field-a",
        size_bytes=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
    )


@pytest.mark.parametrize("size", [0, 1, 262143, 262144, 262145, 1048576, 2097155])
def test_scalar_full_digest_is_compatible_with_partial_and_multiple_blocks(tmp_path, size):
    path = tmp_path / "field.json"
    path.write_bytes((b"abcdef" * (size // 6 + 1))[:size])
    original = descriptor(path, tmp_path)
    assert JobManager._validate_artifact(tmp_path, original) == original
    incomplete = replace(original, size_bytes=0, sha256="", logical_id=None)
    assert JobManager._validate_artifact(tmp_path, incomplete) == original


@pytest.mark.parametrize("cached", [True, False])
def test_scalar_same_size_same_time_replacement_is_always_rechecked(tmp_path, cached):
    path = tmp_path / "field.json"
    content = b"X" * 1048576 + b"A"
    path.write_bytes(content)
    record = descriptor(path, tmp_path)
    stamp = path.stat()
    assert JobManager._validate_artifact(tmp_path, record, allow_cached_geometry=cached) == record
    replacement = tmp_path / "updated.json"
    replacement.write_bytes(content[:-1] + b"B")
    os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    os.replace(replacement, path)
    with pytest.raises(DFMError) as exc:
        JobManager._validate_artifact(tmp_path, record, allow_cached_geometry=cached)
    assert exc.value.code == "artifact_invalid"


def test_scalar_size_path_and_run_ownership_are_checked_separately(tmp_path):
    project = tmp_path / "project"
    path = project / "runs" / "run-a" / "field.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"{}")
    original = descriptor(path, project)
    (tmp_path / "other.json").write_bytes(path.read_bytes())
    assert JobManager._validate_artifact(project, replace(original, run_id=None)) == original
    for damaged in (
        replace(original, size_bytes=3), replace(original, sha256="0" * 64),
        replace(original, run_id="run-b"), replace(original, relative_path="../other.json"),
        replace(original, relative_path=str(path)), replace(original, relative_path="missing.json"),
    ):
        with pytest.raises(DFMError) as exc:
            JobManager._validate_artifact(project, damaged, allow_cached_geometry=True)
        assert exc.value.code == "artifact_invalid"


def test_scalar_recheck_without_file_digest_still_verifies_contents(tmp_path, monkeypatch):
    path = tmp_path / "field.json"
    path.write_bytes(b"original")
    row = descriptor(path, tmp_path)
    monkeypatch.delattr(hashlib, "file_digest", raising=False)
    assert JobManager._validate_artifact(tmp_path, row) == row
    path.write_bytes(b"replaced")
    with pytest.raises(DFMError) as err:
        JobManager._validate_artifact(tmp_path, row)
    assert err.value.code == "artifact_invalid"

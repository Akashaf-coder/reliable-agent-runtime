"""Artifact 存储（ADR-0007 §2，M3-T2）。"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

from reliable_agent.domain.errors import ArtifactNotFoundError, DomainValidationError
from reliable_agent.domain.protocols import ArtifactStore
from reliable_agent.infrastructure.artifacts import (
    FileArtifactStore,
    InMemoryArtifactStore,
    format_artifact_ref,
    parse_artifact_ref,
)

REF_PATTERN = re.compile(r"^artifact:[0-9a-f]{64}$")


def test_ref_roundtrip() -> None:
    digest = hashlib.sha256(b"hello").hexdigest()

    ref = format_artifact_ref(digest)

    assert REF_PATTERN.match(ref)
    assert parse_artifact_ref(ref) == digest


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "artifact:",
        "artifact:abc",
        "artifact:" + "A" * 64,
        "../" + "a" * 64,
        "artifact:../" + "a" * 60,
        "sha256:" + "a" * 64,
    ],
)
def test_invalid_refs_are_rejected(bad: str) -> None:
    with pytest.raises(DomainValidationError):
        parse_artifact_ref(bad)


def test_format_rejects_bad_digest() -> None:
    with pytest.raises(DomainValidationError):
        format_artifact_ref("not-a-digest")


def test_memory_store_satisfies_protocol() -> None:
    assert isinstance(InMemoryArtifactStore(), ArtifactStore)


def test_file_store_satisfies_protocol(tmp_path: Path) -> None:
    assert isinstance(FileArtifactStore(tmp_path / "artifacts"), ArtifactStore)


async def test_memory_store_roundtrip_and_content_addressing() -> None:
    store = InMemoryArtifactStore()

    first = await store.put(b"same-content")
    second = await store.put(b"same-content")
    other = await store.put(b"other-content")

    assert first == second
    assert first != other
    assert await store.get(first) == b"same-content"
    assert await store.get(other) == b"other-content"


async def test_memory_store_missing_ref() -> None:
    store = InMemoryArtifactStore()
    missing = format_artifact_ref("0" * 64)

    with pytest.raises(ArtifactNotFoundError) as excinfo:
        await store.get(missing)

    assert excinfo.value.ref == missing


async def test_memory_store_rejects_invalid_ref() -> None:
    store = InMemoryArtifactStore()

    with pytest.raises(DomainValidationError):
        await store.get("artifact:../etc/passwd")


async def test_file_store_roundtrip_and_layout(tmp_path: Path) -> None:
    root = tmp_path / ".runtime" / "artifacts"
    store = FileArtifactStore(root)

    ref = await store.put(b"hello artifact", media_type="text/plain")
    digest = parse_artifact_ref(ref)

    assert REF_PATTERN.match(ref)
    assert (root / digest).read_bytes() == b"hello artifact"
    assert await store.get(ref) == b"hello artifact"


async def test_file_store_is_idempotent(tmp_path: Path) -> None:
    store = FileArtifactStore(tmp_path / "artifacts")

    first = await store.put(b"repeat")
    second = await store.put(b"repeat")

    assert first == second
    assert len(list((tmp_path / "artifacts").iterdir())) == 1


async def test_file_store_missing_artifact(tmp_path: Path) -> None:
    store = FileArtifactStore(tmp_path / "artifacts")
    missing = format_artifact_ref("0" * 64)

    with pytest.raises(ArtifactNotFoundError):
        await store.get(missing)


async def test_file_store_rejects_invalid_ref_without_touching_disk(tmp_path: Path) -> None:
    store = FileArtifactStore(tmp_path / "artifacts")

    with pytest.raises(DomainValidationError):
        await store.get("artifact:../../etc/passwd")

    assert not (tmp_path / "artifacts").exists()

"""Byte-level integrity primitives for generated prompt artifacts.

Digests in this module are labels for exact byte equality.  They are not
signatures, provenance, or an authorization decision.  Payload and whole-file
integrity are intentionally represented by separate records so a change to
Markdown framing cannot be confused with a change to the canonical payload.
"""

from __future__ import annotations

from dataclasses import dataclass
import errno
import hashlib
import os
from pathlib import Path
import stat
import sys
import tempfile
from typing import Any, Callable, Mapping

from .paths import PathSafetyError, _macos_root_alias, assert_directory_ancestors, assert_regular_output


class IntegrityError(ValueError):
    """Raised when integrity metadata or bytes do not match."""


DigestMismatch = IntegrityError


def sha256_digest(data: bytes | bytearray | memoryview) -> str:
    """Return a stable, explicitly typed SHA-256 digest label."""

    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise IntegrityError("digest input must be bytes")
    return "sha256:" + hashlib.sha256(bytes(data)).hexdigest()


def validate_digest(value: str) -> str:
    if not isinstance(value, str) or len(value) != len("sha256:") + 64:
        raise IntegrityError(f"invalid SHA-256 digest: {value!r}")
    if not value.startswith("sha256:") or any(char not in "0123456789abcdef" for char in value[7:]):
        raise IntegrityError(f"invalid SHA-256 digest: {value!r}")
    return value


@dataclass(frozen=True)
class IntegrityRecord:
    """Exact byte count and digest for one byte sequence."""

    byte_count: int
    digest: str

    def __post_init__(self) -> None:
        if not isinstance(self.byte_count, int) or isinstance(self.byte_count, bool) or self.byte_count < 0:
            raise IntegrityError("byte_count must be a non-negative integer")
        validate_digest(self.digest)

    @property
    def bytes(self) -> int:
        return self.byte_count

    @property
    def sha256(self) -> str:
        return self.digest

    def to_dict(self) -> dict[str, Any]:
        return {"bytes": self.byte_count, "sha256": self.digest}

    @classmethod
    def from_bytes(cls, data: bytes) -> "IntegrityRecord":
        return cls(len(data), sha256_digest(data))

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "IntegrityRecord":
        if set(value) != {"bytes", "sha256"}:
            raise IntegrityError("integrity record has unknown or missing fields")
        return cls(value["bytes"], value["sha256"])

    def verify(self, data: bytes) -> None:
        actual = IntegrityRecord.from_bytes(data)
        if actual != self:
            raise IntegrityError(
                f"integrity mismatch: expected {self.digest}/{self.byte_count}, "
                f"got {actual.digest}/{actual.byte_count}"
            )


FileIntegrity = IntegrityRecord


def integrity_for_bytes(data: bytes) -> IntegrityRecord:
    return IntegrityRecord.from_bytes(data)


def payload_and_file_integrity(payload: bytes, whole_file: bytes) -> dict[str, Any]:
    """Return deliberately separate payload and whole-file fields."""

    payload_record = IntegrityRecord.from_bytes(payload)
    whole_record = IntegrityRecord.from_bytes(whole_file)
    return {
        "payload_bytes": payload_record.byte_count,
        "payload_sha256": payload_record.digest,
        "whole_file_bytes": whole_record.byte_count,
        "whole_file_sha256": whole_record.digest,
    }


def verify_integrity(data: bytes, expected: IntegrityRecord | Mapping[str, Any]) -> IntegrityRecord:
    record = expected if isinstance(expected, IntegrityRecord) else IntegrityRecord.from_dict(expected)
    record.verify(data)
    return record


def read_file_integrity(path: str | os.PathLike[str], *, reject_links: bool = True) -> IntegrityRecord:
    target = Path(path)
    if not target.exists() or target.is_symlink() or not target.is_file():
        raise IntegrityError(f"not a regular file: {target}")
    stat = target.lstat()
    if reject_links and stat.st_nlink != 1:
        raise IntegrityError(f"file has unexpected hard links: {target}")
    return IntegrityRecord.from_bytes(target.read_bytes())


_UNSUPPORTED_LINK = {errno.EPERM, errno.EMLINK, errno.EXDEV, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP}


def _rename_noreplace(source: Path, target: Path) -> bool:
    """Use a native exclusive rename when the platform and volume offer it."""

    if os.name == "nt":
        source.rename(target)
        return True
    if sys.platform not in {"darwin", "linux"}:
        return False

    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    old, new = os.fsencode(source), os.fsencode(target)
    if sys.platform == "darwin":
        rename = getattr(libc, "renamex_np", None)
        if rename is None:
            return False
        rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        result = rename(old, new, 0x4)  # RENAME_EXCL
    else:
        rename = getattr(libc, "renameat2", None)
        if rename is None:
            return False
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        result = rename(-100, old, -100, new, 1)  # AT_FDCWD, RENAME_NOREPLACE
    if result == 0:
        return True
    error = ctypes.get_errno()
    if error in {errno.EINVAL, errno.EXDEV, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP}:
        return False
    raise OSError(error, os.strerror(error), target)


def publish_new_file(temporary: Path, target: Path) -> bool:
    """Publish without replacement, or report that neither method works."""

    assert_directory_ancestors(target)
    try:
        os.link(temporary, target)
    except (AttributeError, NotImplementedError):
        pass
    except OSError as exc:
        if exc.errno not in _UNSUPPORTED_LINK:
            raise
    else:
        temporary.unlink()
        return True
    assert_directory_ancestors(target)
    return _rename_noreplace(temporary, target)


def discard_temporary_file(path: Path, original: os.stat_result | None) -> None:
    # An exclusively created name is known even if its initial fstat failed.
    try:
        if original is None or os.path.samestat(original, path.lstat()):
            path.unlink()
    except FileNotFoundError:
        pass


def verify_file_integrity(
    path: str | os.PathLike[str],
    expected: IntegrityRecord | Mapping[str, Any],
    *,
    reject_links: bool = True,
) -> IntegrityRecord:
    actual = read_file_integrity(path, reject_links=reject_links)
    expected_record = expected if isinstance(expected, IntegrityRecord) else IntegrityRecord.from_dict(expected)
    if actual != expected_record:
        raise IntegrityError(f"integrity mismatch for {path}")
    return actual


def fsync_directory(directory: Path) -> None:
    """Flush a published entry when the directory can be opened for reading."""

    try:
        directory_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except PermissionError:
        return
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def release_lock_file(fd: int, path: Path) -> None:
    """Close a held lock file and remove it unless another one replaced it."""

    try:
        held = os.path.samestat(os.fstat(fd), os.lstat(path))
    except FileNotFoundError:
        held = False
    finally:
        os.close(fd)
    if held:
        path.unlink(missing_ok=True)


def _output_version(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def atomic_write_bytes(
    path: str | os.PathLike[str],
    data: bytes,
    *,
    replace: bool = False,
    mode: int = 0o444,
    expected: bytes | None = None,
    replacement_mode: Callable[[int, Path], int] | None = None,
    _record_publication: Callable[[os.stat_result], None] | None = None,
) -> IntegrityRecord:
    """Write bytes using a same-directory temporary and atomic replacement.

    The target is checked before any write.  Existing symlink and hard-linked
    files are rejected even when replacement was requested. With expected
    bytes, serialize cooperating replacements and verify the preimage again
    before publishing. A replacement mode policy can inspect the locked file.
    """

    if not isinstance(data, bytes):
        raise IntegrityError("atomic_write_bytes requires bytes")
    supplied = Path(path)
    target = _macos_root_alias(supplied)
    if target != supplied and ".." in supplied.parts:
        raise PathSafetyError("symlink path component before parent traversal")
    parent = target.parent
    assert_directory_ancestors(target)
    if not parent.exists() or not parent.is_dir() or parent.is_symlink():
        raise PathSafetyError(f"output parent is not a real directory: {parent}")
    assert_regular_output(target, allow_existing=replace)
    fd: int | None = None
    temporary: Path | None = None
    temporary_info: os.stat_result | None = None
    current = None
    try:
        if replace and expected is not None:
            try:
                from fcntl import LOCK_EX, LOCK_NB, flock
            except ImportError as exc:
                raise IntegrityError("cannot lock existing output on this platform") from exc

            flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
            current = os.fdopen(os.open(target, flags), "rb")
            flock(current, LOCK_EX | LOCK_NB)
            original = os.fstat(current.fileno())
            if (
                not stat.S_ISREG(original.st_mode)
                or original.st_nlink != 1
                or _output_version(target.lstat()) != _output_version(original)
                or current.read(len(expected) + 1) != expected
            ):
                raise IntegrityError(f"output changed before publication: {target}")
        if current is not None and replacement_mode is not None:
            mode = replacement_mode(current.fileno(), parent)
        assert_directory_ancestors(target)
        fd, temporary_name = tempfile.mkstemp(prefix=".prompt-write-", dir=str(parent))
        temporary = Path(temporary_name)
        temporary_info = os.fstat(fd)
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb", closefd=True) as stream:
            fd = None
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if temporary.is_symlink() or temporary.stat().st_nlink != 1:
            raise IntegrityError("temporary output target changed unexpectedly")
        if current is not None and _output_version(target.lstat()) != _output_version(original):
            raise IntegrityError(f"output changed before publication: {target}")
        if replace or not publish_new_file(temporary, target):
            assert_directory_ancestors(target)
            assert_regular_output(target, allow_existing=replace)
            os.replace(temporary, target)
        temporary = None
        if _record_publication is not None:
            _record_publication(temporary_info)
        fsync_directory(parent)
    except BaseException:
        if fd is not None:
            os.close(fd)
        if temporary is not None:
            discard_temporary_file(temporary, temporary_info)
        raise
    finally:
        if current is not None:
            current.close()
    return IntegrityRecord.from_bytes(data)


# Short aliases are useful to library users without weakening the explicit
# names used by manifest generation.
digest_bytes = sha256_digest
compute_integrity = integrity_for_bytes

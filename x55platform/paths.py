"""Save-path normalization, identity and overlap checks.

The X55 target is POSIX (ext4/exFAT), even though the offline prototype runs on
Windows.  Therefore lexical normalization is done in POSIX style on forwarded
slashes; Windows path separators are accepted and folded to ``/`` for safety.

Three notions are kept separate:

* declared path  : the config's ``save_root`` (logical location)
* actual path    : optional ``save_root_actual`` observed from the engine
* real identity  : declared/actual after lexical normalization, optional
                   virtual symlinks and ``realpath`` against a base directory

Only the real identity is used to detect duplicate or overlapping save roots.
"""
from __future__ import annotations

import os
import posixpath
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping


class SavePathError(ValueError):
    pass


def normalize_logical_path(raw: str) -> str:
    """Lexically normalize a POSIX-style save path.

    Accepts backslashes as separators (from Windows-authored configs), collapses
    repeated slashes and ``.``/``..``, removes trailing slashes.  Does not touch
    the filesystem.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise SavePathError("save path must be a non-empty string")
    s = raw.replace("\\", "/")
    while s.startswith("//"):
        s = s[1:]
    norm = posixpath.normpath(s)
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")
    if norm == "":
        norm = "."
    return norm


def is_absolute_path(path: str) -> bool:
    return normalize_logical_path(path).startswith("/")


def _join_identity(base: str, rel: str) -> str:
    return normalize_logical_path(posixpath.join(base, rel))


def _under_parent(path: str, parent: str) -> bool:
    if path == parent:
        return True
    if parent == "/":
        return path.startswith("/")
    if parent == ".":
        return not path.startswith("/") and path != "."
    return path.startswith(parent.rstrip("/") + "/")


def paths_overlap(a: str, b: str) -> bool:
    """Return True when two canonical paths are equal or one contains the other."""
    a = normalize_logical_path(a)
    b = normalize_logical_path(b)
    return _under_parent(a, b) or _under_parent(b, a)


@dataclass(frozen=True)
class PathIdentity:
    raw: str
    lexical: str
    canonical: str
    absolute: str | None
    real: str | None
    absolute_flag: bool
    alias_applied: bool = False

    def keys(self) -> tuple[str, ...]:
        """All comparable keys, structured enough for case-fold collision checks."""
        keys = {self.canonical}
        if self.lexical:
            keys.add(self.lexical)
        if self.absolute:
            keys.add(self.absolute)
        if self.real:
            keys.add(self.real)
        return tuple(sorted(keys))


class PathResolver:
    """Resolve declared/actual save paths to comparable identities.

    Parameters
    ----------
    base_dir:
        Optional directory against which relative save paths are resolved.  When
        a resolved path exists on the local filesystem, ``realpath`` is used so
        symlink aliases compare equal.  On X55 this would be the audited storage
        root (for example ``/storage/x55-port-tests``) in a real probe.
    virtual_symlinks:
        Optional deterministic alias map for tests or offline audit snapshots:
        ``{"saves/link": "saves/real"}``.  Longest prefix wins; chains are
        followed with a small cycle guard.
    case_insensitive_fold:
        Always compute a case-fold companion key in addition to exact keys so
        case-only collisions can be rejected as ambiguous, independent of host
        OS filesystem semantics.
    """

    def __init__(
        self,
        base_dir: str | os.PathLike[str] | None = None,
        virtual_symlinks: Mapping[str, str] | None = None,
    ) -> None:
        self.base_dir: str | None = None
        if base_dir is not None:
            self.base_dir = str(Path(base_dir).resolve()).replace("\\", "/")
        self.virtual_symlinks: dict[str, str] = {}
        if virtual_symlinks:
            for k, v in virtual_symlinks.items():
                self.virtual_symlinks[normalize_logical_path(k)] = normalize_logical_path(v)

    def _apply_virtual_symlinks(self, path: str) -> tuple[str, bool]:
        if not self.virtual_symlinks:
            return path, False
        cur = path
        applied = False
        for _ in range(8):
            changed = False
            for src in sorted(self.virtual_symlinks, key=len, reverse=True):
                dst = self.virtual_symlinks[src]
                if cur == src:
                    cur = dst
                    changed = applied = True
                    break
                if cur.startswith(src.rstrip("/") + "/"):
                    cur = dst.rstrip("/") + "/" + cur[len(src.rstrip("/")) + 1 :]
                    changed = applied = True
                    break
            if not changed:
                break
        return normalize_logical_path(cur), applied

    def identity(self, raw: str) -> PathIdentity:
        lexical = normalize_logical_path(raw)
        absolute_flag = lexical.startswith("/")
        cur = lexical

        # Match aliases written relative to the logical root first (e.g.
        # saves/link -> saves/real), then try aliases expressed against the
        # absolute base-joined path.
        alias_applied = False
        if self.virtual_symlinks and not absolute_flag:
            cur, alias_applied = self._apply_virtual_symlinks(cur)
            absolute_flag = cur.startswith("/")
        if self.virtual_symlinks and not alias_applied and self.base_dir and not absolute_flag:
            joined = _join_identity(self.base_dir, cur)
            mapped, applied = self._apply_virtual_symlinks(joined)
            if applied:
                cur = mapped
                alias_applied = True
                absolute_flag = cur.startswith("/")

        absolute: str | None = None
        real: str | None = None
        candidate: Path | None = None
        if absolute_flag:
            absolute = normalize_logical_path(cur)
            candidate = Path(absolute)
        elif self.base_dir:
            absolute = _join_identity(self.base_dir, cur)
            candidate = Path(absolute)

        if candidate is not None:
            try:
                if candidate.exists():
                    real = str(candidate.resolve(strict=False)).replace("\\", "/")
                    if real.startswith("//"):
                        real = "/" + real.lstrip("/")
            except OSError:
                real = None

        canonical = real or absolute or cur
        return PathIdentity(
            raw=raw,
            lexical=lexical,
            canonical=normalize_logical_path(canonical),
            absolute=absolute,
            real=real,
            absolute_flag=absolute_flag or bool(self.base_dir),
            alias_applied=alias_applied,
        )


@dataclass(frozen=True)
class PathAuditEntry:
    game_id: str
    host_id: str
    declared: str | None
    actual: str | None
    declared_identity: PathIdentity | None
    actual_identity: PathIdentity | None
    verified: bool
    status: str


def identities_conflict(a: PathIdentity, b: PathIdentity) -> tuple[bool, str | None]:
    """Compare two save-path identities; return (conflict, reason).

    - equal canonical -> duplicate
    - one ancestor of other -> overlap
    - case-fold equal but exact different -> ambiguous case collision
    """
    ca, cb = a.canonical.casefold(), b.canonical.casefold()
    if a.canonical == b.canonical:
        return True, "duplicate"
    if ca == cb:
        return True, "case_collision"
    if paths_overlap(a.canonical, b.canonical) or paths_overlap(ca, cb):
        return True, "overlap"
    return False, None


def validate_declared_vs_actual(
    declared: PathIdentity | None, actual: PathIdentity | None
) -> tuple[bool, str | None]:
    """Check declared vs engine-actual.  Returns (consistent, mismatch_reason)."""
    if declared is None or actual is None:
        return True, None
    if declared.canonical == actual.canonical:
        return True, None
    if declared.canonical.casefold() == actual.canonical.casefold():
        return False, "case_collision"
    # If declared is a parent directory of the engine-written directory, that
    # is not the same save root; it must be fixed, not silently accepted.
    if paths_overlap(declared.canonical, actual.canonical):
        return False, "overlap"
    return False, "mismatch"

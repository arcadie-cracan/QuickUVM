"""
Template cache — Jinja's compiled templates, kept between runs.

Compiling the templates is most of what a run of `generate` or `status` does, and the
result is the same every time. It is kept in the user's own cache folder, and only as
a convenience: whatever goes wrong with it — no home folder, a folder that is read
only or somebody else's, a damaged file, a full disk — the templates are compiled as
they were before.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import jinja2
from jinja2 import BytecodeCache, FileSystemBytecodeCache
from jinja2.bccache import Bucket

from . import __version__


class _Quiet(FileSystemBytecodeCache):
    """Jinja's own cache on disk — a file is written aside and renamed, so several
    runs at once never read half of one — that never makes a run fail."""

    def load_bytecode(self, bucket: Bucket) -> None:
        try:
            super().load_bytecode(bucket)
        except Exception:  # what a damaged file raises is up to pickle
            bucket.reset()

    def dump_bytecode(self, bucket: Bucket) -> None:
        try:
            super().dump_bytecode(bucket)
        except Exception:
            pass


def _user_cache_dir() -> Path | None:
    """Where this platform keeps a user's caches, or None when it does not say."""
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        return Path(local) if local and Path(local).is_absolute() else None
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg and Path(xdg).is_absolute():  # the specification: a relative one is void
        return Path(xdg)
    home = Path.home()
    return home / ("Library/Caches" if sys.platform == "darwin" else ".cache")


def _is_ours(folder: Path) -> bool:
    """Is `folder` a real folder of this user's that nobody else can write in? What is
    read from it is run, so one that another account can fill is not used."""
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode):
        return False
    if not hasattr(os, "getuid"):  # Windows: LOCALAPPDATA is the user's by its rights
        return True
    return info.st_uid == os.getuid() and not info.st_mode & 0o022


def template_cache(options: str) -> BytecodeCache | None:
    """The cache of the compiled templates, or None to do without.

    A folder for each version of QuickUVM and of Jinja, and for each set of `options`
    of the environment: those are compiled into the code and are no part of the key
    Jinja looks a template up by (its path, and a checksum of its text)."""
    try:
        base = _user_cache_dir()
        if base is None:
            return None
        ours = base / "quick-uvm"
        folder = ours / f"{__version__}-jinja{jinja2.__version__}-{options}"
        for each in (ours, folder):
            each.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not _is_ours(each):
                return None
        return _Quiet(str(folder))
    except (OSError, RuntimeError, ValueError):
        return None

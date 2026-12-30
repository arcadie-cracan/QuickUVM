"""The compiled templates kept between runs: the same text, and never a failure."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from jinja2.bccache import bc_magic

from quick_uvm import __version__, template_cache
from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig

ROOT = Path(__file__).resolve().parent.parent
CONFIG = {
    "project": {"name": "d"},
    "dut": {"name": "d", "reset": ""},
    "agents": [
        {
            "name": "a",
            "interface": "a_if",
            "sequence_item": "a_item",
            "ports": {"inputs": [{"name": "x"}], "outputs": [{"name": "y"}]},
        }
    ],
}


def _bench() -> dict[str, str]:
    gen = Generator(ProjectConfig.model_validate(CONFIG))
    return {spec.output: gen.render(spec) for spec in gen.files_to_generate()}


@pytest.fixture
def base(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(template_cache, "_user_cache_dir", lambda: tmp_path / "cache")
    return tmp_path / "cache"


def _files(base: Path) -> list[Path]:
    return sorted(base.glob("quick-uvm/*/*.cache"))


def test_the_text_is_the_same_with_and_without(base, monkeypatch):
    monkeypatch.setattr(template_cache, "_user_cache_dir", lambda: None)
    without = _bench()
    assert not base.exists()
    monkeypatch.setattr(template_cache, "_user_cache_dir", lambda: base)
    cold, warm = _bench(), _bench()
    assert cold == warm == without
    folders = [p.name for p in (base / "quick-uvm").iterdir()]
    assert len(folders) == 1 and folders[0].startswith(f"{__version__}-jinja")


def test_a_second_run_compiles_nothing(base, monkeypatch):
    _bench()
    written = {p: p.stat().st_mtime_ns for p in _files(base)}
    assert written
    from jinja2 import Environment

    def compiled(*args, **kwargs):
        raise AssertionError("a template was compiled again")

    monkeypatch.setattr(Environment, "compile", compiled)
    _bench()
    assert {p: p.stat().st_mtime_ns for p in _files(base)} == written


@pytest.mark.parametrize("junk", [b"", b"junk", "half"])
def test_a_damaged_file_is_compiled_again(base, junk):
    want = _bench()
    for path in _files(base):
        data = path.read_bytes()
        # cut right after Jinja's own mark, where reading it raises
        path.write_bytes(data[: len(bc_magic) + 3] if junk == "half" else junk)
    assert _bench() == want
    assert _bench() == want


def test_a_folder_that_cannot_be_made_is_done_without(tmp_path, monkeypatch):
    (tmp_path / "file").write_text("")
    monkeypatch.setattr(template_cache, "_user_cache_dir", lambda: tmp_path / "file")
    assert template_cache.template_cache("x") is None
    assert _bench()

    def no_home():
        raise RuntimeError("no home")

    monkeypatch.setattr(template_cache, "_user_cache_dir", no_home)
    assert template_cache.template_cache("x") is None


def test_a_folder_that_goes_away_meanwhile(base):
    gen = Generator(ProjectConfig.model_validate(CONFIG))
    for path in (base / "quick-uvm").iterdir():
        path.rmdir()
    assert [gen.render(s) for s in gen.files_to_generate()]


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX rights")
def test_a_folder_others_can_write_in_is_not_used(base):
    (base / "quick-uvm").mkdir(parents=True)
    (base / "quick-uvm").chmod(0o777)
    assert template_cache.template_cache("x") is None


def test_a_relative_folder_is_not_used(monkeypatch):
    # it would be made in whatever folder the command runs from
    for name in ("LOCALAPPDATA", "XDG_CACHE_HOME"):
        monkeypatch.setenv(name, "here")
    found = template_cache._user_cache_dir()
    assert found is None or found.is_absolute()


def test_several_processes_at_once(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"] = str(tmp_path)
    if sys.platform == "darwin":
        env["HOME"] = str(tmp_path)
    code = "from tests.test_template_cache import _bench; print(len(_bench()))"
    runs = [
        subprocess.Popen(
            [sys.executable, "-c", code], env=env, cwd=ROOT, stdout=subprocess.PIPE
        )
        for _ in range(3)
    ]
    assert {r.communicate()[0].strip() for r in runs} == {b"23"}
    assert not list(tmp_path.rglob("*.tmp"))

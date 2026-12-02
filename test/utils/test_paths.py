import os
import stat

import pytest

from pyjabber.utils import paths


@pytest.fixture
def no_home(monkeypatch):
    for name in (paths.HOME_ENV, "XDG_DATA_HOME", "LOCALAPPDATA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", "/home/alice")
    monkeypatch.setenv("USERPROFILE", "/home/alice")


def test_pyjabber_home_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path / "data"))
    assert paths.data_dir() == str(tmp_path / "data")
    assert paths.default_cert_path() == os.path.join(str(tmp_path / "data"), "certs")


@pytest.mark.skipif(os.name == "nt", reason="POSIX home directory layout")
@pytest.mark.parametrize(
    "platform, expected",
    [
        ("linux", "/home/alice/.local/share/pyjabber"),
        ("freebsd14", "/home/alice/.local/share/pyjabber"),
        ("darwin", "/home/alice/Library/Application Support/pyjabber"),
    ],
)
def test_data_dir_per_platform(no_home, monkeypatch, platform, expected):
    monkeypatch.setattr(paths.sys, "platform", platform)
    assert paths.data_dir() == expected


@pytest.mark.skipif(os.name == "nt", reason="POSIX home directory layout")
def test_data_dir_follows_xdg(no_home, monkeypatch):
    monkeypatch.setattr(paths.sys, "platform", "linux")
    monkeypatch.setenv("XDG_DATA_HOME", "/data")
    assert paths.data_dir() == "/data/pyjabber"


def test_data_dir_windows(no_home, monkeypatch):
    monkeypatch.setattr(paths.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", os.path.join("C:", "Local"))
    assert paths.data_dir() == os.path.join("C:", "Local", "pyjabber")


def test_default_path_is_not_in_the_package(no_home):
    package = os.path.dirname(os.path.dirname(os.path.abspath(paths.__file__)))
    assert not paths.default_cert_path().startswith(package)


def test_make_private_dir(tmp_path):
    path = tmp_path / "a" / "certs"
    paths.make_private_dir(str(path))
    paths.make_private_dir(str(path))  # already there
    assert path.is_dir()
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o700

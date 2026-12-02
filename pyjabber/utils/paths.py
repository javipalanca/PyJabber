"""Directories where pyjabber keeps its data, outside of the installed package."""

import os
import sys

APP_NAME = "pyjabber"
# Overrides the data directory (e.g. in containers, or to keep several servers apart)
HOME_ENV = "PYJABBER_HOME"


def data_dir() -> str:
    """
    The data directory of pyjabber for the current user:

    - ``$PYJABBER_HOME``, if set.
    - Linux and other Unix: ``$XDG_DATA_HOME/pyjabber`` (``~/.local/share/pyjabber``).
    - macOS: ``~/Library/Application Support/pyjabber``.
    - Windows: ``%LOCALAPPDATA%\\pyjabber``.
    """
    home = os.environ.get(HOME_ENV)
    if home:
        return os.path.abspath(os.path.expanduser(home))

    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser(
            os.path.join("~", "AppData", "Local")
        )
    elif sys.platform == "darwin":
        base = os.path.expanduser(os.path.join("~", "Library", "Application Support"))
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser(
            os.path.join("~", ".local", "share")
        )
    return os.path.join(base, APP_NAME)


def default_cert_path() -> str:
    """Directory of the local CA and the generated host certificates."""
    return os.path.join(data_dir(), "certs")


def make_private_dir(path: str):
    """Creates ``path`` (and its parents) readable only by the owner, if missing."""
    os.makedirs(path, mode=0o700, exist_ok=True)

"""The mailbox's app password, kept in a file only the owner's account can read.

A file, not the desktop's password store, so the program can run as a
background service when nobody is signed in to the desktop.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

from . import config


def password_path() -> Path:
	return config.config_path().parent / "app-password"


def save_password(password: str) -> Path:
	path = password_path()
	path.parent.mkdir(parents=True, exist_ok=True)
	with contextlib.suppress(OSError):
		os.chmod(path.parent, 0o700)
	tmp = path.with_suffix(".tmp")
	with contextlib.suppress(FileNotFoundError):
		tmp.unlink()
	fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
	with os.fdopen(fd, "w", encoding="utf-8") as f:
		f.write(password)
	tmp.replace(path)
	return path


def load_password() -> str | None:
	try:
		return password_path().read_text(encoding="utf-8").strip() or None
	except FileNotFoundError:
		return None


def clean(app_password: str) -> str:
	"""Google shows app passwords in groups of four; the spaces aren't part of it."""
	return "".join(app_password.split())

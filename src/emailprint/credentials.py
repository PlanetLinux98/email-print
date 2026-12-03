"""Secrets kept in files only the owner's account can read: the mailbox's app
password, and the settings page's key.

Files, not the desktop's password store, so the program can run as a
background service when nobody is signed in to the desktop.
"""

from __future__ import annotations

import contextlib
import os
import secrets
from pathlib import Path

from . import config


def password_path() -> Path:
	return config.config_path().parent / "app-password"


def save_password(password: str) -> Path:
	return _save_private(password_path(), password)


def _save_private(path: Path, text: str) -> Path:
	path.parent.mkdir(parents=True, exist_ok=True)
	with contextlib.suppress(OSError):
		os.chmod(path.parent, 0o700)
	tmp = path.with_suffix(".tmp")
	with contextlib.suppress(FileNotFoundError):
		tmp.unlink()
	fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
	with os.fdopen(fd, "w", encoding="utf-8") as f:
		f.write(text)
	tmp.replace(path)
	return path


def load_password() -> str | None:
	try:
		return password_path().read_text(encoding="utf-8").strip() or None
	except FileNotFoundError:
		return None


def settings_key() -> str:
	"""The key to the settings page, made the first time it's needed."""
	path = config.config_path().parent / "settings-key"
	try:
		if key := path.read_text(encoding="utf-8").strip():
			return key
	except FileNotFoundError:
		pass
	key = secrets.token_urlsafe(24)
	_save_private(path, key)
	return key


def clean(app_password: str) -> str:
	"""Google shows app passwords in groups of four; the spaces aren't part of it."""
	return "".join(app_password.split())

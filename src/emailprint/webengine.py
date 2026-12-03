"""The web engine used to lay out formatted (HTML) emails: Google's headless
Chrome ("chrome-headless-shell", from Chrome for Testing).

It's a separate, optional download kept in the program's own folder. It isn't a
browser anyone uses, and it doesn't touch any browser on the computer.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import platform
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

from . import config

VERSIONS_URL = "https://googlechromelabs.github.io/chrome-for-testing/last-known-good-versions-with-downloads.json"


class EngineError(Exception):
	pass


def _quiet(_: str) -> None:
	pass


def platform_name() -> str | None:
	system, machine = platform.system(), platform.machine().lower()
	if system == "Linux":
		return {"x86_64": "linux64", "amd64": "linux64", "aarch64": "linux-arm64", "arm64": "linux-arm64"}.get(machine)
	if system == "Darwin":
		return "mac-arm64" if machine == "arm64" else "mac-x64"
	if system == "Windows":
		return "win64" if machine.endswith("64") else "win32"
	return None


def folder() -> Path:
	return config.data_dir() / "web-engine"


def _exe_name() -> str:
	return "chrome-headless-shell.exe" if platform.system() == "Windows" else "chrome-headless-shell"


def installed_path() -> str | None:
	"""The installed engine's program, or None."""
	for path in sorted(folder().glob(f"*/*/{_exe_name()}"), reverse=True):
		if os.access(path, os.X_OK):
			return str(path)
	return None


def installed_version() -> str | None:
	path = installed_path()
	return Path(path).parent.parent.name if path else None


def latest() -> tuple[str, str, int | None]:
	"""(version, download address, size in bytes) of the current stable engine for this computer."""
	name = platform_name()
	if not name:
		raise EngineError("there's no web engine download for this kind of computer")
	with urllib.request.urlopen(VERSIONS_URL, timeout=30) as r:
		stable = json.load(r)["channels"]["Stable"]
	url = next((d["url"] for d in stable["downloads"]["chrome-headless-shell"] if d["platform"] == name), None)
	if not url:
		raise EngineError(f"no web engine download for {name}")
	size = None
	head = urllib.request.Request(url, method="HEAD")
	with contextlib.suppress(OSError, ValueError), urllib.request.urlopen(head, timeout=30) as r:
		size = int(r.headers["Content-Length"])
	return stable["version"], url, size


def install(progress: Callable[[str], None] = _quiet) -> str:
	"""Download and unpack the current engine. Returns the path to its program."""
	version, url, size = latest()
	target = folder() / version
	exe = installed_path()
	if exe and Path(exe).is_relative_to(target):
		progress(f"The web engine is already up to date (version {version}).")
		return exe
	folder().mkdir(parents=True, exist_ok=True)
	with tempfile.TemporaryDirectory(dir=folder(), prefix=".download-") as tmp:
		archive = Path(tmp) / "engine.zip"
		progress(f"Downloading the web engine, version {version}" + (f" ({size / 1e6:.0f} MB)" if size else "") + "...")
		md5 = hashlib.md5(usedforsecurity=False)
		expected = None
		with urllib.request.urlopen(url, timeout=60) as r, open(archive, "wb") as f:
			for value in r.headers.get_all("x-goog-hash") or []:
				if value.startswith("md5="):
					expected = base64.b64decode(value[4:])
			done, step = 0, 0
			while chunk := r.read(1 << 20):
				f.write(chunk)
				md5.update(chunk)
				done += len(chunk)
				if size and done * 4 // size > step:
					step = done * 4 // size
					progress(f"{step * 25}% downloaded")
		if expected and md5.digest() != expected:
			raise EngineError("the download was damaged; please try again")
		progress("Unpacking...")
		unpacked = Path(tmp) / "unpacked"
		_extract(archive, unpacked)
		staged = Path(tmp) / version
		unpacked.rename(staged)
		if target.exists():
			shutil.rmtree(target)
		staged.rename(target)
	for old in folder().iterdir():
		if old.is_dir() and old != target and not old.name.startswith("."):
			shutil.rmtree(old, ignore_errors=True)
	exe = installed_path()
	if not exe:
		raise EngineError("the web engine didn't unpack as expected")
	try:
		subprocess.run([exe, "--version"], capture_output=True, timeout=60, check=True)
	except (OSError, subprocess.SubprocessError) as e:
		raise EngineError(f"the web engine was downloaded but won't start: {e}") from e
	return exe


def _extract(archive: Path, dest: Path) -> None:
	"""Unpack a zip, keeping every file inside dest and restoring the 'can run' permission."""
	dest.mkdir(parents=True)
	root = dest.resolve()
	with zipfile.ZipFile(archive) as z:
		for info in z.infolist():
			path = (dest / info.filename).resolve()
			if not path.is_relative_to(root):
				raise EngineError("the download contains unexpected file paths")
			if info.is_dir():
				path.mkdir(parents=True, exist_ok=True)
				continue
			path.parent.mkdir(parents=True, exist_ok=True)
			with z.open(info) as src, open(path, "wb") as out:
				shutil.copyfileobj(src, out)
			mode = (info.external_attr >> 16) & 0o777
			if mode & 0o111:
				path.chmod(0o755)


def remove() -> bool:
	if folder().exists():
		shutil.rmtree(folder())
		return True
	return False

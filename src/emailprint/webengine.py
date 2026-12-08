"""The web engine used to lay out formatted (HTML) emails: Google's headless
Chrome ("chrome-headless-shell", from Chrome for Testing).

It's a separate, optional download kept in the program's own folder. It isn't a
browser anyone uses, and it doesn't touch any browser on the computer.

Its sandbox, which keeps each email's page apart from the rest of the computer,
is built on user namespaces. Ubuntu 23.10 and newer let a program use them only
if an AppArmor profile allows it, and Ubuntu's profiles are for the browsers it
knows, so the engine stops at once ("No usable sandbox!"). The fix is a profile
for the engine's own program, as Chromium's documentation describes
(docs/security/apparmor-userns-restrictions.md), rather than turning Ubuntu's
setting off for the whole computer or the engine's sandbox off.
"""

from __future__ import annotations

import base64
import contextlib
import getpass
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

from . import config

VERSIONS_URL = "https://googlechromelabs.github.io/chrome-for-testing/last-known-good-versions-with-downloads.json"
# Whether only programs with an AppArmor profile that allows it may use user namespaces.
RESTRICTION = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
PROFILES = Path("/etc/apparmor.d")
NO_SANDBOX = "No usable sandbox"
CHECK_SECONDS = 30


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


# Checking it works, and Ubuntu's restriction --------------------------------

_checked: dict[tuple, str | None] = {}


def check(fresh: bool = False, browser: str | None = None) -> str | None:
	"""Lay out a small page with the installed engine, or the browser given. None if
	it works (or the engine isn't installed), else what it said, or what went wrong.
	The answer is kept for each program and profile, so the settings page asks once,
	unless fresh."""
	exe = browser or installed_path()
	if not exe:
		return None
	key = (exe, _profile_stamp())
	if fresh or key not in _checked:
		_checked[key] = _try(exe)
	return _checked[key]


def _try(exe: str) -> str | None:
	from . import render

	with tempfile.TemporaryDirectory(prefix="email-print-check-") as tmp:
		page = Path(tmp) / "check.html"
		page.write_text("<!DOCTYPE html><title>Check</title><p>email-print</p>", encoding="utf-8")
		try:
			# Sooner than for an email: the settings page waits for this, in the watcher's turn.
			render.html_to_pdf(page, Path(tmp) / "check.pdf", exe, offline=True, timeout=CHECK_SECONDS)
		except render.RenderError as e:
			said = [note.removeprefix("The web engine said:\n") for note in getattr(e, "__notes__", ())]
			return "\n".join(said) or str(e)
	return None


def sandbox_blocked(said: str | None) -> bool:
	"""Whether what the engine said is that it can't start its sandbox."""
	return bool(said) and NO_SANDBOX in said


def restricted() -> bool:
	"""Whether this computer lets only programs with an AppArmor profile use user
	namespaces (Ubuntu 23.10 and newer)."""
	try:
		return RESTRICTION.read_text().strip() == "1"
	except OSError:
		return False


def can_add_profile() -> bool:
	"""Whether a profile would let the engine start its sandbox here: Ubuntu's
	restriction is what stops it, and AppArmor's tools are installed."""
	return (
		platform.system() == "Linux"
		and restricted()
		and PROFILES.is_dir()
		and any(shutil.which(p) for p in ("apparmor_parser", "/usr/sbin/apparmor_parser", "/sbin/apparmor_parser"))
		and profile_text() is not None
	)


def needs_profile() -> bool:
	"""Whether the installed engine can't start its sandbox, and a profile would fix
	that. Quick everywhere but where Ubuntu's restriction is on."""
	return restricted() and sandbox_blocked(check()) and can_add_profile()


def profile_name() -> str:
	"""One for each person, since the engine is in each person's own folder."""
	return "email-print-web-engine-" + re.sub(r"[^A-Za-z0-9_.-]", "_", getpass.getuser())


def profile_path() -> Path:
	return PROFILES / profile_name()


def _profile_stamp() -> int | None:
	try:
		return profile_path().stat().st_mtime_ns
	except OSError:
		return None


# Characters with a meaning in AppArmor's paths, which a folder's name would need escaped.
_AWKWARD = re.compile(r'[*?\[\]{}^\\"#,\x00-\x1f\x7f]')


def profile_text() -> str | None:
	"""The AppArmor profile that lets this person's web engine use user namespaces
	for its sandbox, and nothing more: it matches only the engine's program, with
	any version, and leaves it unconfined, as it is without a profile. None if the
	folder's name has characters a profile can't take as they are."""
	name, place = platform_name(), str(folder().resolve())
	if not name or _AWKWARD.search(place):
		return None
	pattern = f"{place}/*/chrome-headless-shell-{name}/{_exe_name()}"
	path, profile = profile_path(), profile_name()
	return (
		"# Lets email-print's web engine, which lays out formatted emails, start its sandbox.\n"
		"# The sandbox is built on user namespaces, which Ubuntu lets a program use only if\n"
		"# an AppArmor profile allows it. This one allows that, for the engine's program alone.\n"
		"# Added by email-print. To remove it:\n"
		f"#   sudo apparmor_parser -R {path}; sudo rm {path}\n"
		"\n"
		"abi <abi/4.0>,\n"
		"include <tunables/global>\n"
		"\n"
		f'profile {profile} "{pattern}" flags=(unconfined) {{\n'
		"  userns,\n"
		"\n"
		"  # Site-specific additions and overrides. See local/README for details.\n"
		f"  include if exists <local/{profile}>\n"
		"}\n"
	)


def _sudo() -> list[str]:
	return [] if os.geteuid() == 0 else ["sudo"]


def add_profile_commands(source: Path) -> list[list[str]]:
	"""The commands that put the profile (saved in source) in place and load it."""
	path = str(profile_path())
	return [
		[*_sudo(), "install", "-m", "644", str(source), path],
		[*_sudo(), "apparmor_parser", "-r", path],
	]


def remove_profile_commands() -> list[list[str]]:
	"""The commands that unload the profile and remove it."""
	path = str(profile_path())
	return [[*_sudo(), "apparmor_parser", "-R", path], [*_sudo(), "rm", "-f", path]]

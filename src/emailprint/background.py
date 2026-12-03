"""Running the mailbox watcher in the background, so it starts with the computer.

On Linux it's a systemd user service. It restarts by itself after a problem, its
messages go to the system journal, and with "lingering" turned on for the account
it starts when the computer does and keeps running when nobody is signed in.

Windows and macOS have their own service managers; they come later.
"""

from __future__ import annotations

import getpass
import json
import os
import platform
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .watcher import EXIT_NOT_SET_UP

NAME = "email-print.service"

# Settings that change where the program keeps its files. The service gets the same
# ones as the command that installed it, so both use the same files.
PASSED_ON = (
	"EMAIL_PRINT_CONFIG",
	"EMAIL_PRINT_DATA",
	"EMAIL_PRINT_STATE",
	"XDG_CONFIG_HOME",
	"XDG_DATA_HOME",
	"XDG_STATE_HOME",
)

Run = Callable[..., subprocess.CompletedProcess]


def _run(cmd: Sequence[str], capture: bool = True) -> subprocess.CompletedProcess:
	try:
		return subprocess.run(cmd, capture_output=capture, text=True, check=False)
	except FileNotFoundError as e:
		return subprocess.CompletedProcess(cmd, 127, "", str(e))


class ServiceError(Exception):
	pass


def command() -> list[str]:
	"""How the service starts the watcher: with this same Python, so it uses this installation."""
	return [os.path.abspath(sys.executable), "-m", "emailprint.cli", "watch", "--service"]


def passed_on(environ: dict[str, str] | None = None) -> dict[str, str]:
	environ = os.environ if environ is None else environ
	return {k: environ[k] for k in PASSED_ON if environ.get(k)}


def _quote(value: str, dollars: bool = False) -> str:
	"""Quote a value for a unit file. % is always special; $ is in a command's arguments."""
	value = value.replace("%", "%%")
	if dollars:
		value = value.replace("$", "$$")
	if value and not any(c in value for c in " \t\n\"'\\;"):
		return value
	return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def unit_text(command: Sequence[str], environment: dict[str, str]) -> str:
	if any(c in command[0] for c in "'\"\\") or not command[0].isprintable():
		raise ServiceError(
			f"systemd can't run a program from a folder with quotes or backslashes in its name: {command[0]}"
		)
	lines = [
		"# Written by: email-print service install. To remove it: email-print service remove",
		"[Unit]",
		"Description=email-print: prints what's emailed to the printer",
		"",
		"[Service]",
		"ExecStart=" + " ".join([_quote(command[0]), *(_quote(a, dollars=True) for a in command[1:])]),
		*(f"Environment={_quote(f'{k}={v}')}" for k, v in environment.items()),
		"Environment=PYTHONUNBUFFERED=1",
		"Restart=on-failure",
		"RestartSec=30",
		# Restarting won't help until someone runs email-print setup.
		f"RestartPreventExitStatus={EXIT_NOT_SET_UP}",
		# Asked to stop, it finishes the email in hand first, so nothing prints twice. Only
		# the watcher is asked: a helper it's using (the web engine, LibreOffice) carries on.
		"KillMode=mixed",
		"TimeoutStopSec=5min",
		"",
		"[Install]",
		"WantedBy=default.target",
		"",
	]
	return "\n".join(lines)


def _int(value: str | None) -> int:
	try:
		return int(value or 0)
	except ValueError:
		return 0


def _time(value: str | None, micro: bool = False) -> datetime | None:
	"""A systemd time: "@1764772800" from systemctl, or microseconds from the journal."""
	try:
		n = int((value or "").lstrip("@"))
	except ValueError:
		return None
	return datetime.fromtimestamp(n / 1_000_000 if micro else n) if n else None


@dataclass
class Status:
	installed: bool
	user: str = ""
	enabled: bool = False
	state: str = "inactive"  # systemd's ActiveState
	detail: str = ""  # and SubState
	since: datetime | None = None
	restarts: int = 0
	exit_status: int = 0
	lingering: bool | None = None
	messages: list[str] = field(default_factory=list)

	def summary(self) -> list[str]:
		if not self.installed:
			return [
				"Not running in the background.",
				"To run it in the background, starting with the computer: email-print service install",
			]
		if self.state == "active":
			lines = [f"Running in the background{f' since {self.since:%Y-%m-%d %H:%M}' if self.since else ''}."]
		elif self.state == "activating" or self.detail == "auto-restart":
			lines = ["Starting again after a problem."]
		elif self.state == "deactivating":
			lines = ["Stopping, once it's finished the email it's on."]
		elif self.exit_status == EXIT_NOT_SET_UP:
			lines = ["Stopped: the mailbox isn't set up. Run: email-print setup, then: email-print service install"]
		elif self.state == "failed":
			lines = [
				"Stopped after a problem; the messages below may say why. To start it again: email-print service install"
			]
		else:
			lines = ["Installed, but not running. To start it: email-print service install"]
		if self.restarts:
			lines.append(
				f"It has restarted itself {self.restarts} time{'s' if self.restarts != 1 else ''} after problems."
			)
		if not self.enabled:
			lines.append("It isn't set to start with the computer. To fix that: email-print service install")
		elif self.lingering is False:
			lines.append(
				"It runs only while you're signed in. To keep it running when nobody is: "
				f"sudo loginctl enable-linger {self.user}"
			)
		else:
			lines.append("It starts with the computer, even when nobody's signed in.")
		if self.messages:
			lines += ["", "Recent messages:", *(f"  {m}" for m in self.messages)]
		return lines


class Systemd:
	PROPERTIES = ("ActiveState", "SubState", "UnitFileState", "ActiveEnterTimestamp", "NRestarts", "ExecMainStatus")

	def __init__(self, run: Run = _run, unit_dir: Path | None = None, user: str | None = None):
		self.run = run
		config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
		self.unit_dir = unit_dir or config_home / "systemd" / "user"
		self.user = user or getpass.getuser()

	@property
	def unit_path(self) -> Path:
		return self.unit_dir / NAME

	def _systemctl(self, *args: str) -> str:
		r = self.run(["systemctl", "--user", *args])
		if r.returncode != 0:
			raise ServiceError(f"systemctl {' '.join(args)} didn't work: {(r.stderr or r.stdout or '').strip()}")
		return r.stdout or ""

	def unavailable(self) -> str | None:
		"""Why the service can't be used here, or None if it can."""
		r = self.run(["systemctl", "--user", "show", "--property=Version"])
		if r.returncode == 127:
			return "This computer doesn't use systemd, so running in the background isn't available yet."
		if r.returncode != 0:
			return f"Couldn't reach your account's service manager: {(r.stderr or '').strip()}"
		return None

	def installed(self) -> bool:
		return self.unit_path.exists()

	def install(self, command: Sequence[str], environment: dict[str, str]) -> bool:
		"""Write the service, start it (or restart it with the new settings), and have it
		start with the computer. Returns whether it runs when nobody is signed in."""
		self.unit_dir.mkdir(parents=True, exist_ok=True)
		tmp = self.unit_path.with_name(NAME + ".tmp")
		tmp.write_text(unit_text(command, environment), encoding="utf-8")
		tmp.replace(self.unit_path)
		self._systemctl("daemon-reload")
		self._systemctl("enable", NAME)
		self._systemctl("restart", NAME)
		return bool(self.lingering()) or self.enable_lingering()

	def restart_if_running(self) -> None:
		self._systemctl("try-restart", NAME)

	def remove(self) -> bool:
		"""Stop the service and remove it. Lingering stays as it is: other programs may use it."""
		if not self.installed():
			return False
		self._systemctl("disable", "--now", NAME)
		self.unit_path.unlink()
		self._systemctl("daemon-reload")
		self.run(["systemctl", "--user", "reset-failed", NAME])  # forget any past failure
		return True

	def lingering(self) -> bool | None:
		r = self.run(["loginctl", "show-user", self.user, "--property=Linger", "--value"])
		return r.stdout.strip() == "yes" if r.returncode == 0 else None

	def enable_lingering(self) -> bool:
		# Not captured, so a password question from the system shows if it asks one.
		return self.run(["loginctl", "enable-linger", self.user], capture=False).returncode == 0

	def status(self, messages: int = 10) -> Status:
		s = Status(installed=self.installed(), user=self.user)
		if not s.installed:
			return s
		r = self.run(
			["systemctl", "--user", "show", NAME, "--timestamp=unix", *(f"--property={p}" for p in self.PROPERTIES)]
		)
		props = dict(line.split("=", 1) for line in (r.stdout or "").splitlines() if "=" in line)
		s.state = props.get("ActiveState", "unknown")
		s.detail = props.get("SubState", "")
		s.enabled = props.get("UnitFileState") == "enabled"
		s.since = _time(props.get("ActiveEnterTimestamp"))
		s.restarts = _int(props.get("NRestarts"))
		s.exit_status = _int(props.get("ExecMainStatus"))
		s.lingering = self.lingering()
		s.messages = self.messages(messages)
		return s

	def messages(self, count: int) -> list[str]:
		"""The service's latest messages from the journal, oldest first."""
		r = self.run(["journalctl", "--user", f"--unit={NAME}", f"--lines={count}", "--output=json", "--no-pager"])
		lines = []
		for row in (r.stdout or "").splitlines() if r.returncode == 0 else []:
			try:
				entry = json.loads(row)
			except ValueError:
				continue
			text = entry.get("MESSAGE") or ""
			if isinstance(text, list):  # not valid UTF-8, so the journal gives the bytes
				text = bytes(text).decode("utf-8", "replace")
			when = _time(entry.get("__REALTIME_TIMESTAMP"), micro=True)
			lines.append(f"{when:%Y-%m-%d %H:%M} {text}" if when else str(text))
		return lines


def manager() -> Systemd | None:
	"""The service manager for this computer, or None where running in the background isn't supported yet."""
	return Systemd() if platform.system() == "Linux" else None

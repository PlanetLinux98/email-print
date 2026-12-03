"""Settings, stored as a small TOML file in the usual place for each operating system."""

from __future__ import annotations

import os
import platform
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .options import COLOR, DOUBLE, MONO, SINGLE, PrintOptions

APP = "email-print"


def config_dir() -> Path:
	system = platform.system()
	if system == "Windows":
		return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / APP
	if system == "Darwin":
		return Path.home() / "Library" / "Application Support" / APP
	return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP


def config_path() -> Path:
	return Path(os.environ.get("EMAIL_PRINT_CONFIG", config_dir() / "config.toml"))


def data_dir() -> Path:
	"""Where downloaded helpers (the web engine) are kept."""
	if "EMAIL_PRINT_DATA" in os.environ:
		return Path(os.environ["EMAIL_PRINT_DATA"])
	system = platform.system()
	if system == "Windows":
		return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / APP
	if system == "Darwin":
		return config_dir()
	return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / APP


def state_dir() -> Path:
	"""Where the program keeps its working records (which emails it has handled, held emails)."""
	if "EMAIL_PRINT_STATE" in os.environ:
		return Path(os.environ["EMAIL_PRINT_STATE"])
	system = platform.system()
	if system == "Windows":
		return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / APP
	if system == "Darwin":
		return config_dir() / "state"
	return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / APP


@dataclass
class PrinterSettings:
	name: str = ""  # the name the printer announces on the network
	uuid: str = ""
	uri: str = ""  # last address it was found at


@dataclass
class Defaults:
	colour: str = "colour"  # or "greyscale"
	sides: str = "double"  # or "single"
	quality: str = "normal"  # draft, normal or high


@dataclass
class Tools:
	browser: str = ""  # path to a Chromium-family browser, if not found automatically
	office: str = ""  # path to LibreOffice's soffice, if not found automatically


@dataclass
class Web:
	port: int = 8631  # the settings page, at http://127.0.0.1:8631 on this computer only


WHO_CAN_PRINT = ("anyone", "ask", "approved")


@dataclass
class Mail:
	address: str = ""  # the printer's Gmail address
	owner: str = ""  # the owner's own address: answers approval requests, gets copies
	who_can_print: str = "anyone"  # anyone, ask (the owner approves new senders) or approved (approved senders only)
	approved: list[str] = field(default_factory=list)
	pages_per_email: int = 50  # 0 for no limit; the owner has no limits
	pages_per_day: int = 200
	keep_days: int = 90  # emails it's finished with, and its replies, go to Gmail's Trash after this; 0 keeps them

	def is_owner(self, address: str) -> bool:
		return bool(self.owner) and address.lower() == self.owner.lower()

	def is_approved(self, address: str) -> bool:
		return self.is_owner(address) or address.lower() in {a.lower() for a in self.approved}


@dataclass
class Config:
	printer: PrinterSettings = field(default_factory=PrinterSettings)
	defaults: Defaults = field(default_factory=Defaults)
	mail: Mail = field(default_factory=Mail)
	tools: Tools = field(default_factory=Tools)
	web: Web = field(default_factory=Web)

	def print_options(self) -> PrintOptions:
		d = self.defaults
		return PrintOptions(
			color=MONO if d.colour.lower() in ("greyscale", "grayscale", "grey", "gray", "mono") else COLOR,
			sides=SINGLE if d.sides.lower() in ("single", "one-sided", "one") else DOUBLE,
			quality=d.quality.lower() if d.quality.lower() in ("draft", "normal", "high") else "normal",
		)


def load(path: Path | None = None) -> Config:
	path = path or config_path()
	if not path.exists():
		return Config()
	with open(path, "rb") as f:
		data = tomllib.load(f)
	cfg = Config()
	for section, obj in (
		("printer", cfg.printer),
		("defaults", cfg.defaults),
		("mail", cfg.mail),
		("tools", cfg.tools),
		("web", cfg.web),
	):
		for key, value in data.get(section, {}).items():
			current = getattr(obj, key, None)
			if current is None:
				continue
			if isinstance(current, bool) or type(value) is not type(current):
				continue
			if isinstance(value, list):
				value = [v for v in value if isinstance(v, str)]
			setattr(obj, key, value)
	return cfg


def _quote(s: str) -> str:
	return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _value(v: object) -> str:
	if isinstance(v, list):
		return "[" + ", ".join(_quote(str(x)) for x in v) + "]"
	if isinstance(v, int):
		return str(v)
	return _quote(str(v))


def save(cfg: Config, path: Path | None = None) -> Path:
	path = path or config_path()
	path.parent.mkdir(parents=True, exist_ok=True)
	lines = ["# email-print settings", ""]
	for section, values in asdict(cfg).items():
		lines.append(f"[{section}]")
		lines.extend(f"{k} = {_value(v)}" for k, v in values.items())
		lines.append("")
	tmp = path.with_suffix(".tmp")
	tmp.write_text("\n".join(lines), encoding="utf-8")
	tmp.replace(path)
	return path

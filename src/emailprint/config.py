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
class Config:
	printer: PrinterSettings = field(default_factory=PrinterSettings)
	defaults: Defaults = field(default_factory=Defaults)
	tools: Tools = field(default_factory=Tools)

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
	for section, obj in (("printer", cfg.printer), ("defaults", cfg.defaults), ("tools", cfg.tools)):
		for key, value in data.get(section, {}).items():
			if hasattr(obj, key) and isinstance(value, str):
				setattr(obj, key, value)
	return cfg


def _quote(s: str) -> str:
	return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def save(cfg: Config, path: Path | None = None) -> Path:
	path = path or config_path()
	path.parent.mkdir(parents=True, exist_ok=True)
	lines = ["# email-print settings", ""]
	for section, values in asdict(cfg).items():
		lines.append(f"[{section}]")
		lines.extend(f"{k} = {_quote(v)}" for k, v in values.items())
		lines.append("")
	tmp = path.with_suffix(".tmp")
	tmp.write_text("\n".join(lines), encoding="utf-8")
	tmp.replace(path)
	return path

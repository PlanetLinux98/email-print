"""Finding the saved printer: shared by the command line and the mailbox watcher."""

from __future__ import annotations

from collections.abc import Callable

from . import config, discovery, ipp
from .printer import Printer


class PrinterNotFound(Exception):
	pass


def _quiet(_: str) -> None:
	pass


def connect(cfg: config.Config, override: str | None = None, say: Callable[[str], None] = _quiet) -> Printer:
	"""Use the saved printer, finding it again on the network if its address changed."""
	if override:
		return Printer(override)
	p = cfg.printer
	if not (p.uri or p.name or p.uuid):
		raise PrinterNotFound("No printer chosen yet. Run: email-print printers, then: email-print use NAME")
	if p.uri:
		try:
			printer = Printer(p.uri)
			printer.caps  # noqa: B018 - checks it answers
			return printer
		except ipp.IPPError:
			say(f"The printer didn't answer at {p.uri}; looking for it on the network...")
	found = discovery.resolve(p.name, p.uuid)
	if not found:
		raise PrinterNotFound(f"Couldn't find {p.name or 'the printer'} on the network. Is it switched on?")
	p.uri = found.uri
	config.save(cfg)
	say(f"Found it at {found.uri}")
	printer = Printer(found.uri)
	try:
		printer.caps  # noqa: B018
	except ipp.IPPError as e:
		raise PrinterNotFound(str(e)) from e
	return printer

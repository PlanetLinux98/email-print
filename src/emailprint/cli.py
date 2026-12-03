"""The email-print command."""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from . import config, discovery, ipp, jobs, render
from .options import HELP_TEXT, PrintOptions, parse_subject
from .printer import Printer


def say(msg: str) -> None:
	print(msg, flush=True)


def connect(cfg: config.Config, override: str | None = None) -> Printer:
	"""Use the saved printer, finding it again on the network if its address changed."""
	if override:
		return Printer(override)
	p = cfg.printer
	if not (p.uri or p.name or p.uuid):
		raise SystemExit("No printer chosen yet. Run: email-print printers, then: email-print use NAME")
	if p.uri:
		try:
			printer = Printer(p.uri)
			printer.caps  # noqa: B018 - checks it answers
			return printer
		except ipp.IPPError:
			say(f"The printer didn't answer at {p.uri}; looking for it on the network...")
	found = discovery.resolve(p.name, p.uuid)
	if not found:
		raise SystemExit(f"Couldn't find {p.name or 'the printer'} on the network. Is it switched on?")
	p.uri = found.uri
	config.save(cfg)
	say(f"Found it at {found.uri}")
	return Printer(found.uri)


def cmd_printers(args: argparse.Namespace) -> int:
	say("Looking for printers on the network...")
	found = discovery.browse(args.seconds)
	if not found:
		say("No printers found.")
		return 1
	for p in found:
		say(f"- {p.name}  ({p.uri}{', encrypted' if p.secure else ''})")
	say('\nTo choose one: email-print use "NAME"')
	return 0


def cmd_use(args: argparse.Namespace) -> int:
	cfg = config.load()
	target = args.printer
	if target.startswith(("ipp://", "ipps://")):
		printer = Printer(target)
		caps = printer.caps
		cfg.printer = config.PrinterSettings(name=caps.name, uuid="", uri=target)
	else:
		found = discovery.resolve(target)
		if not found:
			matches = [p for p in discovery.browse() if target.lower() in p.name.lower()]
			if len(matches) != 1:
				say(f"No single printer matches {target!r}. Run: email-print printers")
				return 1
			found = matches[0]
		cfg.printer = config.PrinterSettings(name=found.name, uuid=found.uuid, uri=found.uri)
	path = config.save(cfg)
	say(f"Using {cfg.printer.name} at {cfg.printer.uri}\nSaved in {path}")
	return 0


def cmd_status(args: argparse.Namespace) -> int:
	printer = connect(config.load(), args.printer)
	say(f"{printer.caps.name} ({printer.uri})")
	say(printer.status().summary())
	return 0


def cmd_identify(args: argparse.Namespace) -> int:
	printer = connect(config.load(), args.printer)
	printer.identify()
	say(f"Asked {printer.caps.name} to flash its lights and beep.")
	return 0


def cmd_options(args: argparse.Namespace) -> int:
	defaults = config.load().print_options()
	parsed = parse_subject(args.subject, defaults)
	o = parsed.options
	say(f"Subject without options: {parsed.subject or '(empty)'}")
	say(f"Print settings: {o.describe()}")
	extras = [
		name
		for name, on in (
			("also print the message", o.body),
			("leave out quoted replies", o.latest),
			("test only, don't print", o.test),
			("reply with the help list", o.help),
		)
		if on
	]
	if extras:
		say("Also: " + ", ".join(extras))
	for u in parsed.unknown:
		say(f"Not recognised: {u}")
	for p in parsed.problems:
		say(f"Problem: {p}")
	return 0


def _run_print(
	printer: Printer, files: list[Path], opts: PrintOptions, save_dir: Path | None, wait: bool, cfg: config.Config
) -> int:
	failures = 0
	with tempfile.TemporaryDirectory(prefix="email-print-") as tmp:
		for path in files:
			try:
				item = jobs.prepare(
					path, opts, printer, Path(tmp), browser=cfg.tools.browser or None, office=cfg.tools.office or None
				)
			except (render.RenderError, OSError) as e:
				say(f"Can't print {path.name}: {e}")
				failures += 1
				continue
			say(f"Printing {item.describe()}: {opts.describe()}")
			try:
				if save_dir:
					save_dir.mkdir(parents=True, exist_ok=True)
					if item.is_photo:
						out = save_dir / (path.stem + ".jpg")
						out.write_bytes(item.jpeg or b"")
					else:
						out = save_dir / (path.stem + ".pwg")
						pages, sheets = printer.build_raster(item.source, item.indexes, opts, out, say)
						say(f"{pages} page images on {sheets} sheet{'s' if sheets != 1 else ''}")
					say(f"Saved instead of printing: {out}")
					continue
				result = jobs.print_item(printer, item, opts, path.name, say, wait)
			finally:
				item.close()
			if result.ok:
				say(f"Done: {path.name} printed (job {result.job_id}).")
			elif result.job_id and not result.finished:
				say(f"Job {result.job_id} is {result.state}. {result.message}".strip())
			else:
				say(f"{path.name} didn't print: {result.message or result.state}")
				failures += 1
	return 1 if failures else 0


def cmd_print(args: argparse.Namespace) -> int:
	cfg = config.load()
	parsed = parse_subject(args.subject or "", cfg.print_options())
	for u in parsed.unknown:
		say(f"Not recognised, ignoring: {u}")
	for p in parsed.problems:
		say(f"Problem: {p}")
	printer = connect(cfg, args.printer)
	return _run_print(printer, [Path(f) for f in args.files], parsed.options, args.save, not args.no_wait, cfg)


def cmd_test_page(args: argparse.Namespace) -> int:
	cfg = config.load()
	parsed = parse_subject(args.subject or "", cfg.print_options())
	printer = connect(cfg, args.printer)
	caps = printer.caps

	class TestPages:
		def __init__(self) -> None:
			self.pages = None

		def __len__(self) -> int:
			return 2

		def render(self, index, media, dpi, channels):
			if self.pages is None:
				self.pages = list(render.test_pages(media, dpi, channels, caps.name))
			return self.pages[index]

	opts = parsed.options
	say(f"Printing a 2-page test ({opts.describe()}) on {caps.name}")
	if args.save:
		args.save.mkdir(parents=True, exist_ok=True)
		out = args.save / "test-page.pwg"
		pages, sheets = printer.build_raster(TestPages(), [0, 1], opts, out, say)
		say(f"Saved instead of printing: {out} ({pages} pages, {sheets} sheets)")
		return 0
	result = printer.print_pages(TestPages(), [0, 1], opts, "email-print test page", say)
	if result.ok:
		say("Done. If it printed double-sided, the arrow on both sides should point the same way as the text.")
		return 0
	say(f"Not finished: {result.message or result.state}")
	return 1


def main(argv: list[str] | None = None) -> int:
	ap = argparse.ArgumentParser(prog="email-print", description="Print by email to printers that lack it.")
	ap.add_argument("--printer", help="printer address (ipp:// or ipps://) instead of the saved one")
	sub = ap.add_subparsers(dest="command", required=True)

	p = sub.add_parser("printers", help="list printers on the network")
	p.add_argument("--seconds", type=float, default=4.0)
	p.set_defaults(func=cmd_printers)

	p = sub.add_parser("use", help="choose the printer to print to")
	p.add_argument("printer", help="the printer's name from 'email-print printers', or its address")
	p.set_defaults(func=cmd_use)

	sub.add_parser("status", help="show the printer's state, problems and ink").set_defaults(func=cmd_status)
	sub.add_parser("identify", help="make the printer flash and beep").set_defaults(func=cmd_identify)

	p = sub.add_parser("options", help="show what a subject line would do")
	p.add_argument("subject")
	p.set_defaults(func=cmd_options)

	sub.add_parser("help-text", help="show the list of subject-line options").set_defaults(
		func=lambda a: say(HELP_TEXT) or 0
	)

	for name, func, helptext in (
		("print", cmd_print, "print files"),
		("test-page", cmd_test_page, "print a two-page test"),
	):
		p = sub.add_parser(name, help=helptext)
		if name == "print":
			p.add_argument("files", nargs="+")
		p.add_argument("-s", "--subject", help='options as in an email subject, e.g. "#single #bw #pages1-3"')
		p.add_argument("--save", type=Path, help="write the print job to this folder instead of printing")
		if name == "print":
			p.add_argument("--no-wait", action="store_true", help="don't wait for the job to finish")
		p.set_defaults(func=func)

	args = ap.parse_args(argv)
	try:
		return args.func(args)
	except ipp.IPPError as e:
		say(f"Printer problem: {e}")
		return 2
	except KeyboardInterrupt:
		return 130


if __name__ == "__main__":
	sys.exit(main())

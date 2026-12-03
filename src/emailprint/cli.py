"""The email-print command."""

from __future__ import annotations

import argparse
import getpass
import imaplib
import platform
import sys
import tempfile
from pathlib import Path

from . import (
	background,
	config,
	content,
	credentials,
	discovery,
	gmail,
	ipp,
	jobs,
	processor,
	render,
	service,
	watcher,
	webengine,
)
from .options import PrintOptions, help_text, parse_subject
from .printer import Printer
from .state import State


def say(msg: str) -> None:
	print(msg, flush=True)


def connect(cfg: config.Config, override: str | None = None) -> Printer:
	try:
		return service.connect(cfg, override, say)
	except service.PrinterNotFound as e:
		raise SystemExit(str(e)) from None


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


def cmd_help_text(args: argparse.Namespace) -> int:
	if args.generic:
		say(help_text())
		return 0
	cfg = config.load()
	say(connect(cfg, args.printer).help_text(cfg.print_options()))
	return 0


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


# The mailbox -------------------------------------------------------------

WHO = {
	"anyone": "anyone",
	"ask": "approved senders; you're asked about anyone else",
	"approved": "approved senders only",
}


def _ask(prompt: str, current: str = "") -> str:
	answer = input(f"{prompt}{f' [{current}]' if current else ''}: ").strip()
	return answer or current


def cmd_setup(args: argparse.Namespace) -> int:
	cfg = config.load()
	m = cfg.mail
	say("Setting up the printer's mailbox. To keep a value shown in brackets, press Enter.")
	say("")
	while True:
		address = _ask("The printer's Gmail address", m.address).lower()
		if "@" in address:
			break
		say("That doesn't look like an email address.")
	saved = credentials.load_password() if address == m.address.lower() else None
	password = ""
	for _ in range(3):
		hint = "press Enter to keep the saved one" if saved else "typing is hidden"
		password = credentials.clean(getpass.getpass(f"App password ({hint}): ")) or (saved or "")
		if not password:
			say("The app password is needed. It's 16 letters, from your Google Account's App passwords page.")
			continue
		say("Checking with Gmail...")
		try:
			gmail.check_sign_in(address, password)
		except gmail.SignInError as e:
			say(str(e))
			password = ""
			continue
		except OSError as e:
			say(f"Couldn't reach Gmail: {e}")
			return 1
		say("Gmail accepted it.")
		break
	if not password:
		return 1

	say("")
	say("Your own email address gets approval requests, and a copy when someone not on your list prints.")
	while True:
		owner = _ask("Your own email address (or type none)", m.owner).lower()
		if owner == "none":
			owner = ""
		if not owner or ("@" in owner and owner != address):
			break
		say("That needs to be a different email address from the printer's.")

	say("")
	say("Who can print by emailing the printer?")
	say("1. anyone")
	say("2. approved senders, and you're asked about anyone else")
	say("3. approved senders only")
	modes = {"1": "anyone", "2": "ask", "3": "approved"}
	current = next(k for k, v in modes.items() if v == m.who_can_print)
	while (choice := _ask("Choose 1, 2 or 3", current)) not in modes:
		say("Please type 1, 2 or 3.")
	mode = modes[choice]
	if mode == "ask" and not owner:
		say("Asking needs your own address, so it's set to approved senders only for now.")
		mode = "approved"

	say("")
	say("So the mailbox doesn't fill up, emails the printer has finished with, and its replies,")
	say("go to Gmail's Trash after a while. To keep one, star it in Gmail.")
	while not (days := _ask("Keep them for how many days? (0 keeps them all)", str(m.keep_days))).isdigit():
		say("Please type a number of days, or 0.")

	m.address, m.owner, m.who_can_print, m.keep_days = address, owner, mode, int(days)
	config.save(cfg)
	credentials.save_password(password)
	say("")
	say(f"Saved. Email sent to {address} will print on {cfg.printer.name or 'the printer'}.")
	say(f"Who can print: {WHO[mode]}.")
	say(f"Old emails: {_keeping(m.keep_days)}.")
	mgr = background.manager()
	if mgr and mgr.installed():
		try:
			mgr.restart_if_running()
			say("The background service now uses these settings.")
		except background.ServiceError as e:
			say(f"Couldn't restart the background service, so it still has the old settings. {e}")
	else:
		say("To run it in the background, starting with the computer: email-print service install")
		say("Or to watch in this window: email-print watch")
	return 0


def _keeping(days: int) -> str:
	return f"to Gmail's Trash after {watcher.days_text(days)}" if days > 0 else "all kept"


def cmd_tidy(args: argparse.Namespace) -> int:
	cfg = config.load()
	days = cfg.mail.keep_days if args.days is None else args.days
	password = credentials.load_password()
	if not cfg.mail.address or not password:
		say("Set up the mailbox first: email-print setup")
		return 1
	if days <= 0:
		say(
			"Keeping all emails (the setting is 0 days). To see how many are older than 90 days: email-print tidy --days 90"
		)
		return 0
	try:
		with gmail.Mailbox(cfg.mail.address, password) as box:
			box.prepare(processor.LABELS)
			count = box.tidy(watcher.tidy_query(days), dry_run=not args.now)
	except gmail.SignInError as e:
		say(str(e))
		return 1
	except (imaplib.IMAP4.error, OSError) as e:
		say(f"Couldn't tidy the mailbox: {e}")
		return 1
	emails = f"{count} email{'s' if count != 1 else ''}"
	if args.now:
		say(
			f"Moved {emails} older than {watcher.days_text(days)} to Gmail's Trash. Gmail deletes them for good after 30 days."
		)
	elif count:
		say(
			f"{emails} the printer has finished with {'are' if count != 1 else 'is'} older than {watcher.days_text(days)}."
		)
		say("To move them to Gmail's Trash now: email-print tidy --now" + (f" --days {days}" if args.days else ""))
	else:
		say(f"Nothing the printer has finished with is older than {watcher.days_text(days)}.")
	if not args.now:
		say(f"Old emails: {_keeping(cfg.mail.keep_days)} (checked once a day). To change that: email-print setup")
	return 0


def cmd_watch(args: argparse.Namespace) -> int:
	try:
		watcher.run(once=args.once, wait=args.service)
	except watcher.NotSetUp as e:
		say(str(e))
		return watcher.EXIT_NOT_SET_UP
	except watcher.AlreadyRunning as e:
		say(str(e))
		return 1
	return 0


def cmd_service(args: argparse.Namespace) -> int:
	mgr = background.manager()
	if mgr is None:
		say(f"Running in the background isn't available on {platform.system()} yet. For now, run: email-print watch")
		return 1
	if problem := mgr.unavailable():
		say(problem)
		return 1
	try:
		if args.action == "install":
			return _install_service(mgr)
		if args.action == "remove":
			if not mgr.installed():
				say("The background service isn't installed.")
				return 0
			say("Stopping the background service. If it's printing something, it finishes that first.")
			mgr.remove()
			say("Stopped it and removed it. To watch the mailbox in a window instead: email-print watch")
			return 0
		for line in mgr.status().summary():
			say(line)
		return 0
	except background.ServiceError as e:
		say(str(e))
		return 1


def _install_service(mgr: background.Systemd) -> int:
	cfg = config.load()
	if not cfg.mail.address or not credentials.password_path().exists():
		say("Set up the mailbox first: email-print setup")
		return 1
	if not (cfg.printer.name or cfg.printer.uri):
		say("Choose the printer first: email-print printers, then: email-print use NAME")
		return 1
	again = mgr.installed()
	elsewhere = not again and watcher.is_running()
	lingering = mgr.install(background.command(), background.passed_on())
	say(f"{'Updated and restarted' if again else 'Installed and started'} the background service ({mgr.unit_path}).")
	if lingering:
		say("It starts with the computer, even when nobody's signed in, and restarts by itself after a problem.")
	else:
		say("It starts when you sign in and restarts by itself after a problem.")
		say(f"To keep it running when nobody's signed in: sudo loginctl enable-linger {mgr.user}")
	if elsewhere:
		say("email-print watch is also running in another window. The service takes over once you stop that one.")
	say("To see how it's doing: email-print service status")
	return 0


def cmd_senders(args: argparse.Namespace) -> int:
	cfg = config.load()
	m = cfg.mail
	if args.mode:
		if args.mode == "ask" and not m.owner:
			raise SystemExit("Asking first needs your own email address. Run: email-print setup")
		m.who_can_print = args.mode
		config.save(cfg)
	say(f"Who can print: {WHO[m.who_can_print]}")
	say(f"Your address (owner): {m.owner or 'not set'}")
	say("Approved senders: " + (", ".join(m.approved) if m.approved else "none"))
	limits = []
	if m.pages_per_email:
		limits.append(f"{m.pages_per_email} pages per email")
	if m.pages_per_day:
		limits.append(f"{m.pages_per_day} pages a day")
	say("Page limits: " + (", ".join(limits) + " (not for you)" if limits else "none"))
	return 0


def cmd_approve(args: argparse.Namespace) -> int:
	cfg = config.load()
	m = cfg.mail
	for address in (a.lower() for a in args.addresses):
		if "@" not in address:
			say(f"Skipped {address}: not an email address")
		elif args.remove:
			before = len(m.approved)
			m.approved = [a for a in m.approved if a.lower() != address]
			say(f"Removed {address}" if len(m.approved) < before else f"{address} wasn't on the list")
		elif m.is_approved(address):
			say(f"{address} is already approved")
		else:
			m.approved.append(address)
			say(f"Approved {address}")
	config.save(cfg)
	return 0


def cmd_preview(args: argparse.Namespace) -> int:
	"""Run a saved email (.eml) through everything except printing and sending, and show the result."""
	cfg = config.load()
	msg = processor.parse(Path(args.file).read_bytes())
	subject = str(msg.get("Subject", ""))
	del msg["Subject"]
	msg["Subject"] = f"{subject} #test"
	sent: list = []
	with tempfile.TemporaryDirectory() as tmp:
		proc = processor.Processor(cfg, State(Path(tmp)), lambda: connect(cfg, args.printer), sent.append, say)
		outcome = proc.handle(msg.as_bytes())
	say(f"{outcome.note} (it would be filed under: {outcome.folder})")
	for reply in sent:
		say("")
		say(f"Reply to {reply['To']}, subject: {reply['Subject']}")
		body = reply.get_body(preferencelist=("plain",))
		say(body.get_content().rstrip() if body else "")
		for n, part in enumerate(reply.iter_attachments(), 1):
			name = content.safe_filename(part.get_filename(), part.get_content_type(), n)
			if args.save:
				folder = Path(args.save)
				folder.mkdir(parents=True, exist_ok=True)
				(folder / name).write_bytes(part.get_content())
				say(f"Saved the attachment {folder / name}")
			else:
				say(f"Attached: {name} (add --save FOLDER to keep it)")
	return 0


def cmd_web_engine(args: argparse.Namespace) -> int:
	if args.remove:
		say("Removed the web engine." if webengine.remove() else "The web engine isn't installed.")
		return 0
	if args.install:
		try:
			path = webengine.install(say)
		except (webengine.EngineError, OSError) as e:
			say(f"Couldn't install the web engine: {e}")
			return 1
		say(f"Installed: {path}")
		say("Formatted emails will now print as they look on screen.")
		return 0
	version = webengine.installed_version()
	other = render.find_browser(config.load().tools.browser or None)
	if version:
		say(f"The web engine is installed (version {version}). Formatted emails print as they look on screen.")
	elif other:
		say(f"Using {other} to lay out formatted emails.")
	else:
		say("No web engine: formatted emails print as plain text, and web page attachments can't print.")
		say("To install it (a download of about 130 MB): email-print web-engine --install")
	return 0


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

	p = sub.add_parser("help-text", help="show the #help reply for the saved printer")
	p.add_argument("--generic", action="store_true", help="the list for any printer, without asking the printer")
	p.set_defaults(func=cmd_help_text)

	sub.add_parser("setup", help="sign in to the printer's Gmail and choose who can print").set_defaults(func=cmd_setup)
	p = sub.add_parser("watch", help="watch the mailbox and print what arrives")
	p.add_argument("--once", action="store_true", help="handle what's waiting, then stop")
	# How the background service runs it: if a watcher is already running, wait to take over.
	p.add_argument("--service", action="store_true", help=argparse.SUPPRESS)
	p.set_defaults(func=cmd_watch)
	p = sub.add_parser("service", help="run the watcher in the background, starting with the computer")
	p.add_argument(
		"action",
		nargs="?",
		choices=["install", "remove", "status"],
		default="status",
		help="install (or update) and start it, stop and remove it, or show how it's doing (the default)",
	)
	p.set_defaults(func=cmd_service)
	p = sub.add_parser("tidy", help="how many old emails would go to Gmail's Trash; --now moves them")
	p.add_argument("--now", action="store_true", help="move them to Gmail's Trash now")
	p.add_argument("--days", type=int, help="older than this many days, instead of the setting")
	p.set_defaults(func=cmd_tidy)
	p = sub.add_parser("senders", help="show or change who can print")
	p.add_argument("mode", nargs="?", choices=["anyone", "ask", "approved"])
	p.set_defaults(func=cmd_senders)
	p = sub.add_parser("approve", help="let these addresses print")
	p.add_argument("addresses", nargs="+")
	p.add_argument("--remove", action="store_true", help="take them off the approved list instead")
	p.set_defaults(func=cmd_approve)
	p = sub.add_parser("web-engine", help="the optional web engine for printing formatted emails")
	group = p.add_mutually_exclusive_group()
	group.add_argument("--install", action="store_true", help="download and install it, or update it")
	group.add_argument("--remove", action="store_true", help="remove it")
	p.set_defaults(func=cmd_web_engine)
	p = sub.add_parser("preview", help="show what a saved email (.eml) would print and the reply it would get")
	p.add_argument("file")
	p.add_argument("--save", metavar="FOLDER", help="save the reply's attachments (such as preview.pdf) here")
	p.set_defaults(func=cmd_preview)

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

"""The guided setup, `email-print setup`: everything needed to print by email, one step at a time.

1. The printer: find it on the network, check it, and make it flash and beep.
2. How emails print when they don't say: colour, sides and quality.
3. The printer's mailbox: its Gmail address and app password.
4. Who can print, and how long to keep emails.
5. Optional extras: the web engine and LibreOffice.
6. Running in the background.
Then it offers to email the owner the instructions for printing.

Running it again goes through the same steps; pressing Enter keeps each answer.
Each step is saved as it's finished, so stopping part way loses nothing.
`email-print setup STEP` goes through just one step, to change one thing, and
`settings_text` shows them all, for computers without a browser for the
settings page.
"""

from __future__ import annotations

import contextvars
import getpass
import os
import platform
import shlex
import shutil
import smtplib
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from . import background, config, credentials, discovery, gmail, ipp, processor, render, service, watcher, webengine
from .options import MONO, SINGLE, help_text
from .printer import Printer

STEPS = 6
# The steps that can be run on their own, by name, in order.
STEP_NAMES = ("printer", "printing", "mailbox", "senders", "extras", "background", "instructions")
APP_PASSWORDS = "https://myaccount.google.com/apppasswords"
LIBREOFFICE = "https://www.libreoffice.org/download/"

WHO = {
	"anyone": "anyone",
	"ask": "approved senders; asks approval for others",
	"approved": "approved senders only",
}

Say = Callable[[str], None]


# Asking ------------------------------------------------------------------


def ask(prompt: str, current: str = "") -> str:
	answer = input(f"{prompt}{f' [{current}]' if current else ''}: ").strip()
	return answer or current


def yes(say: Say, prompt: str, default: bool = True) -> bool:
	while True:
		answer = input(f"{prompt} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
		if not answer:
			return default
		if answer in ("y", "yes"):
			return True
		if answer in ("n", "no"):
			return False
		say("Please type y or n.")


def choose(say: Say, prompt: str, options: list[str], current: int | None = None) -> int:
	"""Show numbered options and return the index of the one chosen."""
	for n, option in enumerate(options, 1):
		say(f"{n}. {option}")
	numbers = [str(n) for n in range(1, len(options) + 1)]
	while (answer := ask(prompt, str(current + 1) if current is not None else "")) not in numbers:
		say(f"Please type a number from 1 to {len(options)}.")
	return int(answer) - 1


_one_step = contextvars.ContextVar("one_step", default=False)


def heading(say: Say, n: int, title: str) -> None:
	say("")
	say(title[0].upper() + title[1:] if _one_step.get() else f"Step {n} of {STEPS}: {title}")


def terminal() -> bool:
	"""Whether a person is at a terminal, to answer a password question from the system."""
	return sys.stdin.isatty()


# 1. The printer ----------------------------------------------------------


def printer_step(cfg: config.Config, say: Say) -> Printer | None:
	heading(say, 1, "the printer")
	current = cfg.printer
	while True:
		say("Looking for printers on the network...")
		found = discovery.browse()
		if found:
			break
		say("No printers found. Check the printer is switched on and on the same network as this computer.")
		answer = ask("Press Enter to look again, type its address (ipp://...), or type skip")
		if answer.lower() == "skip":
			return _saved_printer(cfg, say)
		if answer.startswith(("ipp://", "ipps://")):
			return _check_printer(cfg, say, Printer(answer), uuid="")

	def is_current(p: discovery.FoundPrinter) -> bool:
		return bool((current.uuid and p.uuid == current.uuid) or (current.name and p.name == current.name))

	index = next((n for n, p in enumerate(found) if is_current(p)), 0 if len(found) == 1 else None)
	labels = [p.name + (" (chosen now)" if is_current(p) else "") for p in found]
	say("Printers found:")
	chosen = found[choose(say, "Which printer? Type its number", labels, index)]
	return _check_printer(cfg, say, Printer(chosen.uri), uuid=chosen.uuid, name=chosen.name)


def _saved_printer(cfg: config.Config, say: Say) -> Printer | None:
	if not (cfg.printer.uri or cfg.printer.name):
		say("No printer chosen. To choose one later: email-print setup")
		return None
	try:
		return service.connect(cfg)
	except (service.PrinterNotFound, ipp.IPPError) as e:
		say(f"Keeping {cfg.printer.name or cfg.printer.uri}, though it isn't answering: {e}")
		return None


def _check_printer(cfg: config.Config, say: Say, printer: Printer, uuid: str, name: str = "") -> Printer | None:
	try:
		name = printer.caps.name or name
		status = printer.status()
	except ipp.IPPError as e:
		say(f"{name or printer.uri} didn't answer ({e}). Choosing it anyway; check it's switched on.")
		cfg.printer = config.PrinterSettings(name=name, uuid=uuid, uri=printer.uri)
		config.save(cfg)
		return None
	cfg.printer = config.PrinterSettings(name=name, uuid=uuid, uri=printer.uri)
	config.save(cfg)
	say(f"Using {name}.")
	for line in status.summary().splitlines():
		say(f"  {line}")
	say(f"  {printer.caps.sends()}")
	if yes(say, "Make it flash its lights and beep, so you know it's the right one?"):
		try:
			printer.identify()
			say("Asked it to flash its lights and beep three times.")
		except ipp.IPPError as e:
			say(f"It couldn't: {e}")
	return printer


# 2. How emails print -----------------------------------------------------

COLOURS = ("colour", "greyscale")
SIDES = ("double", "single")
QUALITIES = ("draft", "normal", "high")


def defaults_step(cfg: config.Config, say: Say) -> None:
	heading(say, 2, "how emails print when they don't say")
	say("People can still choose for each email, with words like #bw or #single in the subject.")
	d = cfg.print_options()
	colour = choose(say, "Colour or greyscale? Type 1 or 2", ["colour", "greyscale"], int(d.color == MONO))
	sides = choose(say, "Which sides? Type 1 or 2", ["both sides of the paper", "one side"], int(d.sides == SINGLE))
	quality = choose(
		say, "Quality? Type 1, 2 or 3", ["draft: faster, uses less ink", "normal", "best"], QUALITIES.index(d.quality)
	)
	cfg.defaults = config.Defaults(colour=COLOURS[colour], sides=SIDES[sides], quality=QUALITIES[quality])
	config.save(cfg)


# 3. The mailbox ----------------------------------------------------------


def mailbox_step(cfg: config.Config, say: Say) -> bool:
	"""Returns False if Gmail couldn't be reached, or didn't accept the app password."""
	heading(say, 3, "the printer's mailbox")
	m = cfg.mail
	say("The printer has a Gmail account of its own: what's emailed to it prints.")
	while True:
		address = ask("The printer's Gmail address", m.address).lower()
		if "@" in address:
			break
		say("That doesn't look like an email address.")
	saved = credentials.load_password() if address == m.address.lower() else None
	if not saved:
		say("This program signs in with an app password, not the account's usual password. To make one:")
		say("1. Sign in to the printer's Google Account. Turn on 2-Step Verification if it isn't on already.")
		say(f"2. Go to {APP_PASSWORDS}, make an app password named email-print, and copy its 16 letters.")
	for _ in range(3):
		hint = "press Enter to keep the saved one" if saved else "typing is hidden"
		password = credentials.clean(getpass.getpass(f"App password ({hint}): ")) or (saved or "")
		if not password:
			say("The app password is needed. It's 16 letters, from the App passwords page.")
			continue
		say("Checking with Gmail...")
		try:
			gmail.check_sign_in(address, password)
		except gmail.SignInError as e:
			say(str(e))
			continue
		except OSError as e:
			say(f"Couldn't reach Gmail: {e}")
			return False
		say("Gmail accepted it.")
		m.address = address
		config.save(cfg)
		credentials.save_password(password)
		return True
	return False


# 4. Who can print --------------------------------------------------------


def senders_step(cfg: config.Config, say: Say) -> None:
	heading(say, 4, "who can print")
	m = cfg.mail
	say("Your own email address gets approval requests, and a copy when someone not on your list prints.")
	while True:
		owner = ask("Your own email address (or type none)", m.owner).lower()
		if owner == "none":
			owner = ""
		if not owner or ("@" in owner and owner != m.address.lower()):
			break
		say("That needs to be a different email address from the printer's.")
	say("Who can print by emailing the printer?")
	modes = list(WHO)
	mode = modes[
		choose(
			say,
			"Type 1, 2 or 3",
			["anyone", "approved senders, and asks approval for others", "approved senders only"],
			modes.index(m.who_can_print) if m.who_can_print in modes else 0,
		)
	]
	if mode == "ask" and not owner:
		say("Asking needs your own address, so it's set to approved senders only for now.")
		mode = "approved"
	say("")
	say("So the mailbox doesn't fill up, emails the printer has finished with, and its replies,")
	say("go to Gmail's Trash after a while. To keep one, star it in Gmail.")
	while not (days := ask("Keep them for how many days? (0 keeps them all)", str(m.keep_days))).isdigit():
		say("Please type a number of days, or 0.")
	m.owner, m.who_can_print, m.keep_days = owner, mode, int(days)
	config.save(cfg)


# 5. Optional extras ------------------------------------------------------


def office_install_command() -> list[str] | None:
	"""The command that installs LibreOffice with this computer's package manager."""
	parts = ["libreoffice-writer", "libreoffice-calc", "libreoffice-impress"]
	for manager, command in (
		("pacman", ["pacman", "-S", "--needed", "libreoffice-fresh"]),
		("apt-get", ["apt-get", "install", *parts]),
		("dnf", ["dnf", "install", *parts]),
		("zypper", ["zypper", "install", *parts]),
	):
		if platform.system() == "Linux" and shutil.which(manager):
			return command if os.geteuid() == 0 else ["sudo", *command]
	return None


def run_command(command: list[str]) -> int:
	"""Run a command in this terminal, so it can ask its own questions."""
	try:
		return subprocess.run(command, check=False).returncode
	except OSError:
		return 127


def engine_works(say: Say) -> bool:
	"""Check the installed web engine lays out a page. If it can't start its sandbox
	because of Ubuntu's restriction, show the AppArmor profile that fixes that and
	offer to add it. Says nothing if it works."""
	said = webengine.check(fresh=True)
	if not said:
		return True
	if not webengine.sandbox_blocked(said):
		say("Formatted emails: the web engine is installed, but it didn't lay out a test page,")
		say("so they print as plain text. What went wrong:")
		say(said)
		return False
	say("Formatted emails: the web engine is installed, but this computer stops it starting its sandbox,")
	say("which keeps each email's page apart from the rest of the computer. Until that's fixed,")
	say("they print as plain text.")
	if not webengine.can_add_profile():
		say("The sandbox needs user namespaces, which this computer doesn't let programs use. It said:")
		say(said)
		return False
	if not terminal():
		say("To fix it, run this in a terminal: email-print web-engine --fix")
		return False
	text = webengine.profile_text() or ""
	say("Ubuntu lets a program use user namespaces, which the sandbox is built on, only if an")
	say("AppArmor profile allows it. This one allows it for the web engine in your folder and")
	say(f"nothing else. It would be saved as {webengine.profile_path()}:")
	say("")
	for line in text.splitlines():
		say(f"    {line}" if line else "")
	say("")
	with tempfile.TemporaryDirectory(prefix="email-print-") as tmp:
		source = Path(tmp) / webengine.profile_name()
		source.write_text(text, encoding="utf-8")
		source.chmod(0o644)
		commands = webengine.add_profile_commands(source)
		say("Adding it takes these commands:")
		for command in commands:
			say(f"    {shlex.join(command)}")
		if not yes(say, "Run them now? They ask for your administrator password"):
			say("To add it later: email-print web-engine --fix")
			return False
		ok = all(run_command(command) == 0 for command in commands)
	if not ok:
		say("The profile wasn't added. To try again: email-print web-engine --fix")
		return False
	if said := webengine.check(fresh=True):
		say("The profile is added, but the web engine still doesn't lay out a page. It said:")
		say(said)
		return False
	say("Added: the web engine starts its sandbox now, so formatted emails print as they look.")
	return True


def offer_to_remove_profile(say: Say) -> None:
	"""After the web engine is removed, its AppArmor profile isn't needed."""
	if not webengine.profile_path().exists():
		return
	commands = webengine.remove_profile_commands()
	say(f"Its AppArmor profile, {webengine.profile_path()}, isn't needed any more.")
	if terminal() and yes(say, f"Remove it now with: {'; '.join(map(shlex.join, commands))}?"):
		for command in commands:
			run_command(command)
		if not webengine.profile_path().exists():
			say("Removed the profile.")
			return
		say("The profile wasn't removed.")
	say(f"To remove it: {'; '.join(map(shlex.join, commands))}")


def extras_step(cfg: config.Config, say: Say) -> None:
	heading(say, 5, "optional extras")
	formatted_emails_step(cfg, say)
	office_step(cfg, say)


def formatted_emails_step(cfg: config.Config, say: Say) -> None:
	configured = cfg.tools.browser or None
	if version := webengine.installed_version():
		if engine_works(say):
			say(f"Formatted emails: the web engine is installed (version {version}), so they print as they look.")
		return
	if other := render.find_browser(configured):
		if not (said := webengine.check(fresh=True, browser=other)):
			say(f"Formatted emails: laid out with {other}.")
			return
		say(f"Formatted emails: {other} didn't lay out a test page, so they print as plain text.")
		say(f"What went wrong: {said}")
		if configured:  # the settings choose it over the web engine
			return
	else:
		say("Formatted emails, with pictures and layout, print as plain text without the web engine.")
	if yes(say, "Download and install the web engine now? It's about 130 MB"):
		try:
			webengine.install(say)
		except (webengine.EngineError, OSError) as e:
			say(f"Couldn't install it: {e}. To try again later: email-print web-engine --install")
		else:
			if engine_works(say):
				say("Installed. Formatted emails will print as they look on screen.")
	else:
		say("To install it later: email-print web-engine --install")


def office_step(cfg: config.Config, say: Say) -> None:
	if render.find_office(cfg.tools.office or None):
		say("Word, Excel and PowerPoint files: LibreOffice is installed, so they print.")
		return
	say("Word, Excel and PowerPoint files need LibreOffice to print.")
	command = office_install_command()
	if not command:
		say(f"To print them, install LibreOffice from {LIBREOFFICE}")
		return
	shown = " ".join(command)
	if terminal() and yes(say, f"Install it now with: {shown}? It asks for your administrator password"):
		if run_command(command) == 0 and render.find_office(cfg.tools.office or None):
			say("LibreOffice is installed: Word, Excel and PowerPoint files will print.")
			return
		say("LibreOffice didn't install.")
	say(f"To install it later: {shown}")


# 6. Running in the background --------------------------------------------


def install_service(mgr: background.Systemd, say: Say, holding_lock: bool = False) -> int:
	"""Install (or update) the background service and start it. The command line's `service install` too.
	holding_lock: the caller holds the watcher's lock (the settings page shown from a terminal window),
	so it isn't another watcher."""
	cfg = config.load()
	if not cfg.mail.address or not credentials.password_path().exists():
		say("Set up the mailbox first: email-print setup")
		return 1
	if not (cfg.printer.name or cfg.printer.uri):
		say("Choose the printer first: email-print setup")
		return 1
	again = mgr.installed()
	elsewhere = not again and not holding_lock and watcher.is_running()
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


def background_step(say: Say) -> None:
	heading(say, 6, "running in the background")
	mgr = background.manager()
	if mgr is None:
		say(f"Running in the background isn't available on {platform.system()} yet. For now, run: email-print watch")
		return
	if problem := mgr.unavailable():
		say(f"{problem} For now, run: email-print watch")
		return
	try:
		if mgr.installed():
			install_service(mgr, say)  # so it uses the new settings
		elif yes(say, "Run it in the background, so it starts with the computer and always watches the mailbox?"):
			install_service(mgr, say)
		else:
			say("To watch the mailbox in a window instead: email-print watch")
	except background.ServiceError as e:
		say(str(e))


# The instructions for printing -------------------------------------------


def instructions(cfg: config.Config, printer: Printer | None) -> str:
	name = cfg.printer.name or "the printer"
	kinds = "PDFs, photos" + (
		", Word, Excel and PowerPoint files" if render.find_office(cfg.tools.office or None) else ""
	)
	who = {
		"anyone": [],
		"ask": ["The first time you print, the printer's owner is asked to OK it."],
		"approved": ["Only senders the printer's owner has approved can print."],
	}[cfg.mail.who_can_print]
	try:
		options = printer.help_text(cfg.print_options()) if printer else None
	except ipp.IPPError:
		options = None
	lines = [
		f"To print on {name}, email {cfg.mail.address}.",
		"",
		f"Attachments print: {kinds} and more. With no attachments, the message itself prints.",
		"You get a reply saying what printed, or why something didn't.",
		*who,
		"",
		options or help_text(defaults=cfg.print_options().describe()),
	]
	return "\n".join(lines).rstrip() + "\n"


def instructions_step(cfg: config.Config, printer: Printer | None, say: Say) -> None:
	owner = cfg.mail.owner
	password = credentials.load_password()
	if not owner or not password:
		if _one_step.get():
			say("The instructions go to your own address, from the printer's mailbox: set those up first.")
			say("To do that: email-print setup mailbox, then: email-print setup senders")
		return
	say("")
	if not yes(say, f"Email {owner} the instructions for printing, to keep or forward to people who'll print?"):
		return
	name = cfg.printer.name or "the printer"
	message = processor.new_message(cfg, owner, f"How to print on {name}", instructions(cfg, printer))
	try:
		gmail.Outbox(cfg.mail.address, password).send(message)
	except (OSError, smtplib.SMTPException) as e:
		say(f"Couldn't send it: {e}")
		return
	say(f"Sent. It's in {owner}'s inbox.")


# The whole setup ---------------------------------------------------------


def run(say: Say) -> int:
	cfg = config.load()
	say("Setting up email-print. To keep an answer shown in brackets, press Enter.")
	try:
		printer = printer_step(cfg, say)
		defaults_step(cfg, say)
		if not mailbox_step(cfg, say):
			say("")
			say("The mailbox isn't set up, so setup stopped here. To try again: email-print setup")
			return 1
		senders_step(cfg, say)
		extras_step(cfg, say)
		background_step(say)
		instructions_step(cfg, printer, say)
	except (KeyboardInterrupt, EOFError):
		say("")
		say("Setup stopped. The steps you finished are saved; to carry on: email-print setup")
		return 130
	m = cfg.mail
	say("")
	say(f"All set. Email sent to {m.address} prints on {cfg.printer.name or 'the printer'}.")
	say(f"Who can print: {WHO[m.who_can_print]}. Old emails: {watcher.keeping_text(m.keep_days)}.")
	return 0


# One step at a time --------------------------------------------------------


def _printer_if_answering(cfg: config.Config) -> Printer | None:
	try:
		return service.connect(cfg)
	except (service.PrinterNotFound, ipp.IPPError):
		return None


def run_step(name: str, say: Say) -> int:
	"""Go through one step of the setup, to change just that."""
	cfg = config.load()
	token = _one_step.set(True)
	try:
		if name == "printer":
			printer_step(cfg, say)
		elif name == "printing":
			defaults_step(cfg, say)
		elif name == "mailbox":
			if not mailbox_step(cfg, say):
				say("The mailbox wasn't changed.")
				return 1
			_restart_for_new_account(say)
		elif name == "senders":
			senders_step(cfg, say)
		elif name == "extras":
			extras_step(cfg, say)
		elif name == "background":
			background_step(say)
		elif name == "instructions":
			instructions_step(cfg, _printer_if_answering(cfg), say)
		else:
			raise ValueError(f"no setup step called {name}")
	except (KeyboardInterrupt, EOFError):
		say("")
		say("Stopped. Anything already answered is saved.")
		return 130
	finally:
		_one_step.reset(token)
	return 0


def _restart_for_new_account(say: Say) -> None:
	"""The watcher signs in when it starts, so the service restarts to use the account just saved."""
	mgr = background.manager()
	if mgr is None or not mgr.installed():
		return
	try:
		mgr.restart_if_running()
	except background.ServiceError as e:
		say(f"Couldn't restart the background service: {e}")
		return
	say("The background service restarted, to sign in with it.")


# The settings as text ------------------------------------------------------


def limits_text(m: config.Mail) -> str:
	limits = []
	if m.pages_per_email:
		limits.append(f"{m.pages_per_email} pages per email")
	if m.pages_per_day:
		limits.append(f"{m.pages_per_day} pages a day")
	return ", ".join(limits) + " (not for you)" if limits else "none"


def settings_text(cfg: config.Config) -> list[str]:
	"""Every setting, for reading in a terminal."""
	m, p = cfg.mail, cfg.printer
	mailbox = m.address or "not set up"
	if m.address and not credentials.password_path().exists():
		mailbox += " (no app password saved)"
	if version := webengine.installed_version():
		formatted = f"print as they look (web engine version {version})"
	elif other := render.find_browser(cfg.tools.browser or None):
		formatted = f"laid out with {other}"
	else:
		formatted = "print as plain text (the web engine isn't installed)"
	office = "print" if render.find_office(cfg.tools.office or None) else "don't print (LibreOffice isn't installed)"
	mgr = background.manager()
	if mgr is None:
		running = f"Running in the background isn't available on {platform.system()} yet."
	elif problem := mgr.unavailable():
		running = problem
	else:
		running = mgr.status(messages=0).summary()[0]
	return [
		f"Printer: {p.name or p.uri or 'not chosen'}",
		f"How emails print: {cfg.print_options().describe()}",
		f"The printer's Gmail address: {mailbox}",
		f"Your own address: {m.owner or 'none'}",
		f"Who can print: {WHO.get(m.who_can_print, m.who_can_print)}",
		"Approved senders: " + (", ".join(m.approved) if m.approved else "none"),
		f"Page limits: {limits_text(m)}",
		f"Old emails: {watcher.keeping_text(m.keep_days)}",
		f"Formatted emails: {formatted}",
		f"Word, Excel and PowerPoint files: {office}",
		running,
		"",
		"To change something, go through its step of the setup:",
		"  email-print setup printer       which printer",
		"  email-print setup printing      colour, sides and quality when an email doesn't say",
		"  email-print setup mailbox       the printer's Gmail address and app password",
		"  email-print setup senders       your address, who can print, and old emails",
		"  email-print setup extras        the web engine and LibreOffice",
		"  email-print setup background    running in the background",
		"  email-print setup instructions  email yourself the instructions for printing",
		"Approved senders: email-print approve someone@example.com",
	]

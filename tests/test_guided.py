"""The guided setup: each step, running it again with Enter, and stopping part way.

The network, the printer, Gmail, downloads and the package manager are all
stand-ins, so nothing is printed, sent or installed.
"""

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

from emailprint import background, cli, config, credentials, discovery, gmail, guided, render, web, webengine
from emailprint.background import NAME, Systemd
from emailprint.options import MONO, SINGLE

CANON = discovery.FoundPrinter(
	"Canon GX2000 series", "ipps://canon.local:443/ipp/print", "192.0.2.10", "Canon GX2000", "uuid-canon", True
)
OTHER = discovery.FoundPrinter(
	"Office laser", "ipp://laser.local:631/ipp/print", "192.0.2.11", "Laser", "uuid-2", False
)
LIBREOFFICE = ["sudo", "pacman", "-S", "--needed", "libreoffice-fresh"]


class Terminal:
	"""Types the given answers, in order, and keeps the questions asked."""

	def __init__(self, monkeypatch, answers=()):
		self.answers = list(answers)
		self.prompts: list[str] = []
		monkeypatch.setattr("builtins.input", self.input)
		monkeypatch.setattr(guided.getpass, "getpass", self.input)

	def input(self, prompt=""):
		self.prompts.append(prompt)
		if not self.answers:
			raise AssertionError(f"Nothing left to answer: {prompt!r}")
		answer = self.answers.pop(0)
		if isinstance(answer, BaseException):
			raise answer
		return answer


class FakePrinter:
	identified: ClassVar[list[str]] = []

	def __init__(self, uri):
		self.uri = uri
		self.caps = SimpleNamespace(
			name="Canon GX2000 series" if "canon" in uri else "Printer at " + uri,
			sends=lambda: "Documents are sent as PWG raster at 600 dpi; photos as JPEGs.",
		)

	def status(self):
		return SimpleNamespace(summary=lambda: "State: idle\nProblems: none")

	def identify(self):
		FakePrinter.identified.append(self.uri)

	def help_text(self, defaults):
		return f"Add any of these words to the subject line ({defaults.describe()})."


@pytest.fixture
def world(tmp_path, monkeypatch):
	"""A computer with the Canon on the network and nothing set up yet."""
	monkeypatch.setenv("EMAIL_PRINT_CONFIG", str(tmp_path / "config" / "config.toml"))
	monkeypatch.setenv("EMAIL_PRINT_STATE", str(tmp_path / "state"))
	w = SimpleNamespace(
		printers=[CANON],
		signed_in=[],
		sign_in_error=None,
		engine=None,
		engine_installs=0,
		office=None,
		commands=[],
		command_result=0,
		sent=[],
		system=[],
	)
	FakePrinter.identified = []
	monkeypatch.setattr(guided, "Printer", FakePrinter)
	monkeypatch.setattr(discovery, "browse", lambda seconds=4.0: list(w.printers))

	def check_sign_in(address, password):
		w.signed_in.append((address, password))
		if w.sign_in_error:
			raise w.sign_in_error

	monkeypatch.setattr(gmail, "check_sign_in", check_sign_in)

	class Outbox:
		def __init__(self, address, password):
			self.address = address

		def send(self, message):
			w.sent.append(message)

	monkeypatch.setattr(gmail, "Outbox", Outbox)
	monkeypatch.setattr(webengine, "installed_version", lambda: w.engine)

	def install_engine(progress):
		w.engine_installs += 1
		w.engine = "131.0"
		return "/engine"

	monkeypatch.setattr(webengine, "install", install_engine)
	# What the engine says when it's checked, in turn; nothing means it works.
	w.engine_said = []
	w.browser, w.browser_said = None, None  # a browser on the computer, and what it says when checked

	def check(fresh=False, browser=None):
		if browser:
			assert browser == w.browser
			return w.browser_said
		return w.engine_said.pop(0) if w.engine_said else None

	monkeypatch.setattr(webengine, "check", check)
	w.can_add_profile = True
	monkeypatch.setattr(webengine, "can_add_profile", lambda: w.can_add_profile)
	monkeypatch.setenv("EMAIL_PRINT_DATA", str(tmp_path / "data"))
	monkeypatch.setattr(webengine, "PROFILES", tmp_path / "apparmor.d")
	monkeypatch.setattr(webengine.getpass, "getuser", lambda: "sam")
	monkeypatch.setattr(render, "find_browser", lambda configured=None: w.engine and "/engine" or w.browser)
	monkeypatch.setattr(render, "find_office", lambda configured=None: w.office)
	monkeypatch.setattr(guided, "office_install_command", lambda: LIBREOFFICE)
	monkeypatch.setattr(guided, "terminal", lambda: True)
	monkeypatch.setattr(web, "has_browser", lambda: False)  # a computer without a screen, unless a test says

	def run_command(command):
		w.commands.append(command)
		if w.command_result == 0:
			w.office = "/usr/bin/soffice"
		return w.command_result

	monkeypatch.setattr(guided, "run_command", run_command)

	def system(cmd, capture=True):
		w.system.append(" ".join(cmd))
		return subprocess.CompletedProcess(cmd, 0, "yes\n" if cmd[0] == "loginctl" else "", "")

	w.mgr = Systemd(system, tmp_path / "units", user="sam")
	monkeypatch.setattr(background, "manager", lambda: w.mgr)
	return w


def test_first_setup_goes_through_every_step(world, monkeypatch, capsys):
	terminal = Terminal(
		monkeypatch,
		[
			"",  # the only printer found
			"",  # yes, flash and beep
			"2",  # greyscale
			"",  # both sides
			"1",  # draft
			"Printer@Example.com",
			"abcd efgh ijkl mnop",  # the app password, as Google shows it
			"owner@example.com",
			"2",  # approved senders, and ask about anyone else
			"a month",
			"30",
			"",  # yes, download the web engine
			"",  # yes, install LibreOffice
			"",  # yes, run in the background
			"",  # yes, email the instructions
		],
	)
	assert cli.main(["setup"]) == 0
	assert terminal.answers == []
	out = capsys.readouterr().out

	cfg = config.load()
	assert cfg.printer == config.PrinterSettings(CANON.name, CANON.uuid, CANON.uri)
	assert FakePrinter.identified == [CANON.uri]
	assert cfg.defaults == config.Defaults(colour="greyscale", sides="double", quality="draft")
	assert (cfg.mail.address, cfg.mail.owner, cfg.mail.who_can_print, cfg.mail.keep_days) == (
		"printer@example.com",
		"owner@example.com",
		"ask",
		30,
	)
	assert world.signed_in == [("printer@example.com", "abcdefghijklmnop")]
	assert credentials.load_password() == "abcdefghijklmnop"
	assert guided.APP_PASSWORDS in out  # how to make an app password, since there's none saved
	assert "Please type a number of days, or 0." in out
	assert world.engine_installs == 1
	assert world.commands == [LIBREOFFICE]
	assert "LibreOffice is installed" in out
	assert world.mgr.unit_path.exists()
	assert f"systemctl --user enable {NAME}" in world.system

	(message,) = world.sent
	assert message["To"] == "owner@example.com"
	assert message["Subject"] == "How to print on Canon GX2000 series"
	body = message.get_content()
	assert "To print on Canon GX2000 series, email printer@example.com." in body
	assert "Word, Excel and PowerPoint files" in body
	assert "the printer's owner is asked to OK it" in body
	assert "greyscale" in body  # the options list, from the printer, with the new defaults

	for n in range(1, 7):
		assert f"Step {n} of 6:" in out
	assert "All set. Email sent to printer@example.com prints on Canon GX2000 series." in out
	assert "Old emails: to Gmail's Trash after 30 days." in out


@pytest.fixture
def set_up(world):
	cfg = config.Config()
	cfg.printer = config.PrinterSettings(CANON.name, CANON.uuid, CANON.uri)
	cfg.defaults = config.Defaults(colour="greyscale", sides="single", quality="high")
	cfg.mail.address = "printer@example.com"
	cfg.mail.owner = "owner@example.com"
	cfg.mail.who_can_print = "approved"
	cfg.mail.keep_days = 45
	config.save(cfg)
	credentials.save_password("abcdefghijklmnop")
	world.engine = "131.0"
	world.office = "/usr/bin/soffice"
	world.mgr.unit_dir.mkdir(parents=True)
	world.mgr.unit_path.write_text("")
	world.printers = [OTHER, CANON]
	return cfg


def test_running_it_again_keeps_every_answer_with_enter(set_up, world, monkeypatch, capsys):
	before = config.load()
	terminal = Terminal(monkeypatch, ["", "n", "", "", "", "", "", "", "", "", "n"])
	assert cli.main(["setup"]) == 0
	assert terminal.answers == []
	assert config.load() == before
	assert world.signed_in == [("printer@example.com", "abcdefghijklmnop")]  # checked again
	out = capsys.readouterr().out
	assert "2. Canon GX2000 series (chosen now)" in out
	assert guided.APP_PASSWORDS not in out
	assert "the web engine is installed (version 131.0)" in out
	assert "LibreOffice is installed, so they print" in out
	assert "Updated and restarted the background service" in out  # so it uses the settings
	assert FakePrinter.identified == []
	assert world.sent == []
	assert world.commands == []


def test_stopping_part_way_keeps_the_steps_already_done(world, monkeypatch, capsys):
	Terminal(monkeypatch, ["", "n", "", "", "", KeyboardInterrupt()])
	assert cli.main(["setup"]) == 130
	assert config.load().printer.name == CANON.name
	assert "Setup stopped. The steps you finished are saved" in capsys.readouterr().out


def test_setup_stops_when_gmail_wont_accept_the_app_password(world, monkeypatch, capsys):
	world.sign_in_error = gmail.SignInError("Gmail didn't accept the address and app password.")
	Terminal(monkeypatch, ["", "n", "", "", "", "printer@example.com", "wrong", "wrong", "wrong"])
	assert cli.main(["setup"]) == 1
	assert len(world.signed_in) == 3
	assert credentials.load_password() is None
	assert "The mailbox isn't set up, so setup stopped here." in capsys.readouterr().out


# Single steps


def test_choosing_greyscale_and_one_side(world, monkeypatch):
	Terminal(monkeypatch, ["2", "2", "3"])
	cfg = config.Config()
	guided.defaults_step(cfg, lambda _: None)
	options = config.load().print_options()
	assert (options.color, options.sides, options.quality) == (MONO, SINGLE, "high")


def test_no_printer_found_then_its_address_typed(world, monkeypatch, capsys):
	world.printers = []
	Terminal(monkeypatch, ["", "ipp://192.0.2.5/ipp/print", "n"])
	cfg = config.Config()
	assert guided.printer_step(cfg, print) is not None
	assert capsys.readouterr().out.count("No printers found.") == 2  # looked again after Enter
	assert config.load().printer == config.PrinterSettings("Printer at ipp://192.0.2.5/ipp/print", "", cfg.printer.uri)


def test_no_printer_found_and_skipped(world, monkeypatch, capsys):
	world.printers = []
	Terminal(monkeypatch, ["skip"])
	assert guided.printer_step(config.Config(), print) is None
	assert "No printer chosen." in capsys.readouterr().out


def test_a_browser_that_works_is_used(world, monkeypatch, capsys):
	world.browser = "/usr/bin/google-chrome-stable"
	world.office = "/usr/bin/soffice"
	Terminal(monkeypatch, [])  # nothing asked
	guided.extras_step(config.Config(), print)
	assert "Formatted emails: laid out with /usr/bin/google-chrome-stable." in capsys.readouterr().out
	assert world.engine_installs == 0


def test_a_browser_that_doesnt_work_brings_the_offer_of_the_engine(world, monkeypatch, capsys):
	"""Such as a Chromium on Ubuntu without an AppArmor profile, which can't start its sandbox."""
	world.browser = "/usr/bin/chromium"
	world.browser_said = "[FATAL:zygote_host_impl_linux.cc(132)] No usable sandbox!"
	world.office = "/usr/bin/soffice"
	terminal = Terminal(monkeypatch, [""])
	guided.extras_step(config.Config(), print)
	out = capsys.readouterr().out
	assert "Formatted emails: /usr/bin/chromium didn't lay out a test page, so they print as plain text." in out
	assert "What went wrong: [FATAL" in out
	assert terminal.prompts == ["Download and install the web engine now? It's about 130 MB [Y/n]: "]
	assert world.engine_installs == 1 and "Installed. Formatted emails will print as they look on screen." in out


def test_a_browser_chosen_in_the_settings_isnt_replaced(world, monkeypatch, capsys):
	world.browser = "/opt/mine/chrome"
	world.browser_said = "the page couldn't be laid out for printing"
	world.office = "/usr/bin/soffice"
	Terminal(monkeypatch, [])  # the engine isn't offered: the setting would still choose the browser
	cfg = config.Config()
	cfg.tools.browser = "/opt/mine/chrome"
	guided.extras_step(cfg, print)
	assert "/opt/mine/chrome didn't lay out a test page" in capsys.readouterr().out
	assert world.engine_installs == 0


def test_extras_declined(world, monkeypatch, capsys):
	Terminal(monkeypatch, ["n", "n"])
	guided.extras_step(config.Config(), print)
	out = capsys.readouterr().out
	assert "To install it later: email-print web-engine --install" in out
	assert f"To install it later: {' '.join(LIBREOFFICE)}" in out
	assert world.engine_installs == 0
	assert world.commands == []


NO_SANDBOX = "[1:1:1203/225106.2:FATAL:zygote_host_impl_linux.cc(132)] No usable sandbox!"


def test_the_engine_s_sandbox_profile_is_shown_and_added(world, monkeypatch, capsys):
	world.engine = "131.0"
	world.office = "/usr/bin/soffice"
	world.engine_said = [NO_SANDBOX]  # then it works
	terminal = Terminal(monkeypatch, [""])
	guided.extras_step(config.Config(), print)
	out = capsys.readouterr().out
	assert "this computer stops it starting its sandbox" in out
	assert 'profile email-print-web-engine-sam "' in out and "userns," in out  # the profile, shown first
	assert terminal.prompts == ["Run them now? They ask for your administrator password [Y/n]: "]
	profile = str(webengine.PROFILES / "email-print-web-engine-sam")
	(install, load) = world.commands
	assert install[:4] == ["sudo", "install", "-m", "644"] and install[-1] == profile
	assert load == ["sudo", "apparmor_parser", "-r", profile]
	assert f"    sudo apparmor_parser -r {profile}" in out
	assert "Added: the web engine starts its sandbox now" in out
	assert "Formatted emails: the web engine is installed (version 131.0), so they print as they look." in out


def test_the_profile_shown_is_the_one_added(world, monkeypatch):
	world.engine = "131.0"
	world.office = "/usr/bin/soffice"
	world.engine_said = [NO_SANDBOX]
	added = []
	monkeypatch.setattr(
		guided,
		"run_command",
		lambda command: command[1] == "install" and added.append(Path(command[-2]).read_text()) or 0,
	)
	Terminal(monkeypatch, ["y"])
	guided.extras_step(config.Config(), print)
	assert added[0] == webengine.profile_text()


def test_the_profile_declined(world, monkeypatch, capsys):
	world.engine = "131.0"
	world.office = "/usr/bin/soffice"
	world.engine_said = [NO_SANDBOX]
	Terminal(monkeypatch, ["n"])
	guided.extras_step(config.Config(), print)
	out = capsys.readouterr().out
	assert "To add it later: email-print web-engine --fix" in out
	assert "so they print as they look" not in out
	assert world.commands == []


def test_the_profile_isnt_added_without_someone_at_the_terminal(world, monkeypatch, capsys):
	world.engine = "131.0"
	world.office = "/usr/bin/soffice"
	world.engine_said = [NO_SANDBOX]
	monkeypatch.setattr(guided, "terminal", lambda: False)
	Terminal(monkeypatch, [])  # nothing asked
	guided.extras_step(config.Config(), print)
	assert "To fix it, run this in a terminal: email-print web-engine --fix" in capsys.readouterr().out
	assert world.commands == []


def test_when_the_profile_doesnt_help(world, monkeypatch, capsys):
	world.engine = "131.0"
	world.office = "/usr/bin/soffice"
	world.engine_said = [NO_SANDBOX, NO_SANDBOX]
	Terminal(monkeypatch, ["y"])
	guided.extras_step(config.Config(), print)
	out = capsys.readouterr().out
	assert "The profile is added, but the web engine still doesn't lay out a page. It said:" in out
	assert "No usable sandbox!" in out.split("still doesn't")[1]


def test_when_the_profile_isnt_added(world, monkeypatch, capsys):
	world.engine = "131.0"
	world.office = "/usr/bin/soffice"
	world.engine_said = [NO_SANDBOX]
	world.command_result = 1
	Terminal(monkeypatch, ["y"])
	guided.extras_step(config.Config(), print)
	out = capsys.readouterr().out
	assert "The profile wasn't added. To try again: email-print web-engine --fix" in out
	assert len(world.commands) == 1  # it stops at the first that fails


def test_no_profile_offered_where_it_wouldnt_help(world, monkeypatch, capsys):
	"""Namespaces turned off some other way: a profile can't fix that, so it says what the engine said."""
	world.engine = "131.0"
	world.office = "/usr/bin/soffice"
	world.engine_said = [NO_SANDBOX]
	world.can_add_profile = False
	Terminal(monkeypatch, [])
	guided.extras_step(config.Config(), print)
	out = capsys.readouterr().out
	assert "this computer doesn't let programs use" in out and "No usable sandbox!" in out
	assert "--fix" not in out and world.commands == []


def test_an_engine_that_fails_for_another_reason(world, monkeypatch, capsys):
	world.engine = "131.0"
	world.office = "/usr/bin/soffice"
	world.engine_said = ["error while loading shared libraries: libnss3.so"]
	Terminal(monkeypatch, [])
	guided.extras_step(config.Config(), print)
	out = capsys.readouterr().out
	assert "it didn't lay out a test page" in out and "libnss3.so" in out
	assert world.commands == []


def test_a_newly_installed_engine_is_checked(world, monkeypatch, capsys):
	world.office = "/usr/bin/soffice"
	world.engine_said = [NO_SANDBOX]
	Terminal(monkeypatch, ["", "n"])  # yes, download it; no profile for now
	guided.extras_step(config.Config(), print)
	out = capsys.readouterr().out
	assert world.engine_installs == 1
	assert "this computer stops it starting its sandbox" in out and "Installed." not in out


def test_web_engine_fix(world, monkeypatch, capsys):
	world.engine = "131.0"
	world.engine_said = [NO_SANDBOX]
	Terminal(monkeypatch, ["y"])
	assert cli.main(["web-engine", "--fix"]) == 0
	assert "The web engine works (version 131.0)" in capsys.readouterr().out
	assert len(world.commands) == 2
	assert cli.main(["web-engine", "--fix"]) == 0  # nothing to do the second time
	assert len(world.commands) == 2


def test_web_engine_fix_without_the_engine(world, capsys):
	assert cli.main(["web-engine", "--fix"]) == 1
	assert "To install it: email-print web-engine --install" in capsys.readouterr().out


def test_web_engine_status_says_when_it_doesnt_work(world, capsys):
	world.engine = "131.0"
	world.engine_said = [NO_SANDBOX]
	assert cli.main(["web-engine"]) == 1
	out = capsys.readouterr().out
	assert "but it doesn't work" in out and "email-print web-engine --fix" in out
	assert cli.main(["web-engine"]) == 0
	assert "Formatted emails print as they look on screen." in capsys.readouterr().out


def test_web_engine_status_with_a_browser_that_doesnt_work(world, capsys):
	world.browser = "/usr/bin/chromium"
	world.browser_said = "No usable sandbox!"
	assert cli.main(["web-engine"]) == 1
	out = capsys.readouterr().out
	assert "/usr/bin/chromium didn't lay out a test page" in out and "web-engine --install" in out
	world.browser_said = None
	assert cli.main(["web-engine"]) == 0
	assert "Using /usr/bin/chromium to lay out formatted emails." in capsys.readouterr().out


def test_removing_the_engine_offers_to_remove_its_profile(world, monkeypatch, capsys):
	webengine.PROFILES.mkdir()
	webengine.profile_path().write_text("profile")
	monkeypatch.setattr(webengine, "remove", lambda: True)

	def run_command(command):
		world.commands.append(command)
		if command[1] == "rm":
			webengine.profile_path().unlink()
		return 0

	monkeypatch.setattr(guided, "run_command", run_command)
	terminal = Terminal(monkeypatch, [""])
	assert cli.main(["web-engine", "--remove"]) == 0
	out = capsys.readouterr().out
	assert "Removed the web engine." in out and "Removed the profile." in out
	assert "sudo apparmor_parser -R" in terminal.prompts[0]
	assert [c[:3] for c in world.commands] == [["sudo", "apparmor_parser", "-R"], ["sudo", "rm", "-f"]]


def test_libreoffice_isnt_installed_without_someone_at_the_terminal(world, monkeypatch, capsys):
	world.engine = "131.0"
	monkeypatch.setattr(guided, "terminal", lambda: False)
	Terminal(monkeypatch, [])  # nothing asked
	guided.extras_step(config.Config(), print)
	assert f"To install it later: {' '.join(LIBREOFFICE)}" in capsys.readouterr().out
	assert world.commands == []


def test_when_libreoffice_doesnt_install(world, monkeypatch, capsys):
	world.engine = "131.0"
	world.command_result = 1
	Terminal(monkeypatch, [""])
	guided.extras_step(config.Config(), print)
	out = capsys.readouterr().out
	assert "LibreOffice didn't install." in out
	assert f"To install it later: {' '.join(LIBREOFFICE)}" in out


@pytest.mark.parametrize(
	("found", "uid", "command"),
	[
		("pacman", 1000, ["sudo", "pacman", "-S", "--needed", "libreoffice-fresh"]),
		(
			"apt-get",
			1000,
			["sudo", "apt-get", "install", "libreoffice-writer", "libreoffice-calc", "libreoffice-impress"],
		),
		("dnf", 0, ["dnf", "install", "libreoffice-writer", "libreoffice-calc", "libreoffice-impress"]),
		(None, 1000, None),
	],
)
def test_the_libreoffice_command_for_each_package_manager(monkeypatch, found, uid, command):
	monkeypatch.setattr(guided.platform, "system", lambda: "Linux")
	monkeypatch.setattr(guided.shutil, "which", lambda name: f"/usr/bin/{name}" if name == found else None)
	monkeypatch.setattr(guided.os, "geteuid", lambda: uid)
	assert guided.office_install_command() == command


def test_instructions_without_the_printer_or_libreoffice(world):
	cfg = config.Config()
	cfg.printer.name = "Canon GX2000 series"
	cfg.mail.address = "printer@example.com"
	cfg.mail.who_can_print = "approved"
	text = guided.instructions(cfg, None)
	assert text.startswith("To print on Canon GX2000 series, email printer@example.com.\n")
	assert "Attachments print: PDFs, photos and more." in text
	assert "Only senders the printer's owner has approved can print." in text
	assert "#help" in text  # the full options list


def test_without_systemd_it_says_to_run_watch(world, monkeypatch, capsys):
	monkeypatch.setattr(background, "manager", lambda: None)
	guided.background_step(print)
	assert "For now, run: email-print watch" in capsys.readouterr().out


def test_a_who_can_print_setting_it_doesnt_know_is_asked_again(world, monkeypatch):
	cfg = config.Config()
	cfg.mail.address = "printer@example.com"
	cfg.mail.who_can_print = "everybody"  # typed into the settings file by hand
	Terminal(monkeypatch, ["none", "", ""])
	guided.senders_step(cfg, lambda _: None)
	assert config.load().mail.who_can_print == "anyone"


# Browser or terminal, one step at a time, and the settings as text ---------------------------


def test_with_a_browser_it_asks_where_to_set_up(world, monkeypatch, capsys):
	monkeypatch.setattr(web, "has_browser", lambda: True)
	opened, ran = [], []
	monkeypatch.setattr(web, "open_page", lambda port, say, path="/": opened.append((port, path)) or 0)
	monkeypatch.setattr(guided, "run", lambda say: ran.append("terminal") or 0)

	Terminal(monkeypatch, [""])  # Enter: in the browser
	assert cli.main(["setup"]) == 0
	assert opened == [(8631, "/setup")] and ran == []
	assert "Set up in your web browser, or here in the terminal?" in capsys.readouterr().out

	Terminal(monkeypatch, ["2"])
	assert cli.main(["setup"]) == 0
	assert ran == ["terminal"]

	Terminal(monkeypatch, [])  # no question either way
	assert cli.main(["setup", "--terminal"]) == 0
	assert cli.main(["setup", "--browser"]) == 0
	assert ran == ["terminal", "terminal"] and opened == [(8631, "/setup")] * 2


def test_without_a_browser_setup_is_in_the_terminal(world, monkeypatch):
	ran = []
	monkeypatch.setattr(guided, "run", lambda say: ran.append("terminal") or 0)
	Terminal(monkeypatch, [])
	assert cli.main(["setup"]) == 0
	assert ran == ["terminal"]


def test_one_step_on_its_own(set_up, world, monkeypatch, capsys):
	Terminal(monkeypatch, ["1", "1", "2"])  # colour, both sides, normal
	assert cli.main(["setup", "printing"]) == 0
	out = capsys.readouterr().out
	assert "How emails print when they don't say" in out
	assert "Step " not in out
	cfg = config.load()
	assert cfg.defaults == config.Defaults(colour="colour", sides="double", quality="normal")
	assert (cfg.printer, cfg.mail) == (set_up.printer, set_up.mail)  # nothing else changed
	assert FakePrinter.identified == [] and world.sent == []


def test_the_mailbox_step_on_its_own_restarts_the_service(set_up, world, monkeypatch, capsys):
	Terminal(monkeypatch, ["", ""])  # the same address, and the saved app password
	assert cli.main(["setup", "mailbox"]) == 0
	assert world.signed_in == [("printer@example.com", "abcdefghijklmnop")]
	assert f"systemctl --user try-restart {NAME}" in world.system
	assert "The background service restarted, to sign in with it." in capsys.readouterr().out


def test_a_step_that_needs_the_mailbox_says_so(world, monkeypatch, capsys):
	Terminal(monkeypatch, [])
	assert cli.main(["setup", "instructions"]) == 0
	assert "email-print setup mailbox, then: email-print setup senders" in capsys.readouterr().out
	assert world.sent == []


def test_stopping_a_step_part_way(set_up, world, monkeypatch, capsys):
	Terminal(monkeypatch, ["2", KeyboardInterrupt()])
	assert cli.main(["setup", "printing"]) == 130
	assert "Stopped. Anything already answered is saved." in capsys.readouterr().out
	assert config.load().defaults == set_up.defaults


def test_the_settings_as_text(set_up, world, monkeypatch, capsys):
	set_up.mail.approved = ["friend@example.com"]
	set_up.mail.pages_per_email = 20
	set_up.mail.pages_per_day = 0
	config.save(set_up)
	assert cli.main(["settings"]) == 0  # no browser here, so as text
	out = capsys.readouterr().out
	for line in (
		"Printer: Canon GX2000 series",
		"How emails print: greyscale, one-sided, high quality",
		"The printer's Gmail address: printer@example.com",
		"Your own address: owner@example.com",
		"Who can print: approved senders only",
		"Approved senders: friend@example.com",
		"Page limits: 20 pages per email (not for you)",
		"Old emails: to Gmail's Trash after 45 days",
		"Formatted emails: print as they look (web engine version 131.0)",
		"Word, Excel and PowerPoint files: print",
		"  email-print setup mailbox       the printer's Gmail address and app password",
	):
		assert line + "\n" in out


def test_the_settings_as_text_before_setup(world, monkeypatch, capsys):
	monkeypatch.setattr(web, "has_browser", lambda: True)
	assert cli.main(["settings", "--text"]) == 0
	out = capsys.readouterr().out
	assert "Printer: not chosen\n" in out
	assert "The printer's Gmail address: not set up\n" in out
	assert "Formatted emails: print as plain text (the web engine isn't installed)\n" in out
	assert "Not running in the background.\n" in out

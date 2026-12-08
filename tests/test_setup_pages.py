"""First-time setup on the settings page: every step, from a computer with nothing set up.

The page runs as `email-print setup` shows it from a terminal window, with no
watcher. The network, the printer, Gmail, the download and systemd are
stand-ins, so nothing is printed, sent, downloaded or installed.
"""

import subprocess
import threading
from types import SimpleNamespace

import pytest
from test_web import KEY, Browser

from emailprint import (
	background,
	config,
	credentials,
	discovery,
	gmail,
	guided,
	render,
	service,
	watcher,
	web,
	webengine,
)
from emailprint.background import NAME, Systemd
from emailprint.printer import PrinterStatus, Supply
from emailprint.watcher import StopWhenIdle

CANON = discovery.FoundPrinter(
	"Canon GX2000 series", "ipps://canon.local:443/ipp/print", "192.0.2.10", "Canon GX2000", "uuid-canon", True
)
OTHER = discovery.FoundPrinter(
	"Office laser", "ipp://laser.local:631/ipp/print", "192.0.2.11", "Laser", "uuid-2", False
)


class FakePrinter:
	caps = SimpleNamespace(sends=lambda: "Documents are sent as PWG raster at 600 dpi; photos as JPEGs.")

	def __init__(self):
		self.identified = 0

	def status(self):
		return PrinterStatus("idle", [], "", [Supply("Black(BK)", "ink", 80)], "na_letter_8.5x11in")

	def identify(self):
		self.identified += 1

	def help_text(self, defaults):
		return "Add any of these words to the subject line."


@pytest.fixture
def blank(tmp_path, monkeypatch):
	"""The page from a terminal window, on a computer where nothing is set up yet."""
	monkeypatch.setenv("EMAIL_PRINT_CONFIG", str(tmp_path / "config" / "config.toml"))
	monkeypatch.setenv("EMAIL_PRINT_STATE", str(tmp_path / "state"))
	monkeypatch.delenv("INVOCATION_ID", raising=False)
	w = SimpleNamespace(printer=FakePrinter(), signed_in=[], sign_in_error=None, sent=[], engine=None, system=[])
	monkeypatch.setattr(discovery, "browse", lambda seconds=4.0: [OTHER, CANON])
	monkeypatch.setattr(service, "connect", lambda cfg, override=None, say=None: w.printer)

	def check_sign_in(address, password):
		w.signed_in.append((address, password))
		if w.sign_in_error:
			raise w.sign_in_error

	monkeypatch.setattr(gmail, "check_sign_in", check_sign_in)

	class Outbox:
		def __init__(self, address, password):
			pass

		def send(self, message):
			w.sent.append(message)

	monkeypatch.setattr(gmail, "Outbox", Outbox)
	monkeypatch.setattr(webengine, "installed_version", lambda: w.engine)
	monkeypatch.setattr(webengine, "install", lambda progress: setattr(w, "engine", "131.0"))
	w.needs_profile = False
	monkeypatch.setattr(webengine, "needs_profile", lambda: w.needs_profile)
	monkeypatch.setattr(render, "find_browser", lambda configured=None: None)
	monkeypatch.setattr(render, "find_office", lambda configured=None: None)
	monkeypatch.setattr(guided, "office_install_command", lambda: ["sudo", "pacman", "-S", "libreoffice-fresh"])

	w.show = "ActiveState=active\nSubState=running\nUnitFileState=enabled\n"

	def system(cmd, capture=True):
		w.system.append(" ".join(cmd))
		out = "yes\n" if cmd[0] == "loginctl" else w.show if cmd[:3] == ["systemctl", "--user", "show"] else ""
		return subprocess.CompletedProcess(cmd, 0, out, "")

	w.mgr = Systemd(system, tmp_path / "units", user="sam")
	monkeypatch.setattr(background, "manager", lambda: w.mgr)

	app = web.App(KEY, web.Shared(StopWhenIdle(), None, False, lambda _: None))
	w.handed_over = 0
	app.hand_over = lambda: setattr(w, "handed_over", w.handed_over + 1)
	server = web.Server(app, 0)
	threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
	w.browser = Browser(app.port, app.token)
	w.browser.sign_in()
	with watcher.one_watcher(config.state_dir(), wait=False):  # as the terminal window holds it
		yield w
	server.shutdown()
	server.server_close()


def choose_canon(browser):
	browser.get("/setup/printer")  # lists the printers on the network
	assert browser.post("/setup/printer/use", printer="1").status == 303


def follow(browser, response):
	assert response.status == 303, response.text
	return browser.get(response.headers["Location"])


def test_setup_in_the_browser_from_start_to_finish(blank):
	b = blank.browser
	r = b.get("/")
	assert r.status == 303 and r.headers["Location"] == "/setup"  # nothing set up: setup first

	start = b.get("/setup").text
	assert "<h1>Set up email-print</h1>" in start
	assert '<a class="button" href="/setup/printer">Start</a>' in start
	assert "<title>Set up email-print</title>" in start
	assert 'href="/"' not in start  # the settings would only send you back here

	# 1. The printer: none chosen, so the printers on the network are shown.
	r = b.get("/setup/printer")
	assert '<span class="caption">Step 1 of 6</span> The printer' in r.text
	assert "<title>The printer (step 1 of 6) – email-print</title>" in r.text
	assert 'action="/setup/printer/use"' in r.text and "Canon GX2000 series" in r.text
	r = follow(b, b.post("/setup/printer/use", printer="1"))
	assert config.load().printer == config.PrinterSettings(CANON.name, CANON.uuid, CANON.uri)
	assert "Chosen: Canon GX2000 series." in r.text
	assert "Documents are sent as PWG raster" in r.text
	follow(b, b.post("/setup/printer/identify"))
	assert blank.printer.identified == 1
	assert '<a class="button" href="/setup/printing">Continue</a>' in r.text

	# 2. How emails print.
	r = b.post("/setup/printing", colour="greyscale", sides="single", quality="draft")
	assert r.headers["Location"] == "/setup/mailbox"
	assert config.load().defaults == config.Defaults(colour="greyscale", sides="single", quality="draft")

	# 3. The mailbox, with how to make an app password since none is saved.
	page = b.get("/setup/mailbox").text
	assert guided.APP_PASSWORDS in page and "Keep it as it is" not in page
	blank.sign_in_error = gmail.SignInError("Gmail didn't accept that app password.")
	r = b.post("/setup/mailbox", address="Printer@Example.com", password="wrong")
	assert r.status == 400 and '<a href="#password">Gmail didn' in r.text
	blank.sign_in_error = None
	r = b.post("/setup/mailbox", address="Printer@Example.com", password="abcd efgh ijkl mnop")
	assert r.headers["Location"] == "/setup/senders"
	assert config.load().mail.address == "printer@example.com"
	assert credentials.load_password() == "abcdefghijklmnop"

	# 4. Who can print: asking for approval needs your own address.
	r = b.post("/setup/senders", owner="", who="ask", keep_days="30")
	assert r.status == 400 and '<a href="#who">Asking for approval needs your own address' in r.text
	r = b.post("/setup/senders", owner="Owner@Example.com", who="ask", keep_days="30")
	assert r.headers["Location"] == "/setup/extras"
	m = config.load().mail
	assert (m.owner, m.who_can_print, m.keep_days) == ("owner@example.com", "ask", 30)

	# 5. Extras: the web engine downloads from the page; LibreOffice needs a terminal.
	page = b.get("/setup/extras").text
	assert 'action="/setup/web-engine"' in page
	assert "<code>sudo pacman -S libreoffice-fresh</code>" in page
	r = follow(b, b.post("/setup/web-engine"))
	assert "Installed the web engine" in r.text and blank.engine == "131.0"
	assert 'action="/setup/web-engine"' not in r.text

	# 6. Running in the background: the service takes the page over from the terminal window.
	assert 'action="/setup/background"' in b.get("/setup/background").text
	r = b.post("/setup/background")
	assert r.status == 200
	assert "Installed and started the background service" in r.text
	assert "also running in another window" not in r.text  # that's the page's own window
	assert "The background service shows this page from now on" in r.text
	assert '<a class="button" href="/setup/done">Continue</a>' in r.text
	assert blank.mgr.unit_path.exists() and f"systemctl --user enable {NAME}" in blank.system
	assert blank.handed_over == 1

	# The end: a summary, and the instructions by email.
	done = b.get("/setup/done").text
	assert "<h1>All set</h1>" in done
	assert "Email sent to printer@example.com prints on Canon GX2000 series." in done
	r = follow(b, b.post("/setup/instructions"))
	assert "Sent the instructions to owner@example.com." in r.text
	(message,) = blank.sent
	assert message["To"] == "owner@example.com"

	# Set up now, so the settings page shows.
	assert b.get("/").status == 200


def test_going_through_again_shows_what_is_saved(blank):
	b = blank.browser
	choose_canon(b)
	b.post("/setup/mailbox", address="printer@example.com", password="abcdefghijklmnop")
	start = b.get("/setup").text
	assert "It’s set up already" in start and '<a href="/">Go to the settings</a>' in start
	page = b.get("/setup/printer").text
	assert "<h2>Canon GX2000 series</h2>" in page and 'href="/setup/printer/find"' in page
	page = b.get("/setup/mailbox").text
	assert guided.APP_PASSWORDS not in page.split("<form")[0]  # no how-to: a password is saved
	assert "Leave it empty to keep the saved one." in page
	assert '<a class="button" href="/setup/senders">Keep it as it is and continue</a>' in page
	# The saved app password is kept when the field is left empty.
	assert b.post("/setup/mailbox", address="printer@example.com", password="").status == 303
	assert blank.signed_in[-1] == ("printer@example.com", "abcdefghijklmnop")


def test_the_end_says_what_is_missing(blank):
	b = blank.browser
	page = b.get("/setup/done").text
	assert "<h1>Almost done</h1>" in page and 'href="/setup/mailbox"' in page
	b.post("/setup/mailbox", address="printer@example.com", password="abcdefghijklmnop")
	page = b.get("/setup/done").text
	assert "No printer is chosen yet" in page and 'href="/setup/printer"' in page
	assert b.post("/setup/background").headers["Location"] == "/setup/background"
	assert "Choose the printer first, in step 1." in b.get("/setup/background").text
	assert not blank.mgr.unit_path.exists() and blank.handed_over == 0


def test_a_part_set_up_computer_shows_the_settings_with_a_way_back_to_setup(blank):
	b = blank.browser
	choose_canon(b)
	page = b.get("/").text
	assert '<a href="/setup">Finish setting it up</a>' in page
	assert '<a href="/setup">Go through the setup again</a>' in page


def installed(w, show):
	w.mgr.unit_dir.mkdir(parents=True)
	w.mgr.unit_path.write_text("")
	w.show = show


def test_a_browser_that_doesnt_work_brings_the_offer_of_the_engine(blank, monkeypatch):
	monkeypatch.setattr(render, "find_browser", lambda configured=None: "/usr/bin/chromium")
	said = {"/usr/bin/chromium": "No usable sandbox!"}
	monkeypatch.setattr(webengine, "check", lambda fresh=False, browser=None: said.get(browser))
	page = blank.browser.get("/setup/extras").text
	assert "/usr/bin/chromium is on this computer, but it didn’t lay out a test page." in page
	assert 'action="/setup/web-engine"' in page
	said.clear()
	page = blank.browser.get("/setup/extras").text
	assert "laid out with /usr/bin/chromium, so they print as they look." in page
	assert 'action="/setup/web-engine"' not in page


def test_an_engine_that_needs_its_profile_says_what_to_run(blank):
	"""The page doesn't run sudo: the terminal command shows the profile and asks."""
	b = blank.browser
	blank.needs_profile = True
	r = follow(b, b.post("/setup/web-engine"))
	assert "Installed the web engine. It needs one more step: see below." in r.text
	assert "this computer stops it starting its sandbox" in r.text
	assert "<p><code>email-print web-engine --fix</code></p>" in r.text
	blank.needs_profile = False
	page = b.get("/setup/extras").text
	assert "The web engine is installed (version 131.0), so they print as they look." in page
	assert "web-engine --fix" not in page


def test_with_the_service_running_the_background_step_just_says_so(blank):
	installed(blank, "ActiveState=active\nSubState=running\nUnitFileState=enabled\nActiveEnterTimestamp=@1796300000\n")
	page = blank.browser.get("/setup/background").text
	assert 'action="/setup/background"' not in page
	assert "<p>Running in the background since " in page
	assert '<a class="button" href="/setup/done">Continue</a>' in page


def test_a_stopped_service_is_started_again(blank):
	"""Stopped because the mailbox wasn't set up then, which restarting by itself can't fix."""
	b = blank.browser
	choose_canon(b)
	b.post("/setup/mailbox", address="printer@example.com", password="abcdefghijklmnop")
	installed(
		blank, f"ActiveState=failed\nSubState=failed\nUnitFileState=enabled\nExecMainStatus={watcher.EXIT_NOT_SET_UP}\n"
	)
	page = b.get("/setup/background").text
	assert "It’s installed, but stopped, because the mailbox wasn’t set up then." in page
	assert 'class="primary">Start it</button>' in page
	r = b.post("/setup/background")
	assert "Updated and restarted the background service" in r.text
	assert f"systemctl --user restart {NAME}" in blank.system
	assert blank.handed_over == 1


def test_a_service_that_does_not_start_with_the_computer(blank):
	installed(blank, "ActiveState=active\nSubState=running\nUnitFileState=disabled\n")
	page = blank.browser.get("/setup/background").text
	assert "It’s running, but doesn’t start with the computer." in page
	assert 'class="primary">Fix that</button>' in page

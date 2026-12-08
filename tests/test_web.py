"""The settings page, through a real server on a spare port, as a browser would use it.

The printer, Gmail and the processor are stand-ins, so nothing prints or is sent.
"""

import http.client
import os
import re
import signal
import subprocess
import threading
import time
from email.message import EmailMessage
from html.parser import HTMLParser
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

from emailprint import background, config, credentials, discovery, gmail, pages, processor, service, web, webengine
from emailprint.printer import PrinterStatus, Supply
from emailprint.processor import PRINTED, WAITING
from emailprint.state import State
from emailprint.watcher import Stopping, StopWhenIdle

KEY = "the-page-key"


class FakeProcessor:
	def __init__(self, state: State):
		self.state = state
		self.cfg = config.load()
		self.decided: list[tuple[str, str]] = []
		self.unavailable = False

	def decide(self, code, decision):
		if self.unavailable:
			raise processor.PrinterUnavailable("switched off")
		mid = self.state.pending[code]["message_id"]
		self.decided.append((code, decision))
		self.state.release(code)
		return processor.Decision(
			"Printed the email from Sam.", f"The owner said {decision} to request {code}", [(mid, WAITING, PRINTED)]
		)


class FakePrinter:
	caps = SimpleNamespace(sends=lambda: "Documents are sent as PWG raster at 600 dpi; photos as JPEGs.")

	def __init__(self):
		self.identified = 0

	def status(self):
		return PrinterStatus(
			"idle",
			[],
			"",
			[Supply("Black(BK)", "ink", 100), Supply("Cyan", "ink", 90), Supply("MC", "waste-ink", 10)],
			"na_letter_8.5x11in",
		)

	def identify(self):
		self.identified += 1

	def help_text(self, defaults):
		return "Add any of these words to the subject line."


class Browser:
	"""Keeps the page's cookie and sends forms from the page, like a browser."""

	def __init__(self, port: int, token: str):
		self.port = port
		self.token = token
		self.cookie = ""

	def request(self, method, path, form=None, headers=None):
		conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
		sent = {"Host": f"127.0.0.1:{self.port}"}
		if self.cookie:
			sent["Cookie"] = self.cookie
		body = None
		if form is not None:
			body = urlencode(form)
			sent["Content-Type"] = "application/x-www-form-urlencoded"
			sent["Origin"] = f"http://127.0.0.1:{self.port}"
		sent.update(headers or {})
		conn.request(method, path, body, sent)
		response = conn.getresponse()
		result = SimpleNamespace(
			status=response.status, headers=dict(response.getheaders()), text=response.read().decode()
		)
		conn.close()
		return result

	def get(self, path, **headers):
		return self.request("GET", path, headers=headers)

	def post(self, path, headers=None, **fields):
		fields.setdefault("token", self.token)
		return self.request("POST", path, form=fields, headers=headers)

	def sign_in(self):
		r = self.get(f"/?key={KEY}")
		self.cookie = r.headers["Set-Cookie"].split(";")[0]
		return r


@pytest.fixture
def page(tmp_path, monkeypatch):
	monkeypatch.setenv("EMAIL_PRINT_CONFIG", str(tmp_path / "config" / "config.toml"))
	monkeypatch.setenv("EMAIL_PRINT_STATE", str(tmp_path / "state"))
	monkeypatch.delenv("INVOCATION_ID", raising=False)
	cfg = config.Config()
	cfg.printer = config.PrinterSettings("Canon GX2000 series", "uuid-canon", "ipps://canon.local/ipp/print")
	cfg.mail.address = "printer@example.com"
	cfg.mail.owner = "owner@example.com"
	config.save(cfg)
	credentials.save_password("abcdefghijklmnop")
	state = State(tmp_path / "state")
	proc = FakeProcessor(state)
	said: list[str] = []
	app = web.App(KEY, web.Shared(StopWhenIdle(), proc, True, said.append))
	moved: list = []
	monkeypatch.setattr(app.approvals, "file_in_gmail", moved.extend)
	printer = FakePrinter()
	monkeypatch.setattr(service, "connect", lambda cfg, override=None, say=None: printer)
	monkeypatch.setattr(background, "manager", lambda: None)
	# The pages check a browser works by starting it: not here, where one may be slow to start.
	monkeypatch.setattr(webengine, "check", lambda fresh=False, browser=None: None)
	server = web.Server(app, 0)
	threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
	browser = Browser(app.port, app.token)
	browser.sign_in()
	yield SimpleNamespace(
		app=app, server=server, browser=browser, state=state, proc=proc, said=said, moved=moved, printer=printer
	)
	server.shutdown()
	server.server_close()


# Who can open it, and change things


def test_the_page_needs_its_key(page):
	stranger = Browser(page.app.port, "")
	r = stranger.get("/")
	assert r.status == 403
	assert "email-print settings" in r.text
	assert stranger.get("/?key=wrong").status == 403
	r = stranger.get(f"/?key={KEY}")
	assert r.status == 303
	assert r.headers["Location"] == "/"  # the key leaves the address straight away
	assert r.headers["Set-Cookie"] == f"email_print_key={KEY}; HttpOnly; SameSite=Lax; Path=/; Max-Age=31536000"


def test_it_answers_only_at_its_own_address(page):
	# A web site pointing its own name at this computer gets nothing.
	assert page.browser.get("/", Host=f"evil.example:{page.app.port}").status == 400
	assert page.browser.get("/", Host=f"localhost:{page.app.port}").status == 200


def test_changes_only_come_from_the_page(page):
	b = page.browser
	refused = b.post("/keep", headers={"Origin": "http://evil.example"}, keep_days="1")
	assert refused.status == 403
	assert "so it wasn’t made" in refused.text
	assert b.post("/keep", headers={"Origin": "null"}, keep_days="1").status == 403
	assert b.post("/keep", token="guessed", keep_days="1").status == 403
	no_cookie = Browser(page.app.port, page.app.token)
	assert no_cookie.post("/keep", keep_days="1").status == 403
	assert config.load().mail.keep_days == 90
	assert b.post("/keep", keep_days="30").status == 303
	assert config.load().mail.keep_days == 30


def test_pages_are_sent_with_protective_headers(page):
	headers = page.browser.get("/").headers
	assert "default-src 'none'" in headers["Content-Security-Policy"]
	assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
	assert headers["Cache-Control"] == "no-store"
	assert headers["X-Content-Type-Options"] == "nosniff"
	# Browsers send forms with "Origin: null" under no-referrer, and the page would refuse its own forms.
	assert headers["Referrer-Policy"] == "same-origin"


# The settings


def test_saving_who_can_print(page):
	r = page.browser.post(
		"/who",
		who="approved",
		approved="sam@example.com\n\nAlex@Example.com\nsam@example.com",
		per_email="10",
		per_day="0",
	)
	assert (r.status, r.headers["Location"]) == (303, "/")
	m = config.load().mail
	assert (m.who_can_print, m.approved, m.pages_per_email, m.pages_per_day) == (
		"approved",
		["sam@example.com", "alex@example.com"],
		10,
		0,
	)
	text = page.browser.get("/").text
	assert '<div class="notice done" role="status"><p>Saved who can print.</p></div>' in text
	assert "Saved who can print." not in page.browser.get("/").text  # shown once


def test_mistakes_are_explained_next_to_their_fields(page):
	r = page.browser.post(
		"/who", who="anyone", approved="sam@example.com\nnot an address", per_email="lots", per_day="5"
	)
	assert r.status == 400
	assert "<title>Error: Settings – email-print</title>" in r.text
	assert '<a href="#approved">These aren’t email addresses: not an address</a>' in r.text
	assert '<a href="#per_email">' in r.text
	assert 'aria-describedby="approved-hint approved-error" aria-invalid="true"' in r.text
	assert "not an address</textarea>" in r.text  # what was typed is kept
	assert config.load().mail.approved == []


def test_asking_first_needs_the_owners_address(page):
	cfg = config.load()
	cfg.mail.owner = ""
	config.save(cfg)
	r = page.browser.post("/who", who="ask", approved="", per_email="50", per_day="200")
	assert "Asking first needs your own email address" in r.text
	assert config.load().mail.who_can_print == "anyone"


def test_saving_how_emails_print_and_old_emails(page):
	page.browser.post("/defaults", colour="greyscale", sides="single", quality="draft")
	assert config.load().defaults == config.Defaults("greyscale", "single", "draft")
	r = page.browser.post("/keep", keep_days="soon")
	assert "Type a number of days" in r.text
	page.browser.post("/keep", keep_days="0")
	assert config.load().mail.keep_days == 0
	assert "Saved. Old emails: all kept." in page.browser.get("/").text


# Waiting for approval


def hold(state: State, sender="sam@example.com", subject="Tickets") -> str:
	m = EmailMessage()
	m["From"] = f"Sam <{sender}>"
	m["Subject"] = subject
	m["Message-ID"] = "<tickets@example.com>"
	m.set_content("Please print.")
	m.add_attachment(b"%PDF-1.4", maintype="application", subtype="pdf", filename="tickets.pdf")
	return state.hold(m.as_bytes(), {"message_id": "<tickets@example.com>", "sender": sender, "name": "Sam"})


def finished(page):
	page.app.approvals.queue.join()


def test_waiting_emails_are_easy_to_find(page):
	assert "Waiting for approval (1)" not in page.browser.get("/").text
	hold(page.state)
	text = page.browser.get("/").text
	assert '<a href="/approvals">Waiting for approval (1)</a>' in text
	assert '1 email is waiting for your OK. <a href="/approvals">Review it</a>' in text


def test_answering_on_the_page(page):
	code = hold(page.state)
	text = page.browser.get("/approvals").text
	assert '<h2 id="request-' in text and "From Sam (sam@example.com)" in text
	assert "<dd>Tickets</dd>" in text
	assert "<dd>tickets.pdf</dd>" in text
	assert "Print it, and always print from sam@example.com" in text
	r = page.browser.post("/approvals", code=code, decision="always")
	assert r.status == 303
	finished(page)
	assert page.proc.decided == [(code, "always")]
	assert page.moved == [("<tickets@example.com>", WAITING, PRINTED)]
	assert f"The owner said always to request {code}" in page.said
	text = page.browser.get("/approvals").text
	assert "Nothing is waiting for your OK." in text
	assert f"Request {code}: Printed the email from Sam." in text


def test_an_answer_waits_for_the_watchers_turn(page):
	code = hold(page.state)
	with page.app.shared.stop.uninterrupted():  # the watcher is printing something
		page.browser.post("/approvals", code=code, decision="yes")
		time.sleep(0.2)
		assert page.proc.decided == []
	finished(page)
	assert page.proc.decided == [(code, "yes")]


def test_when_the_printer_cant_be_reached_the_email_keeps_waiting(page):
	code = hold(page.state)
	page.proc.unavailable = True
	page.browser.post("/approvals", code=code, decision="yes")
	finished(page)
	text = page.browser.get("/approvals").text
	assert "couldn&#x27;t reach the printer (switched off). It&#x27;s still waiting" in text
	assert f'name="code" value="{code}"' in text


def test_an_answer_to_a_closed_request(page):
	r = page.browser.post("/approvals", code="1234", decision="yes")
	assert r.status == 303
	assert "Request 1234 was already answered, or it expired." in page.browser.get("/approvals").text


# The printer


def test_printer_status_and_ink(page):
	text = page.browser.get("/printer").text
	assert "<h2>Canon GX2000 series</h2>" in text
	assert "<dt>Paper loaded</dt><dd>Letter (8.5 × 11 in)</dd>" in text
	assert '<tr><th scope="row">Black(BK)</th><td>100%</td></tr>' in text
	assert "MC (maintenance cartridge, how full)" in text
	assert "<p>Documents are sent as PWG raster at 600 dpi; photos as JPEGs.</p>" in text
	page.browser.post("/printer/identify")
	assert page.printer.identified == 1
	assert "Asked the printer to flash its lights and beep three times." in page.browser.get("/printer").text


def test_choosing_another_printer(page, monkeypatch):
	other = discovery.FoundPrinter(
		"Office laser", "ipp://laser.local/ipp/print", "192.0.2.11", "Laser", "uuid-2", False
	)
	canon = discovery.FoundPrinter("Canon GX2000 series", "ipps://canon.local/ipp/print", "", "", "uuid-canon", True)
	monkeypatch.setattr(discovery, "browse", lambda seconds=4.0: [canon, other])
	text = page.browser.get("/printer/find").text
	assert "Canon GX2000 series (chosen now)" in text
	assert page.browser.post("/printer/use").status == 400  # nothing chosen
	page.browser.post("/printer/use", printer="1")
	assert config.load().printer == config.PrinterSettings("Office laser", "uuid-2", "ipp://laser.local/ipp/print")
	r = page.browser.post("/printer/use", uri="laser.local")
	assert "The address starts with ipp:// or ipps://" in r.text


# The mailbox


def test_changing_the_app_password(page, monkeypatch):
	def check_sign_in(address, password):
		if password != "newpasswordabcde":
			raise gmail.SignInError("Gmail didn't accept the address and app password.")

	monkeypatch.setattr(gmail, "check_sign_in", check_sign_in)
	r = page.browser.post("/mailbox/account", address="printer@example.com", password="wrong password")
	assert r.status == 400
	assert "Gmail didn&#x27;t accept" in r.text
	assert "wrong password" not in r.text  # never shown again
	assert credentials.load_password() == "abcdefghijklmnop"
	r = page.browser.post("/mailbox/account", address="printer@example.com", password="newp assw ordabcde")
	assert r.status == 303
	assert credentials.load_password() == "newpasswordabcde"
	assert "Gmail accepted it. Restart email-print watch to use it." in page.browser.get("/mailbox").text


def test_keeping_the_saved_app_password(page, monkeypatch):
	checked = []
	monkeypatch.setattr(gmail, "check_sign_in", lambda address, password: checked.append(password))
	page.browser.post("/mailbox/account", address="printer@example.com", password="")
	assert checked == ["abcdefghijklmnop"]
	r = page.browser.post("/mailbox/account", address="other@example.com", password="")
	assert "Type the app password for this account" in r.text  # a new account needs its own


def test_your_own_address(page):
	r = page.browser.post("/mailbox/owner", owner="printer@example.com")
	assert "Use a different address from the printer’s" in r.text
	page.browser.post("/mailbox/owner", owner="Me@Example.com")
	assert config.load().mail.owner == "me@example.com"


def test_emailing_the_instructions(page, monkeypatch):
	sent = []

	class Outbox:
		def __init__(self, address, password):
			pass

		def send(self, message):
			sent.append(message)

	monkeypatch.setattr(gmail, "Outbox", Outbox)
	page.browser.post("/mailbox/instructions")
	(message,) = sent
	assert message["To"] == "owner@example.com"
	assert "Sent the instructions to owner@example.com." in page.browser.get("/mailbox").text


# Running in the background


def test_background_page(page, monkeypatch, tmp_path):
	def system(cmd, capture=True):
		out = ""
		if cmd[:4] == ["systemctl", "--user", "show", background.NAME]:
			out = "ActiveState=active\nSubState=running\nUnitFileState=enabled\nNRestarts=0\nExecMainStatus=0\n"
		elif cmd[0] == "loginctl":
			out = "yes\n"
		elif cmd[0] == "journalctl":
			out = '{"__REALTIME_TIMESTAMP": "1764772800000000", "MESSAGE": "Watching for email to print."}'
		return subprocess.CompletedProcess(cmd, 0, out, "")

	mgr = background.Systemd(system, tmp_path / "units", user="sam")
	mgr.unit_dir.mkdir()
	mgr.unit_path.write_text("")
	monkeypatch.setattr(background, "manager", lambda: mgr)
	text = page.browser.get("/background").text
	assert "<p>Running in the background.</p>" in text
	assert "It starts with the computer, even when nobody&#x27;s signed in." in text
	assert "Watching for email to print." in text


def test_background_page_says_when_the_engine_needs_its_profile(page, monkeypatch):
	monkeypatch.setattr(webengine, "installed_version", lambda: "131.0")
	monkeypatch.setattr(webengine, "needs_profile", lambda: True)
	text = page.browser.get("/background").text
	assert "this computer stops it starting its sandbox" in text
	assert "<p><code>email-print web-engine --fix</code></p>" in text
	assert "the web engine is installed (version 131.0)." not in text
	monkeypatch.setattr(webengine, "needs_profile", lambda: False)
	assert "Formatted emails: the web engine is installed (version 131.0).</p>" in page.browser.get("/background").text


# Every page


class Structure(HTMLParser):
	def __init__(self):
		super().__init__()
		self.h1 = 0
		self.ids: set[str] = set()
		self.labels: set[str] = set()
		self.fields: list[str] = []
		self.lang = ""

	def handle_starttag(self, tag, attrs):
		a = dict(attrs)
		if tag == "html":
			self.lang = a.get("lang", "")
		if tag == "h1":
			self.h1 += 1
		if "id" in a:
			self.ids.add(a["id"])
		if tag == "label":
			self.labels.add(a.get("for", ""))
		if tag in ("input", "textarea", "select") and a.get("type") != "hidden":
			self.fields.append(a.get("id", ""))


@pytest.mark.parametrize(
	"path",
	[
		"/",
		"/approvals",
		"/printer",
		"/mailbox",
		"/background",
		"/printer/find",
		"/setup",
		"/setup/printer",
		"/setup/printer/find",
		"/setup/printing",
		"/setup/mailbox",
		"/setup/senders",
		"/setup/extras",
		"/setup/background",
		"/setup/done",
	],
)
def test_every_page_has_one_heading_and_labelled_fields(page, monkeypatch, path):
	monkeypatch.setattr(discovery, "browse", lambda seconds=4.0: [])
	hold(page.state)
	r = page.browser.get(path)
	assert r.status == 200
	s = Structure()
	s.feed(r.text)
	assert s.lang == "en"
	assert s.h1 == 1
	assert "main" in s.ids  # the skip link's target
	for field in s.fields:
		assert field and field in s.labels, f"{path}: field {field!r} has no label"
	links = re.findall(r'href="#([^"]+)"', r.text)
	assert all(link in s.ids for link in links)


def test_paper_names():
	assert pages.paper_name("na_letter_8.5x11in") == "Letter (8.5 × 11 in)"
	assert pages.paper_name("iso_a4_210x297mm") == "A4 (210 × 297 mm)"
	assert pages.paper_name("na_index-4x6_4x6in") == "Index 4x6 (4 × 6 in)"
	assert pages.paper_name("custom") == "custom"


def test_a_taken_port_doesnt_stop_the_watcher(page):
	said = []
	shared = web.Shared(StopWhenIdle(), None, True, said.append)
	assert web.start(shared, page.app.port) is None
	assert said[0].startswith(f"Couldn't start the settings page on port {page.app.port}")


# Stopping while the page is printing


def test_a_stop_waits_for_the_pages_print_then_stops_the_watcher():
	stop = StopWhenIdle()
	previous = signal.signal(signal.SIGTERM, stop)
	printing, finish = threading.Event(), threading.Event()

	def approve():
		with stop.uninterrupted():
			printing.set()
			finish.wait(5)

	worker = threading.Thread(target=approve)
	worker.start()
	try:
		printing.wait(5)
		os.kill(os.getpid(), signal.SIGTERM)  # while the page's print is going
		time.sleep(0.1)  # the watcher carries on waiting
		with pytest.raises(Stopping):
			finish.set()
			time.sleep(5)  # stopped as soon as the print finishes
	finally:
		finish.set()
		worker.join(5)
		signal.signal(signal.SIGTERM, previous)

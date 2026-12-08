"""The settings page: a small web server for this computer only.

It listens at http://127.0.0.1:8631 (the port is a setting), so nothing else on
the network can reach it, and it answers only browsers that have the page's key.
`email-print settings` opens it with the key in the address; the page swaps the
key for a cookie straight away, so after that the plain address can be bookmarked.

Changes are made with ordinary forms, which only work from the page itself: the
cookie is never sent with requests from other sites, each form carries a token
other sites can't know, and the request has to come from the page's own address.
The page answers only to its own address, so a web site can't reach it by
pointing a name of its own at this computer.

The background service runs it alongside the watcher. An email approved on the
page is printed by a worker thread, taking turns with the watcher. Without the
watcher, `email-print settings` and `email-print setup` show it from a terminal
window; setting up the background service from the page hands the page over to
the service.

First-time setup, at /setup, is in setuppages.py.
"""

from __future__ import annotations

import hmac
import imaplib
import os
import platform
import queue
import smtplib
import threading
import traceback
import webbrowser
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

from . import (
	background,
	config,
	content,
	credentials,
	discovery,
	gmail,
	guided,
	ipp,
	processor,
	render,
	service,
	watcher,
	webengine,
)
from .options import MONO, SINGLE
from .pages import (
	STYLE,
	WHO_OPTIONS,
	button,
	e,
	form,
	layout,
	paper_name,
	paragraphs,
	radios,
	text_field,
	textarea,
)
from .printer import Printer
from .setuppages import SetupPages, sandbox_note
from .state import State
from .watcher import AlreadyRunning, NotSetUp, StopWhenIdle, make_processor, one_watcher

COOKIE = "email_print_key"
MAX_FORM = 64 * 1024
HOST = "127.0.0.1"

Say = Callable[[str], None]


def address(port: int, key: str = "", path: str = "/") -> str:
	return f"http://{HOST}:{port}{path}" + (f"?key={key}" if key else "")


def has_browser() -> bool:
	"""Whether a browser can show the page here: not on a computer without a screen, or over SSH."""
	if platform.system() in ("Windows", "Darwin"):
		return True
	return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


@dataclass
class Response:
	status: int = 200
	body: str | bytes = ""
	headers: list[tuple[str, str]] = field(default_factory=list)
	content_type: str = "text/html; charset=utf-8"


def redirect(path: str, *headers: tuple[str, str]) -> Response:
	return Response(303, headers=[("Location", path), *headers])


@dataclass
class Shared:
	"""What the page shares with the watcher."""

	stop: StopWhenIdle  # turns at the work, so approvals don't print alongside the watcher
	processor: processor.Processor | None  # None when the mailbox isn't set up
	watching: bool  # whether the watcher runs alongside the page
	say: Say


# Approvals given on the page ----------------------------------------------


class Approvals:
	"""Carries out answers given on the page, one at a time, taking turns with the watcher."""

	def __init__(self, shared: Shared):
		self.shared = shared
		self.queue: queue.Queue[tuple[str, str]] = queue.Queue()
		self.working: set[str] = set()
		self.done: list[str] = []  # what came of recent answers, newest first
		self.thread = threading.Thread(target=self._work, name="approvals", daemon=True)
		self.thread.start()

	def answer(self, code: str, decision: str) -> None:
		if code not in self.working:
			self.working.add(code)
			self.queue.put((code, decision))

	def _work(self) -> None:
		while True:
			code, decision = self.queue.get()
			try:
				self._decide(code, decision)
			except Exception:  # noqa: BLE001 - one answer going wrong mustn't stop the rest
				self.shared.say(f"Something went wrong with the answer to request {code}:\n" + traceback.format_exc())
				self._note(f"Request {code}: something went wrong. It's still waiting; try again.")
			finally:
				self.working.discard(code)
				self.queue.task_done()

	def _decide(self, code: str, decision: str) -> None:
		proc = self.shared.processor
		assert proc is not None
		with self.shared.stop.uninterrupted():
			proc.cfg = config.load()  # settings changed on the page
			try:
				result = proc.decide(code, decision)
			except KeyError:
				self._note(f"Request {code} was already answered, or it expired.")
				return
			except processor.PrinterUnavailable as e:
				self._note(f"Request {code}: couldn't reach the printer ({e}). It's still waiting; try again later.")
				return
		self.shared.say(result.note)
		self._note(f"Request {code}: {result.answer}".replace("\n", " "))
		self.file_in_gmail(result.moves)

	def file_in_gmail(self, moves: list[tuple[str, str, str]]) -> None:
		cfg = config.load()
		try:
			with gmail.Mailbox(cfg.mail.address, credentials.load_password() or "") as box:
				box.prepare(processor.LABELS)
				for move in moves:
					box.move_message(*move)
		except (gmail.SignInError, imaplib.IMAP4.error, OSError) as e:
			self.shared.say(f"Couldn't file the email in Gmail: {e}")

	def _note(self, text: str) -> None:
		self.done = [text, *self.done][:10]


# The pages ----------------------------------------------------------------


def _number(value: str) -> int | None:
	value = value.strip()
	return int(value) if value.isdigit() else None


def _when(timestamp: float) -> str:
	t = datetime.fromtimestamp(timestamp)
	return f"{t.day} {t:%B}, {t:%H:%M}"


class App(SetupPages):
	"""Answers each request: checks it may, then shows a page or makes a change."""

	def __init__(self, key: str, shared: Shared, port: int = 0):
		self.key = key
		self.shared = shared
		self.port = port
		self.token = hmac.new(key.encode(), b"forms", "sha256").hexdigest()
		self.notice: tuple[str, str] | None = None  # shown once, on the next page
		self.approvals = Approvals(shared) if shared.processor else None
		self.found: list[discovery.FoundPrinter] = []
		# Set when the page runs from a terminal window: stops it there, so the background service can show it.
		self.hand_over: Callable[[], None] | None = None

	# Checks

	def handle(self, method: str, path: str, query: str, headers: Mapping[str, str], body: bytes) -> Response:
		host = headers.get("Host", "")
		if host not in (f"{HOST}:{self.port}", f"localhost:{self.port}"):
			return Response(400, "This page only answers at its own address.", content_type="text/plain")
		if path == "/style.css":
			return Response(body=STYLE, content_type="text/css; charset=utf-8")
		params = parse_qs(query)
		if method == "GET" and "key" in params:
			if hmac.compare_digest(params["key"][0], self.key):
				cookie = f"{COOKIE}={self.key}; HttpOnly; SameSite=Lax; Path=/; Max-Age=31536000"
				return redirect(path, ("Set-Cookie", cookie))
			return self._locked_out()
		if not hmac.compare_digest(self._cookie(headers), self.key):
			return self._locked_out()
		if method == "POST":
			form_data = {k: v[0] for k, v in parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True).items()}
			if headers.get("Origin") != f"http://{host}" or not hmac.compare_digest(
				form_data.get("token", ""), self.token
			):
				body = paragraphs("That change didn’t come from the settings page, so it wasn’t made.")
				return Response(403, layout("Not changed", body + '<p><a href="/">Go to the settings</a></p>'))
			action = self.POSTS.get(path)
			return action(self, form_data) if action else Response(404, self._not_found())
		show = self.GETS.get(path)
		return show(self, params) if show else Response(404, self._not_found())

	def _cookie(self, headers: Mapping[str, str]) -> str:
		for part in headers.get("Cookie", "").split(";"):
			name, _, value = part.strip().partition("=")
			if name == COOKIE:
				return value
		return ""

	def _locked_out(self) -> Response:
		body = (
			paragraphs(
				"This page needs its key. To open it, run this on this computer:",
			)
			+ "<p><code>email-print settings</code></p>"
		)
		return Response(403, layout("Settings", body))

	def _not_found(self) -> str:
		return layout("Page not found", '<p><a href="/">Go to the settings</a></p>', current="")

	def _page(self, title: str, body: str, current: str | None, errors=(), caption: str = "") -> Response:
		notice, self.notice = self.notice, None
		return Response(
			400 if errors else 200,
			layout(title, body, current, self._waiting(), None if errors else notice, errors, caption),
		)

	def _done(self, path: str, text: str, kind: str = "done") -> Response:
		self.notice = (kind, text)
		return redirect(path)

	def _waiting(self) -> int:
		return len(State(config.state_dir()).pending)

	# Settings: the main page

	def settings(self, params, values: Mapping[str, str] | None = None, errors=()) -> Response:
		cfg = config.load()
		if not (cfg.mail.address or cfg.printer.name or cfg.printer.uri):
			return redirect("/setup")  # nothing is set up yet
		m, d = cfg.mail, cfg.print_options()
		v = dict(values or {})
		err = dict(errors)
		parts = []
		if not (m.address and credentials.password_path().exists()) or not (cfg.printer.name or cfg.printer.uri):
			parts.append(
				'<div class="panel"><p>email-print isn’t completely set up yet, so emails aren’t printed. '
				'<a href="/setup">Finish setting it up</a></p></div>'
			)
		waiting = self._waiting()
		if waiting:
			noun = "email is" if waiting == 1 else "emails are"
			parts.append(f'<div class="panel"><p>{waiting} {noun} waiting for your OK. <a href="/approvals">Review')
			parts.append(f" {'it' if waiting == 1 else 'them'}</a></p></div>")
		if not self.shared.watching:
			parts.append(
				'<div class="panel"><p>The mailbox watcher isn’t running, so emails aren’t printed. '
				"To start it: <code>email-print service install</code></p></div>"
			)
		who = (
			self._who_field(v.get("who", m.who_can_print), err.get("who", ""))
			+ textarea(
				"approved",
				"Approved senders",
				v.get("approved", "\n".join(m.approved)),
				hint="One email address on each line. Your own address can always print.",
				error=err.get("approved", ""),
			)
			+ text_field(
				"per_email",
				"Most pages in one email",
				v.get("per_email", m.pages_per_email),
				hint="0 for no limit. Limits don’t apply to you.",
				error=err.get("per_email", ""),
				attrs='inputmode="numeric"',
			)
			+ text_field(
				"per_day",
				"Most pages in a day",
				v.get("per_day", m.pages_per_day),
				hint="0 for no limit.",
				error=err.get("per_day", ""),
				attrs='inputmode="numeric"',
			)
			+ button("Save who can print")
		)
		printing = self._printing_fields(d) + button("Save print settings")
		keep = self._keep_field(v.get("keep_days", m.keep_days), err.get("keep_days", "")) + button("Save")
		parts += [
			'<section aria-labelledby="who-title"><h2 id="who-title">Who can print</h2>',
			form("/who", self.token, who),
			"</section>",
			'<section aria-labelledby="printing-title"><h2 id="printing-title">How emails print</h2>',
			(
				"<p>When an email doesn’t say. People can still choose for each email, with words like "
				"#bw or #single in the subject.</p>"
			),
			form("/defaults", self.token, printing),
			"</section>",
			'<section aria-labelledby="keep-title"><h2 id="keep-title">Old emails</h2>',
			form("/keep", self.token, keep),
			"</section>",
			'<section aria-labelledby="setup-title"><h2 id="setup-title">Setup</h2>',
			'<p><a href="/setup">Go through the setup again</a>, one step at a time, to check or change each part.</p>',
			"</section>",
		]
		return self._page("Settings", "".join(parts), "/", list(errors))

	# Fields and checks shared with the setup pages

	def _who_field(self, current: str, error: str = "") -> str:
		return radios("who", "Who can print by emailing the printer?", WHO_OPTIONS, current, error=error)

	def _keep_field(self, value: object, error: str = "") -> str:
		return text_field(
			"keep_days",
			"Days to keep emails the printer has finished with",
			value,
			hint="After this, they and the printer’s replies go to Gmail’s Trash, which Gmail empties after "
			"30 days. Starred emails are kept. 0 keeps them all.",
			error=error,
			attrs='inputmode="numeric"',
		)

	def _printing_fields(self, d) -> str:
		return (
			radios("colour", "Colour", (("colour", "Colour"), ("greyscale", "Greyscale")), _colour(d))
			+ radios("sides", "Sides", (("double", "Both sides of the paper"), ("single", "One side")), _sides(d))
			+ radios(
				"quality",
				"Quality",
				(("draft", "Draft: faster, uses less ink"), ("normal", "Normal"), ("high", "Best")),
				d.quality,
			)
		)

	def _save_printing(self, f: Mapping[str, str]) -> bool:
		colour, sides, quality = f.get("colour"), f.get("sides"), f.get("quality")
		if colour not in guided.COLOURS or sides not in guided.SIDES or quality not in guided.QUALITIES:
			return False
		cfg = config.load()
		cfg.defaults = config.Defaults(colour=colour, sides=sides, quality=quality)
		config.save(cfg)
		return True

	def _owner_field(self, value: str, error: str = "") -> str:
		return text_field(
			"owner",
			"Your own email address",
			value,
			hint="It gets approval requests, and a copy when someone not on your list prints. Leave it empty for none.",
			error=error,
			kind="email",
			attrs='autocomplete="email" spellcheck="false" autocapitalize="none"',
		)

	@staticmethod
	def _owner_problem(owner: str, cfg: config.Config) -> str:
		if owner and ("@" not in owner or " " in owner):
			return "Type your email address, or leave it empty"
		if owner and owner == cfg.mail.address.lower():
			return "Use a different address from the printer’s"
		return ""

	def _account_fields(self, cfg: config.Config, v: Mapping[str, str], err: Mapping[str, str]) -> str:
		saved = credentials.load_password() is not None
		return text_field(
			"address",
			"The printer’s Gmail address",
			v.get("address", cfg.mail.address),
			error=err.get("address", ""),
			kind="email",
			attrs='autocomplete="off" spellcheck="false" autocapitalize="none"',
		) + text_field(
			"password",
			"App password",
			"",
			hint=("Leave it empty to keep the saved one. " if saved else "")
			+ "It’s 16 letters, made on the Google Account’s "
			f'<a href="{guided.APP_PASSWORDS}">App passwords page</a>.',
			error=err.get("password", ""),
			kind="password",
			attrs='autocomplete="new-password" spellcheck="false"',
		)

	def _save_account(self, f: Mapping[str, str]) -> list[tuple[str, str]]:
		"""Check the account with Gmail and save it. Returns what's wrong, if anything."""
		cfg = config.load()
		address = f.get("address", "").strip().lower()
		password = credentials.clean(f.get("password", ""))
		saved = credentials.load_password() if address == cfg.mail.address.lower() else None
		if "@" not in address:
			return [("address", "Type the printer’s Gmail address")]
		if not (password or saved):
			return [("password", "Type the app password for this account")]
		try:
			gmail.check_sign_in(address, password or saved or "")
		except gmail.SignInError as err:
			return [("password", str(err))]
		except OSError as err:
			return [("address", f"Couldn’t reach Gmail: {err}")]
		cfg.mail.address = address
		config.save(cfg)
		if password:
			credentials.save_password(password)
		return []

	def _identify(self) -> tuple[str, str]:
		try:
			service.connect(config.load()).identify()
		except (service.PrinterNotFound, ipp.IPPError) as err:
			return "problem", f"It couldn’t: {err}"
		return "done", "Asked the printer to flash its lights and beep three times."

	def _printer_choice(self, action: str, values: Mapping[str, str] | None, errors) -> str:
		"""The printers found on the network to choose from, and a field for typing an address."""
		self.found = discovery.browse()
		current = config.load().printer
		parts = []
		if self.found:
			options = [
				(str(n), p.name + (" (chosen now)" if p.uuid == current.uuid or p.name == current.name else ""))
				for n, p in enumerate(self.found)
			]
			parts.append(
				form(
					action,
					self.token,
					radios("printer", "Printers found", options, "", error=dict(errors).get("printer", ""))
					+ button("Use this printer"),
				)
			)
		else:
			parts.append(paragraphs("No printers found. Check the printer is switched on and on the same network."))
		parts.append("<h2>Or type its address</h2>")
		parts.append(
			form(
				action,
				self.token,
				text_field(
					"uri",
					"The printer’s address",
					(values or {}).get("uri", ""),
					hint="It starts with ipp:// or ipps://",
					error=dict(errors).get("uri", ""),
				)
				+ button("Use this address", secondary=True),
			)
		)
		return "".join(parts)

	def _use_printer(self, f: Mapping[str, str]) -> list[tuple[str, str]]:
		"""Save the printer chosen. Returns what's wrong, if anything."""
		cfg = config.load()
		uri = f.get("uri", "").strip()
		if uri:
			if not uri.startswith(("ipp://", "ipps://")):
				return [("uri", "The address starts with ipp:// or ipps://")]
			try:
				name = Printer(uri).caps.name
			except ipp.IPPError as err:
				return [("uri", f"No printer answered at that address: {err}")]
			cfg.printer = config.PrinterSettings(name=name, uuid="", uri=uri)
		else:
			choice = f.get("printer", "")
			if not choice.isdigit() or int(choice) >= len(self.found):
				return [("printer", "Choose a printer")]
			p = self.found[int(choice)]
			cfg.printer = config.PrinterSettings(name=p.name, uuid=p.uuid, uri=p.uri)
		config.save(cfg)
		return []

	def _send_instructions(self) -> tuple[str, str]:
		cfg = config.load()
		password = credentials.load_password()
		if not cfg.mail.owner or not password:
			return "problem", "Add your own address first."
		try:
			printer = service.connect(cfg)
		except (service.PrinterNotFound, ipp.IPPError):
			printer = None
		name = cfg.printer.name or "the printer"
		message = processor.new_message(
			cfg, cfg.mail.owner, f"How to print on {name}", guided.instructions(cfg, printer)
		)
		try:
			gmail.Outbox(cfg.mail.address, password).send(message)
		except (OSError, smtplib.SMTPException) as err:
			return "problem", f"Couldn’t send it: {err}"
		return "done", f"Sent the instructions to {cfg.mail.owner}."

	def save_who(self, f: dict[str, str]) -> Response:
		cfg = config.load()
		errors = []
		who = f.get("who", "")
		if who not in dict(WHO_OPTIONS):
			errors.append(("who", "Choose who can print"))
		elif who == "ask" and not cfg.mail.owner:
			errors.append(("who", "Asking first needs your own email address. Add it on the Mailbox page first."))
		approved = [a.strip().lower() for a in f.get("approved", "").splitlines() if a.strip()]
		wrong = [a for a in approved if "@" not in a or " " in a]
		if wrong:
			errors.append(("approved", f"These aren’t email addresses: {', '.join(wrong)}"))
		per_email, per_day = _number(f.get("per_email", "")), _number(f.get("per_day", ""))
		if per_email is None:
			errors.append(("per_email", "Type a number of pages for one email, or 0 for no limit"))
		if per_day is None:
			errors.append(("per_day", "Type a number of pages for a day, or 0 for no limit"))
		if errors:
			return self.settings({}, f, errors)
		m = cfg.mail
		m.who_can_print, m.approved = who, list(dict.fromkeys(approved))
		m.pages_per_email, m.pages_per_day = per_email or 0, per_day or 0
		config.save(cfg)
		return self._done("/", "Saved who can print.")

	def save_defaults(self, f: dict[str, str]) -> Response:
		if not self._save_printing(f):
			return self._done("/", "Choose colour, sides and quality.", "problem")
		return self._done("/", "Saved how emails print.")

	def save_keep(self, f: dict[str, str]) -> Response:
		days = _number(f.get("keep_days", ""))
		if days is None:
			return self.settings({}, f, [("keep_days", "Type a number of days, or 0 to keep them all")])
		cfg = config.load()
		cfg.mail.keep_days = days
		config.save(cfg)
		return self._done("/", f"Saved. Old emails: {watcher.keeping_text(days)}.")

	# Waiting for approval

	def approvals_page(self, params) -> Response:
		if not self.approvals:
			body = paragraphs("Approvals need the mailbox set up first.") + '<p><a href="/mailbox">Mailbox</a></p>'
			return self._page("Waiting for approval", body, "/approvals")
		state = State(config.state_dir())
		parts = []
		if not state.pending:
			parts.append(paragraphs("Nothing is waiting for your OK."))
		for code, req in sorted(state.pending.items(), key=lambda item: item[1].get("requested", 0)):
			parts.append(self._request(state, code, req))
		if self.approvals.done:
			items = "".join(f"<li>{e(text)}</li>" for text in self.approvals.done)
			parts.append(f'<h2>Answered on this page</h2><ul class="log">{items}</ul>')
		return self._page("Waiting for approval", "".join(parts), "/approvals")

	def _request(self, state: State, code: str, req: dict) -> str:
		sender = req.get("sender", "")
		who = f"{req['name']} ({sender})" if req.get("name") else sender
		raw = state.held_email(code)
		subject, files = "(missing)", ""
		if raw is not None:
			msg = processor.parse(raw)
			subject = " ".join(str(msg.get("Subject", "")).split()) or "(no subject)"
			found = content.extract(msg)
			names = [a.label for a in found.attachments + found.photos]
			files = ", ".join(names) if names else "None: the message itself prints"
		asked = req.get("requested", 0)
		details = (
			f"<dl><dt>Subject</dt><dd>{e(subject)}</dd>"
			f"<dt>Attachments</dt><dd>{e(files)}</dd>"
			f"<dt>Asked</dt><dd>{e(_when(asked))}</dd>"
			f"<dt>Request</dt><dd>{e(code)}</dd></dl>"
			f"<p>If it isn’t answered by {e(_when(asked + processor.APPROVAL_DAYS * 86400))}, it won’t be printed.</p>"
		)
		if self.approvals and code in self.approvals.working:
			actions = paragraphs("Working on your answer now.")
		else:
			actions = form(
				"/approvals",
				self.token,
				f'<input type="hidden" name="code" value="{e(code)}">'
				+ button("Print it", "decision", "yes")
				+ button(f"Print it, and always print from {sender}", "decision", "always", secondary=True)
				+ button("Don’t print it", "decision", "no", secondary=True),
				label=f"Answer for the email from {who}",
			)
		heading = f'<h2 id="request-{e(code)}">From {e(who)}</h2>'
		return f'<section aria-labelledby="request-{e(code)}">{heading}{details}{actions}</section>'

	def answer(self, f: dict[str, str]) -> Response:
		code, decision = f.get("code", ""), f.get("decision", "")
		if not self.approvals or decision not in ("yes", "always", "no"):
			return self._done("/approvals", "Choose an answer.", "problem")
		if code not in State(config.state_dir()).pending:
			return self._done("/approvals", f"Request {code} was already answered, or it expired.", "problem")
		self.approvals.answer(code, decision)
		text = "It won’t be printed; the sender gets a reply." if decision == "no" else "Printing it now."
		return self._done("/approvals", f"Request {code}: {text} The result shows below when it’s done.")

	# Printer

	def printer_page(self, params) -> Response:
		cfg = config.load()
		parts = []
		if not (cfg.printer.name or cfg.printer.uri):
			parts.append(paragraphs("No printer chosen yet."))
		else:
			parts.append(f"<h2>{e(cfg.printer.name or cfg.printer.uri)}</h2>")
			try:
				printer = service.connect(cfg)
				parts.append(printer_status(printer))
				parts.append(paragraphs(printer.caps.sends()))
				parts.append(form("/printer/identify", self.token, button("Flash its lights and beep", secondary=True)))
			except (service.PrinterNotFound, ipp.IPPError) as err:
				parts.append(paragraphs(f"It isn’t answering: {err}"))
		parts.append("<h2>Choose a different printer</h2>")
		parts.append(paragraphs("Looking for printers on the network takes a few seconds."))
		parts.append('<p><a href="/printer/find">Look for printers</a></p>')
		return self._page("Printer", "".join(parts), "/printer")

	def find_printers(self, params, values: Mapping[str, str] | None = None, errors=()) -> Response:
		body = self._printer_choice("/printer/use", values, errors) + '<p><a href="/printer/find">Look again</a></p>'
		return self._page("Choose a printer", body, "/printer", list(errors))

	def use_printer(self, f: dict[str, str]) -> Response:
		if errors := self._use_printer(f):
			return self.find_printers({}, f, errors)
		return self._done("/printer", f"Emails now print on {config.load().printer.name}.")

	def identify(self, f: dict[str, str]) -> Response:
		kind, text = self._identify()
		return self._done("/printer", text, kind)

	# Mailbox

	def mailbox_page(self, params, values: Mapping[str, str] | None = None, errors=()) -> Response:
		cfg = config.load()
		v, err = dict(values or {}), dict(errors)
		saved = credentials.load_password() is not None
		account = self._account_fields(cfg, v, err) + button("Check with Gmail and save")
		owner = self._owner_field(v.get("owner", cfg.mail.owner), err.get("owner", "")) + button("Save your address")
		parts = [
			"<section><h2>The printer’s Gmail account</h2>",
			paragraphs("Email sent to this address prints."),
			form("/mailbox/account", self.token, account),
			"</section><section><h2>You</h2>",
			form("/mailbox/owner", self.token, owner),
			"</section><section><h2>Instructions for printing</h2>",
		]
		if cfg.mail.owner and saved:
			parts.append(paragraphs("What to send, and the words that change how it prints, to keep or forward."))
			parts.append(form("/mailbox/instructions", self.token, button("Email me the instructions", secondary=True)))
		else:
			parts.append(paragraphs("Add your own address, and the instructions can be emailed to you."))
		parts.append("</section>")
		return self._page("Mailbox", "".join(parts), "/mailbox", list(errors))

	def save_account(self, f: dict[str, str]) -> Response:
		if errors := self._save_account(f):
			return self.mailbox_page({}, f, errors)
		return self._done("/mailbox", "Gmail accepted it." + self._restart_watcher())

	def save_owner(self, f: dict[str, str]) -> Response:
		cfg = config.load()
		owner = f.get("owner", "").strip().lower()
		if problem := self._owner_problem(owner, cfg):
			return self.mailbox_page({}, f, [("owner", problem)])
		if not owner and cfg.mail.who_can_print == "ask":
			error = "Asking first needs your address. Change who can print on the Settings page first."
			return self.mailbox_page({}, f, [("owner", error)])
		cfg.mail.owner = owner
		config.save(cfg)
		return self._done("/mailbox", "Saved your address." if owner else "Removed your address.")

	def send_instructions(self, f: dict[str, str]) -> Response:
		kind, text = self._send_instructions()
		return self._done("/mailbox", text, kind)

	def _restart_watcher(self) -> str:
		"""The watcher signs in once, when it starts, so it restarts to use a new account."""
		if not self.shared.watching:
			return ""
		mgr = background.manager()
		if os.environ.get("INVOCATION_ID") and mgr and mgr.installed():
			threading.Timer(
				1.0, lambda: mgr.run(["systemctl", "--user", "restart", "--no-block", background.NAME])
			).start()
			return " The watcher is restarting to use it; this page is back in a few seconds."
		return " Restart email-print watch to use it."

	# Background

	def background_page(self, params) -> Response:
		cfg = config.load()
		mgr = background.manager()
		parts = ["<h2>The mailbox watcher</h2>"]
		if mgr is None or mgr.unavailable():
			parts.append(paragraphs("Running in the background isn’t available on this computer yet."))
		else:
			status = mgr.status(messages=15)
			summary = status.summary()
			upto = summary.index("") if "" in summary else len(summary)
			parts.append(paragraphs(*summary[:upto]))
			if status.messages:
				items = "".join(f"<li>{e(line)}</li>" for line in reversed(status.messages))
				parts.append(f'<h2>Recent messages</h2><p>Newest first.</p><ul class="log">{items}</ul>')
		parts.append("<h2>Extras</h2>")
		version = webengine.installed_version()
		if version and webengine.needs_profile():
			parts.append(sandbox_note())
		elif version:
			parts.append(paragraphs(f"Formatted emails: the web engine is installed (version {version})."))
		else:
			parts.append(
				paragraphs(
					"Formatted emails print as plain text. To print them as they look: email-print web-engine --install"
				)
			)
		parts.append(
			paragraphs(
				"Word, Excel and PowerPoint files: LibreOffice is installed."
				if render.find_office(cfg.tools.office or None)
				else "Word, Excel and PowerPoint files need LibreOffice. To install it: email-print setup",
			)
		)
		return self._page("Running in the background", "".join(parts), "/background")

	GETS: ClassVar[dict[str, Callable]] = {
		"/": settings,
		"/approvals": approvals_page,
		"/printer": printer_page,
		"/printer/find": find_printers,
		"/mailbox": mailbox_page,
		"/background": background_page,
		**SetupPages.SETUP_GETS,
	}
	POSTS: ClassVar[dict[str, Callable]] = {
		"/who": save_who,
		"/defaults": save_defaults,
		"/keep": save_keep,
		"/approvals": answer,
		"/printer/use": use_printer,
		"/printer/identify": identify,
		"/mailbox/account": save_account,
		"/mailbox/owner": save_owner,
		"/mailbox/instructions": send_instructions,
		**SetupPages.SETUP_POSTS,
	}


def _colour(d) -> str:
	return "greyscale" if d.color == MONO else "colour"


def _sides(d) -> str:
	return "single" if d.sides == SINGLE else "double"


def printer_status(printer: Printer) -> str:
	"""The printer's state, paper and ink, as HTML."""
	status = printer.status()
	problems = status.problems
	rows = [
		f"<dt>State</dt><dd>{e(status.state)}</dd>",
		f"<dt>Problems</dt><dd>{e('the printer has ' + ', '.join(problems) if problems else 'none')}</dd>",
	]
	if status.paper:
		rows.append(f"<dt>Paper loaded</dt><dd>{e(', '.join(paper_name(p) for p in status.paper.split(', ')))}</dd>")
	ink = []
	for s in status.supplies:
		level = "unknown" if s.level is None or s.level < 0 else f"{s.level}%"
		name = f"{s.name} (maintenance cartridge, how full)" if s.kind == "waste-ink" else s.name
		ink.append(f'<tr><th scope="row">{e(name)}</th><td>{e(level)}</td></tr>')
	table = (
		'<table><caption>Ink</caption><thead><tr><th scope="col">Colour</th><th scope="col">Level</th></tr></thead>'
		f"<tbody>{''.join(ink)}</tbody></table>"
		if ink
		else ""
	)
	return f"<dl>{''.join(rows)}</dl>{table}"


# Serving ------------------------------------------------------------------

SECURITY_HEADERS = (
	(
		"Content-Security-Policy",
		(
			"default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; "
			"base-uri 'none'"
		),
	),
	("X-Content-Type-Options", "nosniff"),
	("X-Frame-Options", "DENY"),
	# Not no-referrer: with that, browsers send the page's own forms with "Origin: null".
	("Referrer-Policy", "same-origin"),
	("Cache-Control", "no-store"),
)


class _Handler(BaseHTTPRequestHandler):
	server: Server
	server_version = "email-print"
	sys_version = ""

	def do_GET(self) -> None:
		self._serve("GET")

	def do_POST(self) -> None:
		self._serve("POST")

	def _serve(self, method: str) -> None:
		url = urlsplit(self.path)
		body = b""
		if method == "POST":
			length = int(self.headers.get("Content-Length") or 0)
			if length > MAX_FORM:
				self._send(Response(413, "Too much.", content_type="text/plain"))
				return
			body = self.rfile.read(length)
		try:
			response = self.server.app.handle(method, url.path, url.query, self.headers, body)
		except Exception:  # noqa: BLE001 - one page going wrong mustn't stop the rest
			self.server.app.shared.say("The settings page went wrong:\n" + traceback.format_exc())
			response = Response(500, layout("Something went wrong", paragraphs("Please try again."), current=""))
		self._send(response)

	def _send(self, response: Response) -> None:
		data = response.body.encode() if isinstance(response.body, str) else response.body
		self.send_response(response.status)
		self.send_header("Content-Type", response.content_type)
		self.send_header("Content-Length", str(len(data)))
		for name, value in (*SECURITY_HEADERS, *response.headers):
			self.send_header(name, value)
		self.end_headers()
		self.wfile.write(data)

	def log_message(self, format: str, *args: object) -> None:  # quiet: the log is for what matters
		pass


class Server(ThreadingHTTPServer):
	daemon_threads = True

	def __init__(self, app: App, port: int):
		super().__init__((HOST, port), _Handler)
		self.app = app
		app.port = self.server_address[1]


def start(shared: Shared, port: int) -> Server | None:
	"""Show the page alongside the watcher. None if it can't (the port is taken)."""
	try:
		server = Server(App(credentials.settings_key(), shared), port)
	except OSError as err:
		shared.say(f"Couldn't start the settings page on port {port}: {err}")
		return None
	threading.Thread(target=server.serve_forever, name="settings page", daemon=True).start()
	shared.say(f"Settings page: {address(server.app.port)} (to open it: email-print settings)")
	return server


def open_page(port: int, say: Say, path: str = "/") -> int:
	"""Open the page in the browser: from the watcher if it's running, otherwise from this window."""
	if watcher.is_running():  # the page runs alongside it
		open_in_browser(port, say, path)
		return 0
	return serve_here(port, say, path)


def open_in_browser(port: int, say: Say, path: str = "/") -> None:
	link = address(port, credentials.settings_key(), path)
	say("Opening the settings page in your browser.")
	webbrowser.open(link)
	say(f"If it doesn't open, go to this address, which includes the page's key: {link}")
	say(f"After that, {address(port)} works in that browser, and can be bookmarked.")


def serve_here(port: int, say: Say, path: str = "/") -> int:
	"""Show the page from this window until Ctrl+C, while the watcher isn't running, or
	until the background service is set up on the page and takes it over."""
	try:
		with one_watcher(config.state_dir(), wait=False):  # so nothing else changes the records meanwhile
			try:
				proc = make_processor(config.load(), State(), say)
			except NotSetUp:
				proc = None
			try:
				server = Server(App(credentials.settings_key(), Shared(StopWhenIdle(), proc, False, say)), port)
			except OSError as err:
				say(f"Couldn't start the settings page on port {port}: {err}")
				return 1
			handed_over = threading.Event()

			def hand_over() -> None:
				handed_over.set()
				threading.Timer(1.0, server.shutdown).start()  # once this answer has gone

			server.app.hand_over = hand_over
			if path.startswith("/setup"):
				say(
					"This window shows the setup page until you press Ctrl+C, or until it's set to run in the "
					"background, which shows it from then on."
				)
			else:
				say("The mailbox watcher isn't running, so this window shows the page until you press Ctrl+C.")
			open_in_browser(server.app.port, say, path)
			try:
				server.serve_forever()
			except KeyboardInterrupt:
				say("Closed the settings page.")
			finally:
				server.server_close()
			if handed_over.is_set():
				say("The background service shows the settings page now, so this window is done.")
			return 0
	except AlreadyRunning:  # the watcher started meanwhile, with the page
		open_in_browser(port, say, path)
		return 0

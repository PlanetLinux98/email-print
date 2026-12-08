"""First-time setup on the settings page, at /setup.

The same steps as `email-print setup` in a terminal, one page each, and both
save the same settings, so either can be used, and changed later with the other:

1. The printer: choose it, see its state and ink, and make it flash and beep.
2. How emails print when they don't say.
3. The printer's mailbox: its Gmail address and app password.
4. Your address, who can print, and how long to keep emails.
5. Optional extras: the web engine and LibreOffice.
6. Running in the background.
Then a summary, and a button to email yourself the instructions for printing.

Each step shows what's saved now, so going through again keeps or changes it.
These are the methods of the page (web.App), kept here to keep that file a
manageable size.
"""

from __future__ import annotations

import platform
from collections.abc import Mapping
from typing import TYPE_CHECKING, ClassVar

from . import background, config, credentials, guided, ipp, render, service, watcher, webengine
from .pages import button, e, form, layout, paragraphs

if TYPE_CHECKING:
	from collections.abc import Callable

STEPS = (
	("printer", "The printer"),
	("printing", "How emails print"),
	("mailbox", "The printer’s mailbox"),
	("senders", "Who can print"),
	("extras", "Optional extras"),
	("background", "Running in the background"),
)
_NAMES = [name for name, _ in STEPS]


def _after(step: str) -> str:
	n = _NAMES.index(step)
	return f"/setup/{_NAMES[n + 1]}" if n + 1 < len(_NAMES) else "/setup/done"


def _continue(href: str, text: str = "Continue") -> str:
	return f'<p><a class="button" href="{e(href)}">{e(text)}</a></p>'


def _mailbox_ready(cfg: config.Config) -> bool:
	return bool(cfg.mail.address) and credentials.password_path().exists()


def _printer_chosen(cfg: config.Config) -> bool:
	return bool(cfg.printer.name or cfg.printer.uri)


def sandbox_note() -> str:
	"""The web engine can't start its sandbox until Ubuntu's AppArmor allows it; the
	page doesn't run sudo, so it says what to run in a terminal."""
	return (
		paragraphs(
			"The web engine is installed, but this computer stops it starting its sandbox, which keeps each "
			"email’s page apart from the rest of the computer. Until that’s fixed, formatted emails print as "
			"plain text.",
			"Ubuntu lets a program start a sandbox like this only if an AppArmor profile allows it. To add one "
			"for the web engine, run this in a terminal. It shows the profile and the commands before asking "
			"for your administrator password:",
		)
		+ "<p><code>email-print web-engine --fix</code></p>"
	)


class SetupPages:
	"""The setup steps, as methods of the page (web.App)."""

	# Provided by web.App.
	if TYPE_CHECKING:
		token: str
		hand_over: Callable[[], None] | None
		_page: Callable[..., object]
		_done: Callable[..., object]

	def _step_page(self, step: str, body: str, errors=()):
		n = _NAMES.index(step) + 1
		back = "/setup" if n == 1 else f"/setup/{_NAMES[n - 2]}"
		body += f'<p><a href="{back}">Back</a></p>'
		return self._page(dict(STEPS)[step], body, None, errors, caption=f"Step {n} of {len(STEPS)}")

	# The start

	def setup_start(self, params):
		cfg = config.load()
		steps = "".join(f"<li>{e(title)}</li>" for _, title in STEPS)
		parts = [
			paragraphs(
				"Six short steps, and each is saved as soon as it’s done, so you can stop and carry on later.",
				"You’ll need the printer switched on, and a Gmail account for the printer, with 2-Step "
				"Verification turned on. Email sent to that account is what prints.",
			),
			f'<ol class="steps">{steps}</ol>',
		]
		if _mailbox_ready(cfg) and _printer_chosen(cfg):
			parts.append(paragraphs("It’s set up already. Each step shows what’s saved now, to keep or change."))
		parts.append(_continue("/setup/printer", "Start"))
		if cfg.mail.address or _printer_chosen(cfg):  # with nothing set up, the settings page sends you here
			parts.append('<p><a href="/">Go to the settings</a></p>')
		return self._page("Set up email-print", "".join(parts), None)

	# 1. The printer

	def setup_printer(self, params):
		cfg = config.load()
		if not _printer_chosen(cfg):
			return self.setup_find(params)
		from .web import printer_status  # the page's module, which imports this one

		parts = [f"<h2>{e(cfg.printer.name or cfg.printer.uri)}</h2>"]
		try:
			printer = service.connect(cfg)
			parts.append(printer_status(printer))
			parts.append(paragraphs(printer.caps.sends()))
			parts.append(paragraphs("To check it’s the right printer, make it flash its lights and beep."))
			parts.append(
				form("/setup/printer/identify", self.token, button("Flash its lights and beep", secondary=True))
			)
		except (service.PrinterNotFound, ipp.IPPError) as err:
			parts.append(paragraphs(f"It isn’t answering: {err}. Check it’s switched on, or choose another."))
		parts.append(_continue(_after("printer")))
		parts.append("<h2>Choose a different printer</h2>")
		parts.append(paragraphs("Looking for printers on the network takes a few seconds."))
		parts.append('<p><a href="/setup/printer/find">Look for printers</a></p>')
		return self._step_page("printer", "".join(parts))

	def setup_find(self, params, values: Mapping[str, str] | None = None, errors=()):
		intro = paragraphs("These are the printers on the network. Choose the one emails should print on.")
		body = intro + self._printer_choice("/setup/printer/use", values, errors)  # type: ignore[attr-defined]
		body += '<p><a href="/setup/printer/find">Look again</a></p>'
		return self._step_page("printer", body, list(errors))

	def setup_use_printer(self, f):
		if errors := self._use_printer(f):  # type: ignore[attr-defined]
			return self.setup_find({}, f, errors)
		return self._done("/setup/printer", f"Chosen: {config.load().printer.name}.")

	def setup_identify(self, f):
		kind, text = self._identify()  # type: ignore[attr-defined]
		return self._done("/setup/printer", text, kind)

	# 2. How emails print

	def setup_printing(self, params):
		d = config.load().print_options()
		fields = self._printing_fields(d) + button("Save and continue")  # type: ignore[attr-defined]
		body = paragraphs(
			"When an email doesn’t say. People can still choose for each email, with words like #bw or #single "
			"in the subject."
		) + form("/setup/printing", self.token, fields)
		return self._step_page("printing", body)

	def save_setup_printing(self, f):
		if not self._save_printing(f):  # type: ignore[attr-defined]
			return self._done("/setup/printing", "Choose colour, sides and quality.", "problem")
		return self._done(_after("printing"), "Saved how emails print.")

	# 3. The mailbox

	def setup_mailbox(self, params, values: Mapping[str, str] | None = None, errors=()):
		cfg = config.load()
		fields = self._account_fields(cfg, values or {}, dict(errors))  # type: ignore[attr-defined]
		parts = [paragraphs("The printer has a Gmail account of its own: what’s emailed to it prints.")]
		if not credentials.password_path().exists():
			parts.append(
				"<p>email-print signs in with an app password, not the account’s usual password. To make one:</p><ol>"
				"<li>Sign in to the printer’s Google Account, and turn on 2-Step Verification if it isn’t on.</li>"
				f'<li>Go to the <a href="{guided.APP_PASSWORDS}">App passwords page</a>, make one named '
				"email-print, and copy its 16 letters.</li></ol>"
			)
		parts.append(form("/setup/mailbox", self.token, fields + button("Check with Gmail and continue")))
		if _mailbox_ready(cfg):
			parts.append(_continue(_after("mailbox"), "Keep it as it is and continue"))
		return self._step_page("mailbox", "".join(parts), list(errors))

	def save_setup_mailbox(self, f):
		if errors := self._save_account(f):  # type: ignore[attr-defined]
			return self.setup_mailbox({}, f, errors)
		return self._done(_after("mailbox"), "Gmail accepted it." + self._restart_watcher())  # type: ignore[attr-defined]

	# 4. Who can print

	def setup_senders(self, params, values: Mapping[str, str] | None = None, errors=()):
		m = config.load().mail
		v, err = dict(values or {}), dict(errors)
		fields = (
			self._owner_field(v.get("owner", m.owner), err.get("owner", ""))  # type: ignore[attr-defined]
			+ self._who_field(v.get("who", m.who_can_print), err.get("who", ""))  # type: ignore[attr-defined]
			+ paragraphs(
				"Approved senders and page limits are on the Settings page, once setup is done. "
				"Your own address can always print."
			)
			+ "<h2>Old emails</h2>"
			+ paragraphs(
				"So the mailbox doesn’t fill up, emails the printer has finished with, and its replies, go to "
				"Gmail’s Trash after a while. To keep one, star it in Gmail."
			)
			+ self._keep_field(v.get("keep_days", m.keep_days), err.get("keep_days", ""))  # type: ignore[attr-defined]
			+ button("Save and continue")
		)
		return self._step_page("senders", form("/setup/senders", self.token, fields), list(errors))

	def save_setup_senders(self, f):
		cfg = config.load()
		owner = f.get("owner", "").strip().lower()
		who = f.get("who", "")
		keep = f.get("keep_days", "").strip()
		errors = []
		if problem := self._owner_problem(owner, cfg):  # type: ignore[attr-defined]
			errors.append(("owner", problem))
		if who not in guided.WHO:
			errors.append(("who", "Choose who can print"))
		elif who == "ask" and not owner:
			errors.append(("who", "Asking for approval needs your own address: type it above, or choose another"))
		if not keep.isdigit():
			errors.append(("keep_days", "Type a number of days, or 0 to keep them all"))
		if errors:
			return self.setup_senders({}, f, errors)
		m = cfg.mail
		m.owner, m.who_can_print, m.keep_days = owner, who, int(keep)
		config.save(cfg)
		return self._done(_after("senders"), "Saved who can print.")

	# 5. Optional extras

	def setup_extras(self, params):
		cfg = config.load()
		parts = ["<h2>Formatted emails</h2>"]
		if version := webengine.installed_version():
			if webengine.needs_profile():
				parts.append(sandbox_note())
			else:
				parts.append(
					paragraphs(f"The web engine is installed (version {version}), so they print as they look.")
				)
		elif (other := render.find_browser(cfg.tools.browser or None)) and not webengine.check(browser=other):
			parts.append(paragraphs(f"They’re laid out with {other}, so they print as they look."))
		elif other and cfg.tools.browser:  # the settings choose it over the web engine
			parts.append(paragraphs(f"{other} didn’t lay out a test page, so they print as plain text."))
		else:
			parts.append(
				paragraphs(
					f"{other} is on this computer, but it didn’t lay out a test page." if other else "",
					"Emails with pictures and layout print as plain text without the web engine, a download of "
					"about 130 MB. It takes a minute or so: the next page shows when it’s done.",
				)
			)
			parts.append(form("/setup/web-engine", self.token, button("Download the web engine", secondary=True)))
		parts.append("<h2>Word, Excel and PowerPoint files</h2>")
		if render.find_office(cfg.tools.office or None):
			parts.append(paragraphs("LibreOffice is installed, so they print."))
		elif command := guided.office_install_command():
			parts.append(
				paragraphs("They need LibreOffice to print. To install it, run this in a terminal:")
				+ f"<p><code>{e(' '.join(command))}</code></p>"
				+ paragraphs("It asks for your administrator password.")
			)
		else:
			parts.append(
				f'<p>They need LibreOffice to print. It’s free from <a href="{guided.LIBREOFFICE}">libreoffice.org</a>.</p>'
			)
		parts.append(_continue(_after("extras")))
		return self._step_page("extras", "".join(parts))

	def install_web_engine(self, f):
		try:
			webengine.install(lambda _: None)
		except (webengine.EngineError, OSError) as err:
			return self._done("/setup/extras", f"Couldn’t install the web engine: {err}", "problem")
		if webengine.needs_profile():
			return self._done(
				"/setup/extras", "Installed the web engine. It needs one more step: see below.", "problem"
			)
		return self._done("/setup/extras", "Installed the web engine: formatted emails print as they look.")

	# 6. Running in the background

	def setup_background(self, params):
		mgr = background.manager()
		parts = []
		if mgr is None:
			parts.append(
				paragraphs(
					f"Running in the background isn’t available on {platform.system()} yet. For now, to watch the "
					"mailbox, run this in a terminal and leave it open:"
				)
				+ "<p><code>email-print watch</code></p>"
			)
		elif problem := mgr.unavailable():
			parts.append(paragraphs(problem, "For now, run this in a terminal and leave it open:"))
			parts.append("<p><code>email-print watch</code></p>")
		elif mgr.installed():
			status = mgr.status(messages=0)
			stopped = status.state in ("inactive", "failed")
			if stopped or not status.enabled:  # setup ends with it running, as in the terminal
				if not stopped:
					said = "It’s running, but doesn’t start with the computer."
				elif status.exit_status == watcher.EXIT_NOT_SET_UP:
					said = "It’s installed, but stopped, because the mailbox wasn’t set up then."
				else:
					said = "It’s installed, but stopped."
				parts.append(paragraphs(said))
				parts.append(form("/setup/background", self.token, button("Start it" if stopped else "Fix that")))
				parts.append(_continue(_after("background"), "Continue without it"))
				return self._step_page("background", "".join(parts))
			summary = status.summary()
			parts.append(paragraphs(*summary[: summary.index("") if "" in summary else len(summary)]))
		else:
			parts.append(
				paragraphs(
					"To print what’s emailed, email-print watches the mailbox. In the background, it starts with "
					"the computer and keeps watching, even when nobody’s signed in."
				)
			)
			parts.append(form("/setup/background", self.token, button("Run it in the background")))
			parts.append(_continue(_after("background"), "Continue without it"))
			return self._step_page("background", "".join(parts))
		parts.append(_continue(_after("background")))
		return self._step_page("background", "".join(parts))

	def install_background(self, f):
		cfg = config.load()
		if not _mailbox_ready(cfg):
			return self._done("/setup/background", "Set up the printer’s mailbox first, in step 3.", "problem")
		if not _printer_chosen(cfg):
			return self._done("/setup/background", "Choose the printer first, in step 1.", "problem")
		mgr = background.manager()
		if mgr is None or mgr.unavailable():
			return self._done("/setup/background", "Running in the background isn’t available here.", "problem")
		said: list[str] = []
		try:
			guided.install_service(mgr, said.append, holding_lock=self.hand_over is not None)
		except background.ServiceError as err:
			return self._done("/setup/background", str(err), "problem")
		said = [line for line in said if not line.startswith("To see how it")]  # the next pages show that
		if self.hand_over is None:
			return self._done("/setup/background", " ".join(said))
		# This page runs from a terminal window: it stops there, and the service shows it from now on.
		from .web import Response

		self.hand_over()
		body = (
			paragraphs(*said)
			+ paragraphs(
				"The background service shows this page from now on, so it’s away for a few seconds while the "
				"service starts. If the next page doesn’t load, wait a moment and try again."
			)
			+ _continue(_after("background"))
		)
		return Response(body=layout("Running in the background", body, caption=f"Step {len(STEPS)} of {len(STEPS)}"))

	# The end

	def setup_done(self, params):
		cfg = config.load()
		m = cfg.mail
		parts = []
		if not _mailbox_ready(cfg):
			parts.append(paragraphs("The printer’s mailbox isn’t set up yet, so nothing prints."))
			parts.append(_continue("/setup/mailbox", "Go to step 3: the printer’s mailbox"))
			return self._page("Almost done", "".join(parts), None)
		if not _printer_chosen(cfg):
			parts.append(paragraphs("No printer is chosen yet, so nothing prints."))
			parts.append(_continue("/setup/printer", "Go to step 1: the printer"))
			return self._page("Almost done", "".join(parts), None)
		parts.append(
			paragraphs(
				f"Email sent to {m.address} prints on {cfg.printer.name or 'the printer'}.",
				f"Who can print: {guided.WHO.get(m.who_can_print, m.who_can_print)}.",
				f"Old emails: {watcher.keeping_text(m.keep_days)}.",
			)
		)
		if m.owner:
			parts.append("<h2>Instructions for printing</h2>")
			parts.append(
				paragraphs("What to send, and the words that change how it prints, to keep or forward to people.")
			)
			parts.append(form("/setup/instructions", self.token, button("Email me the instructions", secondary=True)))
		parts.append(_continue("/", "Go to the settings"))
		return self._page("All set", "".join(parts), None)

	def setup_instructions(self, f):
		kind, text = self._send_instructions()  # type: ignore[attr-defined]
		return self._done("/setup/done", text, kind)

	SETUP_GETS: ClassVar[dict[str, Callable]] = {
		"/setup": setup_start,
		"/setup/printer": setup_printer,
		"/setup/printer/find": setup_find,
		"/setup/printing": setup_printing,
		"/setup/mailbox": setup_mailbox,
		"/setup/senders": setup_senders,
		"/setup/extras": setup_extras,
		"/setup/background": setup_background,
		"/setup/done": setup_done,
	}
	SETUP_POSTS: ClassVar[dict[str, Callable]] = {
		"/setup/printer/use": setup_use_printer,
		"/setup/printer/identify": setup_identify,
		"/setup/printing": save_setup_printing,
		"/setup/mailbox": save_setup_mailbox,
		"/setup/senders": save_setup_senders,
		"/setup/web-engine": install_web_engine,
		"/setup/background": install_background,
		"/setup/instructions": setup_instructions,
	}

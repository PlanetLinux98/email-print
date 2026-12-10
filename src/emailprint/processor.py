"""Deciding what to do with each email, printing it, and replying.

The order of checks for every email:
1. Bulk or automatic mail (newsletters, auto-replies, bounces): not printed, no reply.
2. A sender Gmail couldn't confirm: not printed, no reply (the address may be forged).
3. The owner answering an approval request: act on the answer.
4. #help: reply with the options.
5. Who can print: anyone, approved senders, or ask the owner first.
6. Page limits (not for the owner, or for emails the owner approved).
7. Print, then reply with what printed; copy the owner when someone not on
   the approved list printed.
"""

from __future__ import annotations

import re
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formataddr, formatdate, make_msgid
from hashlib import sha256
from pathlib import Path

from . import config, content, ipp, jobs, render, service, trust, webengine, webpage
from .options import SINGLE, ParsedSubject, PrintOptions, help_text, parse_subject
from .printer import JobResult, Printer
from .render import RenderError
from .state import State
from .trust import Sender

# Gmail labels the program files emails under once it has handled them.
PRINTED = "Printed"
NOT_PRINTED = "Not printed"
WAITING = "Waiting for approval"
ARCHIVE = "(archive)"  # out of the inbox, without a label: #help, #test, answers to requests
LABELS = (PRINTED, NOT_PRINTED, WAITING)

FROM_NAME = "Email to Print"
APPROVAL_DAYS = 7
HELP_HINT = "For the words you can add to the subject line, send an email with #help as the subject."

_ANSWERS = {
	**dict.fromkeys(("yes", "y", "ok", "okay", "print", "sure", "yep", "yeah"), "yes"),
	**dict.fromkeys(("always", "approve", "allow"), "always"),
	**dict.fromkeys(("no", "n", "nope", "don't", "dont", "deny", "reject", "never"), "no"),
}


class PrinterUnavailable(Exception):
	"""The printer can't be reached: leave the email in the inbox and try again later."""


@dataclass
class Outcome:
	folder: str  # where the email goes: one of LABELS or ARCHIVE
	note: str  # for the log
	moves: list[tuple[str, str, str]] = field(default_factory=list)  # (Message-ID, from label, to label)


@dataclass
class Decision:
	"""What came of the owner's answer to a print request."""

	answer: str  # for the owner
	note: str  # for the log
	moves: list[tuple[str, str, str]]  # (Message-ID, from label, to label)


@dataclass
class Plan:
	printer: Printer
	opts: PrintOptions
	items: list[jobs.PrintItem]
	failures: list[str]
	workdir: tempfile.TemporaryDirectory

	@property
	def pages(self) -> int:
		return sum(1 if i.is_photo else len(i.indexes) for i in self.items) * self.opts.copies

	def settings(self) -> str:
		opts = self.printer.effective(self.opts)
		if self.items and all(i.one_sided for i in self.items):
			opts = replace(opts, sides=SINGLE)
		text = opts.describe()
		if any(i.borderless for i in self.items):
			text += ", borderless photos"
		return text

	def item_lines(self) -> list[str]:
		return [f"- {i.describe()}" for i in self.items]

	def close(self) -> None:
		for i in self.items:
			i.close()
		self.workdir.cleanup()


def parse(raw: bytes) -> EmailMessage:
	return BytesParser(policy=policy.default).parsebytes(raw)  # type: ignore[return-value]


def message_id(msg: EmailMessage, raw: bytes) -> str:
	return str(msg.get("Message-ID", "")).strip() or "sha256:" + sha256(raw).hexdigest()


def _plural(n: int, word: str) -> str:
	return f"{n} {word}{'' if n == 1 else 's'}"


def _subject(msg: EmailMessage) -> str:
	return " ".join(str(msg.get("Subject", "")).split())


def new_message(cfg: config.Config, to: str, subject: str, body: str, kind: str = "auto-generated") -> EmailMessage:
	"""An email from the printer's mailbox."""
	m = EmailMessage()
	m["From"] = formataddr((FROM_NAME, cfg.mail.address))
	m["To"] = to
	m["Subject"] = subject
	m["Date"] = formatdate(localtime=True)
	m["Message-ID"] = make_msgid("email-print", cfg.mail.address.rpartition("@")[2] or None)
	m["Auto-Submitted"] = kind
	m["X-Auto-Response-Suppress"] = "All"
	m.set_content(body)
	return m


class Processor:
	def __init__(
		self,
		cfg: config.Config,
		state: State,
		get_printer: Callable[[], Printer],
		send: Callable[[EmailMessage], None],
		log: Callable[[str], None] = print,
	):
		self.cfg = cfg
		self.state = state
		self.get_printer = get_printer
		self.send = send
		self.log = log
		self._preview_pages = (0, 0)

	@property
	def me(self) -> str:
		return self.cfg.mail.address.lower()

	def printer(self) -> Printer:
		try:
			return self.get_printer()
		except (service.PrinterNotFound, ipp.IPPError) as e:
			raise PrinterUnavailable(str(e)) from e

	# The main entry point ---------------------------------------------------

	def handle(self, raw: bytes) -> Outcome:
		"""Handle one email from the inbox. Raises PrinterUnavailable to be tried again later."""
		msg = parse(raw)
		mid = message_id(msg, raw)
		if (folder := self.state.handled(mid)) is not None:
			return Outcome(folder, "Already handled this email")
		outcome = self._handle(msg, raw, mid)
		self.state.mark_handled(mid, outcome.folder)
		return outcome

	def _handle(self, msg: EmailMessage, raw: bytes, mid: str) -> Outcome:
		sender = trust.sender_of(msg)
		who = sender.address or "an unknown sender"
		if sender.address and sender.address == self.me:
			return Outcome(ARCHIVE, "Skipped an email sent by this mailbox")
		if why := trust.automatic_reason(msg):
			return Outcome(NOT_PRINTED, f"Not printed: email from {who}, because {why}")
		if not sender.genuine:
			return Outcome(NOT_PRINTED, f"Not printed: email that says it's from {who}, because {sender.reason}")

		if self.cfg.mail.is_owner(sender.address) and (code := self._request_code(msg)):
			return self._answer(msg, sender, code)

		parsed = parse_subject(_subject(msg), self.cfg.print_options())
		if parsed.options.help:
			self._send_help(msg, sender)
			return Outcome(ARCHIVE, f"Sent the option list to {who}")
		permission = self._permission(sender)
		if permission == "no" and not parsed.options.test:
			self._reply(
				msg,
				sender,
				"Your email wasn't printed: this printer only prints email from senders its owner has approved.",
			)
			return Outcome(NOT_PRINTED, f"Not printed: {who} isn't an approved sender")
		return self._print_email(msg, raw, mid, sender, parsed, permission)

	def _permission(self, sender: Sender) -> str:
		"""'yes', 'ask' (the owner decides) or 'no'."""
		mail = self.cfg.mail
		if mail.is_approved(sender.address) or mail.who_can_print == "anyone":
			return "yes"
		if mail.who_can_print == "ask" and mail.owner:
			return "ask"
		return "no"

	# Printing ------------------------------------------------------------------

	def _print_email(
		self,
		msg: EmailMessage,
		raw: bytes,
		mid: str,
		sender: Sender,
		parsed: ParsedSubject,
		permission: str,
		owner_approved: bool = False,
	) -> Outcome:
		who = sender.address
		mail = self.cfg.mail
		plan = self._plan(msg, parsed)
		try:
			limited = not (mail.is_owner(who) or owner_approved or permission == "ask")
			over = self._over_limit(plan) if limited else None
			if parsed.options.test:
				preview = self._preview(plan)
				self._reply(msg, sender, self._test_text(plan, parsed, permission, over, preview), preview)
				return Outcome(ARCHIVE, f"Answered a test email from {who}")
			if not plan.items:
				self._reply(msg, sender, self._nothing_text(plan, parsed))
				return Outcome(NOT_PRINTED, f"Nothing could be printed from the email from {who}")
			if over:
				text = f"Your email wasn't printed: {over}.\n\nYou can choose pages to print with #pages, such as #pages1-10."
				self._reply(msg, sender, text)
				return Outcome(NOT_PRINTED, f"Not printed: the email from {who} is over the page limit ({over})")
			if permission == "ask":
				return self._ask_owner(msg, raw, mid, sender, plan)

			results = self._print(plan, parsed.subject)
			sent = [(item, r) for item, r in results if r.ok or (r.job_id and not r.finished)]
			pages = sum((1 if item.is_photo else len(item.indexes)) * plan.opts.copies for item, _ in sent)
			if limited:
				self.state.add_pages(pages)
			self._reply(msg, sender, self._printed_text(plan, parsed, results))
			if sent and not mail.is_approved(who) and not owner_approved:
				self._tell_owner(
					f"{sender.display} printed “{parsed.subject or '(no subject)'}”",
					f"{sender.display} printed on {plan.printer.caps.name}:\n"
					+ "\n".join(f"- {item.describe()}" for item, _ in sent)
					+ f"\n\nAnyone can print by emailing {self.cfg.mail.address}."
					"\nTo change who can print, run: email-print senders",
				)
			if not sent:
				why = "; ".join(f"{item.name}: {r.message or r.state}" for item, r in results)
				return Outcome(NOT_PRINTED, f"Not printed: the printer didn't print the email from {who} ({why})")
			return Outcome(PRINTED, f"Printed {_plural(len(sent), 'item')} ({_plural(pages, 'page')}) from {who}")
		finally:
			plan.close()

	def _plan(self, msg: EmailMessage, parsed: ParsedSubject) -> Plan:
		printer = self.printer()
		opts = parsed.options
		found = content.extract(msg)
		# Photos placed in the message, as phones do, were sent to be printed: they print on
		# sheets of their own, like attachments, and the message says where each one was.
		attachments = list(found.attachments) + list(found.photos)
		workdir = tempfile.TemporaryDirectory(prefix="email-print-")
		root = Path(workdir.name)
		plan = Plan(printer, opts, [], [], workdir)
		try:
			# The message prints when it's asked for (#body), or when nothing is attached and
			# it's more than a note to go with some photos ("Here's the picture").
			if found.text.strip() and (opts.body or not found.attachments and not content.is_photo_email(found)):
				# #pages is for the attachments when there are any.
				body_opts = replace(opts, pages=None) if found.attachments else opts
				if not self._formatted_message(plan, msg, found, parsed, body_opts, root):
					self._plain_message(plan, msg, found, parsed, body_opts, root)
			for n, att in enumerate(attachments, 1):
				folder = root / f"{n:02d}"
				folder.mkdir()
				path = folder / att.filename
				path.write_bytes(att.data)
				self._prepare(plan, path, opts, att.label, folder)
		except BaseException:
			plan.close()
			raise
		return plan

	def _formatted_message(
		self,
		plan: Plan,
		msg: EmailMessage,
		found: content.Contents,
		parsed: ParsedSubject,
		opts: PrintOptions,
		root: Path,
	) -> bool:
		"""Print the message as it looks on screen, if it has formatting and the web engine is installed.

		Photos print on sheets of their own, so the message shows a note where each one was.
		"""
		browser = self.cfg.tools.browser or None
		if not found.html.strip() or parsed.options.latest or not render.find_browser(browser):
			return False
		photos = {p.data: p for p in found.photos}
		inline: dict[str, tuple[str, bytes]] = {}
		notes: dict[str, str] = {}
		for cid, image in found.inline.items():
			if photo := photos.get(image[1]):
				notes[cid] = f"Photo {photo.label}: printed on a sheet of its own."
			else:
				inline[cid] = image
		try:
			document = webpage.build_document(
				found.html, plan.printer.caps.media, content.header_fields(msg, parsed.subject), inline, notes=notes
			)
			pdf = webpage.to_pdf(document, root / "message.pdf", browser)
		except RenderError as e:
			self.log(f"Couldn't lay out the formatted message ({e}); printing it as plain text")
			for note in getattr(e, "__notes__", ()):  # what the web engine said
				self.log(note)
				if webengine.sandbox_blocked(note):
					self.log("To let the web engine start its sandbox on this computer: email-print web-engine --fix")
			return False
		count = len(plan.items)
		self._prepare(plan, pdf, opts, "the message", root)
		if len(plan.items) == count:
			self.log(f"Couldn't prepare the formatted message ({plan.failures.pop()}); printing it as plain text")
			return False
		return True

	def _plain_message(
		self,
		plan: Plan,
		msg: EmailMessage,
		found: content.Contents,
		parsed: ParsedSubject,
		opts: PrintOptions,
		root: Path,
	) -> None:
		text = content.trim_quoted(found.text, _subject(msg)) if parsed.options.latest else found.text
		if not text.strip():
			return
		path = root / "message.txt"
		path.write_text(content.header_block(msg, parsed.subject) + text + "\n", encoding="utf-8")
		self._prepare(plan, path, opts, "the message", root)

	def _prepare(self, plan: Plan, path: Path, opts: PrintOptions, label: str, workdir: Path) -> None:
		tools = self.cfg.tools
		try:
			item = jobs.prepare(path, opts, plan.printer, workdir, label, tools.browser or None, tools.office or None)
		except RenderError as e:
			plan.failures.append(f"{label}: {e}")
		except Exception as e:  # noqa: BLE001 - one damaged file mustn't stop the rest
			self.log(f"Couldn't read {label}: {e!r}")
			plan.failures.append(f"{label}: it couldn't be read; the file may be damaged")
		else:
			plan.items.append(item)

	def _print(self, plan: Plan, subject: str) -> list[tuple[jobs.PrintItem, JobResult]]:
		results: list[tuple[jobs.PrintItem, JobResult]] = []
		for item in plan.items:
			name = f"{subject or 'Email'} - {item.name}"[:120]
			try:
				result = jobs.print_item(plan.printer, item, plan.opts, name)
			except ipp.IPPError as e:
				if not results and e.status is None:
					raise PrinterUnavailable(str(e)) from e
				result = JobResult(None, "not sent", message=str(e))
			results.append((item, result))
		return results

	def _over_limit(self, plan: Plan) -> str | None:
		mail = self.cfg.mail
		if mail.pages_per_email and plan.pages > mail.pages_per_email:
			return f"it has {_plural(plan.pages, 'page')}, and the limit is {mail.pages_per_email} pages per email"
		if mail.pages_per_day:
			left = max(0, mail.pages_per_day - self.state.pages_today())
			if plan.pages > left:
				return (
					f"it has {_plural(plan.pages, 'page')}, and only {left} more can be printed today "
					f"(the limit is {mail.pages_per_day} a day)"
				)
		return None

	# Reply texts ----------------------------------------------------------------

	@staticmethod
	def _notes(parsed: ParsedSubject) -> list[str]:
		notes = [f"- {u} isn't one of the option words, so it was ignored." for u in parsed.unknown]
		notes += [f"- {p[0].upper() + p[1:]}." for p in parsed.problems]
		return ["", "Notes:", *notes] if notes else []

	def _printed_text(self, plan: Plan, parsed: ParsedSubject, results: list[tuple[jobs.PrintItem, JobResult]]) -> str:
		name = plan.printer.caps.name
		done = [item for item, r in results if r.ok]
		waiting = [(item, r) for item, r in results if not r.ok and r.job_id and not r.finished]
		failed = [(item, r) for item, r in results if not r.ok and (r.finished or not r.job_id)]
		sections: list[list[str]] = []
		if done:
			sections.append([f"Printed on {name} ({plan.settings()}):", *(f"- {i.describe()}" for i in done)])
		if waiting:
			sections.append(
				[
					f"Sent to {name}, but not finished yet:",
					*(f"- {i.describe()}: {r.message or 'the printer is still working on it'}" for i, r in waiting),
					"It will print once the printer is ready.",
				]
			)
		problems = [f"- {f}" for f in plan.failures]
		problems += [f"- {i.name}: the printer didn't print it ({r.message or r.state})" for i, r in failed]
		if problems:
			sections.append(["Not printed:", *problems])
		lines: list[str] = []
		for section in sections:
			lines += ([""] if lines else []) + section
		lines += self._notes(parsed)
		lines += ["", HELP_HINT]
		return "\n".join(lines) + "\n"

	def _preview(self, plan: Plan) -> list[tuple[str, bytes]]:
		if not plan.items:
			return []
		try:
			pdf, shown, total = jobs.preview_pdf(plan.items, plan.printer, plan.opts)
		except Exception as e:  # noqa: BLE001 - the reply still goes without a preview
			self.log(f"Couldn't make a preview: {e!r}")
			return []
		self._preview_pages = (shown, total)
		return [("preview.pdf", pdf)]

	def _test_text(
		self,
		plan: Plan,
		parsed: ParsedSubject,
		permission: str,
		over: str | None,
		preview: list[tuple[str, bytes]] = (),  # type: ignore[assignment]
	) -> str:
		lines = ["Test only: nothing was printed.", ""]
		if plan.items:
			lines += [f"This email would print on {plan.printer.caps.name} ({plan.settings()}):", *plan.item_lines()]
			lines.append(f"That's {_plural(plan.pages, 'page')} in total.")
			if preview:
				shown, total = self._preview_pages
				copy = " (one copy)" if plan.opts.copies > 1 else ""
				which = f"the first {shown} of the {total} pages" if shown < total else "the pages"
				dpi = plan.printer.caps.raster_dpi
				lines += [
					"",
					f"The attached preview.pdf shows {which} as they'll print{copy}.",
					f"To keep this email small, the preview is less sharp than the print: the printer gets {dpi} dots per inch.",
				]
		else:
			lines.append("Nothing in this email could be printed.")
		if plan.failures:
			lines += ["", "Couldn't print:", *(f"- {f}" for f in plan.failures)]
		if permission == "ask":
			lines += ["", "You're not on the approved list yet, so the printer's owner would be asked to OK it first."]
		elif permission == "no":
			lines += ["", "It wouldn't print, though: this printer only prints email from approved senders."]
		if over:
			lines += ["", f"It wouldn't print, though: {over}."]
		lines += self._notes(parsed)
		lines += ["", HELP_HINT]
		return "\n".join(lines) + "\n"

	def _nothing_text(self, plan: Plan, parsed: ParsedSubject) -> str:
		if plan.failures:
			lines = ["Nothing from your email could be printed:", *(f"- {f}" for f in plan.failures)]
		else:
			lines = ["There was nothing to print: the email had no message text and no attachments."]
		lines += self._notes(parsed)
		lines += ["", HELP_HINT]
		return "\n".join(lines) + "\n"

	def _send_help(self, msg: EmailMessage, sender: Sender) -> None:
		defaults = self.cfg.print_options()
		try:
			text = self.printer().help_text(defaults)
		except PrinterUnavailable:
			text = help_text(defaults=defaults.describe())
		self._reply(msg, sender, text)

	# Approval by the owner ---------------------------------------------------------

	def _ask_owner(self, msg: EmailMessage, raw: bytes, mid: str, sender: Sender, plan: Plan) -> Outcome:
		subject = _subject(msg)
		code = self.state.hold(raw, {"message_id": mid, "sender": sender.address, "name": sender.name})
		lines = [
			f"{sender.display} sent an email to the printer.",
			f"Subject: {subject or '(no subject)'}",
			"",
			f"It would print on {plan.printer.caps.name} ({plan.settings()}):",
			*plan.item_lines(),
			f"That's {_plural(plan.pages, 'page')} in total.",
		]
		if plan.failures:
			lines += ["", "Couldn't print:", *(f"- {f}" for f in plan.failures)]
		lines += [
			"",
			"Reply to this email with one word:",
			"yes: print it this time",
			f"always: print it, and always print email from {sender.address}",
			"no: don't print it",
			"",
			f"If there's no answer within {APPROVAL_DAYS} days, it won't be printed.",
		]
		request = self._new_message(
			self.cfg.mail.owner,
			f"Print request {code} from {sender.display}: {subject or '(no subject)'}",
			"\n".join(lines) + "\n",
		)
		self.state.pending[code]["request_id"] = str(request["Message-ID"])
		self.state.save()
		self._send(request, self.cfg.mail.owner)
		self._reply(
			msg,
			sender,
			"Your email is waiting for the printer's owner to OK it. You'll get another email when it's printed.",
		)
		return Outcome(WAITING, f"Asked the owner about the email from {sender.address} (request {code})")

	def _request_code(self, msg: EmailMessage) -> str | None:
		refs = f"{msg.get('In-Reply-To', '')} {msg.get('References', '')}"
		for code, req in self.state.pending.items():
			if req.get("request_id") and req["request_id"] in refs:
				return code
		m = re.search(r"\bPrint request (\d{4})\b", _subject(msg))
		return m.group(1) if m else None

	def _answer(self, msg: EmailMessage, owner: Sender, code: str) -> Outcome:
		req = self.state.pending.get(code)
		if req is None:
			self._reply(msg, owner, f"Print request {code} was already answered, or it expired.")
			return Outcome(ARCHIVE, f"The owner answered request {code}, which was already closed")
		text = content.trim_quoted(content.extract(msg).text)
		word = re.search(r"[A-Za-z']+", text)
		decision = _ANSWERS.get(word.group(0).lower()) if word else None
		if decision is None:
			self._reply(msg, owner, "Please reply with one word: yes, always or no.")
			return Outcome(ARCHIVE, f"Couldn't tell the owner's answer to request {code}")

		result = self.decide(code, decision)
		self._reply(msg, owner, result.answer)
		return Outcome(ARCHIVE, result.note, result.moves)

	def decide(self, code: str, decision: str) -> Decision:
		"""Carry out the owner's answer to print request `code`: yes, always or no.
		Raises KeyError if the request is closed, and PrinterUnavailable to be tried again later."""
		req = self.state.pending[code]
		raw = self.state.held_email(code)
		sender = Sender(req.get("name", ""), req["sender"], True)
		mid = req["message_id"]
		if raw is None:
			self.state.release(code)
			return Decision(
				f"The email for print request {code} is missing, so it can't be printed.",
				f"Request {code}: the held email is missing",
				[(mid, WAITING, NOT_PRINTED)],
			)
		held = parse(raw)

		if decision == "no":
			self._reply(held, sender, "Your email wasn't printed: the printer's owner decided not to print it.")
			self.state.release(code)
			self.state.mark_handled(mid, NOT_PRINTED)
			return Decision(
				"OK, it won't be printed.", f"The owner said no to request {code}", [(mid, WAITING, NOT_PRINTED)]
			)

		if decision == "always" and not self.cfg.mail.is_approved(sender.address):
			self.cfg.mail.approved.append(sender.address)
			config.save(self.cfg)
		parsed = parse_subject(_subject(held), self.cfg.print_options())
		outcome = self._print_email(held, raw, mid, sender, parsed, "yes", owner_approved=True)
		answer = [f"{outcome.note}."]
		if decision == "always":
			answer.append(f"{sender.address} can now print without asking.")
		self.state.release(code)
		self.state.mark_handled(mid, outcome.folder)
		return Decision(
			"\n".join(answer),
			f"The owner said {decision} to request {code}: {outcome.note}",
			[(mid, WAITING, outcome.folder)],
		)

	def expire_requests(self) -> list[tuple[str, str, str]]:
		"""Close requests the owner didn't answer in time. Returns the Gmail moves to make."""
		moves = []
		now = time.time()
		for code, req in list(self.state.pending.items()):
			if now - req.get("requested", now) < APPROVAL_DAYS * 86400:
				continue
			raw = self.state.held_email(code)
			if raw is not None:
				text = f"Your email wasn't printed: the printer's owner didn't OK it within {APPROVAL_DAYS} days."
				self._reply(parse(raw), Sender(req.get("name", ""), req["sender"], True), text)
			self.state.release(code)
			self.state.mark_handled(req["message_id"], NOT_PRINTED)
			moves.append((req["message_id"], WAITING, NOT_PRINTED))
			self.log(f"Request {code} expired without an answer")
		return moves

	# Sending ------------------------------------------------------------------------

	def _new_message(self, to: str, subject: str, body: str, kind: str = "auto-generated") -> EmailMessage:
		return new_message(self.cfg, to, subject, body, kind)

	def _reply(
		self,
		original: EmailMessage,
		sender: Sender,
		body: str,
		attachments: list[tuple[str, bytes]] = (),  # type: ignore[assignment]
	) -> None:
		if not trust.may_reply_to(sender):
			self.log(f"Not replying to {sender.address or 'an unknown sender'}")
			return
		if not self.cfg.mail.is_owner(sender.address) and not self.state.may_reply(sender.address):
			self.log(f"Not replying to {sender.address}: it has had a lot of replies in the last hour")
			return
		subject = _subject(original)
		if not re.match(r"re\s*:", subject, re.IGNORECASE):
			subject = f"Re: {subject}" if subject else "Re: your email"
		reply = self._new_message(sender.address, subject, body, "auto-replied")
		original_id = str(original.get("Message-ID", "")).strip()
		if original_id:
			reply["In-Reply-To"] = original_id
			refs = str(original.get("References", "")).split()
			reply["References"] = " ".join([*refs[-10:], original_id])
		for name, data in attachments:
			reply.add_attachment(data, maintype="application", subtype="pdf", filename=name)
		self._send(reply, sender.address)

	def _tell_owner(self, subject: str, body: str) -> None:
		if self.cfg.mail.owner:
			self._send(self._new_message(self.cfg.mail.owner, subject, body), self.cfg.mail.owner)

	def _send(self, message: EmailMessage, address: str) -> None:
		try:
			self.send(message)
		except Exception as e:  # noqa: BLE001 - a failed reply mustn't stop the printing
			self.log(f"Couldn't send an email to {address}: {e}")
			return
		self.state.note_reply(address)

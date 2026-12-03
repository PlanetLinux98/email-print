"""Talking to Gmail: IMAP to receive and file emails, SMTP to send replies.

Signs in with the address and an app password. New emails arrive straight away
through IMAP IDLE. Handled emails leave the inbox: print jobs are filed under
a label (Printed, Not printed, Waiting for approval), everything else is archived.
"""

from __future__ import annotations

import imaplib
import re
import smtplib
import time
from email.message import EmailMessage
from typing import Self

IMAP_HOST = "imap.gmail.com"
SMTP_HOST = "smtp.gmail.com"
ARCHIVE = "(archive)"

_LIST_LINE = re.compile(rb'\((?P<flags>[^)]*)\) (?:"[^"]*"|NIL) (?P<name>.+)$')


def _quote(name: str) -> str:
	return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _unquote(name: bytes) -> str:
	text = name.decode("utf-8", "replace").strip()
	if text.startswith('"') and text.endswith('"'):
		text = text[1:-1].replace('\\"', '"').replace("\\\\", "\\")
	return text


class SignInError(Exception):
	pass


class Mailbox:
	def __init__(self, address: str, password: str, host: str = IMAP_HOST):
		self.address = address
		self.password = password
		self.host = host
		self.imap: imaplib.IMAP4_SSL | None = None
		self.archive = "[Gmail]/All Mail"

	def __enter__(self) -> Self:
		self.imap = imaplib.IMAP4_SSL(self.host, 993, timeout=60)
		try:
			self.imap.login(self.address, self.password)
		except imaplib.IMAP4.error as e:
			self.close()
			raise SignInError(
				"Gmail didn't accept the address and app password. "
				"Check the address, or make a new app password and run: email-print setup"
			) from e
		return self

	def __exit__(self, *exc: object) -> None:
		self.close()

	def close(self) -> None:
		if self.imap is not None:
			try:
				self.imap.logout()
			except (imaplib.IMAP4.error, OSError):
				pass
			self.imap = None

	@property
	def _imap(self) -> imaplib.IMAP4_SSL:
		assert self.imap is not None, "not connected"
		return self.imap

	def _check(self, result: tuple[str, list], what: str) -> list:
		typ, data = result
		if typ != "OK":
			raise imaplib.IMAP4.error(f"{what} failed: {data!r}")
		return data

	def folders(self) -> dict[str, set[str]]:
		found = {}
		for line in self._check(self._imap.list(), "LIST"):
			if isinstance(line, bytes) and (m := _LIST_LINE.match(line)):
				found[_unquote(m.group("name"))] = set(m.group("flags").decode().split())
		return found

	def prepare(self, labels: tuple[str, ...]) -> None:
		"""Make sure the labels exist, find the archive folder and open the inbox."""
		folders = self.folders()
		for label in labels:
			if label not in folders:
				self._check(self._imap.create(_quote(label)), f"Creating the {label} label")
		self.archive = next((name for name, flags in folders.items() if "\\All" in flags), self.archive)
		self._check(self._imap.select("INBOX"), "Opening the inbox")

	def inbox_position(self) -> tuple[int, int]:
		"""(UIDVALIDITY, UIDNEXT) of the inbox."""
		data = self._check(self._imap.status("INBOX", "(UIDVALIDITY UIDNEXT)"), "STATUS")
		text = data[0].decode() if isinstance(data[0], bytes) else str(data[0])
		validity = int(re.search(r"UIDVALIDITY (\d+)", text).group(1))  # type: ignore[union-attr]
		uidnext = int(re.search(r"UIDNEXT (\d+)", text).group(1))  # type: ignore[union-attr]
		return validity, uidnext

	def new_uids(self, after: int) -> list[int]:
		data = self._check(self._imap.uid("SEARCH", None, f"UID {after + 1}:*"), "SEARCH")
		return sorted(u for u in (int(x) for x in (data[0] or b"").split()) if u > after)

	def fetch(self, uid: int) -> bytes | None:
		for item in self._check(self._imap.uid("FETCH", str(uid), "(BODY.PEEK[])"), "FETCH"):
			if isinstance(item, tuple) and len(item) == 2:
				return item[1]
		return None

	def move(self, uid: int, label: str) -> None:
		target = self.archive if label == ARCHIVE else label
		self._check(self._imap.uid("MOVE", str(uid), _quote(target)), f"Moving an email to {target}")

	def move_message(self, message_id: str, source: str, label: str) -> None:
		"""Move an email found by its Message-ID from one label to another, then go back to the inbox."""
		try:
			self._check(self._imap.select(_quote(source)), f"Opening {source}")
			data = self._check(self._imap.uid("SEARCH", None, "HEADER", "Message-ID", _quote(message_id)), "SEARCH")
			target = self.archive if label == ARCHIVE else label
			for uid in (data[0] or b"").split():
				self._check(self._imap.uid("MOVE", uid.decode(), _quote(target)), f"Moving an email to {target}")
		finally:
			self._check(self._imap.select("INBOX"), "Opening the inbox")

	def wait(self, seconds: float) -> bool:
		"""Wait for new email, up to the given time. True if something arrived."""
		imap = self._imap
		if hasattr(imap, "idle") and "IDLE" in imap.capabilities:
			with imap.idle(duration=seconds) as idler:
				for typ, _ in idler:
					if typ == "EXISTS":
						return True
			return False
		time.sleep(min(seconds, 60))
		self._check(imap.noop(), "NOOP")
		return True


class Outbox:
	def __init__(self, address: str, password: str, host: str = SMTP_HOST):
		self.address = address
		self.password = password
		self.host = host

	def check(self) -> None:
		try:
			with smtplib.SMTP_SSL(self.host, 465, timeout=60) as s:
				s.login(self.address, self.password)
		except smtplib.SMTPAuthenticationError as e:
			raise SignInError("Gmail didn't accept the address and app password for sending email.") from e

	def send(self, msg: EmailMessage) -> None:
		with smtplib.SMTP_SSL(self.host, 465, timeout=60) as s:
			s.login(self.address, self.password)
			s.send_message(msg)


def check_sign_in(address: str, password: str) -> None:
	"""Raise SignInError if Gmail won't accept the address and app password."""
	with Mailbox(address, password) as box:
		box.folders()
	Outbox(address, password).check()

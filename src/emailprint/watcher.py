"""Watching the mailbox: handle each new email in order, then wait for the next.

Emails already in the inbox when the program first starts are left alone, so
the welcome emails of a new Gmail account don't print. After that, emails that
arrive while the program is off are handled when it starts again.
"""

from __future__ import annotations

import imaplib
import ssl
import time
import traceback
from collections.abc import Callable
from datetime import datetime

from . import config, credentials, gmail, service
from .processor import LABELS, NOT_PRINTED, Outcome, PrinterUnavailable, Processor
from .state import State

IDLE_SECONDS = 9 * 60  # Gmail ends IDLE after about 10 minutes
RETRY_SECONDS = 2 * 60  # while the printer can't be reached


def log(message: str) -> None:
	print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}", flush=True)


def make_processor(cfg: config.Config, state: State, say: Callable[[str], None] = log) -> Processor:
	password = credentials.load_password()
	if not cfg.mail.address or not password:
		raise SystemExit("The mailbox isn't set up yet. Run: email-print setup")
	outbox = gmail.Outbox(cfg.mail.address, password)
	processor = Processor(cfg, state, lambda: service.connect(processor.cfg, say=say), outbox.send, say)
	return processor


def handle_new(box: gmail.Mailbox, processor: Processor, state: State, say: Callable[[str], None] = log) -> bool:
	"""Handle every email that arrived since last time. Returns True if the printer couldn't be reached."""
	processor.cfg = config.load()  # pick up changes made with other commands while running
	for move in processor.expire_requests():
		box.move_message(*move)
	for uid in box.new_uids(state.last_uid):
		raw = box.fetch(uid)
		if raw is None:
			state.advance(uid)
			continue
		try:
			outcome = processor.handle(raw)
		except PrinterUnavailable as e:
			say(f"Can't reach the printer ({e}). Will try again in {RETRY_SECONDS // 60} minutes.")
			return True
		except Exception:  # noqa: BLE001 - one bad email mustn't stop the rest
			say("Something went wrong with an email; filing it under Not printed:\n" + traceback.format_exc())
			outcome = Outcome(NOT_PRINTED, "Not printed: something went wrong")
		for move in outcome.moves:
			box.move_message(*move)
		box.move(uid, outcome.folder)
		state.advance(uid)
		say(outcome.note)
	return False


def run(once: bool = False, say: Callable[[str], None] = log) -> None:
	cfg = config.load()
	state = State()
	processor = make_processor(cfg, state, say)
	password = credentials.load_password() or ""
	delay = 5
	while True:
		try:
			with gmail.Mailbox(cfg.mail.address, password) as box:
				box.prepare(LABELS)
				validity, uidnext = box.inbox_position()
				if state.uidvalidity != validity:
					if state.uidvalidity is not None:
						say("Gmail renumbered the inbox; carrying on from the newest email.")
					state.start_from(validity, uidnext - 1)
				say(f"Watching {cfg.mail.address} for email to print.")
				delay = 5
				while True:
					retry = handle_new(box, processor, state, say)
					if once:
						return
					box.wait(RETRY_SECONDS if retry else IDLE_SECONDS)
		except gmail.SignInError as e:
			if once:
				raise SystemExit(str(e)) from None
			say(f"{e} Trying again in 5 minutes.")
			time.sleep(300)
		except (imaplib.IMAP4.error, imaplib.IMAP4.abort, OSError, ssl.SSLError) as e:
			if once:
				raise
			say(f"Lost the connection to Gmail ({e}). Trying again in {delay} seconds.")
			time.sleep(delay)
			delay = min(delay * 2, 300)

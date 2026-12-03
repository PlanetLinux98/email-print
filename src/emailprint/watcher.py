"""Watching the mailbox: handle each new email in order, then wait for the next.

Emails already in the inbox when the program first starts are left alone, so
the welcome emails of a new Gmail account don't print. After that, emails that
arrive while the program is off are handled when it starts again.

Once a day it moves emails it has finished with, and its replies, to Gmail's
Trash once they're older than the days the owner chose to keep them.

Only one watcher runs at a time, or an email could print twice. Asked to stop
(SIGTERM, as the service manager sends), it finishes the email in hand first,
for the same reason.
"""

from __future__ import annotations

import functools
import imaplib
import os
import signal
import ssl
import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import datetime
from pathlib import Path

from . import config, credentials, gmail, service
from .processor import LABELS, NOT_PRINTED, PRINTED, WAITING, Outcome, PrinterUnavailable, Processor
from .state import State

try:
	import fcntl
except ImportError:  # Windows: its own way comes with the Windows service
	fcntl = None

IDLE_SECONDS = 9 * 60  # Gmail ends IDLE after about 10 minutes
RETRY_SECONDS = 2 * 60  # while the printer can't be reached
EXIT_NOT_SET_UP = 78  # sysexits' EX_CONFIG: the service manager doesn't restart it for this


class NotSetUp(Exception):
	pass


class AlreadyRunning(Exception):
	pass


class Stopping(BaseException):
	"""Asked to stop. A BaseException, like KeyboardInterrupt, so nothing on the way catches it."""


@functools.cache
def _to_journal() -> bool:
	"""True when the output goes straight to the system journal, which adds its own times."""
	try:
		st = os.fstat(sys.stdout.fileno())
	except (OSError, ValueError, AttributeError):
		return False
	return os.environ.get("JOURNAL_STREAM") == f"{st.st_dev}:{st.st_ino}"


def log(message: str) -> None:
	print(message if _to_journal() else f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}", flush=True)


class StopWhenIdle:
	"""Work done one piece at a time, and stopping only between pieces.

	The watcher and the settings page (approving an email) take turns. Asked to stop
	(SIGTERM, which always reaches the main thread), it stops at once if nothing is
	being done, or as soon as the work in hand is finished: a print stopped halfway
	would print again on the next start.
	"""

	def __init__(self) -> None:
		self.busy = False
		self.asked = False
		self._turn = threading.Lock()

	def __call__(self, signum: int, frame: object) -> None:
		self.asked = True
		if not self.busy:
			raise Stopping

	def check(self) -> None:
		"""Stop now if asked to: in case the Stopping raised while waiting turned into another error."""
		if self.asked:
			raise Stopping

	@contextmanager
	def uninterrupted(self) -> Iterator[None]:
		"""Take a turn at the work, which isn't cut short by a stop."""
		try:
			with self._turn:
				self.busy = True
				try:
					yield
				finally:
					self.busy = False
		finally:
			if self.asked:
				if threading.current_thread() is threading.main_thread():
					raise Stopping
				signal.pthread_kill(threading.main_thread().ident or 0, signal.SIGTERM)  # the main thread stops now


@contextmanager
def one_watcher(folder: Path, wait: bool, say: Callable[[str], None] = log) -> Iterator[None]:
	"""Hold the watcher's lock. If another watcher has it, wait for it to stop, or raise AlreadyRunning."""
	if fcntl is None:
		yield
		return
	folder.mkdir(parents=True, exist_ok=True)
	with open(folder / "watch.lock", "w") as lock:
		try:
			fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
		except BlockingIOError:
			if not wait:
				raise AlreadyRunning(
					"email-print watch is already running, perhaps in the background (see: email-print service status)."
				) from None
			say("Another email-print watch is running; waiting for it to stop, then taking over.")
			fcntl.flock(lock, fcntl.LOCK_EX)
		yield


def is_running(folder: Path | None = None) -> bool:
	"""Whether a watcher is running now (one that holds the lock)."""
	try:
		with one_watcher(folder or config.state_dir(), wait=False):
			return False
	except AlreadyRunning:
		return True


def make_processor(cfg: config.Config, state: State, say: Callable[[str], None] = log) -> Processor:
	password = credentials.load_password()
	if not cfg.mail.address or not password:
		raise NotSetUp("The mailbox isn't set up yet. Run: email-print setup")
	outbox = gmail.Outbox(cfg.mail.address, password)
	processor = Processor(cfg, state, lambda: service.connect(processor.cfg, say=say), outbox.send, say)
	return processor


def handle_new(
	box: gmail.Mailbox,
	processor: Processor,
	state: State,
	say: Callable[[str], None] = log,
	stop: StopWhenIdle | None = None,
) -> bool:
	"""Handle every email that arrived since last time. Returns True if the printer couldn't be reached."""
	one_email = stop.uninterrupted if stop else nullcontext
	processor.cfg = config.load()  # pick up changes made with other commands while running
	with one_email():
		for move in processor.expire_requests():
			box.move_message(*move)
	for uid in box.new_uids(state.last_uid):
		with one_email():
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


def days_text(days: int) -> str:
	return f"{days} day{'s' if days != 1 else ''}"


def keeping_text(days: int) -> str:
	"""What happens to old emails, for the owner."""
	return f"to Gmail's Trash after {days_text(days)}" if days > 0 else "all kept"


def tidy_query(days: int) -> str:
	return gmail.tidy_query(days, done=(PRINTED, NOT_PRINTED), keep=(WAITING,))


def tidy_if_due(
	box: gmail.Mailbox, days: int, state: State, say: Callable[[str], None] = log, stop: StopWhenIdle | None = None
) -> None:
	"""Once a day, move emails older than the days to keep them to Gmail's Trash. 0 days keeps everything."""
	if days <= 0 or state.tidied_today():
		return
	with stop.uninterrupted() if stop else nullcontext():
		try:
			moved = box.tidy(tidy_query(days))
		except imaplib.IMAP4.abort:
			raise  # the connection broke: try again once it's back
		except imaplib.IMAP4.error as e:
			say(f"Couldn't tidy the mailbox ({e}). Will try again tomorrow.")
		else:
			if moved:
				say(f"Moved {moved} email{'s' if moved != 1 else ''} older than {days_text(days)} to Gmail's Trash.")
		state.mark_tidied()


def run(once: bool = False, say: Callable[[str], None] = log, wait: bool = False) -> None:
	"""Watch the mailbox until stopped. With wait, if another watcher is running, wait to take over from it."""
	stop = StopWhenIdle()
	in_main = threading.current_thread() is threading.main_thread()
	previous = signal.signal(signal.SIGTERM, stop) if in_main else None
	try:
		with one_watcher(config.state_dir(), wait, say):
			_watch(once, say, stop)
	except Stopping:
		say("Stopped.")
	finally:
		if in_main:
			signal.signal(signal.SIGTERM, signal.SIG_DFL if previous is None else previous)


def _watch(once: bool, say: Callable[[str], None], stop: StopWhenIdle) -> None:
	cfg = config.load()
	state = State()
	processor = make_processor(cfg, state, say)
	page = None
	if not once:
		from . import web  # here, as the page is built from the watcher's parts

		page = web.start(web.Shared(stop, processor, True, say), cfg.web.port)
	try:
		_watch_mailbox(once, say, stop, cfg, state, processor)
	finally:
		if page:
			page.shutdown()
			page.server_close()


def _watch_mailbox(
	once: bool, say: Callable[[str], None], stop: StopWhenIdle, cfg: config.Config, state: State, processor: Processor
) -> None:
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
					retry = handle_new(box, processor, state, say, stop)
					if once:
						return
					tidy_if_due(box, processor.cfg.mail.keep_days, state, say, stop)
					box.wait(RETRY_SECONDS if retry else IDLE_SECONDS)
		except gmail.SignInError as e:
			stop.check()
			if once:
				raise SystemExit(str(e)) from None
			say(f"{e} Trying again in 5 minutes.")
			time.sleep(300)
		except (imaplib.IMAP4.error, imaplib.IMAP4.abort, OSError, ssl.SSLError) as e:
			stop.check()
			if once:
				raise
			say(f"Lost the connection to Gmail ({e}). Trying again in {delay} seconds.")
			time.sleep(delay)
			delay = min(delay * 2, 300)

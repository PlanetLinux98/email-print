"""Tidying the mailbox: emails the printer has finished with go to Gmail's Trash after the days to keep them."""

import imaplib
import signal
from datetime import date, timedelta

import pytest

from emailprint import background, cli, config, credentials, gmail, watcher
from emailprint.processor import LABELS
from emailprint.state import State
from emailprint.watcher import Stopping, StopWhenIdle

QUERY_90 = (
	"older_than:90d -in:inbox -is:starred -label:waiting-for-approval "
	"(label:printed OR label:not-printed OR in:sent OR has:nouserlabels)"
)


class FakeIMAP:
	"""Just enough of Gmail's IMAP: folders with their flags (named as in the UK), searches and moves."""

	def __init__(self, found: bytes = b"", fail: str = ""):
		self.found = found  # the UIDs a search finds
		self.fail = fail  # a command that Gmail turns down
		self.selected = ""
		self.commands: list[tuple] = []

	def login(self, address, password):
		return "OK", []

	def logout(self):
		return "BYE", []

	def list(self):
		return "OK", [
			b'(\\HasNoChildren) "/" "INBOX"',
			b'(\\All \\HasNoChildren) "/" "[Google Mail]/All Mail"',
			b'(\\HasNoChildren \\Trash) "/" "[Google Mail]/Bin"',
			*(f'(\\HasNoChildren) "/" "{label}"'.encode() for label in LABELS),
		]

	def select(self, name, readonly=False):
		self.selected = name
		self.commands.append(("SELECT", name, readonly))
		return "OK", [b"1"]

	def uid(self, command, *args):
		self.commands.append((command, *args))
		if command == self.fail:
			return "NO", [b"it went wrong"]
		return "OK", [self.found if command == "SEARCH" else None]

	def moves(self) -> list[tuple]:
		return [c for c in self.commands if c[0] == "MOVE"]


def mailbox(imap: FakeIMAP) -> gmail.Mailbox:
	box = gmail.Mailbox("printer@example.com", "testtesttesttest")
	box.imap = imap
	box.prepare(LABELS)
	imap.commands.clear()
	return box


def uids(n: int) -> bytes:
	return b" ".join(str(u).encode() for u in range(1, n + 1))


# Finding and moving


def test_the_search_finds_only_what_the_printer_has_finished_with():
	assert watcher.tidy_query(90) == QUERY_90


def test_old_emails_go_to_the_trash_and_it_goes_back_to_the_inbox():
	imap = FakeIMAP(uids(450))
	assert mailbox(imap).tidy(QUERY_90) == 450
	assert imap.commands[0] == ("SELECT", '"[Google Mail]/All Mail"', False)
	assert imap.commands[1] == ("SEARCH", "X-GM-RAW", f'"{QUERY_90}"')
	moves = imap.moves()
	assert [len(m[1].split(",")) for m in moves] == [200, 200, 50]
	assert {m[2] for m in moves} == {'"[Google Mail]/Bin"'}  # the Trash, found by its flag
	assert imap.selected == "INBOX"


def test_a_dry_run_only_counts():
	imap = FakeIMAP(b"7 8")
	assert mailbox(imap).tidy(QUERY_90, dry_run=True) == 2
	assert imap.commands[0] == ("SELECT", '"[Google Mail]/All Mail"', True)  # read-only
	assert imap.moves() == []
	assert imap.selected == "INBOX"


def test_back_to_the_inbox_even_when_gmail_turns_the_search_down():
	imap = FakeIMAP(fail="SEARCH")
	with pytest.raises(imaplib.IMAP4.error):
		mailbox(imap).tidy(QUERY_90)
	assert imap.selected == "INBOX"


# Once a day, from the watcher


@pytest.fixture
def state(tmp_path):
	return State(tmp_path / "state")


def test_tidies_once_a_day(state):
	imap, said = FakeIMAP(b"3 4"), []
	box = mailbox(imap)
	watcher.tidy_if_due(box, 90, state, said.append)
	watcher.tidy_if_due(box, 90, state, said.append)
	assert len(imap.moves()) == 1
	assert said == ["Moved 2 emails older than 90 days to Gmail's Trash."]
	state.data["tidied"] = (date.today() - timedelta(days=1)).isoformat()  # the next day
	watcher.tidy_if_due(box, 90, state, said.append)
	assert len(imap.moves()) == 2


def test_nothing_to_tidy_says_nothing(state):
	said = []
	watcher.tidy_if_due(mailbox(FakeIMAP()), 90, state, said.append)
	assert said == []
	assert state.tidied_today()


def test_zero_days_keeps_everything(state):
	imap = FakeIMAP(b"3 4")
	watcher.tidy_if_due(mailbox(imap), 0, state, lambda _: None)
	assert imap.commands == []


def test_when_gmail_turns_it_down_it_tries_again_tomorrow(state):
	said = []
	watcher.tidy_if_due(mailbox(FakeIMAP(b"3", fail="MOVE")), 90, state, said.append)
	assert said[0].startswith("Couldn't tidy the mailbox")
	assert state.tidied_today()


def test_when_the_connection_breaks_it_tries_again_once_its_back(state):
	class BrokenBox:
		def tidy(self, query, dry_run=False):
			raise imaplib.IMAP4.abort("connection lost")

	with pytest.raises(imaplib.IMAP4.abort):
		watcher.tidy_if_due(BrokenBox(), 90, state, lambda _: None)
	assert not state.tidied_today()


def test_asked_to_stop_while_tidying_it_finishes_first(state):
	stop, said = StopWhenIdle(), []

	class Box:
		def tidy(self, query, dry_run=False):
			stop(signal.SIGTERM, None)
			return 1

	with pytest.raises(Stopping):
		watcher.tidy_if_due(Box(), 90, state, said.append, stop)
	assert said == ["Moved 1 email older than 90 days to Gmail's Trash."]
	assert state.tidied_today()


# The setting and the commands


def test_the_setting_defaults_to_90_days_and_is_saved(tmp_path):
	path = tmp_path / "config.toml"
	path.write_text('[mail]\naddress = "printer@example.com"\n')  # from before the setting existed
	cfg = config.load(path)
	assert cfg.mail.keep_days == 90
	cfg.mail.keep_days = 30
	config.save(cfg, path)
	assert config.load(path).mail.keep_days == 30


@pytest.fixture
def mail(tmp_path, monkeypatch):
	monkeypatch.setenv("EMAIL_PRINT_CONFIG", str(tmp_path / "config" / "config.toml"))
	cfg = config.Config()
	cfg.mail.address = "printer@example.com"
	config.save(cfg)
	credentials.save_password("testtesttesttest")
	imap = FakeIMAP(b"3 4")
	monkeypatch.setattr(imaplib, "IMAP4_SSL", lambda *args, **kwargs: imap)
	return imap


def test_tidy_counts_without_moving(mail, capsys):
	assert cli.main(["tidy"]) == 0
	out = capsys.readouterr().out
	assert "2 emails the printer has finished with are older than 90 days." in out
	assert "Old emails: to Gmail's Trash after 90 days" in out
	assert mail.moves() == []


def test_tidy_now_moves_them(mail, capsys):
	assert cli.main(["tidy", "--now", "--days", "30"]) == 0
	assert "Moved 2 emails older than 30 days to Gmail's Trash." in capsys.readouterr().out
	assert ("SEARCH", "X-GM-RAW", f'"{QUERY_90.replace("90d", "30d")}"') in mail.commands
	assert len(mail.moves()) == 1


def test_tidy_with_everything_kept(mail, capsys):
	cfg = config.load()
	cfg.mail.keep_days = 0
	config.save(cfg)
	assert cli.main(["tidy"]) == 0
	assert "Keeping all emails" in capsys.readouterr().out
	assert mail.commands == []


def test_setup_asks_how_long_to_keep_emails(mail, monkeypatch, capsys):
	answers = iter(["", "", "", "a month", "30"])  # address, owner, who can print: as they are
	monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
	monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: "")  # keep the saved app password
	monkeypatch.setattr(gmail, "check_sign_in", lambda address, password: None)
	monkeypatch.setattr(background, "manager", lambda: None)
	assert cli.main(["setup"]) == 0
	out = capsys.readouterr().out
	assert "Please type a number of days, or 0." in out
	assert "Old emails: to Gmail's Trash after 30 days." in out
	assert config.load().mail.keep_days == 30

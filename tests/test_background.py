"""Running in the background: the systemd user service, and the watcher's lock and stopping.

The service tests use a stand-in for systemctl, loginctl and journalctl, so nothing
is installed on the computer running them.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from emailprint import background, cli, config, credentials, watcher
from emailprint.background import NAME, Systemd
from emailprint.processor import PRINTED, Outcome
from emailprint.state import State
from emailprint.watcher import AlreadyRunning, Stopping, StopWhenIdle


class FakeSystem:
	"""Records each command; answers ones that start with a given text, and succeeds quietly otherwise."""

	def __init__(self, answers: dict[str, tuple[int, str]]):
		self.answers = answers
		self.commands: list[str] = []

	def __call__(self, cmd, capture=True):
		line = " ".join(cmd)
		self.commands.append(line)
		for start, (code, out) in self.answers.items():
			if line.startswith(start):
				return subprocess.CompletedProcess(cmd, code, out, "it went wrong" if code else "")
		return subprocess.CompletedProcess(cmd, 0, "", "")


@pytest.fixture
def home(tmp_path, monkeypatch):
	"""A set-up mailbox and printer in a temporary folder, with the service commands faked."""
	monkeypatch.setenv("EMAIL_PRINT_CONFIG", str(tmp_path / "config" / "config.toml"))
	monkeypatch.setenv("EMAIL_PRINT_STATE", str(tmp_path / "state"))
	cfg = config.Config()
	cfg.mail.address = "printer@example.com"
	cfg.printer = config.PrinterSettings(name="Test printer", uri="ipp://printer.local/ipp/print")
	config.save(cfg)
	credentials.save_password("testtesttesttest")
	system = FakeSystem({"loginctl show-user": (0, "yes\n")})
	mgr = Systemd(system, tmp_path / "units", user="sam")
	monkeypatch.setattr(background, "manager", lambda: mgr)
	return SimpleNamespace(path=tmp_path, cfg=cfg, system=system, mgr=mgr)


# The service file


def test_service_runs_the_watcher_and_restarts_it_after_problems():
	text = background.unit_text(["/opt/py/bin/python", "-m", "emailprint.cli", "watch", "--service"], {})
	assert "ExecStart=/opt/py/bin/python -m emailprint.cli watch --service" in text
	assert "Restart=on-failure" in text
	assert "RestartPreventExitStatus=78" in text  # not set up: restarting won't help
	assert "KillMode=mixed" in text  # stopping asks only the watcher, which finishes the email in hand
	assert "WantedBy=default.target" in text


def test_service_gets_the_same_file_locations_as_the_installer():
	env = background.passed_on({"XDG_CONFIG_HOME": "/srv/my config", "EMAIL_PRINT_STATE": "", "PATH": "/bin"})
	assert env == {"XDG_CONFIG_HOME": "/srv/my config"}
	assert 'Environment="XDG_CONFIG_HOME=/srv/my config"' in background.unit_text(["/bin/python"], env)


def test_command_uses_this_python():
	cmd = background.command()
	assert cmd[0] == os.path.abspath(sys.executable)
	assert cmd[1:] == ["-m", "emailprint.cli", "watch", "--service"]


@pytest.mark.skipif(not shutil.which("systemd-analyze"), reason="needs systemd")
def test_systemd_reads_the_file_even_with_odd_characters_in_the_path(tmp_path):
	odd = tmp_path / "odd dir %h $HOME"
	odd.mkdir()
	(odd / "py thon").symlink_to(sys.executable)
	units = tmp_path / "units"
	units.mkdir()

	def verify(program):
		(units / NAME).write_text(background.unit_text([str(program), "-m", "emailprint.cli"], {"A": "b%c$d e"}))
		cmd = ["systemd-analyze", "--user", "verify", str(units / NAME)]
		return subprocess.run(cmd, capture_output=True, text=True, check=False)

	result = verify(odd / "py thon")
	assert result.returncode == 0, result.stderr
	assert verify(odd / "missing").returncode != 0  # it does check the program is there


def test_a_program_path_systemd_cant_use_is_explained():
	with pytest.raises(background.ServiceError, match="quotes or backslashes"):
		background.unit_text(["/home/sam/Sam's things/python", "-m", "emailprint.cli"], {})


# Installing, removing and checking on it


def test_install_writes_the_service_starts_it_and_keeps_it_running_when_signed_out(home, capsys):
	home.system.answers["loginctl show-user"] = (0, "no\n")
	assert cli.main(["service", "install"]) == 0
	text = (home.path / "units" / NAME).read_text()
	assert "watch --service" in text
	assert home.system.commands[1:] == [
		"systemctl --user daemon-reload",
		f"systemctl --user enable {NAME}",
		f"systemctl --user restart {NAME}",
		"loginctl show-user sam --property=Linger --value",
		"loginctl enable-linger sam",
	]
	out = capsys.readouterr().out
	assert "Installed and started" in out
	assert "even when nobody's signed in" in out


def test_install_again_updates_it(home, capsys):
	cli.main(["service", "install"])
	cli.main(["service", "install"])
	assert "Updated and restarted" in capsys.readouterr().out
	assert "loginctl enable-linger sam" not in home.system.commands  # already on


def test_when_lingering_cant_be_turned_on_it_says_how(home, capsys):
	home.system.answers["loginctl show-user"] = (0, "no\n")
	home.system.answers["loginctl enable-linger"] = (1, "")
	assert cli.main(["service", "install"]) == 0
	out = capsys.readouterr().out
	assert "starts when you sign in" in out
	assert "sudo loginctl enable-linger sam" in out


def test_install_needs_the_mailbox_and_printer_first(home, capsys):
	credentials.password_path().unlink()
	assert cli.main(["service", "install"]) == 1
	assert "Set up the mailbox first" in capsys.readouterr().out
	credentials.save_password("testtesttesttest")
	home.cfg.printer = config.PrinterSettings()
	config.save(home.cfg)
	assert cli.main(["service", "install"]) == 1
	assert "Choose the printer first" in capsys.readouterr().out
	assert not (home.path / "units" / NAME).exists()


def test_install_mentions_a_watcher_running_in_a_window(home, capsys):
	with watcher.one_watcher(home.path / "state", wait=False):
		cli.main(["service", "install"])
	assert "also running in another window" in capsys.readouterr().out


def test_a_failed_step_is_reported(home, capsys):
	home.system.answers["systemctl --user enable"] = (1, "")
	assert cli.main(["service", "install"]) == 1
	assert "systemctl enable email-print.service didn't work: it went wrong" in capsys.readouterr().out


def test_remove(home, capsys):
	assert cli.main(["service", "remove"]) == 0
	assert "isn't installed" in capsys.readouterr().out
	cli.main(["service", "install"])
	home.system.commands.clear()
	assert cli.main(["service", "remove"]) == 0
	assert not (home.path / "units" / NAME).exists()
	assert home.system.commands[1:3] == [f"systemctl --user disable --now {NAME}", "systemctl --user daemon-reload"]
	assert "Stopped it and removed it" in capsys.readouterr().out


def test_without_systemd(home, capsys):
	home.system.answers["systemctl"] = (127, "")
	assert cli.main(["service", "status"]) == 1
	assert "doesn't use systemd" in capsys.readouterr().out


def journal(*entries: tuple[int, object]) -> str:
	return "\n".join(json.dumps({"__REALTIME_TIMESTAMP": str(t * 1_000_000), "MESSAGE": m}) for t, m in entries)


def test_status_while_running(home, capsys):
	cli.main(["service", "install"])
	started = int(time.mktime((2026, 12, 3, 9, 30, 0, 0, 0, -1)))
	props = f"ActiveState=active\nSubState=running\nUnitFileState=enabled\nActiveEnterTimestamp=@{started}\n"
	home.system.answers[f"systemctl --user show {NAME}"] = (0, props + "NRestarts=2\nExecMainStatus=0\n")
	home.system.answers["journalctl"] = (
		0,
		journal((started, "Watching printer@example.com for email to print."), (started + 60, list(b"caf\xe9"))),
	)
	assert cli.main(["service"]) == 0
	out = capsys.readouterr().out
	assert "Running in the background since 2026-12-03 09:30." in out
	assert "restarted itself 2 times" in out
	assert "starts with the computer, even when nobody's signed in" in out
	assert "2026-12-03 09:30 Watching printer@example.com" in out
	assert "2026-12-03 09:31 caf\N{REPLACEMENT CHARACTER}" in out


def test_status_when_stopped_because_the_mailbox_isnt_set_up(home):
	home.mgr.unit_path.parent.mkdir(parents=True)
	home.mgr.unit_path.write_text("")
	home.system.answers[f"systemctl --user show {NAME}"] = (
		0,
		"ActiveState=failed\nSubState=failed\nUnitFileState=enabled\nNRestarts=0\nExecMainStatus=78\n",
	)
	home.system.answers["loginctl show-user"] = (0, "no\n")
	lines = home.mgr.status().summary()
	assert lines[0].startswith("Stopped: the mailbox isn't set up.")
	assert "sudo loginctl enable-linger sam" in lines[1]


def test_status_when_not_installed(home, capsys):
	cli.main(["service", "status"])
	assert "To run it in the background, starting with the computer: email-print service install" in (
		capsys.readouterr().out
	)


# The watcher: one at a time, and stopping between emails


def test_only_one_watcher_at_a_time(tmp_path):
	assert not watcher.is_running(tmp_path)
	with watcher.one_watcher(tmp_path, wait=False):
		assert watcher.is_running(tmp_path)
		with pytest.raises(AlreadyRunning), watcher.one_watcher(tmp_path, wait=False):
			pass
	assert not watcher.is_running(tmp_path)


def test_the_service_waits_for_a_watcher_in_a_window_to_stop(tmp_path):
	said: list[str] = []
	took_over = threading.Event()

	def service():
		with watcher.one_watcher(tmp_path, wait=True, say=said.append):
			took_over.set()

	with watcher.one_watcher(tmp_path, wait=False):
		thread = threading.Thread(target=service)
		thread.start()
		assert not took_over.wait(0.3)
	thread.join(5)
	assert took_over.is_set()
	assert said == ["Another email-print watch is running; waiting for it to stop, then taking over."]


@pytest.fixture
def sigterm():
	stop = StopWhenIdle()
	previous = signal.signal(signal.SIGTERM, stop)
	yield stop
	signal.signal(signal.SIGTERM, previous)


def test_asked_to_stop_while_waiting_it_stops_at_once(sigterm):
	start = time.monotonic()
	with pytest.raises(Stopping):
		os.kill(os.getpid(), signal.SIGTERM)
		time.sleep(5)
	assert time.monotonic() - start < 2


def test_asked_to_stop_while_printing_it_finishes_the_email_first(sigterm):
	finished = False
	with pytest.raises(Stopping), sigterm.busy_with_email():
		os.kill(os.getpid(), signal.SIGTERM)
		time.sleep(0.1)
		finished = True
	assert finished


class FakeBox:
	def __init__(self, uids):
		self.uids = uids
		self.moved: list[tuple[int, str]] = []

	def new_uids(self, after):
		return [u for u in self.uids if u > after]

	def fetch(self, uid):
		return b"email %d" % uid

	def move(self, uid, folder):
		self.moved.append((uid, folder))

	def move_message(self, *move):
		pass


def test_stopping_between_emails_leaves_the_rest_for_next_time(home):
	stop = StopWhenIdle()

	class Processor:
		def __init__(self):
			self.cfg = home.cfg
			self.printed: list[bytes] = []

		def expire_requests(self):
			return []

		def handle(self, raw):
			stop(signal.SIGTERM, None)  # asked to stop in the middle of printing
			self.printed.append(raw)
			return Outcome(PRINTED, "Printed")

	box, state, proc = FakeBox([5, 6]), State(home.path / "state"), Processor()
	with pytest.raises(Stopping):
		watcher.handle_new(box, proc, state, lambda _: None, stop)
	assert proc.printed == [b"email 5"]
	assert box.moved == [(5, PRINTED)]
	assert state.last_uid == 5  # email 6 is still waiting, and nothing prints twice


def test_watch_stops_for_good_when_the_mailbox_isnt_set_up(home, capsys):
	credentials.password_path().unlink()
	assert cli.main(["watch", "--once"]) == watcher.EXIT_NOT_SET_UP
	assert "The mailbox isn't set up yet" in capsys.readouterr().out


def test_no_times_added_to_messages_going_to_the_journal(tmp_path, monkeypatch):
	with open(tmp_path / "out", "w") as f:
		st = os.fstat(f.fileno())
		monkeypatch.setattr(sys, "stdout", f)
		monkeypatch.setenv("JOURNAL_STREAM", f"{st.st_dev}:{st.st_ino}")
		watcher._to_journal.cache_clear()
		watcher.log("Printed")
		monkeypatch.setenv("JOURNAL_STREAM", "1:2")
		watcher._to_journal.cache_clear()
		watcher.log("Printed")
	watcher._to_journal.cache_clear()
	first, second = (tmp_path / "out").read_text().splitlines()
	assert first == "Printed"
	assert second.endswith(" Printed") and second[:4].isdigit()

"""The web engine's check, and the AppArmor profile Ubuntu needs before its sandbox starts.

Nothing here downloads the engine, runs sudo or loads a profile: the engine is a
stand-in script, and Ubuntu's setting is a file in a temporary folder.
"""

import os

import pytest

from emailprint import render, webengine

SANDBOX_FATAL = (
	"[1:1:1203/225106.2:FATAL:zygote_host_impl_linux.cc(132)] No usable sandbox! If you are running on Ubuntu"
)


@pytest.fixture
def ubuntu(tmp_path, monkeypatch):
	"""A computer like Ubuntu 24.04: the restriction is on, with AppArmor's folder and tools."""
	monkeypatch.setenv("EMAIL_PRINT_DATA", str(tmp_path / "data"))
	restriction = tmp_path / "apparmor_restrict_unprivileged_userns"
	restriction.write_text("1\n")
	monkeypatch.setattr(webengine, "RESTRICTION", restriction)
	(tmp_path / "apparmor.d").mkdir()
	monkeypatch.setattr(webengine, "PROFILES", tmp_path / "apparmor.d")
	monkeypatch.setattr(webengine.platform, "system", lambda: "Linux")
	monkeypatch.setattr(webengine.platform, "machine", lambda: "x86_64")
	monkeypatch.setattr(webengine.getpass, "getuser", lambda: "sam")
	which = webengine.shutil.which
	monkeypatch.setattr(
		webengine.shutil, "which", lambda name: "/usr/sbin/apparmor_parser" if "apparmor" in name else which(name)
	)
	monkeypatch.setattr(webengine.os, "geteuid", lambda: 1000)
	webengine._checked.clear()
	return restriction


def test_the_profile_lets_only_the_engine_use_user_namespaces(ubuntu, tmp_path):
	text = webengine.profile_text()
	assert "abi <abi/4.0>," in text
	engine = f"{(tmp_path / 'data').resolve()}/web-engine/*/chrome-headless-shell-linux64/chrome-headless-shell"
	assert f'profile email-print-web-engine-sam "{engine}" flags=(unconfined) {{\n  userns,\n' in text
	assert "include if exists <local/email-print-web-engine-sam>" in text
	assert webengine.profile_path() == tmp_path / "apparmor.d" / "email-print-web-engine-sam"


def test_each_person_has_their_own_profile(ubuntu, monkeypatch):
	monkeypatch.setattr(webengine.getpass, "getuser", lambda: "sam@ad.example.com")
	assert webengine.profile_name() == "email-print-web-engine-sam_ad.example.com"


@pytest.mark.parametrize("awkward", ["data*", "data{1,2}", 'da"ta', "da\nta", "data#1"])
def test_no_profile_for_a_folder_name_it_cant_take(ubuntu, tmp_path, monkeypatch, awkward):
	monkeypatch.setenv("EMAIL_PRINT_DATA", str(tmp_path / awkward))
	assert webengine.profile_text() is None
	assert not webengine.can_add_profile()


def test_a_folder_name_with_spaces_is_quoted(ubuntu, tmp_path, monkeypatch):
	monkeypatch.setenv("EMAIL_PRINT_DATA", str(tmp_path / "Sam Smith" / "data"))
	assert f'"{(tmp_path / "Sam Smith").resolve()}/data/web-engine/*/' in webengine.profile_text()


def test_the_commands_that_add_and_remove_it(ubuntu, tmp_path):
	profile = str(tmp_path / "apparmor.d" / "email-print-web-engine-sam")
	assert webengine.add_profile_commands(tmp_path / "new") == [
		["sudo", "install", "-m", "644", str(tmp_path / "new"), profile],
		["sudo", "apparmor_parser", "-r", profile],
	]
	assert webengine.remove_profile_commands() == [
		["sudo", "apparmor_parser", "-R", profile],
		["sudo", "rm", "-f", profile],
	]


def test_no_sudo_for_root(ubuntu, monkeypatch, tmp_path):
	monkeypatch.setattr(webengine.os, "geteuid", lambda: 0)
	assert webengine.add_profile_commands(tmp_path / "new")[1][0] == "apparmor_parser"


def test_a_profile_helps_only_where_the_restriction_is_on(ubuntu, tmp_path, monkeypatch):
	assert webengine.restricted() and webengine.can_add_profile()
	ubuntu.write_text("0\n")
	assert not webengine.restricted() and not webengine.can_add_profile()
	monkeypatch.setattr(webengine, "RESTRICTION", tmp_path / "missing")  # a kernel without it
	assert not webengine.restricted()


def test_a_profile_needs_apparmors_tools(ubuntu, monkeypatch):
	which = webengine.shutil.which
	monkeypatch.setattr(webengine.shutil, "which", lambda name: None if "apparmor" in name else which(name))
	assert not webengine.can_add_profile()


def stand_in_engine(tmp_path, said: str | None) -> str:
	"""A program where the engine goes, that writes the PDF, or says something and stops."""
	folder = tmp_path / "data" / "web-engine" / "131.0" / "chrome-headless-shell-linux64"
	folder.mkdir(parents=True)
	exe = folder / "chrome-headless-shell"
	if said:
		exe.write_text(f"#!/bin/sh\necho '{said}' >&2\nexit 1\n")
	else:
		exe.write_text('#!/bin/sh\nfor a; do case "$a" in --print-to-pdf=*) echo pdf > "${a#*=}";; esac; done\n')
	exe.chmod(0o755)
	return str(exe)


@pytest.mark.skipif(os.name != "posix", reason="the stand-in engine is a shell script")
def test_the_check_lays_out_a_page(ubuntu, tmp_path):
	stand_in_engine(tmp_path, None)
	assert webengine.check() is None
	assert not webengine.needs_profile()


@pytest.mark.skipif(os.name != "posix", reason="the stand-in engine is a shell script")
def test_an_engine_without_its_sandbox_needs_the_profile(ubuntu, tmp_path):
	stand_in_engine(tmp_path, SANDBOX_FATAL)
	said = webengine.check()
	assert said == SANDBOX_FATAL  # the engine's own words
	assert webengine.sandbox_blocked(said) and webengine.needs_profile()


@pytest.mark.skipif(os.name != "posix", reason="the stand-in engine is a shell script")
def test_without_the_restriction_a_profile_wouldnt_help(ubuntu, tmp_path):
	stand_in_engine(tmp_path, SANDBOX_FATAL)
	ubuntu.write_text("0\n")
	assert webengine.sandbox_blocked(webengine.check())
	assert not webengine.needs_profile()


def test_the_answer_is_kept_until_the_profile_changes(ubuntu, tmp_path, monkeypatch):
	(tmp_path / "data" / "web-engine" / "131.0" / "chrome-headless-shell-linux64").mkdir(parents=True)
	exe = tmp_path / "data" / "web-engine" / "131.0" / "chrome-headless-shell-linux64" / "chrome-headless-shell"
	exe.write_text("")
	exe.chmod(0o755)
	tries: list[str] = []
	monkeypatch.setattr(webengine, "_try", lambda exe: tries.append(exe) or "No usable sandbox!")
	webengine.check()
	webengine.check()
	assert len(tries) == 1
	webengine.profile_path().write_text("profile")
	webengine.check()
	assert len(tries) == 2
	webengine.check(fresh=True)
	assert len(tries) == 3


def test_the_settings_page_doesnt_start_the_engine_where_theres_no_restriction(ubuntu, monkeypatch):
	ubuntu.write_text("0\n")
	monkeypatch.setattr(webengine, "check", lambda fresh=False: pytest.fail("started the engine"))
	assert not webengine.needs_profile()


def test_nothing_to_check_without_the_engine(ubuntu, monkeypatch):
	monkeypatch.setattr(render, "html_to_pdf", lambda *a, **k: pytest.fail("started an engine"))
	assert webengine.check() is None


# Snaps, such as Ubuntu's Chromium, have a /tmp of their own, so they can't lay out the page.


@pytest.mark.skipif(os.name != "posix", reason="links and shell scripts")
def test_snaps_are_recognised(tmp_path):
	snap = tmp_path / "usr" / "bin" / "snap"
	snap.parent.mkdir(parents=True)
	snap.write_bytes(b"\x7fELF")
	(tmp_path / "chromium").symlink_to(snap)  # as /snap/bin/chromium is
	wrapper = tmp_path / "chromium-browser"  # as Ubuntu's /usr/bin/chromium-browser is
	wrapper.write_text('#!/bin/sh\n# transitional package\nexec /snap/bin/chromium "$@"\n')
	chrome = tmp_path / "google-chrome"
	chrome.write_text('#!/bin/bash\nexec -a "$0" "/opt/google/chrome/chrome" "$@"\n')
	assert render.is_snap(str(tmp_path / "chromium"))
	assert render.is_snap(str(wrapper))
	assert not render.is_snap(str(chrome))
	assert not render.is_snap(str(tmp_path / "missing"))


@pytest.mark.skipif(os.name != "posix", reason="links and shell scripts")
def test_the_search_for_a_browser_passes_snaps_by(tmp_path, monkeypatch):
	monkeypatch.setenv("EMAIL_PRINT_DATA", str(tmp_path / "data"))  # no web engine
	bin_ = tmp_path / "bin"
	bin_.mkdir()
	(bin_ / "chromium").write_text('#!/bin/sh\nexec /snap/bin/chromium "$@"\n')
	(bin_ / "google-chrome").write_text('#!/bin/sh\nexec /opt/google/chrome/chrome "$@"\n')
	for program in bin_.iterdir():
		program.chmod(0o755)
	monkeypatch.setenv("PATH", str(bin_))
	monkeypatch.setattr(render.platform, "system", lambda: "Linux")
	assert render.find_browser() == str(bin_ / "google-chrome")
	assert render.find_browser("chromium") == str(bin_ / "chromium")  # chosen in the settings, so it's used


def test_the_check_gives_up_sooner_than_printing_does(ubuntu, tmp_path, monkeypatch):
	stand_in_engine(tmp_path, None)
	timeouts: list[float] = []
	monkeypatch.setattr(render, "html_to_pdf", lambda *a, timeout=90, **k: timeouts.append(timeout))
	webengine.check()
	assert timeouts == [webengine.CHECK_SECONDS] and webengine.CHECK_SECONDS < 90

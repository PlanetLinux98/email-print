# email-print

Notes for anyone working on the code, and for coding agents.

Email-to-print, like HP's ePrint, for printers that don't have it. README.md is
the user guide, and the project's page on PyPI. docs/design.md has the design
and the decisions already made; CONTRIBUTING.md has development and releasing;
CHANGELOG.md is what's new in each version.

## Working here

- Python 3.14 in `.venv`: `python -m venv .venv && .venv/bin/pip install -e '.[test]'`.
  The package supports Python 3.11 and newer: GitHub Actions tests 3.11 to 3.14,
  so check new standard-library features against 3.11.
- Tests: `.venv/bin/pytest`. The printing tests use CUPS's `ippeveprinter`, run
  with `-c true` so jobs finish at once (without a command it pretends to print
  for 5 to 15 seconds a job). Started with an attributes file (`-a`) it lists URF
  but refuses it, so the URF tests start one with `-f image/urf` instead. The
  engine tests run only when the web engine is installed.
- Lint and format before committing: `.venv/bin/ruff check src tests && .venv/bin/ruff format src tests`
  (tabs, 120 columns).
- Keep real email addresses out of committed files and tests: use example.com.
- User-facing docs (README, CHANGELOG, the instructions email, the program's
  messages) are written clear and to the point, as user-friendly utilities are
  (the owner asked, 2026-12-08): "you", short sentences, steps numbered, commands
  in tables, "Note:" for notes. In Markdown, one sentence per line. README and
  CHANGELOG use full GitHub links, since PyPI shows them and can't follow
  relative ones.
- Add each change users will notice to CHANGELOG.md, under the next version
  (New features, Changes, Bug fixes); a release's notes are its entries. An entry
  from an issue or pull request ends with a full link to it, and thanks anyone
  outside the project who reported or fixed it by GitHub name:
  `([#12](https://github.com/PlanetLinux98/email-print/issues/12), thanks to @someone)`.
  In release notes, @someone links to them. Releases are the owner's to make.
- `.github` has the issue forms (bug report, suggestion) and the pull request
  checklist; SECURITY.md asks for security problems to be reported privately.
- The Gmail app password and the settings page's key are kept beside the settings
  (`~/.config/email-print/app-password` and `settings-key`). Never read, print or
  copy them: setup and `email-print settings` use them.

## Trying things safely

- Setup on a test copy, without touching the real settings: point
  `EMAIL_PRINT_CONFIG` and `EMAIL_PRINT_STATE` at a scratch folder, with `[web]`
  `port = 18641` in that config, and set `BROWSER=true` so it doesn't open the
  default browser. Its key is beside that config.
- `email-print tidy` counts the old emails the watcher would move to Gmail's Trash
  (opening All Mail read-only); only `tidy --now` and the watcher's daily tidy
  move anything.
- To try an email end to end without printing or sending anything:
  `email-print preview FILE.eml --save DIR`. A made-up .eml needs an
  `Authentication-Results: mx.google.com; ... dmarc=pass header.from=...` header,
  or it's treated as an unconfirmed sender.

## What's next

Phases 1 to 5 are done: printing, the mailbox, running in the background on
Linux, the guided setup in `guided.py`, and the settings page in `web.py` and
`pages.py`. The aim now is a version others can install, on Linux first, then
Windows and macOS. Agreed with the owner (2026-12-03), roughly in this order:

1. Done 2026-12-03: printers that don't take PWG raster get Apple raster (URF)
   or a PDF of the page images, and photos go as pages to printers without JPEG.
2. Done 2026-12-03: setup either way: a first-time setup in the browser
   alongside the terminal one, both writing the same settings; `setup STEP` for
   one step, and `settings --text`.
3. Publishing: on GitHub since 2026-12-03, public, at
   https://github.com/PlanetLinux98/email-print, MIT licence. `tests.yml` runs on
   every push: ruff, the tests on Python 3.11 to 3.14 on Ubuntu (and 3.14 on
   64-bit ARM, as in a Raspberry Pi, since 2026-12-08), and building the
   package and installing it on its own. Publishing a GitHub release tagged
   `vX.Y.Z` (matching pyproject's version) runs `publish.yml`, which tests again
   and publishes to PyPI by trusted publishing, so no token is stored (the
   trusted publisher: owner PlanetLinux98, repository email-print, workflow
   publish.yml, environment pypi). 0.1.0 was published this way on 2026-12-08:
   https://pypi.org/project/email-print/. The name stays email-print: "ePrint"
   is HP's trademark, so not in the name.
   Found when publishing (2026-12-03): Ubuntu 23.10 and newer (and GitHub's
   Ubuntu machines) block the user namespaces Chrome's sandbox needs, for
   programs without an AppArmor profile
   (`kernel.apparmor_restrict_unprivileged_userns = 1`), so the downloaded web
   engine stopped at once ("No usable sandbox!") and formatted emails printed
   as plain text. Fixed 2026-12-07, after weighing the alternatives (docs/design.md,
   "The sandbox on Ubuntu", says why): setup checks the engine lays out a page,
   and on Ubuntu shows and offers an AppArmor profile for the engine's program
   alone, `/etc/apparmor.d/email-print-web-engine-USER`, added with sudo
   (`webengine.py`, `guided.engine_works`); `email-print web-engine --fix` does
   the same later, and the pages show that command. Not chosen: turning the
   setting off, `--no-sandbox`, the old setuid sandbox (not in the headless
   download, and being retired), or a root-owned engine folder (sudo for every
   engine update). The `web-engine` job in `tests.yml` tries it on real Ubuntu,
   x86 and ARM, with the restriction left on; the test matrix still lifts the restriction,
   for the runner's own `/usr/bin/chromium`, which has no profile. Complete
   uninstalling (item 5) should remove the profile too: `web-engine --remove`
   offers to. Also found then: a snap browser (Ubuntu's Chromium) can't lay out
   a page, because snaps have a private `/tmp`, so `render.find_browser` passes
   snaps by, and setup tests any browser it finds, offering the engine if it
   fails.
4. Windows and macOS: their own service managers (Task Scheduler or a Windows
   service; launchd), behind `background.manager()`. The watcher's one-at-a-time
   lock uses `fcntl`, so Windows needs its own lock too. Setup's LibreOffice
   step only knows Linux package managers. `cmd_settings` opens the page with
   `webbrowser`, which works there already.
5. Downloads for each OS besides pipx (an executable, script or AppImage; on
   macOS perhaps a script, to avoid Gatekeeper's warning), and easy upgrading
   and complete uninstalling. A bundled download should use pi-heif (decoding
   only) rather than pillow-heif, whose wheels include the GPL x265 encoder.
   The owner's direction (2026-12-08): installers automate as much as they can,
   so someone gets from the download to printing in the fewest steps. They put
   `email-print` where the terminal finds it, check that folder is on PATH and
   offer to fix it if not, then start setup (in the browser where there's a
   screen). On Linux, an AppImage is the preferred download, if it can be done
   well: it copies itself to a fixed place (`~/.local/bin` is the natural one),
   so the service always finds it, and handles upgrading and uninstalling. Also
   weighed: .deb and .rpm packages (no PATH step, but a package repository for
   each family to host); Flatpak and Snap fit poorly, since their sandboxes get
   in the way of the service, finding printers and the web engine.
6. To consider later (the owner's idea, 2026-12-10): running on a NAS, which is
   always on. Nearly every NAS runs Docker (Synology Container Manager, QNAP
   Container Station, Unraid, TrueNAS SCALE, OpenMediaVault), so a Docker image
   rather than a package for each NAS's app store: built for x86 and 64-bit ARM
   on each release and published to GitHub's container registry, with a compose
   file in the README. The container uses the NAS's own network, so printer
   discovery's multicast works; settings and records go in a mounted folder
   (`EMAIL_PRINT_CONFIG`, `EMAIL_PRINT_STATE`); Docker restarts it, so the
   service step needs to know it's in a container. Two decisions for the owner
   first: the settings page on the home network, since a NAS has no screen (it's
   127.0.0.1 only now, by design; it would need its key, and probably HTTPS), and
   the web engine's sandbox, since Docker's default security profile blocks the
   user namespaces it needs (a seccomp profile, or no sandbox inside the
   container, which revisits docs/design.md). LibreOffice would add several
   hundred MB to the image. Until then, setup works in the container's terminal
   (`docker exec -it email-print email-print setup`).

Decided for the guided setup (2026-12-03): it's setup only, not an installer for
the program itself (a one-line installer can wait for Windows and macOS). It
offers to run the LibreOffice install with sudo, showing the command first. Its
checks are flash-and-beep when choosing the printer and the instructions email to
the owner; it doesn't offer a test page.

Decided for the settings page (2026-12-03): this computer only (127.0.0.1, with
a key); always available, shown by the watcher, so the service keeps it running;
the app password can be changed on it. The main settings are on the opening
page, and the rest (approvals, printer and ink, mailbox, the service and its
messages) are on their own pages in the navigation, so they don't get in the way.
It runs inside the watcher's process, taking turns with it, so only one process
writes the records. No scripts, and it should stay usable with a screen reader.

Decided for setup in the browser (2026-12-03): `email-print setup` asks browser
or terminal when there's a screen (`web.has_browser()`: DISPLAY or
WAYLAND_DISPLAY on Linux, always on Windows and macOS). The browser setup is
part of the settings page (`setuppages.py`, mixed into `web.App`), at `/setup`,
and `/` goes there while nothing is set up. With no watcher running, the
terminal window shows the page, holding the watcher's lock; step 6 installs (or
starts) the service and hands the page over to it. The page never runs sudo: it
shows the LibreOffice command to run in a terminal. Without a screen,
`email-print settings` shows the settings as text.

Ideas offered but not asked for yet:

- A `#whole` word that keeps the whole picture when `#photo` prints borderless
  (borderless trims about 11% of a phone photo on 4x6 paper).

`email-print watch` waits for mail with IMAP IDLE using Python 3.14's imaplib;
older Pythons fall back to checking every minute.

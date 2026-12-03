# email-print

Email-to-print, like HP's ePrint, for printers that don't have it. README.md has
the design, the decisions already made, and the commands.

## Working here

- Python 3.14 in `.venv`: `python -m venv .venv && .venv/bin/pip install -e '.[test]'`. This
  `.venv` has pillow-heif for iPhone photos, from before pi-heif became a dependency;
  `render.py` takes either. The package supports Python 3.11 and newer: GitHub
  Actions tests 3.11 to 3.14, so check new standard-library features against 3.11.
- Tests: `.venv/bin/pytest`. The printing tests use CUPS's `ippeveprinter`, run
  with `-c true` so jobs finish at once (without a command it pretends to print
  for 5 to 15 seconds a job). Started with an attributes file (`-a`) it lists URF
  but refuses it, so the URF tests start one with `-f image/urf` instead. The
  engine tests run only when the web engine is installed.
- Lint and format before committing: `.venv/bin/ruff check src tests && .venv/bin/ruff format src tests`
  (tabs, 120 columns).
- The owner is happy for work to be committed once it's tested and passing. There's
  no remote yet: ask before adding one or pushing.
- Ask before downloading anything, giving the file, where it's from and its size.

## Private things

- The Gmail app password is in `~/.config/email-print/app-password`. Never read,
  print or copy it, and never ask for it in chat: the owner enters it only through
  `email-print setup` or the settings page's Mailbox page. Don't type it into the
  page in the browser pane either.
- The settings page's key is in `~/.config/email-print/settings-key`. Don't read or
  print it either: `email-print settings` opens the page with it.
- `~/.config/email-print/config.toml` holds the owner's email addresses. Keep real
  addresses out of committed files and tests (use example.com), and out of
  anything sent to outside services.

## This computer's setup

- The printer is a Canon MAXIFY GX2020, which calls itself "Canon GX2000 series".
  It takes only 600 dpi PWG raster or URF, and JPEG.
- The web engine for formatted emails is installed in `~/.local/share/email-print/web-engine`.
- `~/.local/bin/email-print` is a link to this checkout's `.venv/bin/email-print`,
  so `email-print` works in the owner's terminals (fish and zsh).
- The watcher runs as the systemd user service `email-print.service`, with
  lingering on (installed 2026-12-03). `email-print service` shows how it's doing
  and its latest messages. It runs this checkout's `.venv`, so after changing the
  code, restart it: `systemctl --user restart email-print`. Don't also run
  `email-print watch` by hand: it refuses while the service holds the lock. The
  program's records are in `~/.local/state/email-print`.
- The service also shows the settings page at `http://127.0.0.1:8631/`. To look at
  it, run `email-print settings` (it opens the default browser, and prints a link
  with the key, so redirect its output away from chat). In the browser pane, the
  key cookie from an earlier visit may still be there. Saving on the page changes
  the real settings.
- To try setup without touching the real settings, point `EMAIL_PRINT_CONFIG`
  and `EMAIL_PRINT_STATE` at the scratchpad, with `[web]` `port = 18641` in that
  config, and set `BROWSER=true` so it doesn't open the default browser. Its key
  is beside that config. Don't press "Run it in the background" there: there's
  one service, so that would replace the real one.
- `email-print tidy` counts the old emails the watcher would move to Gmail's Trash
  (opening All Mail read-only); only `tidy --now` and the watcher's daily tidy
  move anything.
- To try an email end to end without printing or sending anything:
  `email-print preview FILE.eml --save DIR`. A made-up .eml needs an
  `Authentication-Results: mx.google.com; ... dmarc=pass header.from=...` header,
  or it's treated as an unconfirmed sender.

## What's next

README calls the work so far phases 1 to 5 (printing, the mailbox, running in
the background on Linux, the guided setup in `guided.py`, the settings page in
`web.py` and `pages.py`). The aim now is a version others can install, on
Linux first, then Windows and macOS. Agreed with the owner (2026-12-03), roughly
in this order:

1. Done 2026-12-03: printers that don't take PWG raster get Apple raster (URF)
   or a PDF of the page images, and photos go as pages to printers without JPEG.
2. Done 2026-12-03: setup either way: a first-time setup in the browser
   alongside the terminal one, both writing the same settings; `setup STEP` for
   one step, and `settings --text`.
3. Publishing: on GitHub (the owner is open to it; ask before creating the repo
   or pushing), MIT licence, tests on GitHub Actions across Python versions
   rather than installing other Pythons here, and on PyPI for `pipx install`.
   `email-print` was free on PyPI on 2026-12-03.
4. Windows and macOS: their own service managers (Task Scheduler or a Windows
   service; launchd), behind `background.manager()`. The watcher's one-at-a-time
   lock uses `fcntl`, so Windows needs its own lock too. Setup's LibreOffice
   step only knows Linux package managers. `cmd_settings` opens the page with
   `webbrowser`, which works there already.
5. Downloads for each OS besides pipx (an executable, script or AppImage; on
   macOS perhaps a script, to avoid Gatekeeper's warning), and easy upgrading
   and complete uninstalling. A bundled download should use pi-heif (decoding
   only) rather than pillow-heif, whose wheels include the GPL x265 encoder.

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

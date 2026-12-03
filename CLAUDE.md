# email-print

Email-to-print, like HP's ePrint, for printers that don't have it. README.md has
the design, the decisions already made, and the commands.

## Working here

- Python 3.14 in `.venv`: `python -m venv .venv && .venv/bin/pip install -e '.[heic,test]'`.
- Tests: `.venv/bin/pytest`. The printing tests use CUPS's `ippeveprinter`; the
  engine tests run only when the web engine is installed.
- Lint and format before committing: `.venv/bin/ruff check src tests && .venv/bin/ruff format src tests`
  (tabs, 120 columns).
- The owner is happy for work to be committed once it's tested and passing. There's
  no remote yet: ask before adding one or pushing.
- Ask before downloading anything, giving the file, where it's from and its size.

## Private things

- The Gmail app password is in `~/.config/email-print/app-password`. Never read,
  print or copy it, and never ask for it in chat: the owner enters it only through
  `email-print setup`.
- `~/.config/email-print/config.toml` holds the owner's email addresses. Keep real
  addresses out of committed files and tests (use example.com), and out of
  anything sent to outside services.

## This computer's setup

- The printer is a Canon MAXIFY GX2020, which calls itself "Canon GX2000 series".
  It takes only 600 dpi PWG raster or URF, and JPEG.
- The web engine for formatted emails is installed in `~/.local/share/email-print/web-engine`.
- The watcher runs as the systemd user service `email-print.service`, with
  lingering on (installed 2026-12-03). `email-print service` shows how it's doing
  and its latest messages. It runs this checkout's `.venv`, so after changing the
  code, restart it: `systemctl --user restart email-print`. Don't also run
  `email-print watch` by hand: it refuses while the service holds the lock. The
  program's records are in `~/.local/state/email-print`.
- `email-print tidy` counts the old emails the watcher would move to Gmail's Trash
  (opening All Mail read-only); only `tidy --now` and the watcher's daily tidy
  move anything.
- To try an email end to end without printing or sending anything:
  `email-print preview FILE.eml --save DIR`. A made-up .eml needs an
  `Authentication-Results: mx.google.com; ... dmarc=pass header.from=...` header,
  or it's treated as an unconfirmed sender.

## What's next

README calls the work so far phases 1 to 4 (printing, the mailbox, running in
the background on Linux, the guided setup in `guided.py`). Next:

1. A settings page in the browser.
2. Windows and macOS: their own service managers (Task Scheduler or a Windows
   service; launchd), behind `background.manager()`. The watcher's one-at-a-time
   lock uses `fcntl`, so Windows needs its own lock too. Setup's LibreOffice
   step only knows Linux package managers.

Decided for the guided setup (2026-12-03): it's setup only, not an installer for
the program itself (a one-line installer can wait for Windows and macOS). It
offers to run the LibreOffice install with sudo, showing the command first. Its
checks are flash-and-beep when choosing the printer and the instructions email to
the owner; it doesn't offer a test page.

Ideas offered but not asked for yet:

- A `#whole` word that keeps the whole picture when `#photo` prints borderless
  (borderless trims about 11% of a phone photo on 4x6 paper).

`email-print watch` waits for mail with IMAP IDLE using Python 3.14's imaplib;
older Pythons fall back to checking every minute.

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

README calls the work so far phases 1 to 3 (printing, the mailbox, running in
the background on Linux). Next:

1. Guided installer: setup that also offers the optional pieces (the web engine,
   LibreOffice for Office files), checks the printer and the mailbox, and offers
   to install the background service.
2. A settings page in the browser.
3. Windows and macOS: their own service managers (Task Scheduler or a Windows
   service; launchd), behind `background.manager()`. The watcher's one-at-a-time
   lock uses `fcntl`, so Windows needs its own lock too.

Ideas offered but not asked for yet:

- A `#whole` word that keeps the whole picture when `#photo` prints borderless
  (borderless trims about 11% of a phone photo on 4x6 paper).

`email-print watch` waits for mail with IMAP IDLE using Python 3.14's imaplib;
older Pythons fall back to checking every minute.

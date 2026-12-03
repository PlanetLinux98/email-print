# email-print

Email-to-print for printers that don't have it, like HP's ePrint. A computer
that's always on watches a mailbox and prints what arrives, straight to the
printer over the network.

Status: printing (phase 1), the mailbox (phase 2), running in the background on
Linux (phase 3) and the guided setup (phase 4) work. A settings page in the
browser is next.

## How printing works

- The program talks to the printer directly with IPP, the protocol AirPrint and
  Mopria printers use, over an encrypted connection when the printer offers one.
  It doesn't use the operating system's print system, so it works the same on
  Linux, Windows and macOS, and the printer doesn't need to be installed on the
  computer.
- It finds the printer on the network by name, so it keeps working if the
  router gives the printer a new address.
- Documents are sent as 600 dpi page images (PWG raster), the same thing a phone
  sends with AirPrint, so prints look the same. Photos are sent as JPEGs and the
  printer sizes them to the page.
- Every job is followed until the printer says it's done, and printer problems
  (out of paper, jams, ink) are reported in plain language.

What it prints:

- PDFs, rendered with PDFium (the engine in Chrome)
- photos: JPEG, PNG, GIF, BMP, TIFF, WebP and iPhone HEIC
- plain text, drawn directly
- Word, Excel, PowerPoint and OpenDocument files, if LibreOffice is installed
- formatted (HTML) emails and web page attachments, once the web engine is
  installed (`email-print web-engine --install`); without it they print as text

## Subject-line options

Option words start with `#` and can go anywhere in the subject, in any case.

- `#colour` / `#color`, or `#bw` / `#grey` / `#mono`
- `#double` / `#duplex`, or `#single`
- `#draft`, `#normal`, `#high` / `#best`
- `#photo`: when photo paper is loaded, print with the photo paper setting at
  best quality, one-sided; on printers that can, photos print borderless
- `#copies2`, `#copies 2` or `#2copies`
- `#pages1-3`, `#pages1,3,5-7`, `#pages 1, 3, 5,6-7`, `#pages5-` (to the end);
  any kind of dash works, overlaps are merged, pages print in document order
- `#body`: also print the message when there are attachments or photos
- `#latest`: leave out earlier messages quoted in a reply
- `#test`: reply with what would print, without printing
- `#help`: reply with the options this printer supports, then any it doesn't
  and what happens instead

Defaults (changeable in settings): colour, double-sided, normal quality.
Every default has its own option word, so options still work if you change them.

## Design decisions

- **Mailbox:** a dedicated Gmail account, signed in with an app password.
  Supporting one provider well makes the sender check dependable (we know
  exactly how Gmail marks genuine senders) and the setup steps exact.
  Other providers can come later as an advanced option.
- **Who can print** is a setup choice, changeable later:
  1. anyone (like HP's default)
  2. approved senders print; for anyone else you get an email to answer
     "yes" (print once), "always" (print and approve) or "no"
  3. approved senders only
- **Always, in every mode:** nothing in Gmail's Spam is printed, nor bulk mail
  (newsletters, marketing); page limits per email and per day; you're copied
  when someone not on your list prints; replies only go to senders Gmail
  confirms are genuine.
- **Email bodies:** printed when there are no attachments; with attachments only
  the attachments print unless `#body` is added (HP printed the body every time).
  A short header (from, date, subject) starts the message. Forwarded emails print
  in full; quoted replies are included unless `#latest` is used.
- **Photos** print one per sheet, sized to fit inside the paper's usual
  margins. With `#photo` they print as large as the printer allows: to the edges
  of the paper on printers that can print borderless (the photo is then trimmed
  slightly to the paper's shape), otherwise inside the smallest margins the
  printer lists for that paper.
  A photo placed inside the message, as iPhones do, is treated as an attachment:
  it gets its own sheet, and when the message prints too (`#body`, or a message
  longer than a short note) a line in the message says where each photo was.
  Small pictures in a message, like logos, stay in it.
- **Formatted emails** print as they look in a mail app. The web engine is
  Google's headless Chrome (chrome-headless-shell from Chrome for Testing, about
  130 MB), an optional download kept in `~/.local/share/email-print/web-engine`.
  It never sees the email as sent: the HTML is rebuilt from a list of allowed
  tags and styles, every picture is put inside the page (pictures from the web
  are fetched only from public addresses, with size limits), and the page
  carries a policy that forbids scripts, frames and loading anything. The engine
  itself runs with no network. Without the engine, the plain-text version prints.

## What happens to each email

1. Newsletters, mailing lists, auto-replies and bounces: not printed, no reply.
2. A sender Gmail couldn't confirm (failed SPF/DKIM/DMARC): not printed, no
   reply, since the address may be forged.
3. `#help`: a reply listing the options, for this printer.
4. Who can print, as chosen in setup: anyone, approved senders only, or approved
   senders plus an email to you about anyone else, answered with yes, always or no.
5. Page limits: 50 per email and 200 a day by default, except for you.
6. It prints, and the sender gets a reply saying what printed and anything that
   didn't. You get a copy when someone not on your approved list prints.

Handled emails leave the inbox and are filed under the Gmail labels Printed,
Not printed or Waiting for approval; `#help` and `#test` emails are archived.
Emails already in the inbox when it first starts are left alone.

## Keeping the mailbox tidy

So the account's storage doesn't fill up, once a day the watcher moves emails it
has finished with to Gmail's Trash after 90 days (`keep_days` in the settings,
asked by `email-print setup`; 0 keeps everything). Gmail empties the Trash after
another 30 days, so anything moved by mistake can still be got back.

- It tidies: emails under Printed and Not printed, emails it archived without a
  label (`#help`, `#test`, answers to approval requests), and its replies in Sent
  Mail.
- It never touches: the inbox, Waiting for approval, starred emails (star one to
  keep it), or archived emails you've given a label of your own.
- `email-print tidy` shows how many emails are old enough, without moving
  anything; `--days N` checks a different number of days, and `--now` moves them
  straight away.

It finds them with Gmail's own search, so it doesn't need to remember them:
`older_than:90d -in:inbox -is:starred -label:waiting-for-approval (label:printed
OR label:not-printed OR in:sent OR has:nouserlabels)`.

Its own records stay small by themselves: it remembers the last 2,000 emails it
handled, held emails are deleted once answered or after 7 days, and its messages
go to the system journal, which limits its own size.

## Setting it up

```
email-print setup
```

One walk-through, step by step. Run it again any time to change something:
pressing Enter keeps each answer, and each step is saved as it's finished, so
stopping part way loses nothing.

1. **The printer**: finds printers on the network, shows the chosen one's state
   and ink, and offers to make it flash and beep so you know it's the right one.
   If none is found, you can look again or type its address.
2. **How emails print** when they don't say: colour or greyscale, one or both
   sides, and quality.
3. **The printer's mailbox**: its Gmail address and an app password (with where
   to make one), checked with Gmail.
4. **Who can print**, your own address, and how long to keep emails.
5. **Optional extras**: offers to download the web engine (for formatted emails)
   and to install LibreOffice (for Word, Excel and PowerPoint files) with this
   computer's package manager, which asks for the administrator password.
6. **Running in the background**: offers to install the service, or restarts it
   so it uses the new settings.

At the end it offers to email you the instructions for printing (what to send,
and the `#` words), to keep or forward to people who'll print.

## Using it now

```
email-print printers                 # list printers on the network
email-print use "Canon GX2000 series"
email-print status                   # state, problems, ink
email-print options "Report #bw #pages1-3"
email-print help-text                # the #help reply for this printer
email-print print report.pdf -s "#single #copies2"
email-print test-page                # two-sided test sheet

email-print setup                    # set everything up, step by step
email-print watch                    # watch the mailbox and print what arrives
email-print service install          # run in the background, starting with the computer
email-print service                  # is it running, and its latest messages
email-print service remove           # stop it and remove it
email-print senders                  # who can print; also: senders anyone|ask|approved
email-print approve friend@example.com
email-print tidy                     # how many old emails would go to Gmail's Trash
email-print preview message.eml      # what an email would print, and the reply
email-print preview message.eml --save out   # also keep the reply's preview.pdf
email-print web-engine --install     # download the engine for formatted emails
```

The app password is kept in `~/.config/email-print/app-password`, readable only
by your account. The program's records (which emails it handled, emails waiting
for approval) are in `~/.local/state/email-print`.

`--save FOLDER` on `print` and `test-page` writes the job to a file instead of
printing it.

## Running in the background

`email-print service install` sets up the watcher as a systemd user service,
`~/.config/systemd/user/email-print.service`, and starts it. Run it again after
moving the program, to update the service.

- It turns on "lingering" for your account, so the service starts with the
  computer and keeps running when nobody is signed in. If the system won't allow
  that without an administrator, it says so and gives the `sudo loginctl
  enable-linger` command; until then it runs while you're signed in.
- It restarts by itself 30 seconds after a problem, except when the mailbox
  isn't set up, which restarting can't fix.
- Its messages go to the system journal: `email-print service` shows the latest
  ones, and `journalctl --user -u email-print` shows them all.
- When it's stopped (by `service remove`, or when the computer shuts down), it
  finishes the email in hand first, so nothing prints twice.
- Only one watcher runs at a time. If `email-print watch` is already running in
  a window, the service waits and takes over once that one stops.
- `email-print setup` restarts the service so it uses the new settings.
- `service remove` leaves lingering on, as other programs may rely on it. To turn
  it off: `loginctl disable-linger`.

Windows and macOS will use their own service managers; for now, run
`email-print watch` there.

## Development

```
python -m venv .venv
.venv/bin/pip install -e '.[heic,test]'
.venv/bin/pytest
```

The printing tests run against CUPS's virtual printer (`ippeveprinter`) on
localhost, which keeps every job so the tests can check exactly what was sent.

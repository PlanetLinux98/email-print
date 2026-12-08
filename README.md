# email-print

Email-to-print for printers that don't have it, like HP's ePrint. A computer
that's always on watches a mailbox and prints what arrives, straight to the
printer over the network.

Status: printing (phase 1), the mailbox (phase 2), running in the background on
Linux (phase 3), the guided setup (phase 4, in the terminal or the browser) and
the settings page in the browser (phase 5) work. Windows and macOS are next.

## Installing

For now it runs on Linux; Windows and macOS are next. You need:

- a printer on the same network that takes AirPrint, Mopria or IPP Everywhere,
  as most network printers made since about 2013 do;
- a Gmail account for the printer, with 2-Step Verification turned on (setup
  says how to make the app password it signs in with);
- Python 3.11 or newer, and [pipx](https://pipx.pypa.io/) (on most Linux
  systems, the `pipx` package).

```
pipx install email-print
email-print setup
```

Setup goes through everything, in the browser or the terminal, and can set it
running in the background so it starts with the computer.

On Ubuntu 23.10 and newer, the web engine for formatted emails also needs an
AppArmor profile before its sandbox starts: setup shows it and offers to add it
(with sudo), or later, `email-print web-engine --fix`.

To upgrade (the second line restarts the background service on the new
version, if it runs in the background):

```
pipx upgrade email-print
email-print service install
```

To remove it completely:

```
email-print service remove
email-print web-engine --remove
pipx uninstall email-print
rm -r ~/.config/email-print ~/.local/state/email-print ~/.local/share/email-print
```

The second line removes the web engine, and offers to remove its AppArmor
profile if setup added one. The last line deletes the settings (and the saved
app password) and the program's records. The printer's Gmail account isn't
touched.

## How printing works

- The program talks to the printer directly with IPP, the protocol AirPrint and
  Mopria printers use, over an encrypted connection when the printer offers one.
  It doesn't use the operating system's print system, so it works the same on
  Linux, Windows and macOS, and the printer doesn't need to be installed on the
  computer.
- It finds the printer on the network by name, so it keeps working if the
  router gives the printer a new address.
- Documents are sent as page images, at 600 dpi where the printer allows, the
  same thing a phone sends with AirPrint, so prints look the same on any printer.
  The format is the first of these the printer takes:
  1. PWG raster, which IPP Everywhere and Mopria printers take;
  2. Apple raster (URF), which AirPrint printers take;
  3. PDF: for printers that take neither, a PDF of the same page images, each
     compressed whichever way is smaller (losslessly for text, as a JPEG for
     photos).
- Photos are sent as JPEGs, which the printer sizes to the page, or as a page
  image to printers that don't take JPEGs.
- `email-print status`, setup and the settings page's Printer page say which
  format a printer gets.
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
  itself runs with no network, and in Chrome's sandbox. Without the engine, the
  plain-text version prints, unless a browser on the computer lays out setup's
  test page. A browser installed as a snap, as Ubuntu's Chromium is, is passed
  by: snaps have a `/tmp` of their own, so it can't see the page or leave the
  PDF where the program looks for it.
- The sandbox is built on user namespaces, which Ubuntu 23.10 and newer let a
  program use only if an AppArmor profile allows it. Rather than turn that off
  for the whole computer, or run the engine without its sandbox, setup adds a
  profile, `/etc/apparmor.d/email-print-web-engine-USER`, that allows it for the
  engine's program alone (as Chromium's documentation describes), after showing
  it and the commands. The engine is otherwise unconfined, as without a profile.
  The cost: anything running as you could put a program where the engine goes
  and use namespaces too. A profile for an engine kept in a folder only an
  administrator can change would avoid that, but every update of the engine
  would then need the administrator password.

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

One walk-through, step by step, in the web browser or here in the terminal. On a
computer with a screen it asks which; `--browser` or `--terminal` chooses
straight away. Both save the same settings. Run it again any time to change
something: each step shows what's saved, to keep (in the terminal, by pressing
Enter) or change, and each step is saved as it's finished, so stopping part way
loses nothing.

1. **The printer**: finds printers on the network, shows the chosen one's state
   and ink, and offers to make it flash and beep so you know it's the right one.
   If none is found, you can look again or type its address.
2. **How emails print** when they don't say: colour or greyscale, one or both
   sides, and quality.
3. **The printer's mailbox**: its Gmail address and an app password (with where
   to make one), checked with Gmail.
4. **Who can print**, your own address, and how long to keep emails.
5. **Optional extras**: offers to download the web engine (for formatted emails),
   and checks it lays out a page; on Ubuntu it offers the AppArmor profile the
   engine's sandbox needs. It offers to install LibreOffice (for Word, Excel and
   PowerPoint files) with this computer's package manager. Both ask for the
   administrator password, and show the commands first.
6. **Running in the background**: offers to install the service, or restarts it
   so it uses the new settings.

At the end it offers to email you the instructions for printing (what to send,
and the `#` words), to keep or forward to people who'll print.

In the browser, setup is part of the settings page, at `/setup`, and the
settings page starts there while nothing is set up. Until the background service
runs, the terminal window shows the page; once step 6 sets the service up, the
service shows the page from then on and the window is done. The extras step
downloads the web engine from the page, and shows the commands that install
LibreOffice and add the engine's AppArmor profile, to run in a terminal since
they ask for the administrator password.

For a computer without a screen, or to change one thing:

```
email-print setup mailbox      # just that step: printer, printing, mailbox, senders,
                               # extras, background or instructions
email-print settings --text    # the settings, and the step that changes each
```

On a computer without a screen, `email-print settings` shows them as text by
itself.

## The settings page

```
email-print settings
```

Opens the settings page in your browser, at `http://127.0.0.1:8631/`. The
watcher shows it whenever it's running, so with the background service it's
always there to bookmark. If the watcher isn't running, `email-print settings`
shows the page from that window until you press Ctrl+C.

The main settings come first, on the opening page: who can print, approved
senders and page limits; how emails print when they don't say; and how long to
keep old emails. The rest is a link away:

- **Waiting for approval** (with a count when there are any): each request's
  sender, subject and attachments, answered with yes, always or no, as by email.
- **Printer**: its state and ink, a button to make it flash and beep, and
  looking for printers to switch to another.
- **Mailbox**: the printer's Gmail address and app password (checked with Gmail
  before it's saved), your own address, and a button to email you the
  instructions for printing.
- **Background**: whether the service is running, and its latest messages.

Changes apply from the next email; a new app password restarts the watcher.

Kept to this computer:

- It only answers on 127.0.0.1, so other computers can't reach it, and only when
  the browser asked for that address, which stops websites that point a name of
  their own at it.
- It needs a key, kept in `~/.config/email-print/settings-key` (readable only by
  your account). `email-print settings` opens the page with the key in the
  address; the page swaps it for a cookie and drops it from the address, so the
  plain address works in that browser afterwards.
- Changes are only accepted from the page's own forms: each form carries a
  token made from the key, and the browser has to say the request came from the
  page. Other websites can't change anything, even with the cookie.
- The page has no scripts, can't be shown inside other sites, and isn't cached.
- Port 8631 can be changed with `port` under `[web]` in the settings file.

The page works with a keyboard and screen readers, and follows the browser's text
size and light or dark mode. Mistakes are listed at the top, each linking to its
field.

## Using it now

```
email-print printers                 # list printers on the network
email-print use "Canon GX2000 series"
email-print status                   # state, problems, ink
email-print options "Report #bw #pages1-3"
email-print help-text                # the #help reply for this printer
email-print print report.pdf -s "#single #copies2"
email-print test-page                # two-sided test sheet

email-print setup                    # set everything up, step by step, in the browser or here
email-print setup senders            # just one step of it
email-print settings                 # open the settings page in your browser
email-print settings --text          # the settings as text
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
email-print web-engine               # is it installed, and does it work
email-print web-engine --fix         # on Ubuntu, add the profile its sandbox needs
```

The app password is kept in `~/.config/email-print/app-password`, readable only
by your account. The program's records (which emails it handled, emails waiting
for approval) are in `~/.local/state/email-print`.

`--save FOLDER` on `print` and `test-page` writes the job to a file instead of
printing it, in the format the printer takes (`.pwg`, `.urf` or `.pdf`, or `.jpg`
for a photo).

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
- `email-print setup` restarts the service so it uses the new settings; the
  settings page doesn't need to, except for a new app password.
- The settings page runs inside the service, so the two take turns with the
  program's records and the mailbox.
- `service remove` leaves lingering on, as other programs may rely on it. To turn
  it off: `loginctl disable-linger`.

Windows and macOS will use their own service managers; for now, run
`email-print watch` there.

## Development

```
python -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/pytest
ln -s "$PWD/.venv/bin/email-print" ~/.local/bin/   # so `email-print` works in any terminal
```

The printing tests run against CUPS's virtual printer (`ippeveprinter`) on
localhost, which keeps every job so the tests can check exactly what was sent.

On GitHub, every push runs the tests on Python 3.11 to 3.14, checks the code's
style with ruff, and builds the package and tries installing it on its own.
Publishing a release on GitHub, tagged with the version (`v0.1.0`), runs the tests
again and then publishes that version to PyPI.

## Licence

MIT: see the LICENSE file.

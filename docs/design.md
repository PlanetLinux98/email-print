# How email-print works, and why

This explains how email-print works and the decisions behind it.
To install and use it, see the [README](../README.md).

## Printing

- email-print talks to the printer directly with IPP, the protocol AirPrint and Mopria printers use.
  It uses an encrypted connection when the printer offers one.
- It doesn't use the operating system's print system, so it works the same on Linux, Windows and macOS, and the printer doesn't need to be set up on the computer.
- It finds the printer on the network by name, so it keeps working if the router gives the printer a new address.
- Documents are sent as page images, at 600 dpi where the printer allows, as a phone does with AirPrint.
  This makes prints look the same on any printer.
  The format is the first of these the printer takes:
  1. PWG raster, which IPP Everywhere and Mopria printers take
  2. Apple raster (URF), which AirPrint printers take
  3. PDF: for printers that take neither, a PDF of the same page images.
     Each page is compressed whichever way is smaller: losslessly for text, or as a JPEG for photos.
- Photos are sent as JPEGs, which the printer sizes to the page.
  Printers that don't take JPEGs get a page image instead.
- `email-print status`, setup and the settings page's Printer page say which format a printer gets.
- Every job is followed until the printer says it's done.
  Printer problems, such as no paper, jams and ink, are described in plain language.
- PDFs are drawn with PDFium, the PDF engine in Chrome.
  Office documents are converted with LibreOffice.

## The mailbox

email-print only supports Gmail, with an account just for the printer, signed in with an app password.
Supporting one provider well makes the sender check dependable, because we know exactly how Gmail marks genuine senders.
It also lets setup give exact steps.
Other providers could come later as an advanced option.

## Who can print

Who can print is a setup choice, changeable later:

1. Anyone, as with HP ePrint's default
2. Approved senders print.
   For anyone else, the owner gets an email to answer `yes` (print once), `always` (print and approve) or `no`.
3. Approved senders only

In every mode:

- Nothing in Gmail's Spam folder is printed, nor bulk mail such as newsletters and marketing.
- There are page limits for each email and for each day.
- The owner gets a copy of the reply when someone not on the approved list prints.
- Replies only go to senders Gmail confirms are genuine, so email-print can't be used to send email to forged addresses.

## What happens to each email

The checks, in order:

1. Newsletters, mailing lists, automatic replies and bounces: not printed, no reply.
2. A sender Gmail couldn't confirm (failed SPF, DKIM or DMARC): not printed, no reply, since the address may be forged.
3. The owner answering an approval request: act on the answer.
4. `#help`: reply with the options, for this printer.
5. Who can print, as chosen in setup.
6. Page limits: 50 pages for each email and 200 a day by default.
   They don't apply to the owner, or to an email the owner approved.
7. Print, and reply with what printed and anything that didn't.

Handled emails leave the inbox and are filed under the Gmail labels Printed, Not printed or Waiting for approval.
`#help` and `#test` emails, and answers to approval requests, are archived without a label.
Emails already in the inbox when email-print first starts are left alone.

## The message and its photos

- With no attachments, the message prints.
  With attachments, only the attachments print, unless `#body` is added.
  (HP ePrint printed the message every time.)
- A short header (from, date and subject) starts the printed message.
- Forwarded emails print in full.
  Quoted replies are included unless `#latest` is used.
- PDF pages (and documents turned into PDFs) print at actual size, centred on the paper, as phones and computers print them, so a document's own margins stay as they were made.
  A page is shrunk to fit inside the paper's usual margins only when something on it lies in the edge the printer can't reach, or when it's much bigger than the paper.
  (They used to shrink every time, which added about 5 mm to every margin: noticed 2026-12-10, comparing a print from an iPhone.)
- Photos print one to a sheet, sized to fit inside the paper's usual margins.
  With `#photo`, they print as large as the printer allows: to the edges of the paper on printers that can print borderless, with the photo trimmed slightly to the paper's shape, or otherwise inside the smallest margins the printer lists for that paper.
- A photo placed inside the message, as iPhones do, is treated as an attachment and gets its own sheet.
  When the message prints too, a line in it says where each photo was.
  Small pictures in a message, such as logos, stay in it.

## Formatted emails and the web engine

Formatted (HTML) emails print as they look in a mail app.
The web engine is Google's headless Chrome (chrome-headless-shell from Chrome for Testing, about 130 MB).
It's an optional download, kept in `~/.local/share/email-print/web-engine`.

The engine never sees the email as it was sent:

- The HTML is rebuilt from a list of allowed tags and styles.
- Every picture is put inside the page.
  Pictures from the web are fetched only from public addresses, with size limits.
- The page carries a policy that forbids scripts, frames and loading anything.
- The engine runs with no network access, and in Chrome's sandbox.

Without the engine, the plain-text version of the email prints, unless a browser on the computer passes setup's test.
A browser installed as a snap, as Chromium is on Ubuntu, is passed by.
Snaps have a `/tmp` of their own, so the browser can't see the page or leave the PDF where email-print looks for it.

### The sandbox on Ubuntu

Chrome's sandbox is built on user namespaces.
Ubuntu 23.10 and newer let a program use them only if an AppArmor profile allows it (`kernel.apparmor_restrict_unprivileged_userns = 1`).
Ubuntu's own profiles cover the browsers it knows, so the engine stops at once ("No usable sandbox!").

email-print adds a profile, `/etc/apparmor.d/email-print-web-engine-USER`, that allows user namespaces for the engine's program alone, as Chromium's documentation describes.
Setup shows the profile and the commands before running them with sudo.
Otherwise the engine is unconfined, as it is without a profile.

The cost: anything running as you could put a program where the engine goes and use namespaces too.
A profile for an engine kept in a folder only an administrator can change would avoid that, but every update of the engine would then need the administrator password.

Not chosen:

- Turning Ubuntu's restriction off, which affects the whole computer
- Running the engine without its sandbox (`--no-sandbox`)
- Chrome's older setuid sandbox, which isn't in the headless download and is being retired

## Keeping the mailbox tidy

email-print finds old emails with Gmail's own search, so it doesn't need to remember them:

```
older_than:90d -in:inbox -is:starred -label:waiting-for-approval (label:printed OR label:not-printed OR in:sent OR has:nouserlabels)
```

`has:nouserlabels` finds the emails it archived without a label.

Its own records stay small by themselves:

- It remembers the last 2,000 emails it handled.
- Held emails are deleted once answered, or after 7 days.
- Its messages go to the system journal, which limits its own size.

## The settings page

The settings page runs inside the watcher's process, taking turns with it, so only one process writes the records and uses the mailbox.
It's kept to this computer:

- It only answers on 127.0.0.1, so other computers can't reach it.
  It also checks the browser asked for that address, which stops websites that point a name of their own at it.
- It needs a key, kept in `~/.config/email-print/settings-key`, readable only by your account.
  `email-print settings` opens the page with the key in the address.
  The page swaps it for a cookie and drops it from the address, so the plain address works in that browser afterwards.
- Changes are only accepted from the page's own forms.
  Each form carries a token made from the key, and the browser has to say the request came from the page.
  Other websites can't change anything, even with the cookie.
- The page has no scripts, can't be shown inside other sites, and isn't cached.

Mistakes in a form are listed at the top, each linking to its field.

### Setup in the browser

Browser setup is part of the settings page, at `/setup`, and the settings page starts there while nothing is set up.
Until the background service runs, the terminal window shows the page.
Once the background step sets the service up, the service shows the page from then on.
The page never runs sudo: it shows the commands that install LibreOffice and add the engine's AppArmor profile, to run in a terminal.

## Running in the background

`email-print service install` sets up the watcher as a systemd user service, `~/.config/systemd/user/email-print.service`, and starts it.
Run it again after moving the program, to update the service.

- It turns on lingering for your account, so the service starts with the computer and keeps running when nobody is signed in.
  If the system won't allow that without an administrator, it says so and gives the `sudo loginctl enable-linger` command.
  Until then, the service runs while you're signed in.
- It restarts by itself 30 seconds after a problem, except when the mailbox isn't set up, which restarting can't fix.
- When it's stopped, by `service remove` or when the computer shuts down, it finishes the email in hand first, so nothing prints twice.
- Only one watcher runs at a time.
  If `email-print watch` is already running in a window, the service waits and takes over once that one stops.
- `email-print setup` restarts the service so it uses the new settings.
  The settings page doesn't need to, except for a new app password.
- `service remove` leaves lingering on, as other programs may rely on it.
  To turn it off: `loginctl disable-linger`.

Windows and macOS will use their own service managers.
Until then, run `email-print watch` there.

The watcher waits for new mail with IMAP IDLE, using Python 3.14's imaplib.
On older Pythons, it checks every minute instead.

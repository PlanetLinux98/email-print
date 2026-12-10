# What's new in email-print

## 0.1.1

Documents now print at their actual size, and a few bugs are fixed.

To upgrade, run `pipx upgrade email-print`.
If email-print runs in the background, then run `email-print service install`, so the service runs the new version.

### Changes

- The installing steps in the user guide now show how to install pipx on each system, and what to do on Ubuntu 22.04, whose Python is too old.
- When you make the printer flash its lights and beep, it now does it three times, a second apart.
  One short beep was easy to miss, and you couldn't always tell which printer it came from.
- PDFs, documents and formatted emails now print at their actual size, as they do from a phone or computer.
  Before, every page was shrunk slightly to fit inside the printer's margins, so the margins came out larger than the document's own.
  A page is still shrunk when something on it would otherwise be cut off at the edge of the paper.

### Bug fixes

- Several copies of a one-page document now print one-sided.
  Before, each sheet went back through the printer to print a blank back.
- When the printer doesn't finish a job, such as when it's cancelled on the printer, the program's messages now say so.
  Before, they said "Printed 0 items".

## 0.1.0

The first release.
email-print watches a Gmail inbox and prints what people send to it, on any network printer that supports AirPrint, Mopria or IPP Everywhere.
It runs on Linux.
Windows and macOS support is planned.

To install it, run `pipx install email-print`, then `email-print setup`.

### New features

- Prints PDFs, photos (including iPhone HEIC photos), plain text, and formatted emails as they look in a mail app.
- Prints Word, Excel, PowerPoint and OpenDocument files when LibreOffice is installed.
- Words in the subject line change how an email prints, such as `#bw`, `#single`, `#copies2` and `#pages1-3`.
  Send an email with `#help` in the subject for the full list.
- You choose who can print: anyone, only senders you approve, or approved senders plus a yes-or-no email to you about anyone else.
- Spam, newsletters, and emails from senders who may be forged don't print.
- Each sender gets a reply saying what printed, or why something didn't.
- Page limits for each email and for each day.
- Works with printers that take PWG raster, Apple raster (URF) or PDF, so prints look the same on any printer.
- A guided setup, in your web browser or the terminal.
- A settings page in your web browser, which works with a keyboard and screen readers.
- Runs in the background as a systemd user service, and starts with the computer.
- Moves emails it has finished with to Gmail's Trash after 90 days, so the account doesn't fill up.
- On Ubuntu 23.10 and newer, setup offers the AppArmor profile the web engine needs to print formatted emails.

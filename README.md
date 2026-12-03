# email-print

Email-to-print for printers that don't have it, like HP's ePrint. A computer
that's always on watches a mailbox and prints what arrives, straight to the
printer over the network.

Status: the printing part works (phase 1). The email part is next.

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
- web pages, if a Chromium-family browser with a headless mode is available
  (Chrome, Chromium, Edge; not Brave Origin)

## Subject-line options

Option words start with `#` and can go anywhere in the subject, in any case.

- `#colour` / `#color`, or `#bw` / `#grey` / `#mono`
- `#double` / `#duplex`, or `#single`
- `#draft`, `#normal`, `#high` / `#best`
- `#photo`: photo paper, best quality, one-sided
- `#copies2`, `#copies 2` or `#2copies`
- `#pages1-3`, `#pages1,3,5-7`, `#pages 1, 3, 5,6-7`, `#pages5-` (to the end);
  any kind of dash works, overlaps are merged, pages print in document order
- `#body`: also print the message when there are attachments
- `#latest`: leave out earlier messages quoted in a reply
- `#test`: reply with what would print, without printing
- `#help`: reply with the list of options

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
- **Photos** print one per sheet, sized to fit.

## Using it now

```
email-print printers                 # list printers on the network
email-print use "Canon GX2000 series"
email-print status                   # state, problems, ink
email-print options "Report #bw #pages1-3"
email-print print report.pdf -s "#single #copies2"
email-print test-page                # two-sided test sheet
```

`--save FOLDER` on `print` and `test-page` writes the job to a file instead of
printing it.

## Development

```
python -m venv .venv
.venv/bin/pip install -e '.[heic,test]'
.venv/bin/pytest
```

The printing tests run against CUPS's virtual printer (`ippeveprinter`) on
localhost, which keeps every job so the tests can check exactly what was sent.

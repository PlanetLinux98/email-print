# email-print

Print by email on a printer that can't do it itself.

email-print watches a Gmail inbox and prints what people send to it, like HP ePrint.
It runs on a computer that's always on, and sends each job straight to the printer over your network.

It runs on Linux. Windows and macOS support is planned.

## Features

- Prints PDFs, photos (including iPhone HEIC photos), plain text, and formatted emails as they look in a mail app
- Prints Word, Excel, PowerPoint and OpenDocument files when LibreOffice is installed
- Words in the subject line change how an email prints, such as `#bw`, `#single` and `#pages1-3`
- You choose who can print: anyone, only senders you approve, or approved senders plus a yes-or-no email to you about anyone else
- Doesn't print spam, newsletters, or emails from senders who may be forged
- Replies to each sender with what printed, or why something didn't
- Page limits for each email and for each day
- Moves old emails to Gmail's Trash, so the account doesn't fill up
- A guided setup, in your web browser or the terminal
- A settings page in your web browser, which works with a keyboard and screen readers
- Runs in the background and starts with the computer
- Talks to the printer directly: the printer doesn't need to be set up on the computer, and email-print finds it again if its network address changes

## Requirements

- Linux
- A network printer that supports AirPrint, Mopria or IPP Everywhere.
  Most network printers made since about 2013 do.
- A Gmail account just for the printer, with 2-Step Verification turned on.
  email-print signs in with an app password, and setup explains how to create one.
- Python 3.11 or newer, and [pipx](https://pipx.pypa.io/).
  [Installing](https://github.com/PlanetLinux98/email-print#installing) shows how to get pipx.

Optional:

- The web engine, to print formatted emails as they look.
  Setup offers to download it (about 130 MB).
- LibreOffice, to print Word, Excel and PowerPoint files.
  Setup offers to install it.

## Installing

You install email-print with pipx, a tool that installs each Python program in a place of its own.

1. If you don't have pipx yet, install it with the command for your system, from the table below.
2. Run `pipx ensurepath`.
   This lets your terminal find the programs pipx installs.
3. Close the terminal, and open a new one.
4. Run `pipx install email-print`.
5. Run `email-print setup`.
   Setup takes you through the rest.

| System | Command to install pipx |
|---|---|
| Ubuntu, Debian, Raspberry Pi OS | `sudo apt install pipx` |
| Fedora | `sudo dnf install pipx` |
| Arch | `sudo pacman -S python-pipx` |

Note: If your terminal says `email-print: command not found`, sign out of the computer and back in, then try again.

Note: email-print needs Python 3.11 or newer.
To see which one you have, run `python3 --version`.
Ubuntu 22.04 comes with Python 3.10, so install Python 3.11 alongside it, and tell pipx to use it, in place of step 4:

| Step | Command |
|---|---|
| Install Python 3.11 | `sudo apt install python3.11 python3.11-venv` |
| Install email-print with it | `pipx install --python python3.11 email-print` |

## Setting up

Run `email-print setup`.
On a computer with a screen, it asks whether to set up in your web browser or in the terminal.
To choose straight away, add `--browser` or `--terminal`.

Setup has these steps:

1. **Printer**: finds printers on your network.
   It can make the printer you choose flash and beep, so you know it's the right one.
   If your printer isn't found, you can search again or type its address.
2. **Printing**: colour or greyscale, one or both sides, and quality, for emails that don't say.
3. **Mailbox**: the printer's Gmail address and app password.
   Setup explains how to create the app password, and checks it with Gmail.
4. **Senders**: who can print, your own email address, and how long to keep old emails.
5. **Extras**: the web engine for formatted emails, and LibreOffice for office documents.
   Both are optional.
   Setup shows any command that needs your administrator password before running it.
6. **Background**: runs email-print in the background, so it starts with the computer.

At the end, setup offers to email you the instructions for printing.
Forward them to anyone who'll print.

Each step is saved when you finish it, so you can stop at any time.
Run setup again to change anything.
In the terminal, press Enter to keep the answer shown in brackets.

To go through one step on its own, add its name: `printer`, `printing`, `mailbox`, `senders`, `extras`, `background` or `instructions`.
For example:

```
email-print setup mailbox
```

Note: in the browser, setup can download the web engine itself, but it shows the commands that need your administrator password, for you to run in a terminal.

## Printing by email

Send an email to the printer's Gmail address.

- Attachments print.
  The message itself prints only when there are no attachments.
  To print it as well, add `#body` to the subject.
- Documents print at their actual size, as they do from a phone or computer.
  A page is shrunk only when something on it would otherwise be cut off at the edge of the paper.
- Photos print one to a sheet, inside the paper's usual margins.
  A photo placed inside the message, as iPhones do, prints as an attachment.
- Forwarded emails print in full.
  Earlier messages quoted in a reply print too, unless you add `#latest`.
- The sender gets a reply saying what printed, or why something didn't.

email-print prints:

- PDFs
- Photos: JPEG, PNG, GIF, BMP, TIFF, WebP and HEIC
- Plain text
- Word, Excel, PowerPoint and OpenDocument files, when LibreOffice is installed
- Formatted emails and web pages, when the web engine is installed.
  Without it, they print as plain text.

### Subject-line words

Add these words anywhere in the subject to change how an email prints.
Upper and lower case both work.

| Word | What it does |
| --- | --- |
| `#colour` or `#color` | Print in colour |
| `#bw`, `#grey` or `#mono` | Print in greyscale |
| `#double` or `#duplex` | Print on both sides of the paper |
| `#single` | Print on one side |
| `#draft` | Print faster, using less ink |
| `#normal` | Print at normal quality |
| `#high` or `#best` | Print at best quality |
| `#photo` | For photo paper: best quality, one side, and the printer's photo paper setting. Photos print as large as the printer allows, to the edges of the paper on printers that can. |
| `#copies2` | Print 2 copies. `#copies 2` and `#2copies` work too. |
| `#pages1-3` | Print only pages 1 to 3. Also `#pages1,3,5-7` for any mix, and `#pages5-` for page 5 to the end. |
| `#body` | Also print the message when there are attachments |
| `#latest` | Leave out earlier messages quoted in a reply |
| `#test` | Don't print. Reply with what would print. |
| `#help` | Reply with the words this printer supports |

With no words added, emails print in colour, on both sides, at normal quality.
You can change these defaults in setup or on the settings page.

## Who can print

Choose who can print in setup or on the settings page:

- **Anyone**
- **Ask me**: senders you've approved print.
  For anyone else, you get an email asking whether to print.
  Reply `yes` to print once, `always` to print and approve the sender, or `no`.
  You can also answer on the settings page.
  A request you don't answer within 7 days is deleted.
- **Approved senders only**

Whatever you choose:

- Emails in Gmail's Spam folder don't print.
- Newsletters, mailing lists, automatic replies and bounced emails don't print, and get no reply.
- Emails from senders Gmail can't confirm are genuine don't print, and get no reply, because the address may be forged.
- Each email can print up to 50 pages, and everyone together can print up to 200 pages a day.
  You can change both limits.
  They don't apply to you.
- When someone you haven't approved prints, you get a copy of the reply.

### Where emails go in Gmail

When email-print has handled an email, it moves it out of the inbox and labels it in Gmail: Printed, Not printed, or Waiting for approval.
`#help` and `#test` emails are archived.

Emails already in the inbox when email-print first starts are left alone.

## Keeping the mailbox tidy

Once a day, email-print moves emails it has finished with to Gmail's Trash when they're 90 days old, so the account doesn't fill up.
Gmail deletes them from the Trash 30 days later, so you can still get one back until then.

It moves:

- Emails labelled Printed or Not printed
- `#help` and `#test` emails, and answers to approval requests
- Its own replies, in Sent Mail

It never moves:

- Anything in the inbox, or labelled Waiting for approval
- Starred emails: star an email to keep it
- Emails you've given a label of your own

To keep emails for longer, change the number of days in `email-print setup senders` or on the settings page.
Set it to 0 to keep everything.

To see how many emails are old enough to go, run `email-print tidy`.
It doesn't move anything.
To move them now, run `email-print tidy --now`.

## The settings page

Run `email-print settings` to open the settings page in your web browser.

While email-print runs in the background, the page is always at `http://127.0.0.1:8631/`, so you can bookmark it.
Otherwise, the page stays open until you press Ctrl+C in the terminal.

The opening page has the main settings: who can print, approved senders, page limits, how emails print, and how long to keep old emails.
The other pages are:

- **Waiting for approval**: emails from senders you haven't approved, to answer yes, always or no
- **Printer**: the printer's state and ink, a button to make it flash and beep, and a search for other printers
- **Mailbox**: the printer's Gmail address and app password, your own address, and a button to email you the instructions for printing
- **Background**: whether email-print is running, and its latest messages

Changes apply from the next email.

The page works with a keyboard and screen readers, and follows your browser's text size and light or dark mode.

Only this computer can open the page, and only with its key.
`email-print settings` opens the page with the key, and your browser remembers it after that.
Other websites can't change your settings.

On a computer without a screen, `email-print settings` shows the settings as text.
To see them as text anywhere, run `email-print settings --text`.

## Running in the background

Setup's last step runs email-print in the background as a systemd user service.
It starts with the computer, keeps running when nobody is signed in, and restarts by itself after a problem.

| Command | What it does |
| --- | --- |
| `email-print service` | Shows whether it's running, and its latest messages |
| `email-print service install` | Sets it up and starts it, or restarts it |
| `email-print service remove` | Stops it and removes it |
| `journalctl --user -u email-print` | Shows all its messages |

Note: to run when nobody is signed in, the service needs "lingering" turned on for your account.
Setup turns it on.
If your system only lets an administrator do that, setup shows the command to run: `sudo loginctl enable-linger`.

To watch the mailbox in a terminal window instead, run `email-print watch`.
Only one copy of email-print watches the mailbox at a time.

## Formatted emails

To print formatted emails as they look in a mail app, email-print needs a web engine.
It uses Google's headless Chrome, a separate download of about 130 MB.
It isn't a browser, and it doesn't change any browser on the computer.

Setup offers to download it.
To download or update it later, run `email-print web-engine --install`.
To check it works, run `email-print web-engine`.

The engine only sees a cleaned-up copy of each email, has no network access, and runs in Chrome's sandbox.

If Chrome, Chromium or Microsoft Edge is already installed, setup checks whether it can print formatted emails, and uses it if it can.
A browser installed as a snap, as Chromium is on Ubuntu, can't be used.

### Ubuntu 23.10 and newer

These versions of Ubuntu stop the web engine's sandbox from starting, so formatted emails print as plain text.
To fix this, email-print adds an AppArmor profile that lets the engine start its sandbox.
The profile applies to the engine alone.

Setup shows the profile and offers to add it, which needs your administrator password.
To add it later, run `email-print web-engine --fix`.

## Commands

For each command's options, add `--help`, as in `email-print print --help`.

### Setting up

| Command | What it does |
| --- | --- |
| `email-print setup` | Sets everything up, step by step |
| `email-print setup STEP` | Goes through one step of setup |
| `email-print settings` | Opens the settings page |
| `email-print settings --text` | Shows the settings as text |
| `email-print senders` | Shows who can print. Add `anyone`, `ask` or `approved` to change it. |
| `email-print approve ADDRESS` | Lets an address print |

### The printer

| Command | What it does |
| --- | --- |
| `email-print printers` | Lists printers on the network |
| `email-print use "NAME"` | Chooses the printer to print to |
| `email-print status` | Shows the printer's state, problems and ink |
| `email-print identify` | Makes the printer flash and beep |
| `email-print print FILE` | Prints a file. Add `-s "#bw #single"` for subject-line words. |
| `email-print test-page` | Prints a two-sided test page |

### Watching the mailbox

| Command | What it does |
| --- | --- |
| `email-print watch` | Watches the mailbox in this window |
| `email-print service install` | Runs in the background, starting with the computer |
| `email-print service` | Shows whether it's running, and its latest messages |
| `email-print service remove` | Stops it and removes it |
| `email-print tidy` | Shows how many old emails would go to Gmail's Trash |

### Checking

| Command | What it does |
| --- | --- |
| `email-print options "SUBJECT"` | Shows what the words in a subject line would do |
| `email-print help-text` | Shows the `#help` reply for your printer |
| `email-print preview FILE.eml` | Shows what a saved email would print, and the reply it would get, without printing or sending anything |

### The web engine

| Command | What it does |
| --- | --- |
| `email-print web-engine` | Shows whether it's installed, and whether it works |
| `email-print web-engine --install` | Downloads it, or updates it |
| `email-print web-engine --fix` | On Ubuntu, adds the AppArmor profile it needs |
| `email-print web-engine --remove` | Removes it, and offers to remove its AppArmor profile |

## Troubleshooting

**An email didn't print.**
Check the reply sent to the sender: it says why.
No reply means Gmail couldn't confirm the sender, or the email looked like a newsletter or automatic message.
The email is labelled Not printed in Gmail, and `email-print service` shows the latest messages.

**Formatted emails print as plain text.**
Run `email-print web-engine`.
It says whether the web engine is installed and works, and what to do if it doesn't.

**The terminal says `email-print: command not found`.**
Run `pipx ensurepath`, then sign out of the computer and back in.
pipx puts its programs in a folder your terminal may not look in until then.

**email-print can't find the printer.**
Check the printer is on and connected to the same network as the computer.
Then run `email-print setup printer`, and search again or type the printer's address.

## Upgrading

1. Run `pipx upgrade email-print`.
2. If email-print runs in the background, run `email-print service install`.
   This restarts the service, so it runs the new version.

## Uninstalling

```
email-print service remove
email-print web-engine --remove
pipx uninstall email-print
rm -r ~/.config/email-print ~/.local/state/email-print ~/.local/share/email-print
```

These commands:

1. Stop the background service and remove it.
2. Remove the web engine, and offer to remove its AppArmor profile.
3. Uninstall email-print.
4. Delete your settings, the saved app password, and email-print's records.

The printer's Gmail account isn't changed.

## Where things are kept

- Settings: `~/.config/email-print/config.toml`
- The app password and the settings page's key: in the same folder, readable only by your account
- Records of the emails it has handled, and emails waiting for approval: `~/.local/state/email-print`
- The web engine: `~/.local/share/email-print/web-engine`

To use a different port for the settings page, set `port` under `[web]` in the settings file.

## More information

- [What's new](https://github.com/PlanetLinux98/email-print/blob/main/CHANGELOG.md)
- [How it works, and why](https://github.com/PlanetLinux98/email-print/blob/main/docs/design.md)
- [Contributing](https://github.com/PlanetLinux98/email-print/blob/main/CONTRIBUTING.md)
- [Report a problem](https://github.com/PlanetLinux98/email-print/issues)

## Licence

MIT. See [LICENSE](https://github.com/PlanetLinux98/email-print/blob/main/LICENSE).

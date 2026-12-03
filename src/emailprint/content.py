"""What to print from an email: its text and its attachments.

- The message text is the plain-text version when there is one (almost every
  email has it); otherwise the HTML version, turned into text.
- Attachments include photos placed inside the message, as iPhones do, but not
  small pictures such as signature logos, nor digital signatures, calendar
  invitations and contact cards.
- An email attached to an email (a forward "as attachment") becomes a text
  document of its own, followed by its own attachments.
"""

from __future__ import annotations

import io
import mimetypes
import re
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import unquote

# Left out without comment.
_IGNORED_TYPES = {
	"application/pkcs7-signature",
	"application/x-pkcs7-signature",
	"application/pgp-signature",
	"application/pgp-keys",
	"application/pgp-encrypted",
	"text/calendar",
	"application/ics",
	"text/vcard",
	"text/x-vcard",
	"text/directory",
	"message/delivery-status",
	"message/disposition-notification",
	"text/rfc822-headers",
}
_IGNORED_EXTENSIONS = (".p7s", ".asc", ".sig", ".ics", ".vcf")

# Pictures placed in a message that are smaller than this on both sides are
# decoration (logos, icons, tracking pixels), not photos.
_DECORATION_PX = 400


@dataclass
class Attachment:
	filename: str  # safe to use as a file name
	content_type: str
	data: bytes
	label: str = ""  # how it's named in replies

	def __post_init__(self) -> None:
		self.label = self.label or self.filename


@dataclass
class Contents:
	text: str  # the message as plain text, "" if none
	html: str = ""  # the formatted version, if the email has one
	attachments: list[Attachment] = field(default_factory=list)
	inline: dict[str, tuple[str, bytes]] = field(default_factory=dict)  # pictures the HTML shows, by Content-ID
	photos: list[Attachment] = field(default_factory=list)  # photo-sized pictures placed in the message
	skipped: list[str] = field(default_factory=list)  # left out quietly, for the log
	from_html: bool = False


# A message with no more text than this, and photos in it, is a photo email:
# the photos print like attachments ("Here's the picture. Sent from my iPhone").
PHOTO_EMAIL_TEXT = 300


def extract(msg: EmailMessage) -> Contents:
	plain: list[str] = []
	html: list[str] = []
	pictures: list[tuple[str, Attachment, str | None]] = []  # (Content-ID, picture, disposition)
	out = Contents("")
	_walk(msg, plain, html, out, pictures, plain_ok=True, html_ok=True)
	text = "\n\n".join(t.strip("\n") for t in plain if t.strip())
	out.html = "\n".join(html)
	if not text.strip() and html:
		text = "\n\n".join(html_to_text(h) for h in html).strip()
		out.from_html = bool(text)
	out.text = text.strip("\n")

	shown = {unquote(c).strip("<> ") for c in re.findall(r"""cid:([^"'\s)>]+)""", out.html, re.IGNORECASE)}
	for cid, picture, disposition in pictures:
		if cid in shown:
			out.inline[cid] = (picture.content_type, picture.data)
			if not _is_decoration(picture.data):
				out.photos.append(picture)
		elif disposition != "attachment" and _is_decoration(picture.data):
			out.skipped.append(f"{picture.label} (small picture in the message)")
		else:
			out.attachments.append(picture)
	return out


def is_photo_email(contents: Contents) -> bool:
	return bool(contents.photos) and not contents.attachments and len(contents.text.strip()) <= PHOTO_EMAIL_TEXT


def _has_text(part: EmailMessage, ctype: str) -> bool:
	if part.is_multipart():
		return any(_has_text(p, ctype) for p in part.iter_parts())
	return part.get_content_type() == ctype and part.get_content_disposition() != "attachment"


def _walk(
	part: EmailMessage,
	plain: list[str],
	html: list[str],
	out: Contents,
	pictures: list[tuple[str, Attachment, str | None]],
	plain_ok: bool,
	html_ok: bool,
) -> None:
	ctype = part.get_content_type()
	if ctype == "message/rfc822":
		inner = part.get_payload(0) if part.is_multipart() else None
		if isinstance(inner, EmailMessage):
			_add_forwarded(inner, out)
		return
	if part.is_multipart():
		subs = list(part.iter_parts())
		if ctype == "multipart/alternative" and subs:
			# Different versions of the same message: take the plain text from one
			# and the formatted text from another, but pictures from all of them.
			best_plain = next((s for s in subs if _has_text(s, "text/plain")), subs[-1])
			best_html = next((s for s in reversed(subs) if _has_text(s, "text/html")), subs[-1])
			for s in subs:
				_walk(s, plain, html, out, pictures, plain_ok and s is best_plain, html_ok and s is best_html)
		else:
			for s in subs:
				_walk(s, plain, html, out, pictures, plain_ok, html_ok)
		return

	disposition = part.get_content_disposition()
	filename = part.get_filename()
	if ctype in ("text/plain", "text/html") and disposition != "attachment" and not filename:
		if plain_ok if ctype == "text/plain" else html_ok:
			try:
				(plain if ctype == "text/plain" else html).append(part.get_content())
			except (LookupError, UnicodeError):
				payload = part.get_payload(decode=True) or b""
				(plain if ctype == "text/plain" else html).append(payload.decode("utf-8", "replace"))
		return
	name = filename or ctype
	if ctype in _IGNORED_TYPES or (filename or "").lower().endswith(_IGNORED_EXTENSIONS):
		out.skipped.append(name)
		return
	data = part.get_payload(decode=True) or b""
	if not data:
		return
	attachment = Attachment(safe_filename(filename, ctype, len(out.attachments) + len(pictures) + 1), ctype, data)
	cid = str(part.get("Content-ID", "")).strip().strip("<>")
	if ctype.startswith("image/") and cid:
		pictures.append((cid, attachment, disposition))  # sorted out once the HTML is known
		return
	if ctype.startswith("image/") and disposition != "attachment" and _is_decoration(data):
		out.skipped.append(f"{name} (small picture in the message)")
		return
	out.attachments.append(attachment)


def _add_forwarded(inner: EmailMessage, out: Contents) -> None:
	contents = extract(inner)
	subject = str(inner.get("Subject", "")).strip()
	label = f"forwarded email “{subject}”" if subject else "forwarded email"
	document = header_block(inner) + contents.text
	n = len(out.attachments) + 1
	out.attachments.append(Attachment(f"{n:02d}-forwarded-email.txt", "text/plain", document.encode("utf-8"), label))
	out.attachments.extend(contents.attachments)
	out.skipped.extend(contents.skipped)


def _is_decoration(data: bytes) -> bool:
	from PIL import Image

	try:
		with Image.open(io.BytesIO(data)) as im:
			w, h = im.size
	except Exception:  # noqa: BLE001 - not a picture Pillow knows; treat it as a real attachment
		return False
	return w < _DECORATION_PX and h < _DECORATION_PX


_EXTENSIONS = {"image/jpeg": ".jpg", "text/plain": ".txt", "image/heic": ".heic", "image/heif": ".heif"}


def safe_filename(filename: str | None, content_type: str, number: int) -> str:
	name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
	name = re.sub(r"[\x00-\x1f<>:\"|?*]", "_", name).strip(" .")
	ext = _EXTENSIONS.get(content_type) or mimetypes.guess_extension(content_type) or ""
	if not name:
		return f"attachment-{number}{ext}"
	if "." not in name and ext:
		name += ext
	return name[:150]


def header_fields(msg: EmailMessage, subject: str | None = None) -> list[tuple[str, str]]:
	"""What starts a printed email: who it's from, when, and the subject."""
	fields = []
	sender = str(msg.get("From", "")).strip()
	if sender:
		fields.append(("From", sender))
	date = _format_date(str(msg.get("Date", "")))
	if date:
		fields.append(("Date", date))
	subject = str(msg.get("Subject", "")).strip() if subject is None else subject
	fields.append(("Subject", subject or "(no subject)"))
	return fields


def header_block(msg: EmailMessage, subject: str | None = None) -> str:
	return "\n".join(f"{k}: {v}" for k, v in header_fields(msg, subject)) + "\n\n"


def _format_date(value: str) -> str:
	if not value:
		return ""
	try:
		dt = parsedate_to_datetime(value)
	except (TypeError, ValueError):
		return value
	if dt.tzinfo is not None:
		dt = dt.astimezone()
	hour = dt.hour % 12 or 12
	return f"{dt:%A} {dt.day} {dt:%B %Y}, {hour}:{dt:%M} {'am' if dt.hour < 12 else 'pm'}"


# Leaving out quoted replies (#latest) -------------------------------------

_REPLY_MARKERS = [
	re.compile(r"^On\b[^\n]{0,300}(?:\n[^\n]{0,300})?\bwrote:[ \t]*$", re.MULTILINE),  # Gmail, Apple Mail, Thunderbird
	re.compile(r"^-{2,}\s*Original Message\s*-{2,}[ \t]*$", re.MULTILINE | re.IGNORECASE),  # Outlook
	re.compile(r"^_{10,}[ \t]*\n(?:From|De|Von): ", re.MULTILINE),  # Outlook on the web
	re.compile(r"^From: [^\n]+\n(?:Sent|Date): [^\n]+\n(?:To|Subject): ", re.MULTILINE),  # Outlook desktop
]
_FORWARD_MARKERS = [
	re.compile(r"^-{3,}\s*Forwarded message\s*-{3,}", re.MULTILINE | re.IGNORECASE),  # Gmail
	re.compile(r"^Begin forwarded message:", re.MULTILINE),  # Apple Mail
	re.compile(r"^-{3,}\s*Forwarded Message\s*-{3,}", re.MULTILINE | re.IGNORECASE),  # Thunderbird
]


def trim_quoted(text: str, subject: str = "") -> str:
	"""Leave out earlier messages quoted in a reply, but keep forwarded messages."""
	forward = min((m.start() for p in _FORWARD_MARKERS if (m := p.search(text))), default=None)
	if forward is None and re.match(r"\s*(fwd?|fw)\s*:", subject, re.IGNORECASE):
		# Outlook writes forwards with the same header block as replies.
		forward = min((m.start() for p in _REPLY_MARKERS[1:] if (m := p.search(text))), default=None)
	reply = min((m.start() for p in _REPLY_MARKERS if (m := p.search(text))), default=None)
	if reply is not None and (forward is None or reply < forward):
		kept, rest = text[:reply], ""
	elif forward is not None:
		kept, rest = text[:forward], text[forward:]
	else:
		kept, rest = text, ""
	kept = "\n".join(line for line in kept.split("\n") if not line.lstrip().startswith(">"))
	return (kept.rstrip() + ("\n\n" + rest if rest else "")).strip("\n")


# HTML to text ---------------------------------------------------------------

_BLOCK = {
	"p",
	"div",
	"section",
	"article",
	"header",
	"footer",
	"table",
	"tr",
	"ul",
	"ol",
	"blockquote",
	"h1",
	"h2",
	"h3",
	"h4",
	"h5",
	"h6",
	"pre",
	"hr",
	"address",
}
_SKIP = {"script", "style", "head", "title", "template", "noscript"}


class _TextMaker(HTMLParser):
	def __init__(self) -> None:
		super().__init__(convert_charrefs=True)
		self.out: list[str] = []
		self.skip = 0
		self.pre = 0

	def _newline(self, count: int = 1) -> None:
		text = "".join(self.out)
		have = len(text) - len(text.rstrip("\n"))
		if text.strip() and have < count:
			self.out.append("\n" * (count - have))

	def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
		if tag in _SKIP:
			self.skip += 1
		elif tag == "br":
			self.out.append("\n")
		elif tag == "li":
			self._newline()
			self.out.append("• ")
		elif tag in ("td", "th"):
			self.out.append("  ")
		elif tag in _BLOCK:
			self._newline(2 if tag in ("p", "h1", "h2", "h3", "table", "blockquote") else 1)
			if tag == "pre":
				self.pre += 1

	def handle_endtag(self, tag: str) -> None:
		if tag in _SKIP:
			self.skip = max(0, self.skip - 1)
		elif tag in _BLOCK or tag == "li":
			if tag == "pre":
				self.pre = max(0, self.pre - 1)
			self._newline(2 if tag in ("p", "h1", "h2", "h3", "table", "blockquote") else 1)

	def handle_data(self, data: str) -> None:
		if self.skip:
			return
		if not self.pre:
			data = re.sub(r"\s+", " ", data)
			text = "".join(self.out)
			if not text or text.endswith(("\n", " ")):
				data = data.lstrip()
		self.out.append(data)


def html_to_text(html: str) -> str:
	maker = _TextMaker()
	maker.feed(html)
	maker.close()
	text = "".join(maker.out)
	text = "\n".join(line.rstrip() for line in text.split("\n"))
	return re.sub(r"\n{3,}", "\n\n", text).strip()

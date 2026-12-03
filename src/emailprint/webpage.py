"""Laying out an email's formatted (HTML) version as a PDF, safely.

The HTML comes from whoever sent the email, and test previews are emailed back
to them, so before the web engine sees it:
- it's rebuilt from a list of allowed tags and attributes: no scripts, frames,
  embedded objects or forms, and nothing that loads another page or file;
- every picture becomes part of the page itself (a data: address): pictures
  sent with the email, and pictures on the web, which this program downloads
  itself, only from public internet addresses, never from this computer or
  the home network;
- styles keep their formatting but lose anything that would load something.
The web engine then runs with scripts off and no network access.
"""

from __future__ import annotations

import base64
import contextlib
import html as htmllib
import http.client
import io
import ipaddress
import re
import socket
import ssl
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

from . import render
from .render import Media, RenderError

Image = tuple[str, bytes]  # (content type, data)

_ALLOWED = {
	"a", "abbr", "address", "article", "aside", "b", "bdi", "bdo", "big", "blockquote", "br", "caption",
	"center", "cite", "code", "col", "colgroup", "dd", "del", "details", "dfn", "div", "dl", "dt", "em",
	"figcaption", "figure", "font", "footer", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "i", "img",
	"ins", "kbd", "li", "main", "mark", "nav", "ol", "p", "pre", "q", "s", "samp", "section", "small", "span",
	"strike", "strong", "style", "sub", "summary", "sup", "table", "tbody", "td", "tfoot", "th", "thead", "time",
	"tr", "tt", "u", "ul", "var", "wbr",
}  # fmt: skip
# Left out together with everything inside them.
_DROPPED = {
	"script", "iframe", "frame", "frameset", "object", "embed", "applet", "noscript", "template", "svg", "math",
	"canvas", "video", "audio", "title", "select", "textarea", "button", "xml", "form", "map", "dialog",
}  # fmt: skip
_VOID = {"br", "hr", "img", "col", "wbr"}
_ATTRS = {
	"align", "valign", "width", "height", "bgcolor", "color", "border", "cellpadding", "cellspacing", "colspan",
	"rowspan", "dir", "lang", "face", "size", "alt", "title", "style", "class", "id", "span", "start", "type",
	"nowrap", "clear", "hspace", "vspace", "summary", "scope", "headers", "reversed", "value",
}  # fmt: skip
_DATA_IMAGE = re.compile(r"^data:image/(png|jpe?g|gif|webp|bmp);base64,[A-Za-z0-9+/=\s]+$", re.IGNORECASE)

MAX_IMAGES = 40
MAX_IMAGE_BYTES = 8_000_000
MAX_TOTAL_BYTES = 30_000_000
TIMEOUT = 10


def clean_css(css: str) -> str:
	"""Keep formatting, remove anything that would load a file or page."""
	css = css.replace("\\", "")  # CSS escapes could hide the words below
	css = re.sub(r"@import[^;]*;?", "", css, flags=re.IGNORECASE)
	css = re.sub(r"url\s*\(\s*(['\"]?)(?!data:image/)[^)]*\)", "none", css, flags=re.IGNORECASE)
	css = re.sub(r"(?:-webkit-)?image-set\s*\([^)]*\)", "none", css, flags=re.IGNORECASE)
	css = re.sub(r"(['\"])[^'\"]*?(?:://|file:)[^'\"]*\1", "''", css, flags=re.IGNORECASE)
	css = re.sub(r"(?i)expression\s*\(", "none(", css)
	css = re.sub(r"(?i)://|file:", " ", css)  # nothing address-like is left, even where it couldn't load
	return css.replace("</", "< /")


class _Sanitizer(HTMLParser):
	def __init__(self, picture: Callable[[str], str | None], note: Callable[[str], str | None] | None = None):
		super().__init__(convert_charrefs=True)
		self.picture = picture
		self.note = note
		self.out: list[str] = []
		self.dropping: list[str] = []
		self.style: list[str] | None = None

	def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
		if self.dropping:
			if tag in _DROPPED and tag not in _VOID:
				self.dropping.append(tag)
			return
		if tag in _DROPPED:
			self.dropping.append(tag)
			return
		if tag not in _ALLOWED:
			return
		if tag == "style":
			self.style = []
			return
		kept = []
		for name, value in attrs:
			name = name.lower()
			if value is None:
				value = ""
			if name in _ATTRS:
				kept.append((name, clean_css(value) if name == "style" else value))
			elif name == "href" and tag == "a" and re.match(r"(?i)\s*(https?:|mailto:)", value):
				kept.append((name, value))
		if tag == "img":
			src = dict(attrs).get("src") or ""
			data = self.picture(src.strip()) if src else None
			if not data:
				note = self.note(src.strip()) if self.note and src else None
				if note:
					self.out.append(f'<span class="email-print-note">{htmllib.escape(note, quote=False)}</span>')
				return
			kept.append(("src", data))
		text = "".join(f' {n}="{htmllib.escape(v, quote=True)}"' for n, v in kept)
		self.out.append(f"<{tag}{text}>")

	def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
		self.handle_starttag(tag, attrs)
		if tag not in _VOID and not self.dropping and tag in _ALLOWED and tag != "style":
			self.out.append(f"</{tag}>")
		elif self.dropping and self.dropping[-1] == tag and tag not in _VOID:
			self.dropping.pop()

	def handle_endtag(self, tag: str) -> None:
		if self.dropping:
			if self.dropping[-1] == tag:
				self.dropping.pop()
			return
		if tag == "style" and self.style is not None:
			self.out.append(f"<style>{clean_css(''.join(self.style))}</style>")
			self.style = None
		elif tag in _ALLOWED and tag not in _VOID:
			self.out.append(f"</{tag}>")

	def handle_data(self, data: str) -> None:
		if self.dropping:
			return
		if self.style is not None:
			self.style.append(data)
		else:
			self.out.append(htmllib.escape(data, quote=False))


def sanitize(html: str, picture: Callable[[str], str | None], note: Callable[[str], str | None] | None = None) -> str:
	"""Rebuild HTML from allowed parts.

	`picture` turns an image address into a data: address, or None to leave the picture out.
	`note`, for a picture left out, gives a line of text to show in its place, or None.
	"""
	s = _Sanitizer(picture, note)
	s.feed(html)
	s.close()
	if s.style is not None:
		s.out.append(f"<style>{clean_css(''.join(s.style))}</style>")
	return "".join(s.out)


class _ImageSources(HTMLParser):
	def __init__(self) -> None:
		super().__init__(convert_charrefs=True)
		self.sources: list[str] = []

	def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
		if tag == "img":
			src = dict(attrs).get("src")
			if src:
				self.sources.append(src.strip())


def image_sources(html: str) -> list[str]:
	p = _ImageSources()
	p.feed(html)
	p.close()
	return p.sources


def data_uri(image: Image) -> str:
	return f"data:{image[0]};base64,{base64.b64encode(image[1]).decode('ascii')}"


# Fetching pictures from the web ------------------------------------------------------


def public_address(host: str, port: int) -> str | None:
	"""The host's address if every address it has is on the public internet, else None."""
	try:
		infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
	except (socket.gaierror, UnicodeError, OSError):
		return None
	addresses = [info[4][0] for info in infos]
	for a in addresses:
		ip = ipaddress.ip_address(a.split("%")[0])
		if not ip.is_global or ip.is_multicast:
			return None
	return next((a for a in addresses if ":" not in a), addresses[0] if addresses else None)


class _PinnedHTTP(http.client.HTTPConnection):
	def __init__(self, host: str, port: int, ip: str):
		super().__init__(host, port, timeout=TIMEOUT)
		self._ip = ip

	def connect(self) -> None:
		self.sock = socket.create_connection((self._ip, self.port), self.timeout)


class _PinnedHTTPS(http.client.HTTPSConnection):
	def __init__(self, host: str, port: int, ip: str):
		super().__init__(host, port, timeout=TIMEOUT, context=ssl.create_default_context())
		self._ip = ip

	def connect(self) -> None:
		sock = socket.create_connection((self._ip, self.port), self.timeout)
		self.sock = self._context.wrap_socket(sock, server_hostname=self.host)  # type: ignore[attr-defined]


def _check_image(data: bytes) -> str | None:
	from PIL import Image as PILImage

	try:
		with PILImage.open(io.BytesIO(data)) as im:
			fmt = im.format
			im.verify()
	except Exception:  # noqa: BLE001 - anything Pillow can't read isn't used
		return None
	return {"JPEG": "image/jpeg", "PNG": "image/png", "GIF": "image/gif", "WEBP": "image/webp", "BMP": "image/bmp"}.get(
		fmt or ""
	)


def fetch_image(url: str) -> Image | None:
	"""Download one picture from a public web address. None if it can't or mustn't be fetched."""
	for _ in range(4):  # the address and up to three redirects
		parts = urlsplit(url)
		if parts.scheme not in ("http", "https") or not parts.hostname:
			return None
		port = parts.port or (443 if parts.scheme == "https" else 80)
		ip = public_address(parts.hostname, port)
		if not ip:
			return None
		conn_cls = _PinnedHTTPS if parts.scheme == "https" else _PinnedHTTP
		conn = conn_cls(parts.hostname, port, ip)
		try:
			path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
			conn.request("GET", path, headers={"User-Agent": "Mozilla/5.0 (email-print)", "Accept": "image/*"})
			resp = conn.getresponse()
			if resp.status in (301, 302, 303, 307, 308) and resp.getheader("Location"):
				url = urljoin(url, resp.getheader("Location", ""))
				continue
			if resp.status != 200:
				return None
			data = resp.read(MAX_IMAGE_BYTES + 1)
		except (OSError, http.client.HTTPException, ValueError):
			return None
		finally:
			conn.close()
		if len(data) > MAX_IMAGE_BYTES:
			return None
		ctype = _check_image(data)
		return (ctype, data) if ctype else None
	return None


def fetch_images(urls: list[str], fetch: Callable[[str], Image | None] = fetch_image) -> dict[str, Image]:
	wanted = list(dict.fromkeys(u for u in urls if re.match(r"(?i)https?://", u)))[:MAX_IMAGES]
	found: dict[str, Image] = {}
	total = 0
	with ThreadPoolExecutor(max_workers=8) as pool:
		for url, image in zip(wanted, pool.map(fetch, wanted), strict=True):
			if image and total + len(image[1]) <= MAX_TOTAL_BYTES:
				found[url] = image
				total += len(image[1])
	return found


# Putting the page together --------------------------------------------------------------


def _page_css(media: Media) -> str:
	return (
		f"@page {{ size: {media.width / 100:.1f}mm {media.height / 100:.1f}mm; margin: 10mm; }}\n"
		"html, body { margin: 0; padding: 0; }\n"
		"body { font-family: Arial, Helvetica, sans-serif; -webkit-print-color-adjust: exact; print-color-adjust: exact; }\n"
		# Pictures never run past a page, and leave room for a short message on the same sheet.
		f"img {{ max-width: 100%; max-height: {(media.height / 100 - 20) * 0.7:.0f}mm; height: auto;"
		" object-fit: contain; break-inside: avoid; }\n"
		".email-print-header { font: 10pt Arial, Helvetica, sans-serif; color: #000; border-bottom: 1px solid #888;"
		" padding-bottom: 6px; margin-bottom: 14px; }\n"
		".email-print-note { display: block; font: italic 10pt Arial, Helvetica, sans-serif; color: #333;"
		" margin: 8px 0; }\n"
	)


def _cid(src: str) -> str | None:
	return unquote(src[4:]).strip("<> ") if src.lower().startswith("cid:") else None


def build_document(
	html: str,
	media: Media,
	header: list[tuple[str, str]] | None = None,
	inline: dict[str, Image] | None = None,
	fetch: Callable[[list[str]], dict[str, Image]] | None = fetch_images,
	notes: dict[str, str] | None = None,
) -> str:
	"""A complete, self-contained page: the sanitised HTML, its pictures, and an optional header.

	`notes` maps the Content-IDs of the email's own pictures that aren't shown in the
	page to a line of text that goes where each picture was.
	"""
	inline = inline or {}
	notes = notes or {}
	remote = fetch(image_sources(html)) if fetch else {}

	def picture(src: str) -> str | None:
		if (cid := _cid(src)) is not None:
			image = inline.get(cid)
			return data_uri(image) if image else None
		if _DATA_IMAGE.match(src):
			return src
		image = remote.get(src)
		return data_uri(image) if image else None

	def note(src: str) -> str | None:
		cid = _cid(src)
		return notes.get(cid) if cid is not None else None

	body = sanitize(html, picture, note)
	top = ""
	if header:
		rows = "".join(f"<div><b>{htmllib.escape(k)}:</b> {htmllib.escape(v)}</div>" for k, v in header)
		top = f'<div class="email-print-header">{rows}</div>'
	return (
		f'<!DOCTYPE html><html><head><meta charset="utf-8">{_POLICY}<style>{_page_css(media)}</style></head>'
		f"<body>{top}{body}</body></html>"
	)


# A second wall behind the rebuild: the page itself forbids scripts, frames, and
# loading anything except the pictures already inside it.
_POLICY = (
	'<meta http-equiv="Content-Security-Policy" '
	"content=\"default-src 'none'; img-src data:; style-src 'unsafe-inline'; form-action 'none'\">"
)


def to_pdf(document: str, out_pdf: Path, browser: str | None = None) -> Path:
	page = out_pdf.with_suffix(".html")
	page.write_text(document, encoding="utf-8")
	try:
		render.html_to_pdf(page, out_pdf, browser, offline=True)
	finally:
		with contextlib.suppress(OSError):
			page.unlink()
	return out_pdf


def html_file_to_pdf(path: Path, out_pdf: Path, media: Media, browser: str | None = None) -> Path:
	"""An HTML attachment, made safe the same way."""
	if not render.find_browser(browser):
		raise RenderError("formatted web pages can't be printed: the web engine isn't installed")
	return to_pdf(build_document(render.read_text(path), media), out_pdf, browser)

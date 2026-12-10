"""Turning documents into printable pages.

PDFs are rendered with PDFium (the engine in Chrome) into page images.
Photos are prepared as JPEGs, which the printer scales itself, or which become
a page image for printers that don't take JPEGs.
Plain text is drawn directly. Web pages go through a Chromium-family browser
in headless mode, and Office documents through LibreOffice if it's installed;
both of those produce a PDF.
"""

from __future__ import annotations

import contextlib
import os
import platform
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageDraw, ImageFont, ImageOps

try:  # iPhone photos: pi-heif reads them (pillow-heif, which can also write them, works too)
	from pi_heif import register_heif_opener
except ImportError:
	try:
		from pillow_heif import register_heif_opener
	except ImportError:
		register_heif_opener = None
if register_heif_opener:
	register_heif_opener()
HEIC = register_heif_opener is not None

PDF_TYPES = {".pdf"}
IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff", ".webp"} | (
	{".heic", ".heif"} if HEIC else set()
)
TEXT_TYPES = {".txt", ".text", ".log", ".csv", ".md"}
HTML_TYPES = {".html", ".htm"}
OFFICE_TYPES = {
	".doc",
	".docx",
	".odt",
	".rtf",
	".xls",
	".xlsx",
	".ods",
	".ppt",
	".pptx",
	".odp",
	".pages",
	".numbers",
	".key",
}


class RenderError(Exception):
	"""A document couldn't be turned into pages; the message is shown to the sender."""


@dataclass(frozen=True)
class Media:
	"""A sheet of paper, in hundredths of a millimetre (IPP units)."""

	name: str
	width: int
	height: int
	top: int = 500
	left: int = 500
	right: int = 500
	bottom: int = 500
	media_type: str = "stationery"

	def px(self, hmm: int, dpi: int) -> int:
		return round(hmm * dpi / 2540)

	def size_px(self, dpi: int) -> tuple[int, int]:
		return self.px(self.width, dpi), self.px(self.height, dpi)

	def size_pt(self) -> tuple[int, int]:
		return round(self.width * 72 / 2540), round(self.height * 72 / 2540)

	def printable_px(self, dpi: int) -> tuple[int, int, int, int]:
		"""left, top, right, bottom of the printable area, in pixels."""
		w, h = self.size_px(dpi)
		return (
			self.px(self.left, dpi),
			self.px(self.top, dpi),
			w - self.px(self.right, dpi),
			h - self.px(self.bottom, dpi),
		)


LETTER = Media("na_letter_8.5x11in", 21590, 27940)


def place(content: np.ndarray, media: Media, dpi: int, channels: int) -> np.ndarray:
	"""Centre a rendered image in the printable area of a blank page."""
	w, h = media.size_px(dpi)
	left, top, right, bottom = media.printable_px(dpi)
	page = np.full((h, w, channels), 255, dtype=np.uint8)
	ch, cw = content.shape[:2]
	ch, cw = min(ch, bottom - top), min(cw, right - left)
	y = top + ((bottom - top) - ch) // 2
	x = left + ((right - left) - cw) // 2
	page[y : y + ch, x : x + cw] = content[:ch, :cw].reshape(ch, cw, channels)
	return page


def _to_channels(arr: np.ndarray, channels: int) -> np.ndarray:
	if arr.ndim == 2:
		arr = arr[:, :, None]
	if arr.shape[2] == 4:
		arr = arr[:, :, :3]
	if channels == 1 and arr.shape[2] == 3:
		gray = arr[:, :, 0] * 0.299 + arr[:, :, 1] * 0.587 + arr[:, :, 2] * 0.114
		return np.clip(gray + 0.5, 0, 255).astype(np.uint8)[:, :, None]
	if channels == 3 and arr.shape[2] == 1:
		return np.repeat(arr, 3, axis=2)
	return arr


# --- PDF ------------------------------------------------------------------


class PdfDocument:
	def __init__(self, path: Path, password: str | None = None):
		try:
			self.pdf = pdfium.PdfDocument(str(path), password=password)
		except pdfium.PdfiumError as e:
			if "password" in str(e).lower():
				raise RenderError("it's protected with a password") from e
			raise RenderError("it doesn't look like a valid PDF") from e
		with contextlib.suppress(Exception):  # filled-in forms are drawn when PDFium can load them
			self.pdf.init_forms()

	def __len__(self) -> int:
		return len(self.pdf)

	def close(self) -> None:
		self.pdf.close()

	def render(self, index: int, media: Media, dpi: int, channels: int) -> np.ndarray:
		"""A page as it prints: at actual size, centred on the paper, as phones and computers print it,
		so the document's own margins stay as they were made. It's shrunk to fit the printable area
		only when something on it would otherwise fall in the edge the printer can't reach."""
		page = self.pdf[index]
		try:
			pw, ph = page.get_size()
			w, h = media.size_px(dpi)
			left, top, right, bottom = media.printable_px(dpi)
			box_w, box_h = right - left, bottom - top
			# Turn landscape pages sideways so they fill portrait paper.
			rotation = 90 if (pw > ph) != (box_w > box_h) else 0
			ew, eh = (ph, pw) if rotation else (pw, ph)
			actual = dpi / 72
			# Pages much bigger than the paper have to shrink anyway, so they aren't drawn twice.
			if ew * eh * actual * actual <= ACTUAL_SIZE_AREA * w * h:
				arr = _to_channels(self._draw(page, actual, rotation, channels), channels)
				ox, oy = (w - arr.shape[1]) // 2, (h - arr.shape[0]) // 2  # its place on the paper
				if not _ink_outside(arr, left - ox, top - oy, right - ox, bottom - oy):
					return _centre_on_paper(arr, w, h, channels)
			# Shrink to fit the printable area, but never enlarge beyond actual size.
			scale = min(box_w / ew, box_h / eh, actual)
			arr = self._draw(page, scale, rotation, channels)
		finally:
			page.close()
		return place(_to_channels(arr, channels), media, dpi, channels)

	@staticmethod
	def _draw(page: pdfium.PdfPage, scale: float, rotation: int, channels: int) -> np.ndarray:
		bitmap = page.render(
			scale=scale,
			rotation=rotation,
			fill_color=(255, 255, 255, 255),
			grayscale=channels == 1,
			rev_byteorder=True,
			draw_annots=True,
			may_draw_forms=True,
			optimize_mode="print",
		)
		return bitmap.to_numpy()


# A page up to this much bigger than the paper (in area) is tried at actual size, so an A4
# document with ordinary margins prints at actual size on Letter paper, and the other way round.
ACTUAL_SIZE_AREA = 1.25
# Lighter than this counts as blank paper, so faint specks in a scan's margins don't count.
INK = 248


def _ink_outside(arr: np.ndarray, left: int, top: int, right: int, bottom: int) -> bool:
	"""Whether anything is drawn outside the given area of an image (which may reach past it)."""
	h, w = arr.shape[:2]
	left, top = min(max(left, 0), w), min(max(top, 0), h)
	right, bottom = max(min(right, w), left), max(min(bottom, h), top)
	strips = (arr[:top], arr[bottom:], arr[top:bottom, :left], arr[top:bottom, right:])
	return any(s.size and s.min() < INK for s in strips)


def _centre_on_paper(content: np.ndarray, w: int, h: int, channels: int) -> np.ndarray:
	"""Centre an image on a blank sheet of w × h pixels, cutting off any of it past the edges."""
	page = np.full((h, w, channels), 255, dtype=np.uint8)
	ch, cw = content.shape[:2]
	x, y = (w - cw) // 2, (h - ch) // 2
	sx, sy = max(0, -x), max(0, -y)  # where the part on the paper starts in the image
	px, py = max(0, x), max(0, y)
	cw, ch = min(cw - sx, w - px), min(ch - sy, h - py)
	page[py : py + ch, px : px + cw] = content[sy : sy + ch, sx : sx + cw].reshape(ch, cw, channels)
	return page


# --- Photos ----------------------------------------------------------------


def prepare_photo(path: Path, media: Media, dpi: int, gray: bool, borderless: bool = False) -> bytes:
	"""Return a baseline JPEG, upright and turned to suit portrait paper.

	Borderless photos are trimmed to the paper's shape, as printing to the edges needs:
	the same small trim a photo lab makes.
	"""
	try:
		with Image.open(path) as im:
			im.load()
			img = ImageOps.exif_transpose(im)
	except Exception as e:
		raise RenderError("the picture couldn't be opened") from e
	if img.mode in ("RGBA", "LA", "P") or "transparency" in img.info:
		img = img.convert("RGBA")
		bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
		img = Image.alpha_composite(bg, img)
	img = img.convert("L" if gray else "RGB")
	if borderless:
		box_w, box_h = media.size_px(dpi)
	else:
		left, top, right, bottom = media.printable_px(dpi)
		box_w, box_h = right - left, bottom - top
	if (img.width > img.height) != (box_w > box_h):
		img = img.transpose(Image.Transpose.ROTATE_90)
	if borderless:
		img = _trim_to_shape(img, box_w / box_h)
	if img.width > box_w or img.height > box_h:
		img.thumbnail((box_w, box_h), Image.Resampling.LANCZOS)
	quality = 92
	while True:
		out = _jpeg_bytes(img, quality)
		if len(out) <= 15 * 1024 * 1024 or quality <= 60:
			return out
		quality -= 10


class PhotoPage:
	"""A prepared photo as one page image, for printers that don't take JPEGs.
	It's fitted to the printable area of `media`, as the printer would fit a JPEG."""

	def __init__(self, jpeg: bytes, media: Media):
		self.jpeg = jpeg
		self.media = media

	def __len__(self) -> int:
		return 1

	def close(self) -> None:
		pass

	def render(self, index: int, media: Media, dpi: int, channels: int) -> np.ndarray:
		import io

		with Image.open(io.BytesIO(self.jpeg)) as im:
			photo = im.convert("RGB" if channels == 3 else "L")
		left, top, right, bottom = self.media.printable_px(dpi)
		fitted = ImageOps.contain(photo, (right - left, bottom - top), Image.Resampling.LANCZOS)
		page = Image.new(photo.mode, media.size_px(dpi), "white")
		page.paste(fitted, (left + (right - left - fitted.width) // 2, top + (bottom - top - fitted.height) // 2))
		return _to_channels(np.asarray(page), channels)


def _trim_to_shape(img: Image.Image, ratio: float) -> Image.Image:
	"""Trim equally from both sides of the long edge so width / height == ratio."""
	if img.width / img.height > ratio:
		w = round(img.height * ratio)
		x = (img.width - w) // 2
		return img.crop((x, 0, x + w, img.height))
	h = round(img.width / ratio)
	y = (img.height - h) // 2
	return img.crop((0, y, img.width, y + h))


def _jpeg_bytes(img: Image.Image, quality: int) -> bytes:
	import io

	buf = io.BytesIO()
	img.save(buf, "JPEG", quality=quality, progressive=False, optimize=False)
	return buf.getvalue()


# --- Text, web pages and Office documents ---------------------------------

# Brave Origin is left out on purpose: it has no headless mode and hangs.
_BROWSERS = {
	"Linux": [
		"chrome-headless-shell",
		"chromium",
		"chromium-browser",
		"google-chrome-stable",
		"google-chrome",
		"microsoft-edge-stable",
		"microsoft-edge",
		"brave",
		"brave-browser",
		"vivaldi-stable",
	],
	"Darwin": [
		"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
		"/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
		"/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
		"/Applications/Chromium.app/Contents/MacOS/Chromium",
	],
	"Windows": [
		r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
		r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
		r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
		r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
	],
}


def find_browser(configured: str | None = None) -> str | None:
	"""The configured browser, or else the web engine, or else a browser on the computer
	that isn't a snap."""
	if not configured:
		from . import webengine

		if installed := webengine.installed_path():
			return installed
	candidates = [configured] if configured else _BROWSERS.get(platform.system(), [])
	for c in candidates:
		c = os.path.expandvars(c)
		found = shutil.which(c) or (c if os.path.isfile(c) else None)
		if found and (configured or not is_snap(found)):
			return found
	return None


def is_snap(path: str) -> bool:
	"""Whether a program is a snap (as Ubuntu's Chromium is), or a script that starts one.
	A snap has a /tmp of its own, so it can't open the page or leave the PDF where
	they're looked for, and formatted emails would always print as plain text."""
	real = os.path.realpath(path)
	if real.startswith("/snap/") or os.path.basename(real) == "snap":
		return True
	try:
		with open(real, "rb") as f:
			head = f.read(4096)
	except OSError:
		return False
	return head.startswith(b"#!") and b"/snap/bin/" in head


def run_with_timeout(cmd: list[str], timeout: float, log: Path | None = None) -> int:
	"""Run a program, and on timeout stop it and everything it started. Its messages
	go to the log file, if given."""
	kwargs: dict = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
	if log:
		kwargs["stderr"] = open(log, "wb")  # noqa: SIM115 - closed below
	if os.name == "posix":
		kwargs["start_new_session"] = True
	else:
		kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
	try:
		return _wait(subprocess.Popen(cmd, **kwargs), timeout)
	finally:
		if log:
			kwargs["stderr"].close()


def _wait(proc: subprocess.Popen, timeout: float) -> int:
	try:
		return proc.wait(timeout=timeout)
	except subprocess.TimeoutExpired:
		if os.name == "posix":
			import signal

			try:
				os.killpg(proc.pid, signal.SIGKILL)
			except ProcessLookupError:
				pass
		else:
			subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
		proc.wait()
		raise


def html_to_pdf(
	html_path: Path, out_pdf: Path, browser: str | None = None, offline: bool = False, timeout: float = 90
) -> None:
	"""Lay out a page and save it as a PDF.

	Scripts can't be switched off here (headless Chrome then writes no PDF), so pages
	must forbid them themselves; webpage.build_document does that for every email.
	"""
	exe = find_browser(browser)
	if not exe:
		raise RenderError("no web engine is available to lay out the page")
	with tempfile.TemporaryDirectory(prefix="email-print-browser-") as profile:
		cmd = [
			exe,
			"--headless",
			"--disable-gpu",
			"--no-first-run",
			"--no-default-browser-check",
			"--disable-extensions",
			"--disable-sync",
			"--mute-audio",
			"--password-store=basic",
			"--use-mock-keychain",
			f"--user-data-dir={profile}",
			"--no-pdf-header-footer",
			"--print-to-pdf-no-header",
			f"--print-to-pdf={out_pdf}",
		]
		if offline:
			# Everything the page needs is already inside it; nothing may be fetched.
			cmd += [
				"--proxy-server=http://127.0.0.1:9",
				"--proxy-bypass-list=<-loopback>",
				"--host-resolver-rules=MAP * ~NOTFOUND",
				"--disable-background-networking",
				"--disable-component-update",
				"--no-pings",
			]
		cmd.append(html_path.resolve().as_uri())
		log = Path(profile) / "engine.log"
		try:
			run_with_timeout(cmd, timeout, log)
		except subprocess.TimeoutExpired as e:
			raise RenderError("laying out the page took too long") from e
		if not out_pdf.exists() or out_pdf.stat().st_size == 0:
			err = RenderError("the page couldn't be laid out for printing")
			if said := last_lines(log):
				err.add_note(f"The web engine said:\n{said}")  # for the log and tracebacks, not the reply
			raise err


def last_lines(log: Path, count: int = 8) -> str:
	"""The last few lines a program wrote, for saying why it failed: Chrome's FATAL
	lines if there are any (it then prints a crash dump), else its ERROR lines."""
	try:
		lines = [line for line in log.read_text(errors="replace").splitlines() if line.strip()]
	except OSError:
		return ""
	chosen = [x for x in lines if ":FATAL:" in x] or [x for x in lines if ":ERROR:" in x] or lines
	return "\n".join(line[:300] for line in chosen[-count:])


# --- Plain text, drawn directly so no browser is needed --------------------

_MONO_FONTS = ("DejaVuSansMono.ttf", "LiberationMono-Regular.ttf", "consola.ttf", "Menlo.ttc", "cour.ttf")


def _mono_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
	for name in _MONO_FONTS:
		try:
			return ImageFont.truetype(name, size)
		except OSError:
			continue
	for folder in ("/usr/share/fonts", "/System/Library/Fonts", "/Library/Fonts"):
		for path in Path(folder).rglob("*Mono*.tt[fc]") if Path(folder).is_dir() else []:
			try:
				return ImageFont.truetype(str(path), size)
			except OSError:
				continue
	return ImageFont.load_default(size=size)


class TextDocument:
	"""Plain text laid out in pages of 11-point monospaced type."""

	POINT_SIZE = 11
	MARGIN_IN = 0.6

	def __init__(self, text: str, media: Media, dpi: int):
		import textwrap

		self.size = round(self.POINT_SIZE * dpi / 72)
		self.font = _mono_font(self.size)
		self.line_height = round(self.size * 1.35)
		w, h = media.size_px(dpi)
		left, top, right, bottom = media.printable_px(dpi)
		margin = round(self.MARGIN_IN * dpi)
		self.x0, self.y0 = max(left, margin), max(top, margin)
		usable_w = min(right, w - margin) - self.x0
		usable_h = min(bottom, h - margin) - self.y0
		char_w = self.font.getlength("M") or self.size * 0.6
		cols = max(20, int(usable_w // char_w))
		rows = max(5, int(usable_h // self.line_height))
		self.pages: list[list[str]] = []
		page: list[str] = []
		for chunk in text.replace("\r\n", "\n").replace("\r", "\n").split("\f"):
			for raw in chunk.split("\n"):
				raw = raw.expandtabs(8)
				lines = textwrap.wrap(raw, cols, replace_whitespace=False, drop_whitespace=False) or [""]
				lines = lines[:1] + [s.lstrip() for s in lines[1:]]
				for line in lines:
					if len(page) == rows:
						self.pages.append(page)
						page = []
					page.append(line)
			self.pages.append(page)
			page = []
		while len(self.pages) > 1 and not any(s.strip() for s in self.pages[-1]):
			self.pages.pop()

	def __len__(self) -> int:
		return len(self.pages)

	def close(self) -> None:
		pass

	def render(self, index: int, media: Media, dpi: int, channels: int) -> np.ndarray:
		w, h = media.size_px(dpi)
		img = Image.new("L", (w, h), 255)
		d = ImageDraw.Draw(img)
		for i, line in enumerate(self.pages[index]):
			d.text((self.x0, self.y0 + i * self.line_height), line, font=self.font, fill=0)
		return _to_channels(np.asarray(img), channels)


def read_text(path: Path) -> str:
	data = path.read_bytes()
	for enc in ("utf-8-sig", "utf-16"):
		try:
			return data.decode(enc)
		except UnicodeDecodeError:
			continue
	return data.decode("latin-1")


def find_office(configured: str | None = None) -> str | None:
	names = (
		[configured]
		if configured
		else {
			"Linux": ["soffice", "libreoffice"],
			"Darwin": ["/Applications/LibreOffice.app/Contents/MacOS/soffice"],
			"Windows": [
				r"%ProgramFiles%\LibreOffice\program\soffice.exe",
				r"%ProgramFiles(x86)%\LibreOffice\program\soffice.exe",
			],
		}.get(platform.system(), [])
	)
	for n in names:
		n = os.path.expandvars(n)
		found = shutil.which(n) or (n if os.path.isfile(n) else None)
		if found:
			return found
	return None


def office_to_pdf(path: Path, workdir: Path, office: str | None = None) -> Path:
	exe = find_office(office)
	if not exe:
		raise RenderError("printing Office documents isn't turned on (it needs LibreOffice)")
	profile = (workdir / "lo-profile").resolve().as_uri()
	cmd = [
		exe,
		f"-env:UserInstallation={profile}",
		"--headless",
		"--norestore",
		"--convert-to",
		"pdf",
		"--outdir",
		str(workdir),
		str(path),
	]
	try:
		run_with_timeout(cmd, 180)
	except subprocess.TimeoutExpired as e:
		raise RenderError("converting the document took too long") from e
	out = workdir / (path.stem + ".pdf")
	if not out.exists():
		raise RenderError("the document couldn't be converted for printing")
	return out


# --- Test page -------------------------------------------------------------


def _font(size: int) -> ImageFont.ImageFont:
	for candidate in ("DejaVuSans-Bold.ttf", "Arial Bold.ttf", "arialbd.ttf"):
		try:
			return ImageFont.truetype(candidate, size)
		except OSError:
			continue
	return ImageFont.load_default(size=size)


def test_pages(media: Media, dpi: int, channels: int, printer_name: str = "") -> Iterator[np.ndarray]:
	"""Two pages for checking double-sided printing: each says which side it is and points up."""
	w, h = media.size_px(dpi)
	left, top, right, bottom = media.printable_px(dpi)
	for side in ("FRONT", "BACK"):
		img = Image.new("RGB", (w, h), "white")
		d = ImageDraw.Draw(img)
		d.rectangle([left, top, right - 1, bottom - 1], outline=(0, 0, 0), width=dpi // 50)
		cx = w // 2
		arrow_top = top + dpi // 2
		d.polygon([(cx, arrow_top), (cx - dpi, arrow_top + dpi), (cx + dpi, arrow_top + dpi)], fill=(0, 0, 0))
		d.rectangle([cx - dpi // 3, arrow_top + dpi, cx + dpi // 3, arrow_top + 2 * dpi], fill=(0, 0, 0))
		big, mid = _font(dpi), _font(dpi // 3)
		d.text((cx, top + 3 * dpi), "THIS WAY UP", font=mid, fill=(0, 0, 0), anchor="mt")
		d.text((cx, h // 2), side, font=big, fill=(0, 0, 0), anchor="mm")
		d.text((cx, h // 2 + dpi), "email-print test page", font=mid, fill=(0, 0, 0), anchor="mt")
		if printer_name:
			d.text((cx, h // 2 + int(1.6 * dpi)), printer_name, font=mid, fill=(0, 0, 0), anchor="mt")
		bar_w = (right - left - dpi) // 4
		for i, colour in enumerate([(0, 255, 255), (255, 0, 255), (255, 255, 0), (0, 0, 0)]):
			x0 = left + dpi // 2 + i * bar_w
			d.rectangle([x0, bottom - 2 * dpi, x0 + bar_w - dpi // 10, bottom - dpi], fill=colour)
		yield _to_channels(np.asarray(img), channels)

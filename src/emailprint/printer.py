"""Printing straight to an IPP Everywhere / AirPrint printer.

Documents are sent as page images: PWG raster where the printer takes it, else
Apple raster (URF), else a PDF of the page images. Photos are sent as JPEGs, or
as a page image when the printer doesn't take JPEGs. Each job carries its
options (sides, colour, quality, paper type) and is followed until the printer
says it's finished.
"""

from __future__ import annotations

import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from . import ipp, pdfpages, pwg
from .options import COLOR, DOUBLE, MONO, SINGLE, PrintOptions, help_text
from .render import LETTER, Media

PWG_RASTER = "image/pwg-raster"
URF = "image/urf"
PDF = "application/pdf"
JPEG = "image/jpeg"
PAGE_FORMATS = (PWG_RASTER, URF, PDF)  # in the order they're preferred
FORMAT_NAMES = {PWG_RASTER: "PWG raster", URF: "Apple raster (URF)", PDF: "PDF"}
EXTENSIONS = {PWG_RASTER: ".pwg", URF: ".urf", PDF: ".pdf"}
NO_PAGE_FORMAT = "the printer doesn't take PWG raster, Apple raster or PDF, so documents can't be sent to it"
# Apple raster's duplex modes: how the back of each sheet must be turned.
_URF_SHEET_BACK = {"DM1": "normal", "DM2": "flipped", "DM3": "rotated", "DM4": "manual-tumble"}
STANDARD_SIZES = {
	(21590, 27940): "na_letter_8.5x11in",
	(21000, 29700): "iso_a4_210x297mm",
	(21590, 35560): "na_legal_8.5x14in",
}


class PageSource(Protocol):
	def __len__(self) -> int: ...

	def render(self, index: int, media: Media, dpi: int, channels: int) -> np.ndarray: ...


@dataclass
class Capabilities:
	name: str
	make_model: str
	media: Media
	formats: set[str]
	raster_dpi: int
	raster_types: set[str]
	sheet_back: str
	sides: set[str]
	color_modes: set[str]
	qualities: set[int]
	media_types: set[str]
	max_copies: int
	borderless: bool = False  # photos can be printed to the edges of the loaded paper
	# The smallest margins (top, left, right, bottom) listed for the loaded paper, short of none.
	photo_margins: tuple[int, int, int, int] | None = None

	@classmethod
	def from_attributes(cls, a: dict[str, list[Any]]) -> Capabilities:
		first = ipp.first
		media = _ready_media(a)
		formats = set(a.get("document-format-supported", []))
		color_modes = set(a.get("print-color-mode-supported", ["monochrome"]))
		dpi, types, sheet_back = _page_settings(a, _page_format(formats), color_modes)
		copies = first(a, "copies-supported", (1, 1))
		caps = cls(
			name=first(a, "printer-dns-sd-name") or first(a, "printer-info") or first(a, "printer-name", "Printer"),
			make_model=first(a, "printer-make-and-model", ""),
			media=media,
			formats=formats,
			raster_dpi=dpi,
			raster_types=types,
			sheet_back=sheet_back,
			sides=set(a.get("sides-supported", ["one-sided"])),
			color_modes=color_modes,
			qualities=set(a.get("print-quality-supported", [4])),
			media_types=set(a.get("media-type-supported", [])),
			max_copies=copies[1] if isinstance(copies, tuple) else 1,
			borderless=_borderless(a, media),
		)
		caps.photo_margins = _smallest_margins(a, media, caps.photo_media_type)
		return caps

	@property
	def page_format(self) -> str | None:
		"""The format documents are sent in, or None if the printer takes none of them."""
		return _page_format(self.formats)

	def sends(self) -> str:
		"""How documents and photos go to this printer, for the printer's status."""
		if self.page_format is None:
			return (
				"It doesn't take PWG raster, Apple raster (URF) or PDF, the page formats email-print makes, "
				"so documents can't print on it."
			)
		photos = "as JPEGs" if JPEG in self.formats else "as pages too"
		return f"Documents are sent as {FORMAT_NAMES[self.page_format]} at {self.raster_dpi} dpi; photos {photos}."

	@property
	def photo_media_type(self) -> str | None:
		for t in ("photographic-glossy", "photographic", "com.canon-mtglossy"):
			if t in self.media_types:
				return t
		return next((t for t in sorted(self.media_types) if "photo" in t or "glossy" in t), None)


def _page_format(formats: set[str]) -> str | None:
	return next((f for f in PAGE_FORMATS if f in formats), None)


def _pick_dpi(dpis: list[int], default: int) -> int:
	"""600 dpi if the printer takes it; otherwise the finest below that, or failing that the coarsest."""
	if not dpis:
		return default
	if 600 in dpis:
		return 600
	below = [d for d in dpis if d < 600]
	return max(below) if below else min(dpis)


def _page_settings(
	a: dict[str, list[Any]], page_format: str | None, color_modes: set[str]
) -> tuple[int, set[str], str]:
	"""(dpi, page types as PWG names, how the back of a sheet is turned) for the format pages go in."""
	if page_format == URF:
		codes = set(a.get("urf-supported", []))
		dpis = [int(d) for c in codes if c.startswith("RS") for d in c[2:].split("-") if d.isdigit()]
		types = {t for code, t in (("SRGB24", "srgb_8"), ("W8", "sgray_8")) if code in codes}
		back = next((_URF_SHEET_BACK[c] for c in sorted(codes) if c in _URF_SHEET_BACK), "normal")
		return _pick_dpi(dpis, _printer_dpi(a)), types or {"sgray_8"}, back
	if page_format == PDF:
		types = {"sgray_8", "srgb_8"} if "color" in color_modes else {"sgray_8"}
		return _printer_dpi(a), types, "normal"
	dpis = [r[0] for r in a.get("pwg-raster-document-resolution-supported", []) if r[0] == r[1]]
	types = set(a.get("pwg-raster-document-type-supported", [])) or {"sgray_8"}
	return _pick_dpi(dpis, _printer_dpi(a)), types, ipp.first(a, "pwg-raster-document-sheet-back", "normal")


def _printer_dpi(a: dict[str, list[Any]]) -> int:
	"""The printer's own resolution, from printer-resolution-supported (units 3 are dots per inch)."""
	dpis = [r[0] for r in a.get("printer-resolution-supported", []) if len(r) == 3 and r[2] == 3 and r[0] == r[1]]
	return _pick_dpi(dpis, 300)


def _ready_media(a: dict[str, list[Any]]) -> Media:
	col = ipp.first(a, "media-col-ready") or ipp.first(a, "media-col-default")
	if not col:
		return LETTER
	size = col.get("media-size", [{}])[0]
	w = size.get("x-dimension", [LETTER.width])[0]
	h = size.get("y-dimension", [LETTER.height])[0]
	name = ipp.first(a, "media-ready") or ipp.first(a, "media-default") or STANDARD_SIZES.get((w, h), f"custom_{w}x{h}")

	def margin(key: str) -> int:
		return col.get(key, [500])[0]

	return Media(
		name=name,
		width=w,
		height=h,
		top=margin("media-top-margin"),
		left=margin("media-left-margin"),
		right=margin("media-right-margin"),
		bottom=margin("media-bottom-margin"),
		media_type=col.get("media-type", ["stationery"])[0],
	)


_MARGINS = ("media-top-margin", "media-bottom-margin", "media-left-margin", "media-right-margin")


def _borderless(a: dict[str, list[Any]], media: Media) -> bool:
	"""Whether the printer lists the loaded paper size with no margins (borderless printing)."""
	database = a.get("media-col-database")
	if not database:
		return all(0 in a.get(f"{m}-supported", []) for m in _MARGINS)
	for col in database:
		size = col.get("media-size", [{}])[0]
		if (size.get("x-dimension", [None])[0], size.get("y-dimension", [None])[0]) != (media.width, media.height):
			continue
		if all(col.get(m, [None])[0] == 0 for m in _MARGINS):
			return True
	return False


def _smallest_margins(
	a: dict[str, list[Any]], media: Media, photo_type: str | None
) -> tuple[int, int, int, int] | None:
	"""The smallest margins the printer lists for the loaded paper, other than none at all.

	Entries for the photo paper type are preferred, since that's what #photo asks for.
	"""
	found: list[tuple[str | None, tuple[int, int, int, int]]] = []
	for col in a.get("media-col-database", []):
		size = col.get("media-size", [{}])[0]
		if (size.get("x-dimension", [None])[0], size.get("y-dimension", [None])[0]) != (media.width, media.height):
			continue
		margins = tuple(col.get(m, [None])[0] for m in _MARGIN_ORDER)
		if None in margins or not any(margins):
			continue
		found.append((col.get("media-type", [None])[0], margins))  # type: ignore[arg-type]
	pool = [m for t, m in found if t == photo_type] or [m for _, m in found]
	return min(pool, key=sum) if pool else None


_MARGIN_ORDER = ("media-top-margin", "media-left-margin", "media-right-margin", "media-bottom-margin")


# --- Status ----------------------------------------------------------------

_REASONS = {
	"media-empty": "out of paper",
	"media-needed": "out of paper",
	"media-jam": "a paper jam",
	"media-low": "paper running low",
	"door-open": "a door or cover open",
	"cover-open": "a door or cover open",
	"interlock-open": "a door or cover open",
	"marker-supply-empty": "an ink tank empty",
	"marker-supply-low": "ink running low",
	"marker-waste-full": "the maintenance cartridge full",
	"marker-waste-almost-full": "the maintenance cartridge nearly full",
	"output-area-full": "the output tray full",
	"output-tray-missing": "the output tray missing",
	"input-tray-missing": "the paper tray missing",
	"offline": "gone offline",
	"shutdown": "been switched off",
	"paused": "been paused",
	"moving-to-paused": "been paused",
}


def describe_reasons(reasons: list[str]) -> list[str]:
	out: list[str] = []
	for r in reasons:
		base = r
		for suffix in ("-error", "-warning", "-report"):
			base = base.removesuffix(suffix)
		text = _REASONS.get(base)
		# Normal while busy, not problems: the printer is just working or its job memory is full.
		ignored = base in (
			"none",
			"other",
			"printer-stopped",
			"job-printing",
			"processing-to-stop-point",
			"spool-area-full",
		)
		if text is None and not ignored and not base.startswith(("job-", "cups-", "com.")):
			text = base.replace("-", " ")
		if text and text not in out:
			out.append(text)
	return out


@dataclass
class Supply:
	name: str
	kind: str
	level: int | None


@dataclass
class PrinterStatus:
	state: str
	reasons: list[str]
	message: str
	supplies: list[Supply]
	paper: str

	@property
	def problems(self) -> list[str]:
		return describe_reasons(self.reasons)

	def summary(self) -> str:
		lines = [f"State: {self.state}"]
		problems = self.problems
		lines.append("Problems: " + ("the printer has " + ", ".join(problems) if problems else "none"))
		if self.paper:
			lines.append(f"Paper loaded: {self.paper}")
		for s in self.supplies:
			level = "unknown" if s.level is None or s.level < 0 else f"{s.level}%"
			label = s.name
			if s.kind == "waste-ink":
				label += " (maintenance cartridge, how full)"
			lines.append(f"{label}: {level}")
		return "\n".join(lines)


# --- Jobs ------------------------------------------------------------------


@dataclass
class JobResult:
	job_id: int | None
	state: str
	reasons: list[str] = field(default_factory=list)
	printer_problems: list[str] = field(default_factory=list)
	pages: int = 0
	sheets: int = 0
	message: str = ""

	@property
	def ok(self) -> bool:
		return self.state == "completed"

	@property
	def finished(self) -> bool:
		return self.state in ("completed", "canceled", "aborted")


ProgressFn = Callable[[str], None]


def _quiet(_: str) -> None:
	pass


IDENTIFY_TIMES = 3  # flash-and-beep: one short beep is easy to miss
IDENTIFY_GAP = 1.0  # seconds between, so each beep is heard on its own


class Printer:
	def __init__(self, uri: str, user: str = "email-print"):
		self.uri = uri
		self.client = ipp.Client(uri, user=user)
		self._caps: Capabilities | None = None

	@property
	def caps(self) -> Capabilities:
		if self._caps is None:
			self._caps = Capabilities.from_attributes(self.client.get_printer_attributes())
		return self._caps

	def status(self) -> PrinterStatus:
		a = self.client.get_printer_attributes(
			[
				"printer-state",
				"printer-state-reasons",
				"printer-state-message",
				"marker-names",
				"marker-levels",
				"marker-types",
				"media-ready",
			]
		)
		names = a.get("marker-names", [])
		levels = a.get("marker-levels", [])
		kinds = a.get("marker-types", [])
		supplies = [
			Supply(n, kinds[i] if i < len(kinds) else "", levels[i] if i < len(levels) else None)
			for i, n in enumerate(names)
		]
		return PrinterStatus(
			state=ipp.PRINTER_STATES.get(ipp.first(a, "printer-state", 0), "unknown"),
			reasons=a.get("printer-state-reasons", []),
			message=ipp.first(a, "printer-state-message", "") or "",
			supplies=supplies,
			paper=", ".join(a.get("media-ready", [])),
		)

	def identify(self, times: int = IDENTIFY_TIMES, gap: float = IDENTIFY_GAP) -> None:
		"""Make the printer flash its lights and beep, a few times, so you can tell which
		printer it is. Printers decide how long they beep, often one short beep, so it's
		asked again after a pause. Raises IPPError only if the first request fails."""
		actions = {"identify-actions": [ipp.keyword("flash"), ipp.keyword("sound")]}
		self.client.request(ipp.IDENTIFY_PRINTER, actions)
		for _ in range(times - 1):
			time.sleep(gap)
			try:
				self.client.request(ipp.IDENTIFY_PRINTER, actions)
			except ipp.IPPError:
				return  # it has flashed and beeped once already

	# Job attributes -----------------------------------------------------

	def borderless(self, opts: PrintOptions) -> bool:
		"""Whether photos with these options print to the edges of the paper."""
		return self.caps.borderless and JPEG in self.caps.formats and self.effective(opts).photo

	def photo_media(self, opts: PrintOptions) -> Media:
		"""The paper as a photo prints on it: with #photo, borderless where the printer can,
		otherwise with the smallest margins it allows."""
		m = self.caps.media
		if self.borderless(opts):
			return replace(m, top=0, left=0, right=0, bottom=0)
		if (
			opts.photo
			and self.caps.photo_margins
			and sum(self.caps.photo_margins) < m.top + m.left + m.right + m.bottom
		):
			top, left, right, bottom = self.caps.photo_margins
			return replace(m, top=top, left=left, right=right, bottom=bottom)
		return m

	def _media_col(self, opts: PrintOptions, media: Media | None = None) -> dict[str, Any]:
		m = media or self.caps.media
		media_type = m.media_type
		if opts.photo and self.caps.photo_media_type:
			media_type = self.caps.photo_media_type
		return {
			"media-size": {"x-dimension": ipp.integer(m.width), "y-dimension": ipp.integer(m.height)},
			"media-top-margin": ipp.integer(m.top),
			"media-left-margin": ipp.integer(m.left),
			"media-right-margin": ipp.integer(m.right),
			"media-bottom-margin": ipp.integer(m.bottom),
			"media-type": ipp.keyword(media_type),
		}

	def _quality(self, opts: PrintOptions) -> int:
		q = ipp.QUALITY["high" if opts.photo else opts.quality]
		return q if q in self.caps.qualities else 4

	def _color_mode(self, opts: PrintOptions) -> str:
		if opts.color == COLOR and "color" in self.caps.color_modes:
			return "color"
		return "monochrome"

	def _sides(self, opts: PrintOptions) -> str:
		# Photo paper can only be printed on one side.
		if opts.photo or opts.sides not in self.caps.sides:
			return SINGLE
		return opts.sides

	def effective(self, opts: PrintOptions) -> PrintOptions:
		"""The options as this printer will really print them, for confirmations and #help."""
		return replace(
			opts,
			color=COLOR if self._color_mode(opts) == "color" else MONO,
			sides=self._sides(opts),
			quality={3: "draft", 4: "normal", 5: "high"}[self._quality(opts)],
			photo=opts.photo and self.caps.photo_media_type is not None,
		)

	def unsupported_options(self) -> dict[str, str]:
		"""Subject options this printer can't do, each with what printing does instead."""
		caps = self.caps
		out: dict[str, str] = {}
		if "color" not in caps.color_modes:
			out["colour"] = "prints in greyscale, as this printer has no colour"
		if DOUBLE not in caps.sides:
			out["double"] = "prints on one side, as this printer can't print on both"
		if 3 not in caps.qualities:
			out["draft"] = "prints at normal quality"
		if 5 not in caps.qualities:
			out["high"] = "prints at normal quality"
		if caps.photo_media_type is None:
			quality = "best" if 5 in caps.qualities else "normal"
			out["photo"] = f"this printer has no photo paper setting, so it prints one-sided at {quality} quality"
		return out

	def help_text(self, defaults: PrintOptions) -> str:
		"""The #help reply for this printer."""
		return help_text(
			self.caps.name,
			self.effective(defaults).describe(),
			self.unsupported_options(),
			borderless=self.borderless(replace(defaults, photo=True)),
		)

	def job_attributes(self, opts: PrintOptions, document_format: str) -> dict[str, Any]:
		photo = document_format == JPEG
		borderless = photo and self.borderless(opts)
		media = self.photo_media(opts) if photo else self.caps.media
		attrs: dict[str, Any] = {
			"print-color-mode": ipp.keyword(self._color_mode(opts)),
			"print-quality": ipp.enum(self._quality(opts)),
			"media-col": ipp.collection(self._media_col(opts, media)),
		}
		if photo:
			attrs["sides"] = ipp.keyword(SINGLE)
			# A borderless photo is already trimmed to the paper's shape, so "fill" crops nothing more.
			attrs["print-scaling"] = ipp.keyword("fill" if borderless else "fit")
			if opts.copies > 1:
				attrs["copies"] = ipp.integer(min(opts.copies, self.caps.max_copies))
			return attrs
		# Page images already have their copies, and fill the paper exactly.
		attrs["sides"] = ipp.keyword(self._sides(opts))
		if document_format == PDF:
			attrs["print-scaling"] = ipp.keyword("none")
		return attrs

	# Printing -------------------------------------------------------------

	@property
	def page_extension(self) -> str:
		"""The file extension for a saved job in this printer's page format."""
		return EXTENSIONS.get(self.caps.page_format or PWG_RASTER, ".pwg")

	def build_pages(
		self, source: PageSource, indexes: list[int], opts: PrintOptions, out_path: Path, progress: ProgressFn = _quiet
	) -> tuple[int, int]:
		"""Write a job file for these pages in the printer's page format. Returns (pages written, sheets)."""
		caps = self.caps
		fmt = caps.page_format
		if fmt is None:
			raise ipp.IPPError(NO_PAGE_FORMAT, status=0x040A)  # client-error-document-format-not-supported
		media = caps.media
		dpi = caps.raster_dpi
		gray = not (self._color_mode(opts) == "color" and "srgb_8" in caps.raster_types)
		# A printer that only takes colour page images gets greyscale ones as colour.
		channels = 1 if gray and "sgray_8" in caps.raster_types else 3
		sides = self._sides(opts)
		duplex = sides != SINGLE
		tumble = sides == "two-sided-short-edge"
		media_type = self._media_col(opts)["media-type"].value
		copies = max(1, opts.copies)

		# Each copy starts on a new sheet: add a blank back page to odd-length copies.
		per_copy = len(indexes)
		blank_after = duplex and per_copy % 2 == 1 and copies > 1
		sequence: list[int | None] = []
		for c in range(copies):
			sequence.extend(indexes)
			if blank_after and c < copies - 1:
				sequence.append(None)
		total = len(sequence)

		# The image for the back of a sheet is turned as the printer asks; a PDF printer turns it itself.
		back_xf = _back_side_transform(caps.sheet_back, tumble) if duplex and fmt != PDF else (1, 1)
		w, h = media.size_px(dpi)
		encode: Callable[[np.ndarray], Any] = pdfpages.encode if fmt == PDF else pwg.encode_bitmap
		# Later copies reuse the pages encoded for the first one.
		encoded: dict[tuple[int | None, bool], Any] = {}

		def page_bytes(key: tuple[int | None, bool]) -> Any:
			if key in encoded:
				return encoded[key]
			index, turned = key
			if index is None:
				img = np.full((h, w, channels), 255, dtype=np.uint8)
			else:
				progress(f"Preparing page {index + 1}")
				img = source.render(index, media, dpi, 1 if gray else 3)
				if img.shape[2] != channels:
					img = np.repeat(img, channels, axis=2)
			if turned and back_xf == (-1, -1):
				img = img[::-1, ::-1]
			elif turned and back_xf == (1, -1):
				img = img[::-1, :]
			elif turned and back_xf == (-1, 1):
				img = img[:, ::-1]
			data = encode(np.ascontiguousarray(img))
			if copies > 1 and fmt != PDF:  # the PDF keeps each picture once anyway
				encoded[key] = data
			return data

		with open(out_path, "wb") as f:
			pdf = pdfpages.PdfWriter(f, (media.width * 72 / 2540, media.height * 72 / 2540)) if fmt == PDF else None
			f.write(pwg.urf_file_header(total) if fmt == URF else pwg.SYNC if fmt == PWG_RASTER else b"")
			for pos, index in enumerate(sequence):
				back = duplex and pos % 2 == 1
				key = (index, back and back_xf != (1, 1))
				if pdf is not None:
					pdf.add_page(key, None if key in pdf.images else page_bytes(key), w, h, channels)
					continue
				header = pwg.PageHeader(
					width=w,
					height=h,
					dpi=dpi,
					channels=channels,
					page_size_pt=media.size_pt(),
					page_size_name=media.name,
					media_type=media_type,
					duplex=duplex,
					tumble=tumble,
					total_pages=total,
					quality=self._quality(opts),
					cross_feed_transform=back_xf[0] if back else 1,
					feed_transform=back_xf[1] if back else 1,
				)
				f.write(pwg.urf_page_header(header) if fmt == URF else header.pack())
				f.write(page_bytes(key))
			if pdf is not None:
				pdf.close()
		sheets = (total + 1) // 2 if duplex else total
		return total, sheets

	def print_pages(
		self,
		source: PageSource,
		indexes: list[int],
		opts: PrintOptions,
		job_name: str,
		progress: ProgressFn = _quiet,
		wait: bool = True,
	) -> JobResult:
		fmt = self.caps.page_format
		if fmt is None:
			return JobResult(job_id=None, state="not sent", message=NO_PAGE_FORMAT)
		with tempfile.TemporaryDirectory(prefix="email-print-job-") as tmp:
			job = Path(tmp) / ("job" + EXTENSIONS[fmt])
			pages, sheets = self.build_pages(source, indexes, opts, job, progress)
			progress(f"Sending {pages} page{'s' if pages != 1 else ''} to the printer")
			result = self._submit(job, fmt, opts, job_name)
		result.pages, result.sheets = pages, sheets
		return self.wait(result, progress) if wait and result.job_id else result

	def print_jpeg(
		self, data: bytes, opts: PrintOptions, job_name: str, progress: ProgressFn = _quiet, wait: bool = True
	) -> JobResult:
		if JPEG not in self.caps.formats:
			raise ipp.IPPError("this printer doesn't accept JPEG pictures")
		with tempfile.TemporaryDirectory(prefix="email-print-job-") as tmp:
			path = Path(tmp) / "photo.jpg"
			path.write_bytes(data)
			progress("Sending the picture to the printer")
			result = self._submit(path, JPEG, opts, job_name)
		result.pages = result.sheets = max(1, opts.copies)
		return self.wait(result, progress) if wait and result.job_id else result

	def _submit(self, path: Path, fmt: str, opts: PrintOptions, job_name: str) -> JobResult:
		op = {"job-name": ipp.name(job_name[:200] or "email-print"), "document-format": ipp.mime(fmt)}
		size = path.stat().st_size
		for attempt in range(6):
			with open(path, "rb") as doc:
				resp = self.client.request(
					ipp.PRINT_JOB,
					op,
					self.job_attributes(opts, fmt),
					document=doc,
					document_length=size,
					timeout=300,
				)
			if resp.status == 0x0507:  # server-error-busy: printer is working on another job
				time.sleep(min(30, 5 * (attempt + 1)))
				continue
			break
		if not resp.ok:
			msg = ipp.first(resp.operation, "status-message", "") or f"status 0x{resp.status:04x}"
			return JobResult(job_id=None, state="aborted", message=f"the printer refused the job ({msg})")
		job_id = ipp.first(resp.job, "job-id")
		state = ipp.JOB_STATES.get(ipp.first(resp.job, "job-state", 3), "pending")
		return JobResult(job_id=job_id, state=state, reasons=resp.job.get("job-state-reasons", []))

	def wait(
		self, result: JobResult, progress: ProgressFn = _quiet, timeout: float = 900, stuck_after: float = 120
	) -> JobResult:
		"""Follow a job until it finishes, or until it's been stuck on a printer problem for a while."""
		start = time.monotonic()
		stuck_since: float | None = None
		last_note = ""
		while True:
			try:
				j = self.client.get_job_attributes(result.job_id)  # type: ignore[arg-type]
			except ipp.IPPError as e:
				if time.monotonic() - start > timeout:
					result.message = str(e)
					return result
				time.sleep(3)
				continue
			result.state = ipp.JOB_STATES.get(ipp.first(j, "job-state", 3), "unknown")
			result.reasons = j.get("job-state-reasons", [])
			if result.finished:
				return result
			try:
				problems = describe_reasons(self.status().reasons)
			except ipp.IPPError:
				problems = []
			result.printer_problems = problems
			note = f"Printer has {', '.join(problems)}" if problems else f"Job is {result.state}"
			if note != last_note:
				progress(note)
				last_note = note
			now = time.monotonic()
			if problems:
				stuck_since = stuck_since or now
				if now - stuck_since > stuck_after:
					result.message = "waiting for the printer: it has " + ", ".join(problems)
					return result
			else:
				stuck_since = None
			if now - start > timeout:
				result.message = "the printer is taking a long time to finish"
				return result
			time.sleep(2)


def _back_side_transform(sheet_back: str, tumble: bool) -> tuple[int, int]:
	"""(cross-feed, feed) flips for the back of each sheet, as the printer asks for them."""
	if sheet_back == "flipped":
		return (-1, 1) if tumble else (1, -1)
	if sheet_back == "rotated":
		return (1, 1) if tumble else (-1, -1)
	if sheet_back == "manual-tumble":
		return (-1, -1) if tumble else (1, 1)
	return (1, 1)

"""Printing straight to an IPP Everywhere / AirPrint printer.

Documents are sent as PWG raster page images and photos as JPEGs, with the
job's options (sides, colour, quality, copies, paper type). Each job is then
followed until the printer says it's finished.
"""

from __future__ import annotations

import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from . import ipp, pwg
from .options import COLOR, DOUBLE, MONO, SINGLE, PrintOptions, help_text
from .render import LETTER, Media

PWG_RASTER = "image/pwg-raster"
JPEG = "image/jpeg"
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
		res = first(a, "pwg-raster-document-resolution-supported")
		dpis = [r[0] for r in a.get("pwg-raster-document-resolution-supported", []) if r[0] == r[1]]
		dpi = 600 if 600 in dpis else (max(dpis) if dpis else (res[0] if res else 300))
		copies = first(a, "copies-supported", (1, 1))
		caps = cls(
			name=first(a, "printer-dns-sd-name") or first(a, "printer-info") or first(a, "printer-name", "Printer"),
			make_model=first(a, "printer-make-and-model", ""),
			media=media,
			formats=set(a.get("document-format-supported", [])),
			raster_dpi=dpi,
			raster_types=set(a.get("pwg-raster-document-type-supported", [])),
			sheet_back=first(a, "pwg-raster-document-sheet-back", "normal"),
			sides=set(a.get("sides-supported", ["one-sided"])),
			color_modes=set(a.get("print-color-mode-supported", ["monochrome"])),
			qualities=set(a.get("print-quality-supported", [4])),
			media_types=set(a.get("media-type-supported", [])),
			max_copies=copies[1] if isinstance(copies, tuple) else 1,
			borderless=_borderless(a, media),
		)
		caps.photo_margins = _smallest_margins(a, media, caps.photo_media_type)
		return caps

	@property
	def photo_media_type(self) -> str | None:
		for t in ("photographic-glossy", "photographic", "com.canon-mtglossy"):
			if t in self.media_types:
				return t
		return next((t for t in sorted(self.media_types) if "photo" in t or "glossy" in t), None)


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

	def identify(self) -> None:
		"""Make the printer flash or beep, to check you have the right one."""
		self.client.request(ipp.IDENTIFY_PRINTER, {"identify-actions": [ipp.keyword("flash"), ipp.keyword("sound")]})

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
		if document_format == PWG_RASTER:
			attrs["sides"] = ipp.keyword(self._sides(opts))
		else:
			attrs["sides"] = ipp.keyword(SINGLE)
			# A borderless photo is already trimmed to the paper's shape, so "fill" crops nothing more.
			attrs["print-scaling"] = ipp.keyword("fill" if borderless else "fit")
			if opts.copies > 1:
				attrs["copies"] = ipp.integer(min(opts.copies, self.caps.max_copies))
		return attrs

	# Printing -------------------------------------------------------------

	def build_raster(
		self, source: PageSource, indexes: list[int], opts: PrintOptions, out_path: Path, progress: ProgressFn = _quiet
	) -> tuple[int, int]:
		"""Write a PWG raster file for these pages. Returns (pages written, sheets)."""
		caps = self.caps
		media = caps.media
		dpi = caps.raster_dpi
		channels = 3 if self._color_mode(opts) == "color" and "srgb_8" in caps.raster_types else 1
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

		back_xf = _back_side_transform(caps.sheet_back, tumble) if duplex else (1, 1)
		w, h = media.size_px(dpi)
		# Later copies reuse the pages encoded for the first one.
		encoded: dict[tuple[int | None, bool], bytes] = {}

		def page_bytes(index: int | None, back: bool) -> bytes:
			key = (index, back)
			if key in encoded:
				return encoded[key]
			if index is None:
				img = np.full((h, w, channels), 255, dtype=np.uint8)
			else:
				progress(f"Preparing page {index + 1}")
				img = source.render(index, media, dpi, channels)
			if back and back_xf == (-1, -1):
				img = img[::-1, ::-1]
			elif back and back_xf == (1, -1):
				img = img[::-1, :]
			elif back and back_xf == (-1, 1):
				img = img[:, ::-1]
			data = pwg.encode_bitmap(np.ascontiguousarray(img))
			if copies > 1:
				encoded[key] = data
			return data

		with open(out_path, "wb") as f:
			f.write(pwg.SYNC)
			for pos, index in enumerate(sequence):
				back = duplex and pos % 2 == 1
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
				f.write(header.pack())
				f.write(page_bytes(index, back))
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
		if PWG_RASTER not in self.caps.formats:
			raise ipp.IPPError("this printer doesn't accept PWG raster page images")
		with tempfile.TemporaryDirectory(prefix="email-print-job-") as tmp:
			raster = Path(tmp) / "job.pwg"
			pages, sheets = self.build_raster(source, indexes, opts, raster, progress)
			progress(f"Sending {pages} page{'s' if pages != 1 else ''} to the printer")
			result = self._submit(raster, PWG_RASTER, opts, job_name)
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

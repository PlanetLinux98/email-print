"""Preparing a file for printing and printing it: the step shared by the
command line and (later) the mailbox watcher."""

from __future__ import annotations

import io
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import render
from .options import COLOR, MONO, SINGLE, PrintOptions
from .printer import JPEG, NO_PAGE_FORMAT, JobResult, PageSource, Printer, ProgressFn, _quiet
from .render import RenderError


@dataclass
class PrintItem:
	name: str
	source: PageSource | None = None  # documents, and photos as a page for printers that don't take JPEGs
	jpeg: bytes | None = None  # photos
	borderless: bool = False  # a photo printed to the edges of the paper
	indexes: list[int] = field(default_factory=list)
	total_pages: int = 0
	missing: list[int] = field(default_factory=list)

	@property
	def is_photo(self) -> bool:
		return self.jpeg is not None

	@property
	def one_sided(self) -> bool:
		"""Photos, and single pages: printed double-sided, each copy would go back through
		the printer for a blank back."""
		return self.is_photo or len(self.indexes) == 1

	def close(self) -> None:
		if self.source is not None and hasattr(self.source, "close"):
			self.source.close()

	def describe(self) -> str:
		if self.is_photo:
			return f"{self.name} (picture)"
		n = len(self.indexes)
		text = f"{self.name} ({n} page{'s' if n != 1 else ''}"
		if n != self.total_pages:
			text += f" of {self.total_pages}"
		text += ")"
		if self.missing:
			text += f"; it has no page {', '.join(map(str, self.missing))}"
		return text


def _kind(path: Path) -> str:
	ext = path.suffix.lower()
	for kind, types in (
		("pdf", render.PDF_TYPES),
		("photo", render.IMAGE_TYPES),
		("text", render.TEXT_TYPES),
		("html", render.HTML_TYPES),
		("office", render.OFFICE_TYPES),
	):
		if ext in types:
			return kind
	with open(path, "rb") as f:
		head = f.read(16)
	if head.startswith(b"%PDF"):
		return "pdf"
	from PIL import Image

	try:
		with Image.open(path):
			return "photo"
	except Exception:  # noqa: BLE001 - Pillow raises many types for non-images
		return "unknown"


def prepare(
	path: Path,
	opts: PrintOptions,
	printer: Printer,
	workdir: Path,
	name: str | None = None,
	browser: str | None = None,
	office: str | None = None,
) -> PrintItem:
	"""Turn a file into something the printer can take. Raises RenderError with a reason."""
	name = name or path.name
	media = printer.caps.media
	dpi = printer.caps.raster_dpi
	kind = _kind(path)
	if kind == "photo":
		if JPEG not in printer.caps.formats and printer.caps.page_format is None:
			raise RenderError(NO_PAGE_FORMAT)
		borderless = printer.borderless(opts)
		photo_media = printer.photo_media(opts)
		jpeg = render.prepare_photo(path, photo_media, dpi, gray=opts.color == MONO, borderless=borderless)
		page = render.PhotoPage(jpeg, photo_media)
		return PrintItem(name, source=page, jpeg=jpeg, borderless=borderless, indexes=[0], total_pages=1)
	if printer.caps.page_format is None:
		raise RenderError(NO_PAGE_FORMAT)
	if kind == "pdf":
		source: PageSource = render.PdfDocument(path)
	elif kind == "text":
		source = render.TextDocument(render.read_text(path), media, dpi)
	elif kind == "html":
		from . import webpage

		out = workdir / (path.stem + ".pdf")
		webpage.html_file_to_pdf(path, out, media, browser)
		source = render.PdfDocument(out)
	elif kind == "office":
		source = render.PdfDocument(render.office_to_pdf(path, workdir, office))
	else:
		ext = path.suffix.lower() or "this kind of"
		raise RenderError(f"{ext} files can't be printed")
	total = len(source)
	if total == 0:
		raise RenderError("it has no pages")
	if opts.pages:
		indexes, missing = opts.pages.resolve(total)
		if not indexes:
			raise RenderError(
				f"it has only {total} page{'s' if total != 1 else ''}, so none of the pages asked for exist"
			)
	else:
		indexes, missing = list(range(total)), []
	return PrintItem(name, source=source, indexes=indexes, total_pages=total, missing=missing)


def as_jpeg(printer: Printer, item: PrintItem) -> bool:
	"""Whether this item goes to the printer as a JPEG, rather than as pages."""
	return item.is_photo and JPEG in printer.caps.formats


def page_options(item: PrintItem, opts: PrintOptions) -> PrintOptions:
	"""The options for printing an item as pages: photos and single pages are printed one-sided."""
	return replace(opts, sides=SINGLE) if item.one_sided else opts


def print_item(
	printer: Printer,
	item: PrintItem,
	opts: PrintOptions,
	job_name: str,
	progress: ProgressFn = _quiet,
	wait: bool = True,
) -> JobResult:
	if as_jpeg(printer, item):
		return printer.print_jpeg(item.jpeg, opts, job_name, progress, wait)  # type: ignore[arg-type]
	return printer.print_pages(item.source, item.indexes, page_options(item, opts), job_name, progress, wait)  # type: ignore[arg-type]


def preview_pdf(
	items: list[PrintItem], printer: Printer, opts: PrintOptions, max_pages: int = 10, dpi: int = 200
) -> tuple[bytes, int, int]:
	"""A PDF of the pages as they'd print (one copy): (pdf, pages shown, pages in total)."""
	from PIL import Image, ImageOps

	media = printer.caps.media
	channels = 3 if printer.effective(opts).color == COLOR else 1
	size = media.size_px(dpi)
	total = sum(1 if i.is_photo else len(i.indexes) for i in items)
	pages: list[Image.Image] = []
	for item in items:
		if len(pages) >= max_pages:
			break
		if item.is_photo:
			with Image.open(io.BytesIO(item.jpeg)) as photo:  # type: ignore[arg-type]
				if item.borderless:  # already trimmed to the paper's shape
					pages.append(photo.convert("RGB").resize(size, Image.Resampling.LANCZOS))
					continue
				left, top, right, bottom = printer.photo_media(opts).printable_px(dpi)
				fitted = ImageOps.contain(photo.convert("RGB"), (right - left, bottom - top))
			page = Image.new("RGB", size, "white")
			page.paste(fitted, (left + (right - left - fitted.width) // 2, top + (bottom - top - fitted.height) // 2))
			pages.append(page)
			continue
		# PDFs can be drawn at the preview size; text is laid out for the printer's resolution.
		pdf = isinstance(item.source, render.PdfDocument)
		at = dpi if pdf else printer.caps.raster_dpi
		for index in item.indexes[: max_pages - len(pages)]:
			arr = item.source.render(index, media, at, channels)  # type: ignore[union-attr]
			img = Image.fromarray(arr[:, :, 0] if arr.shape[2] == 1 else arr)
			pages.append(img if img.size == size else img.resize(size, Image.Resampling.LANCZOS))
	buf = io.BytesIO()
	pages[0].save(buf, "PDF", save_all=True, append_images=pages[1:], resolution=dpi, quality=85)
	return buf.getvalue(), len(pages), total

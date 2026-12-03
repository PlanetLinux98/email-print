"""Preparing a file for printing and printing it: the step shared by the
command line and (later) the mailbox watcher."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import render
from .options import MONO, PrintOptions
from .printer import JobResult, PageSource, Printer, ProgressFn, _quiet
from .render import RenderError


@dataclass
class PrintItem:
	name: str
	source: PageSource | None = None  # documents
	jpeg: bytes | None = None  # photos
	indexes: list[int] = field(default_factory=list)
	total_pages: int = 0
	missing: list[int] = field(default_factory=list)

	@property
	def is_photo(self) -> bool:
		return self.jpeg is not None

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
		return PrintItem(name, jpeg=render.prepare_photo(path, media, dpi, gray=opts.color == MONO))
	if kind == "pdf":
		source: PageSource = render.PdfDocument(path)
	elif kind == "text":
		source = render.TextDocument(render.read_text(path), media, dpi)
	elif kind == "html":
		out = workdir / (path.stem + ".pdf")
		render.html_to_pdf(path, out, browser)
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


def print_item(
	printer: Printer,
	item: PrintItem,
	opts: PrintOptions,
	job_name: str,
	progress: ProgressFn = _quiet,
	wait: bool = True,
) -> JobResult:
	if item.is_photo:
		return printer.print_jpeg(item.jpeg, opts, job_name, progress, wait)  # type: ignore[arg-type]
	return printer.print_pages(item.source, item.indexes, opts, job_name, progress, wait)  # type: ignore[arg-type]

"""What the program does with printers that can do less (or more) than the Canon."""

import io

import pypdfium2
import pytest
from PIL import Image

from emailprint import jobs
from emailprint.options import PrintOptions, help_text, parse_subject
from emailprint.printer import Capabilities, Printer
from emailprint.render import LETTER


def printer_with(**caps) -> Printer:
	"""A printer with the given capabilities, without asking a real one."""
	base = {
		"name": "Office Laser",
		"make_model": "",
		"media": LETTER,
		"formats": {"image/pwg-raster"},
		"raster_dpi": 600,
		"raster_types": {"sgray_8"},
		"sheet_back": "normal",
		"sides": {"one-sided"},
		"color_modes": {"monochrome"},
		"qualities": {4},
		"media_types": {"stationery"},
		"max_copies": 99,
	}
	p = Printer("ipp://localhost:1/ipp/print")
	p._caps = Capabilities(**(base | caps))
	return p


def test_basic_black_and_white_printer():
	p = printer_with()
	assert set(p.unsupported_options()) == {"colour", "double", "draft", "high", "photo"}
	assert p.effective(PrintOptions()).describe() == "greyscale, one-sided, normal quality"
	text = p.help_text(PrintOptions())
	assert "With no words added, emails print like this: greyscale, one-sided, normal quality." in text
	supported, heading, rest = text.partition("Not supported on Office Laser")
	assert heading
	assert "#colour" not in supported and "#duplex" not in supported and "#photo" not in supported
	assert "#bw, #grey or #mono: print in greyscale" in supported
	assert "#colour or #color: prints in greyscale, as this printer has no colour" in rest
	assert "#photo: this printer has no photo paper setting, so it prints one-sided at normal quality" in rest
	# Unsupported options keep the order of the full list.
	assert rest.index("#colour") < rest.index("#double") < rest.index("#draft") < rest.index("#photo")


def test_printer_that_can_do_everything():
	p = printer_with(
		sides={"one-sided", "two-sided-long-edge"},
		color_modes={"color", "monochrome"},
		qualities={3, 4, 5},
		media_types={"stationery", "photographic"},
	)
	assert p.unsupported_options() == {}
	assert "Not supported" not in p.help_text(PrintOptions())
	assert p.effective(parse_subject("#photo").options).describe() == "colour, one-sided, high quality, photo paper"


def test_photo_without_a_photo_paper_setting():
	p = printer_with(color_modes={"color"}, qualities={3, 4, 5})
	assert p.effective(parse_subject("#photo").options).describe() == "colour, one-sided, high quality"
	assert "prints one-sided at best quality" in p.unsupported_options()["photo"]


def test_generic_help_has_every_option_and_no_printer_section():
	text = help_text()
	for word in ("#colour", "#bw", "#double", "#single", "#draft", "#best", "#photo", "#copies2", "#pages5-", "#body"):
		assert word in text
	assert "Not supported" not in text


# Borderless photos ---------------------------------------------------------------------------


def _col(w: int, h: int, margin: int, media_type: str = "photographic") -> dict:
	return {
		"media-size": [{"x-dimension": [w], "y-dimension": [h]}],
		"media-top-margin": [margin],
		"media-bottom-margin": [margin],
		"media-left-margin": [margin],
		"media-right-margin": [margin],
		"media-type": [media_type],
	}


def _attributes(database: list[dict]) -> dict:
	return {
		"printer-dns-sd-name": ["Photo Printer"],
		"media-col-ready": [_col(21590, 27940, 300, "stationery")],
		"media-col-database": database,
	}


def test_borderless_is_read_from_the_paper_list():
	# Like a PIXMA: letter can be printed with no margins.
	assert Capabilities.from_attributes(_attributes([_col(21590, 27940, 300), _col(21590, 27940, 0)])).borderless
	# Like the MAXIFY GX2020: 5 mm is the least it allows.
	assert not Capabilities.from_attributes(_attributes([_col(21590, 27940, 500)])).borderless
	# Borderless only on other paper sizes doesn't count.
	assert not Capabilities.from_attributes(_attributes([_col(10160, 15240, 0), _col(21590, 27940, 300)])).borderless


def photo_printer(borderless: bool) -> Printer:
	return printer_with(
		formats={"image/pwg-raster", "image/jpeg"},
		color_modes={"color", "monochrome"},
		qualities={3, 4, 5},
		media_types={"stationery", "photographic"},
		borderless=borderless,
	)


def _margins(attrs: dict) -> list[int]:
	col = attrs["media-col"].value
	return [col[f"media-{side}-margin"].value for side in ("top", "bottom", "left", "right")]


def test_photo_word_prints_photos_borderless_where_the_printer_can():
	photo = parse_subject("#photo").options
	p = photo_printer(True)
	attrs = p.job_attributes(photo, "image/jpeg")
	assert _margins(attrs) == [0, 0, 0, 0] and attrs["print-scaling"].value == "fill"
	# Documents, and photos without #photo, keep their margins.
	assert _margins(p.job_attributes(photo, "image/pwg-raster")) == [500] * 4
	plain = p.job_attributes(PrintOptions(), "image/jpeg")
	assert _margins(plain) == [500] * 4 and plain["print-scaling"].value == "fit"
	# A printer that can't print borderless keeps its margins with #photo too.
	assert _margins(photo_printer(False).job_attributes(photo, "image/jpeg")) == [500] * 4


def test_help_mentions_borderless_only_where_it_happens():
	assert "photos fill the paper to its edges" in photo_printer(True).help_text(PrintOptions())
	assert "photos fill the paper to its edges" not in photo_printer(False).help_text(PrintOptions())
	assert "#photo: when photo paper is loaded" in photo_printer(False).help_text(PrintOptions())


def _preview_corner(item, printer: Printer) -> tuple[int, int, int]:
	data, _, _ = jobs.preview_pdf([item], printer, parse_subject("#photo").options, dpi=50)
	return pypdfium2.PdfDocument(data)[0].render(scale=50 / 72).to_pil().convert("RGB").getpixel((1, 1))


def test_borderless_photo_is_trimmed_to_the_paper_and_fills_the_preview(tmp_path):
	path = tmp_path / "wide.jpg"
	Image.new("RGB", (4000, 2000), (200, 30, 30)).save(path)  # 2:1, much wider than letter
	photo = parse_subject("#photo").options

	edge = photo_printer(True)
	item = jobs.prepare(path, photo, edge, tmp_path)
	assert item.borderless
	with Image.open(io.BytesIO(item.jpeg)) as im:
		# Turned to portrait and trimmed to letter's shape (8.5 x 11).
		assert abs(im.width / im.height - 8.5 / 11) < 0.01
	red, green, _ = _preview_corner(item, edge)
	assert red > 150 and green < 100  # the photo reaches the corner

	margins = photo_printer(False)
	item = jobs.prepare(path, photo, margins, tmp_path)
	assert not item.borderless
	assert _preview_corner(item, margins) == (255, 255, 255)


def test_smallest_margins_for_photos_are_read_from_the_paper_list():
	# A printer whose usual margins (from media-col-ready) are 3 mm but can go to 1.5 mm on photo paper.
	caps = Capabilities.from_attributes(
		_attributes(
			[
				_col(21590, 27940, 300, "stationery"),
				_col(21590, 27940, 100, "stationery"),
				_col(21590, 27940, 150, "photographic"),
				_col(10160, 15240, 50, "photographic"),
			]
		)
		| {"media-type-supported": ["stationery", "photographic"]}
	)
	assert caps.photo_margins == (150, 150, 150, 150)  # photo paper entries first, this paper size only
	assert not caps.borderless
	# Like the MAXIFY GX2020: its usual margins are already its smallest.
	assert Capabilities.from_attributes(_attributes([_col(21590, 27940, 500)])).photo_margins == (500, 500, 500, 500)


def test_photo_word_uses_the_smallest_margins_where_borderless_isnt_possible():
	p = printer_with(
		formats={"image/pwg-raster", "image/jpeg"},
		media_types={"stationery", "photographic"},
		photo_margins=(300, 340, 340, 300),
	)
	photo = parse_subject("#photo").options
	assert _margins(p.job_attributes(photo, "image/jpeg")) == [300, 300, 340, 340]
	assert p.job_attributes(photo, "image/jpeg")["print-scaling"].value == "fit"
	# Documents, and photos without #photo, keep the usual margins.
	assert _margins(p.job_attributes(photo, "image/pwg-raster")) == [500] * 4
	assert _margins(p.job_attributes(PrintOptions(), "image/jpeg")) == [500] * 4
	# Margins larger than the usual ones are never used.
	wider = printer_with(formats={"image/jpeg"}, photo_margins=(800, 800, 800, 800))
	assert _margins(wider.job_attributes(photo, "image/jpeg")) == [500] * 4


# Page formats ---------------------------------------------------------------------------------


def described(**attributes) -> Capabilities:
	return Capabilities.from_attributes({k.replace("_", "-"): v for k, v in attributes.items()})


def test_pwg_raster_is_preferred_then_apple_raster_then_pdf():
	everything = ["application/pdf", "image/urf", "image/pwg-raster", "image/jpeg"]
	assert described(document_format_supported=everything).page_format == "image/pwg-raster"
	assert described(document_format_supported=everything[:2]).page_format == "image/urf"
	assert described(document_format_supported=["application/pdf"]).page_format == "application/pdf"
	assert described(document_format_supported=["image/jpeg"]).page_format is None


def test_apple_raster_settings_come_from_urf_supported():
	caps = described(
		document_format_supported=["image/urf", "image/jpeg"],
		urf_supported=["V1.4", "CP1", "PQ3-4-5", "RS300-600", "SRGB24", "W8", "DM2", "IS1"],
	)
	assert (caps.raster_dpi, caps.raster_types, caps.sheet_back) == (600, {"srgb_8", "sgray_8"}, "flipped")
	caps = described(document_format_supported=["image/urf"], urf_supported=["V1.4", "RS300", "W8", "DM4"])
	assert (caps.raster_dpi, caps.raster_types, caps.sheet_back) == (300, {"sgray_8"}, "manual-tumble")
	# No duplex mode listed: the back is printed as it is.
	assert described(document_format_supported=["image/urf"], urf_supported=["RS600", "W8"]).sheet_back == "normal"


def test_resolution_is_600_dpi_where_possible_and_never_needlessly_large():
	pwg = ["image/pwg-raster"]
	res = "pwg_raster_document_resolution_supported"
	assert described(document_format_supported=pwg, **{res: [(300, 300, 3), (600, 600, 3)]}).raster_dpi == 600
	assert described(document_format_supported=pwg, **{res: [(300, 300, 3), (1200, 1200, 3)]}).raster_dpi == 300
	assert described(document_format_supported=pwg, **{res: [(1200, 1200, 3)]}).raster_dpi == 1200
	pdf = ["application/pdf"]
	printer_res = [(600, 600, 3), (1200, 1200, 3), (236, 236, 4)]  # the last is in dots per centimetre
	assert described(document_format_supported=pdf, printer_resolution_supported=printer_res).raster_dpi == 600
	assert described(document_format_supported=pdf).raster_dpi == 300  # not said: a safe guess


def test_pdf_page_colours_follow_the_printers_colour_modes():
	pdf = ["application/pdf"]
	assert described(
		document_format_supported=pdf, print_color_mode_supported=["color", "monochrome"]
	).raster_types == {
		"srgb_8",
		"sgray_8",
	}
	assert described(document_format_supported=pdf).raster_types == {"sgray_8"}


def test_pdf_jobs_arent_scaled_and_keep_their_sides():
	p = printer_with(formats={"application/pdf"}, sides={"one-sided", "two-sided-long-edge"})
	attrs = p.job_attributes(parse_subject("#double #copies3").options, "application/pdf")
	assert attrs["print-scaling"].value == "none"  # the page images already fill the paper
	assert attrs["sides"].value == "two-sided-long-edge"
	assert "copies" not in attrs  # the copies are in the PDF, each starting on a new sheet


def test_a_printer_with_no_page_format_says_so(tmp_path):
	pdf = tmp_path / "doc.pdf"
	Image.new("RGB", (85, 110), "white").save(pdf)
	photo = tmp_path / "photo.png"
	Image.new("RGB", (60, 40), "red").save(photo)
	opts = PrintOptions()

	jpeg_only = printer_with(formats={"image/jpeg"})
	assert "documents can't print on it" in jpeg_only.caps.sends()
	with pytest.raises(jobs.RenderError, match="doesn't take PWG raster, Apple raster or PDF"):
		jobs.prepare(pdf, opts, jpeg_only, tmp_path)
	assert jobs.prepare(photo, opts, jpeg_only, tmp_path).jpeg  # photos still print, as JPEGs

	neither = printer_with(formats={"application/postscript"})
	with pytest.raises(jobs.RenderError, match="doesn't take PWG raster, Apple raster or PDF"):
		jobs.prepare(photo, opts, neither, tmp_path)
	result = neither.print_pages(None, [0], opts, "job")  # type: ignore[arg-type]
	assert not result.ok and "doesn't take" in result.message


# Flash and beep ----------------------------------------------------------------------


def identify_with(monkeypatch, fail_from: int | None = None):
	"""A printer whose identify requests are recorded; from request number fail_from on,
	the printer can't be reached."""
	from emailprint import ipp
	from emailprint import printer as printer_module

	p = Printer("ipp://localhost:1/ipp/print")
	sent, slept = [], []

	def request(operation, attrs=None, **kwargs):
		if fail_from is not None and len(sent) + 1 >= fail_from:
			raise ipp.IPPError("could not reach the printer")
		sent.append((operation, [v.value for v in attrs["identify-actions"]]))

	monkeypatch.setattr(p.client, "request", request)
	monkeypatch.setattr(printer_module.time, "sleep", slept.append)
	return p, sent, slept


def test_flash_and_beep_three_times_a_second_apart(monkeypatch):
	"""Printers often beep once, briefly, which is easy to miss."""
	from emailprint import ipp

	p, sent, slept = identify_with(monkeypatch)
	p.identify()
	assert sent == [(ipp.IDENTIFY_PRINTER, ["flash", "sound"])] * 3
	assert slept == [1.0, 1.0]


def test_a_repeat_that_fails_is_let_go(monkeypatch):
	p, sent, _ = identify_with(monkeypatch, fail_from=2)
	p.identify()  # it beeped once, which is what was asked
	assert len(sent) == 1


def test_a_printer_that_cant_be_reached_says_so(monkeypatch):
	from emailprint import ipp

	p, sent, slept = identify_with(monkeypatch, fail_from=1)
	with pytest.raises(ipp.IPPError):
		p.identify()
	assert sent == [] and slept == []

"""What the program does with printers that can do less (or more) than the Canon."""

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

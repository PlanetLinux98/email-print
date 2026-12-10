"""Where a PDF's pages land on the paper."""

import numpy as np
from PIL import Image, ImageDraw

from emailprint.render import LETTER, PdfDocument

DPI = 100  # Letter is 850 × 1100 pixels; its 5 mm margins are 20 pixels


def pdf_page(tmp_path, size_in: tuple[float, float], box_in: tuple[float, float, float, float]):
	"""A one-page PDF of the given size in inches, with a black box at (left, top, right, bottom) inches."""
	w, h = round(size_in[0] * 72), round(size_in[1] * 72)
	img = Image.new("L", (w, h), 255)
	ImageDraw.Draw(img).rectangle([round(v * 72) for v in box_in], fill=0)
	path = tmp_path / "page.pdf"
	img.save(path, "PDF", resolution=72)
	return PdfDocument(path)


def ink_box(page: np.ndarray) -> tuple[float, float, float, float]:
	"""left, top, right, bottom of what's drawn, in inches."""
	ys, xs = np.nonzero(page[:, :, 0] < 128)
	return xs.min() / DPI, ys.min() / DPI, (xs.max() + 1) / DPI, (ys.max() + 1) / DPI


def assert_near(found, expected, within=0.03):
	assert np.allclose(found, expected, atol=within), f"{found} isn't {expected}"


def test_a_page_with_its_own_margins_prints_at_actual_size(tmp_path):
	# As a phone prints it: the document's 0.4 inch margins stay 0.4 inches.
	doc = pdf_page(tmp_path, (8.5, 11), (0.4, 0.4, 8.1, 10.6))
	page = doc.render(0, LETTER, DPI, 1)
	assert page.shape == (1100, 850, 1)
	assert_near(ink_box(page), (0.4, 0.4, 8.1, 10.6))


def test_a_page_drawn_to_the_edge_shrinks_to_fit_the_printable_area(tmp_path):
	doc = pdf_page(tmp_path, (8.5, 11), (0.05, 0.05, 8.45, 10.95))
	left, top, right, bottom = ink_box(doc.render(0, LETTER, DPI, 3))
	edge = 20 / DPI
	assert left >= edge and top >= edge and right <= 8.5 - edge and bottom <= 11 - edge
	assert right - left < 8.4  # smaller than it was


def test_an_a4_page_prints_at_actual_size_on_letter_paper_when_it_fits(tmp_path):
	# A4 is 8.27 × 11.69 inches; with 1 inch margins its contents fit on Letter, centred.
	doc = pdf_page(tmp_path, (8.27, 11.69), (1, 1, 7.27, 10.69))
	off_x, off_y = (8.5 - 8.27) / 2, (11 - 11.69) / 2
	assert_near(ink_box(doc.render(0, LETTER, DPI, 1)), (1 + off_x, 1 + off_y, 7.27 + off_x, 10.69 + off_y))


def test_a_page_much_bigger_than_the_paper_is_shrunk(tmp_path):
	# Legal paper, 8.5 × 14 inches, shrinks to fit even with wide margins.
	doc = pdf_page(tmp_path, (8.5, 14), (1, 1, 7.5, 13))
	left, top, right, bottom = ink_box(doc.render(0, LETTER, DPI, 1))
	assert bottom - top < 11 and right - left < 6.5


def test_landscape_pages_turn_to_fit_portrait_paper(tmp_path):
	doc = pdf_page(tmp_path, (11, 8.5), (0.5, 0.5, 10.5, 2))  # a band along the top
	left, top, right, bottom = ink_box(doc.render(0, LETTER, DPI, 1))
	assert bottom - top > 9.9 and right - left < 1.6  # now running down the page, at actual size

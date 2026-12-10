"""End-to-end printing against CUPS's virtual IPP Everywhere printer (ippeveprinter).

The virtual printer runs on localhost only, isn't announced on the network, and
keeps every job it receives, so the tests can decode exactly what was sent.
"""

import shutil
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pypdfium2
import pytest
from PIL import Image, ImageDraw

from emailprint import jobs, pwg
from emailprint.options import parse_subject
from emailprint.printer import Capabilities, Printer

ATTRS = """\
ATTR mimeMediaType document-format-supported image/pwg-raster,image/jpeg
ATTR keyword sides-supported one-sided,two-sided-long-edge,two-sided-short-edge
ATTR keyword pwg-raster-document-sheet-back rotated
ATTR resolution pwg-raster-document-resolution-supported 600dpi
ATTR keyword pwg-raster-document-type-supported srgb_8,sgray_8
ATTR keyword print-color-mode-supported auto,color,monochrome
ATTR enum print-quality-supported 3,4,5
ATTR keyword media-type-supported stationery,photographic
ATTR rangeOfInteger copies-supported 1-99
"""

pytestmark = pytest.mark.skipif(not shutil.which("ippeveprinter"), reason="needs CUPS's ippeveprinter")
# Run as each job's print command, so the virtual printer finishes jobs straight away instead of
# pretending to print for 5 to 15 seconds. It still keeps every job it receives.
TRUE = shutil.which("true") or "/bin/true"


def free_port() -> int:
	with socket.socket() as s:
		s.bind(("127.0.0.1", 0))
		return s.getsockname()[1]


@contextmanager
def ippeveprinter(root: Path, *options: str):
	"""Run a virtual printer with these options, keeping the jobs it receives in root/spool."""
	spool = root / "spool"
	spool.mkdir()
	port = free_port()
	proc = subprocess.Popen(
		[
			"ippeveprinter",
			"-k",
			"-r",
			"off",
			"-n",
			"localhost",
			"-p",
			str(port),
			"-d",
			str(spool),
			"-c",
			TRUE,
			*options,
		],
		cwd=root,
		stdout=subprocess.DEVNULL,
		stderr=subprocess.DEVNULL,
	)
	uri = f"ipp://localhost:{port}/ipp/print"
	try:
		for _ in range(50):
			try:
				Printer(uri).caps  # noqa: B018
				break
			except Exception:  # noqa: BLE001
				time.sleep(0.1)
		yield Printer(uri), spool
	finally:
		proc.terminate()
		proc.wait(timeout=10)


@pytest.fixture(scope="module")
def virtual(tmp_path_factory):
	"""A colour, two-sided printer that takes PWG raster, and wants the backs of sheets rotated."""
	root = tmp_path_factory.mktemp("ippeve")
	(root / "attrs.conf").write_text(ATTRS)
	with ippeveprinter(root, "-a", str(root / "attrs.conf"), "Virtual Test Printer") as printer:
		yield printer


@pytest.fixture(scope="module")
def pdf_printer(tmp_path_factory):
	"""A greyscale, two-sided printer that takes only PDF and JPEG."""
	root = tmp_path_factory.mktemp("ippeve-pdf")
	with ippeveprinter(root, "-2", "-f", "application/pdf,image/jpeg", "Virtual PDF Printer") as printer:
		yield printer


@pytest.fixture(scope="module")
def urf_printer(tmp_path_factory):
	"""A greyscale, two-sided printer that takes only Apple raster (URF)."""
	root = tmp_path_factory.mktemp("ippeve-urf")
	with ippeveprinter(root, "-2", "-f", "image/urf", "Virtual AirPrint Printer") as printer:
		yield printer


def described_as(printer: Printer, **attributes: list) -> Printer:
	"""The same virtual printer, describing itself with these attributes instead. It keeps
	whatever it's sent without checking, so this shows what's sent to such a printer."""
	attrs = printer.client.get_printer_attributes() | {k.replace("_", "-"): v for k, v in attributes.items()}
	other = Printer(printer.uri)
	other._caps = Capabilities.from_attributes(attrs)
	return other


def make_pdf(path: Path, pages: int) -> None:
	"""A PDF whose page k has a black square in its top-left corner and k grey bars."""
	images = []
	for k in range(1, pages + 1):
		im = Image.new("RGB", (850, 1100), "white")
		d = ImageDraw.Draw(im)
		d.rectangle([0, 0, 120, 120], fill="black")
		for b in range(k):
			d.rectangle([200 + b * 60, 500, 240 + b * 60, 700], fill=(128, 128, 128))
		images.append(im)
	images[0].save(path, save_all=True, append_images=images[1:], resolution=100)


def spooled(spool: Path, job_id: int) -> Path:
	matches = [
		p
		for p in spool.iterdir()
		if (p.name.startswith(f"{job_id}-") or p.name.startswith(f"{job_id:05d}")) and p.suffix != ".prn"
	]
	assert matches, f"job {job_id} not found in {list(spool.iterdir())}"
	return matches[0]


def bars(img: np.ndarray) -> int:
	"""Count grey bars along the row through the middle of the bars."""
	gray = img.mean(axis=2) if img.shape[2] == 3 else img[:, :, 0].astype(float)
	h = gray.shape[0]
	rows = gray[int(h * 0.45) : int(h * 0.62)]
	is_bar = (rows.min(axis=0) > 80) & (rows.min(axis=0) < 180)
	return int(np.count_nonzero(np.diff(is_bar.astype(int)) == 1))


def corner(img: np.ndarray) -> str:
	"""Which corner the black square ended up in."""
	gray = img.mean(axis=2)
	h, w = gray.shape
	quads = {
		"top-left": gray[: h // 4, : w // 4],
		"top-right": gray[: h // 4, -w // 4 :],
		"bottom-left": gray[-h // 4 :, : w // 4],
		"bottom-right": gray[-h // 4 :, -w // 4 :],
	}
	return min(quads, key=lambda q: quads[q].mean())


def print_file(printer, tmp_path, path, subject):
	opts = parse_subject(subject).options
	item = jobs.prepare(path, opts, printer, tmp_path)
	try:
		return jobs.print_item(printer, item, opts, path.name), item
	finally:
		item.close()


def test_double_sided_pages_and_back_side_rotation(virtual, tmp_path):
	printer, spool = virtual
	pdf = tmp_path / "doc.pdf"
	make_pdf(pdf, 3)
	result, _ = print_file(printer, tmp_path, pdf, "#double")
	assert result.ok, result
	assert (result.pages, result.sheets) == (3, 2)
	pages = pwg.decode(spooled(spool, result.job_id).read_bytes())
	assert len(pages) == 3
	assert [bars(img) for _, img in pages] == [1, 2, 3]
	# The printer wants the back of each sheet rotated: page 2's square moves to the bottom right.
	assert [corner(img) for _, img in pages] == ["top-left", "bottom-right", "top-left"]
	assert pages[1][0]["transforms"] == (-1, -1) and pages[0][0]["transforms"] == (1, 1)
	assert all(info["duplex"] == 1 and info["total_pages"] == 3 for info, _ in pages)
	assert all(info["color_space"] == pwg.CSPACE_SRGB for info, _ in pages)


def test_single_sided_greyscale_page_selection(virtual, tmp_path):
	printer, spool = virtual
	pdf = tmp_path / "doc.pdf"
	make_pdf(pdf, 7)
	result, item = print_file(printer, tmp_path, pdf, "#single #bw #pages1,3,5-6,9")
	assert result.ok, result
	assert item.missing == [9]
	pages = pwg.decode(spooled(spool, result.job_id).read_bytes())
	assert [bars(img) for _, img in pages] == [1, 3, 5, 6]
	assert all(corner(img) == "top-left" for _, img in pages)
	assert all(info["duplex"] == 0 and info["color_space"] == pwg.CSPACE_SGRAY for info, _ in pages)


def test_copies_start_on_a_fresh_sheet(virtual, tmp_path):
	printer, spool = virtual
	pdf = tmp_path / "doc.pdf"
	make_pdf(pdf, 3)
	result, _ = print_file(printer, tmp_path, pdf, "#copies2")
	assert result.ok, result
	pages = pwg.decode(spooled(spool, result.job_id).read_bytes())
	# copy 1: pages 1-3 plus a blank back; copy 2: pages 1-3
	assert [bars(img) for _, img in pages] == [1, 2, 3, 0, 1, 2, 3]
	assert (result.pages, result.sheets) == (7, 4)


def test_copies_of_one_page_print_one_sided(virtual, tmp_path):
	# Double-sided, each copy would go back through the printer for a blank back.
	printer, spool = virtual
	pdf = tmp_path / "doc.pdf"
	make_pdf(pdf, 1)
	result, _ = print_file(printer, tmp_path, pdf, "#double #copies2")
	assert result.ok, result
	pages = pwg.decode(spooled(spool, result.job_id).read_bytes())
	assert [bars(img) for _, img in pages] == [1, 1]
	assert all(info["duplex"] == 0 for info, _ in pages)
	assert (result.pages, result.sheets) == (2, 2)


def test_photo_quality_and_paper_type_reach_the_raster(virtual, tmp_path):
	printer, spool = virtual
	pdf = tmp_path / "doc.pdf"
	make_pdf(pdf, 1)
	result, _ = print_file(printer, tmp_path, pdf, "#photo #single")
	assert result.ok, result
	((info, _),) = pwg.decode(spooled(spool, result.job_id).read_bytes())
	assert info["quality"] == 5
	assert info["media_type"] == "photographic"


def test_text_file(virtual, tmp_path):
	printer, spool = virtual
	txt = tmp_path / "notes.txt"
	txt.write_text("\n".join(f"line {i}" for i in range(200)))
	result, item = print_file(printer, tmp_path, txt, "#single")
	assert result.ok, result
	assert item.total_pages == 5  # 47 lines of 11-point text per page
	assert len(pwg.decode(spooled(spool, result.job_id).read_bytes())) == 5


def test_unprintable_file_gives_a_reason(virtual, tmp_path):
	printer, _ = virtual
	bad = tmp_path / "archive.xyz"
	bad.write_bytes(b"\x00\x01binary")
	with pytest.raises(jobs.RenderError, match="can't be printed"):
		jobs.prepare(bad, parse_subject("").options, printer, tmp_path)


def test_pages_that_dont_exist(virtual, tmp_path):
	printer, _ = virtual
	pdf = tmp_path / "doc.pdf"
	make_pdf(pdf, 2)
	with pytest.raises(jobs.RenderError, match="only 2 pages"):
		jobs.prepare(pdf, parse_subject("#pages5-9").options, printer, tmp_path)


# Printers that don't take PWG raster ---------------------------------------------------------


def test_apple_raster_for_airprint_printers(urf_printer, tmp_path):
	printer, spool = urf_printer
	urf = described_as(
		printer,
		urf_supported=["V1.4", "CP1", "PQ3-4-5", "RS300-600", "SRGB24", "W8", "DM3"],
		print_color_mode_supported=["auto", "color", "monochrome"],
	)
	assert urf.caps.page_format == "image/urf" and urf.caps.raster_dpi == 600
	pdf = tmp_path / "doc.pdf"
	make_pdf(pdf, 3)
	result, _ = print_file(urf, tmp_path, pdf, "#double")
	assert result.ok, result
	assert (result.pages, result.sheets) == (3, 2)
	pages = pwg.decode_urf(spooled(spool, result.job_id).read_bytes())
	assert [bars(img) for _, img in pages] == [1, 2, 3]
	# DM3 asks for the back of each sheet rotated, as the PWG printer above does.
	assert [corner(img) for _, img in pages] == ["top-left", "bottom-right", "top-left"]
	assert all(i["duplex"] == pwg.URF_LONG_EDGE and i["color_space"] == pwg.URF_SRGB for i, _ in pages)
	assert all((i["dpi"], i["pages_in_file"], i["quality"]) == (600, 3, 4) for i, _ in pages)


def test_apple_raster_greyscale_printer_as_it_describes_itself(urf_printer, tmp_path):
	printer, spool = urf_printer
	assert printer.caps.sends() == "Documents are sent as Apple raster (URF) at 600 dpi; photos as pages too."
	assert printer.caps.sheet_back == "normal" and printer.caps.raster_types == {"sgray_8"}
	pdf = tmp_path / "doc.pdf"
	make_pdf(pdf, 3)
	result, _ = print_file(printer, tmp_path, pdf, "#double #copies2")
	assert result.ok, result
	pages = pwg.decode_urf(spooled(spool, result.job_id).read_bytes())
	assert [bars(img) for _, img in pages] == [1, 2, 3, 0, 1, 2, 3]
	assert all(corner(img) == "top-left" for i, (_, img) in enumerate(pages) if i != 3)  # backs aren't turned
	assert all(i["duplex"] == pwg.URF_LONG_EDGE and i["color_space"] == pwg.URF_SGRAY for i, _ in pages)


def test_photo_goes_as_a_page_to_a_printer_without_jpeg(urf_printer, tmp_path):
	printer, spool = urf_printer
	urf = described_as(
		printer, urf_supported=["V1.4", "RS600", "SRGB24", "W8", "DM1"], print_color_mode_supported=["color"]
	)
	photo = tmp_path / "photo.png"
	Image.new("RGB", (1200, 800), (200, 30, 30)).save(photo)
	result, item = print_file(urf, tmp_path, photo, "#double")
	assert result.ok, result
	assert item.describe() == "photo.png (picture)"
	((info, img),) = pwg.decode_urf(spooled(spool, result.job_id).read_bytes())
	assert info["duplex"] == pwg.URF_ONE_SIDED  # photos print on one side
	assert img.shape[:2] == (6600, 5100)  # the whole letter page at 600 dpi
	red, green, _ = img[3300, 2550]
	assert red > 150 and green < 100  # the photo is in the middle
	assert tuple(img[10, 10]) == (255, 255, 255)  # and the margin is white


def test_pdf_for_printers_that_take_only_pdf(pdf_printer, tmp_path):
	printer, spool = pdf_printer
	assert printer.caps.page_format == "application/pdf"
	pdf = tmp_path / "doc.pdf"
	make_pdf(pdf, 3)
	result, _ = print_file(printer, tmp_path, pdf, "#double #copies2")
	assert result.ok, result
	assert (result.pages, result.sheets) == (7, 4)
	data = spooled(spool, result.job_id).read_bytes()
	assert data.count(b"/Subtype /Image") == 4  # pages 1-3 and the blank back, each kept once
	sent = pypdfium2.PdfDocument(data)
	assert [sent[i].get_size() for i in range(len(sent))] == [(612, 792)] * 7
	images = [sent[i].render(scale=60 / 72).to_numpy()[:, :, :3] for i in range(len(sent))]
	assert [bars(img) for img in images] == [1, 2, 3, 0, 1, 2, 3]
	# The printer turns the backs of sheets itself, so every page is the right way up.
	assert all(corner(img) == "top-left" for i, img in enumerate(images) if i != 3)


def test_pdf_printer_status_says_how_pages_go(pdf_printer):
	printer, _ = pdf_printer
	assert printer.caps.sends() == "Documents are sent as PDF at 600 dpi; photos as JPEGs."


def test_flash_and_beep(virtual):
	"""The virtual printer takes all three requests (it can't beep)."""
	printer, _ = virtual
	printer.identify(gap=0)

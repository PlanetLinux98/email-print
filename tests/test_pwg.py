import io
import os
import subprocess
from pathlib import Path

import numpy as np
import pytest

from emailprint import pwg

RASTERTOPWG = "/usr/lib/cups/filter/rastertopwg"


def roundtrip(img):
	out = io.BytesIO()
	out.write(pwg.SYNC)
	h = img.shape[2] if img.ndim == 3 else 1
	header = pwg.PageHeader(
		width=img.shape[1],
		height=img.shape[0],
		dpi=600,
		channels=h,
		page_size_pt=(612, 792),
		page_size_name="na_letter_8.5x11in",
		media_type="stationery",
		duplex=True,
		total_pages=1,
		cross_feed_transform=-1,
		feed_transform=-1,
		quality=4,
	)
	pwg.write_page(out, header, img)
	((info, decoded),) = pwg.decode(out.getvalue())
	return info, decoded


@pytest.mark.parametrize("channels", [1, 3])
def test_random_noise_roundtrips(channels):
	rng = np.random.default_rng(1)
	img = rng.integers(0, 256, size=(97, 301, channels), dtype=np.uint8)
	_, decoded = roundtrip(img)
	assert np.array_equal(decoded, img)


@pytest.mark.parametrize("channels", [1, 3])
def test_structured_image_roundtrips(channels):
	rng = np.random.default_rng(2)
	img = np.full((700, 517, channels), 255, dtype=np.uint8)
	img[10:20] = 0  # solid band: identical rows
	img[30:330, 40:300] = 7  # long runs, > 256 identical rows
	img[400:410, :] = rng.integers(0, 3, size=(10, 517, channels), dtype=np.uint8)  # short runs mixed with singles
	img[500, 100:229] = rng.integers(0, 256, size=(129, channels), dtype=np.uint8)  # literal of 129 (128 + 1)
	img[501, 0] = 1  # single pixel at a row start
	img[502, 516] = 1  # single pixel at a row end
	_, decoded = roundtrip(img)
	assert np.array_equal(decoded, img)


def test_blank_page_is_tiny():
	img = np.full((6600, 5100, 3), 255, dtype=np.uint8)
	out = pwg.encode_bitmap(img)
	assert len(out) < 10_000  # versus about 100 MB uncompressed


def test_header_fields():
	img = np.zeros((4, 8, 3), dtype=np.uint8)
	info, _ = roundtrip(img)
	assert info["class"] == "PwgRaster"
	assert info["dpi"] == (600, 600)
	assert info["page_size_pt"] == (612, 792)
	assert info["color_space"] == pwg.CSPACE_SRGB
	assert info["transforms"] == (-1, -1)
	assert info["duplex"] == 1 and info["tumble"] == 0
	assert info["quality"] == 4
	assert info["media_type"] == "stationery"
	assert info["page_size_name"] == "na_letter_8.5x11in"


# Apple raster (URF) -----------------------------------------------------------------


def urf_file(*pages: tuple[np.ndarray, bool, bool, int]) -> bytes:
	"""An Apple raster stream of (image, duplex, tumble, quality) pages."""
	data = pwg.urf_file_header(len(pages))
	for img, duplex, tumble, quality in pages:
		header = pwg.PageHeader(
			width=img.shape[1],
			height=img.shape[0],
			dpi=300,
			channels=img.shape[2],
			page_size_pt=(612, 792),
			duplex=duplex,
			tumble=tumble,
			quality=quality,
		)
		data += pwg.urf_page_header(header) + pwg.encode_bitmap(img)
	return data


def two_pages() -> tuple[np.ndarray, np.ndarray]:
	rng = np.random.default_rng(3)
	colour = np.full((200, 170, 3), 255, dtype=np.uint8)
	colour[10:60, 10:60] = (200, 30, 30)
	colour[100:110] = rng.integers(0, 256, size=(10, 170, 3), dtype=np.uint8)
	grey = np.full((200, 170, 1), 255, dtype=np.uint8)
	grey[150:190, 100:160] = 0
	grey[5] = rng.integers(0, 256, size=(170, 1), dtype=np.uint8)
	return colour, grey


def test_apple_raster_pages_and_headers():
	colour, grey = two_pages()
	data = urf_file((colour, True, False, 5), (grey, True, True, 3), (grey, False, False, 4))
	assert data.startswith(b"UNIRAST\0\0\0\0\3")
	pages = pwg.decode_urf(data)
	infos = [info for info, _ in pages]
	assert [(i["bits"], i["color_space"]) for i in infos] == [
		(24, pwg.URF_SRGB),
		(8, pwg.URF_SGRAY),
		(8, pwg.URF_SGRAY),
	]
	assert [i["duplex"] for i in infos] == [pwg.URF_LONG_EDGE, pwg.URF_SHORT_EDGE, pwg.URF_ONE_SIDED]
	assert [i["quality"] for i in infos] == [5, 3, 4]
	assert all((i["width"], i["height"], i["dpi"]) == (170, 200, 300) for i in infos)
	assert np.array_equal(pages[0][1], colour) and np.array_equal(pages[1][1], grey)


@pytest.mark.parametrize("channels", [1, 3])
def test_structured_image_roundtrips_as_apple_raster(channels):
	rng = np.random.default_rng(4)
	img = np.full((300, 517, channels), 255, dtype=np.uint8)
	img[30:290, 40:300] = 7
	img[200, 100:229] = rng.integers(0, 256, size=(129, channels), dtype=np.uint8)
	img[201, 516] = 0  # a dark pixel at a row's end, where Apple raster's "white to the end" code would go
	((_, decoded),) = pwg.decode_urf(urf_file((img, False, False, 4)))
	assert np.array_equal(decoded, img)


@pytest.mark.skipif(not Path(RASTERTOPWG).exists(), reason="needs CUPS's rastertopwg filter")
def test_cups_reads_the_apple_raster_the_same_way():
	"""CUPS's own reader turns the Apple raster back into PWG raster with the same pixels and settings."""
	colour, grey = two_pages()
	data = urf_file((colour, True, False, 4), (grey, True, True, 4))
	env = dict(os.environ, CONTENT_TYPE="image/urf", FINAL_CONTENT_TYPE="image/pwg-raster")
	result = subprocess.run(
		[RASTERTOPWG, "1", "user", "title", "1", ""], input=data, capture_output=True, env=env, check=False
	)
	assert result.returncode == 0, result.stderr.decode()[-500:]
	pages = pwg.decode(result.stdout)
	assert [(i["color_space"], i["duplex"], i["tumble"], i["dpi"]) for i, _ in pages] == [
		(pwg.CSPACE_SRGB, 1, 0, (300, 300)),
		(pwg.CSPACE_SGRAY, 1, 1, (300, 300)),
	]
	assert np.array_equal(pages[0][1], colour) and np.array_equal(pages[1][1], grey)

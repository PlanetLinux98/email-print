import io

import numpy as np
import pytest

from emailprint import pwg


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

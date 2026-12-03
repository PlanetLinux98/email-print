"""Page images for printers: PWG Raster and Apple Raster (URF).

PWG Raster (PWG 5102.4) is the format IPP Everywhere printers accept. Each page
is a 1796-byte header followed by the image, compressed line by line with a
simple run-length scheme. The encoder is vectorised with NumPy so a 600 dpi
Letter page encodes in well under a second.

Apple Raster (URF), which AirPrint printers accept, compresses lines the same
way, with a short header: "UNIRAST", the number of pages, then 32 bytes before
each page. The encoder never writes the one code the two read differently.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import BinaryIO

import numpy as np

SYNC = b"RaS2"
HEADER_SIZE = 1796
CSPACE_SGRAY = 18
CSPACE_SRGB = 19
_ROW_BATCH = 256

URF_SYNC = b"UNIRAST\0"
URF_HEADER_SIZE = 32
URF_SGRAY = 0
URF_SRGB = 1
URF_ONE_SIDED, URF_SHORT_EDGE, URF_LONG_EDGE = 1, 2, 3


@dataclass
class PageHeader:
	width: int
	height: int
	dpi: int
	channels: int  # 1 (sGray) or 3 (sRGB)
	page_size_pt: tuple[int, int]
	page_size_name: str = ""
	media_type: str = ""
	duplex: bool = False
	tumble: bool = False
	total_pages: int = 0
	cross_feed_transform: int = 1
	feed_transform: int = 1
	quality: int = 0  # 3 draft, 4 normal, 5 high, 0 unspecified

	def pack(self) -> bytes:
		h = bytearray(HEADER_SIZE)

		def put_str(offset: int, s: str) -> None:
			b = s.encode("ascii", "replace")[:63]
			h[offset : offset + len(b)] = b

		def put_u32(offset: int, v: int) -> None:
			struct.pack_into(">I", h, offset, v & 0xFFFFFFFF)

		def put_i32(offset: int, v: int) -> None:
			struct.pack_into(">i", h, offset, v)

		put_str(0, "PwgRaster")
		put_str(128, self.media_type)
		put_u32(272, int(self.duplex))
		put_u32(276, self.dpi)
		put_u32(280, self.dpi)
		put_u32(340, 1)  # NumCopies: copies are made by repeating pages
		put_u32(352, self.page_size_pt[0])
		put_u32(356, self.page_size_pt[1])
		put_u32(368, int(self.tumble))
		put_u32(372, self.width)
		put_u32(376, self.height)
		put_u32(384, 8)  # BitsPerColor
		put_u32(388, 8 * self.channels)  # BitsPerPixel
		put_u32(392, self.width * self.channels)  # BytesPerLine
		put_u32(396, 0)  # ColorOrder: chunky
		put_u32(400, CSPACE_SRGB if self.channels == 3 else CSPACE_SGRAY)
		put_u32(420, self.channels)  # NumColors
		put_u32(452, self.total_pages)
		put_i32(456, self.cross_feed_transform)
		put_i32(460, self.feed_transform)
		put_u32(480, 0x00FFFFFF)  # AlternatePrimary (white)
		put_u32(484, self.quality)
		put_str(1732, self.page_size_name)
		return bytes(h)


def _row_groups(img: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
	"""Start row and length (<= 256) of each run of identical consecutive rows."""
	height = img.shape[0]
	same = np.zeros(height, dtype=bool)
	for b in range(1, height, 1024):
		e = min(b + 1024, height)
		same[b:e] = (img[b:e] == img[b - 1 : e - 1]).reshape(e - b, -1).all(axis=1)
	starts = np.flatnonzero(~same)
	lengths = np.diff(np.append(starts, height))
	pieces = (lengths + 255) // 256
	first = np.cumsum(pieces) - pieces
	j = np.arange(int(pieces.sum())) - np.repeat(first, pieces)
	return np.repeat(starts, pieces) + 256 * j, np.minimum(256, np.repeat(lengths, pieces) - 256 * j)


def _encode_rows(rows: np.ndarray, repeats: np.ndarray) -> bytes:
	"""Encode distinct rows (G, W, C), each followed in the output by its repeat count."""
	g, w, c = rows.shape
	pix = rows.reshape(-1, c)
	if c == 3:
		keys = (pix[:, 0].astype(np.uint32) << 16) | (pix[:, 1].astype(np.uint32) << 8) | pix[:, 2]
	else:
		keys = pix[:, 0]
	n = keys.size

	# Runs of identical pixels, never crossing a row boundary.
	change = np.empty(n, dtype=bool)
	change[0] = True
	np.not_equal(keys[1:], keys[:-1], out=change[1:])
	change[::w] = True
	run_starts = np.flatnonzero(change)
	run_lens = np.diff(np.append(run_starts, n))

	# Segments: each run of 2+ pixels, or a stretch of single pixels within one row.
	single = run_lens == 1
	prev_single = np.empty_like(single)
	prev_single[0] = False
	prev_single[1:] = single[:-1]
	seg_mask = ~single | ~prev_single | (run_starts % w == 0)
	seg_idx = np.flatnonzero(seg_mask)
	seg_starts = run_starts[seg_idx]
	seg_lens = np.diff(np.append(seg_starts, n))
	seg_literal = single[seg_idx]

	# Codes of at most 128 pixels each.
	pieces = (seg_lens + 127) // 128
	first = np.cumsum(pieces) - pieces
	code_seg = np.repeat(np.arange(seg_starts.size), pieces)
	j = np.arange(int(pieces.sum())) - np.repeat(first, pieces)
	code_start = seg_starts[code_seg] + 128 * j
	code_len = np.minimum(128, seg_lens[code_seg] - 128 * j)
	code_literal = seg_literal[code_seg] & (code_len >= 2)
	code_byte = np.where(code_literal, 257 - code_len, code_len - 1).astype(np.uint8)
	payload = np.where(code_literal, code_len, 1)
	code_size = 1 + c * payload

	# Layout: [row repeat byte][codes of row 0][row repeat byte][codes of row 1]...
	before = np.cumsum(code_size) - code_size
	code_row = code_start // w
	code_pos = before + code_row + 1
	row_first_code = np.searchsorted(code_row, np.arange(g))
	line_pos = before[row_first_code] + np.arange(g)

	out = np.empty(int(code_size.sum()) + g, dtype=np.uint8)
	out[line_pos] = (repeats - 1).astype(np.uint8)
	out[code_pos] = code_byte
	total_px = int(payload.sum())
	px_first = np.cumsum(payload) - payload
	k = np.arange(total_px) - np.repeat(px_first, payload)
	src = np.repeat(code_start, payload) + k
	dst = np.repeat(code_pos + 1, payload) + c * k
	for ch in range(c):
		out[dst + ch] = pix[src, ch]
	return out.tobytes()


def encode_bitmap(img: np.ndarray) -> bytes:
	"""Compress one page image of shape (height, width, channels), dtype uint8."""
	if img.ndim == 2:
		img = img[:, :, None]
	starts, lengths = _row_groups(img)
	parts = []
	for b in range(0, starts.size, _ROW_BATCH):
		sel = starts[b : b + _ROW_BATCH]
		parts.append(_encode_rows(img[sel], lengths[b : b + _ROW_BATCH]))
	return b"".join(parts)


def write_page(out: BinaryIO, header: PageHeader, img: np.ndarray) -> None:
	out.write(header.pack())
	out.write(encode_bitmap(img))


def urf_file_header(pages: int) -> bytes:
	return URF_SYNC + struct.pack(">I", pages)


def urf_page_header(header: PageHeader) -> bytes:
	"""The 32 bytes before each page in Apple Raster. The back of a sheet is
	turned in the image itself, as for PWG Raster, so there's no field for it."""
	h = bytearray(URF_HEADER_SIZE)
	h[0] = 8 * header.channels  # bits per pixel
	h[1] = URF_SRGB if header.channels == 3 else URF_SGRAY
	h[2] = (URF_SHORT_EDGE if header.tumble else URF_LONG_EDGE) if header.duplex else URF_ONE_SIDED
	h[3] = header.quality
	struct.pack_into(">III", h, 12, header.width, header.height, header.dpi)
	return bytes(h)


# --- Decoding, used by the tests to check the encoder ---------------------


def _decode_image(data: bytes, pos: int, width: int, height: int, channels: int) -> tuple[np.ndarray, int]:
	img = np.empty((height, width, channels), dtype=np.uint8)
	y = 0
	while y < height:
		repeat = data[pos] + 1
		pos += 1
		line = bytearray()
		x = 0
		while x < width:
			code = data[pos]
			pos += 1
			if code == 128:
				line += b"\xff" * (channels * (width - x))
				x = width
			elif code < 128:
				count = code + 1
				line += data[pos : pos + channels] * count
				pos += channels
				x += count
			else:
				count = 257 - code
				line += data[pos : pos + channels * count]
				pos += channels * count
				x += count
		row = np.frombuffer(bytes(line), dtype=np.uint8).reshape(width, channels)
		img[y : y + repeat] = row
		y += repeat
	return img, pos


def decode(data: bytes) -> list[tuple[dict, np.ndarray]]:
	if data[:4] != SYNC:
		raise ValueError("not a PWG raster stream")
	pos = 4
	pages = []
	while pos < len(data):
		h = data[pos : pos + HEADER_SIZE]
		pos += HEADER_SIZE
		width, height = struct.unpack_from(">II", h, 372)
		channels = struct.unpack_from(">I", h, 420)[0]
		info = {
			"class": h[:64].split(b"\0")[0].decode(),
			"dpi": struct.unpack_from(">II", h, 276),
			"duplex": struct.unpack_from(">I", h, 272)[0],
			"tumble": struct.unpack_from(">I", h, 368)[0],
			"page_size_pt": struct.unpack_from(">II", h, 352),
			"width": width,
			"height": height,
			"channels": channels,
			"color_space": struct.unpack_from(">I", h, 400)[0],
			"total_pages": struct.unpack_from(">I", h, 452)[0],
			"transforms": struct.unpack_from(">ii", h, 456),
			"quality": struct.unpack_from(">I", h, 484)[0],
			"media_type": h[128:192].split(b"\0")[0].decode(),
			"page_size_name": h[1732:1796].split(b"\0")[0].decode(),
		}
		img, pos = _decode_image(data, pos, width, height, channels)
		pages.append((info, img))
	return pages


def decode_urf(data: bytes) -> list[tuple[dict, np.ndarray]]:
	if data[:8] != URF_SYNC:
		raise ValueError("not an Apple raster stream")
	count = struct.unpack_from(">I", data, 8)[0]
	pos = 12
	pages = []
	while pos < len(data):
		h = data[pos : pos + URF_HEADER_SIZE]
		pos += URF_HEADER_SIZE
		width, height, dpi = struct.unpack_from(">III", h, 12)
		channels = h[0] // 8
		info = {
			"pages_in_file": count,
			"bits": h[0],
			"color_space": h[1],
			"duplex": h[2],
			"quality": h[3],
			"width": width,
			"height": height,
			"dpi": dpi,
		}
		img, pos = _decode_image(data, pos, width, height, channels)
		pages.append((info, img))
	return pages

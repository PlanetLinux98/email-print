"""A PDF of page images, for printers that take PDF but no page-image format.

Each page is one picture the size of the paper, drawn exactly as it would be
sent in PWG or Apple raster, so it prints the same whichever format the printer
takes. Each picture is compressed whichever way makes it smaller: losslessly
(best for text) or as a JPEG (best for photos), as Mopria's PCLm does. The file
is written a page at a time, so long documents don't have to fit in memory, and
a page repeated for more copies is stored once.
"""

from __future__ import annotations

import io
import zlib
from typing import BinaryIO

import numpy as np
from PIL import Image

JPEG_QUALITY = 90


def jpeg(img: np.ndarray, quality: int = JPEG_QUALITY) -> bytes:
	"""A page image (height, width, 1 or 3 channels) as a JPEG."""
	pic = Image.fromarray(img[:, :, 0] if img.shape[2] == 1 else img)
	buf = io.BytesIO()
	pic.save(buf, "JPEG", quality=quality)
	return buf.getvalue()


def encode(img: np.ndarray) -> tuple[bytes, bytes]:
	"""A page image compressed the smaller way: (data, the PDF filter that reads it)."""
	lossless = zlib.compress(img.tobytes(), 6)
	lossy = jpeg(img)
	return (lossless, b"/FlateDecode") if len(lossless) <= len(lossy) else (lossy, b"/DCTDecode")


class PdfWriter:
	"""Writes pages of the given size in points, each one picture filling the page."""

	def __init__(self, out: BinaryIO, page_size_pt: tuple[float, float]):
		self.out = out
		self.width, self.height = page_size_pt
		self.offsets: dict[int, int] = {}
		self.pages: list[int] = []
		self.images: dict[object, int] = {}
		self.next_number = 3  # 1 is the catalogue and 2 the page list, written at the end
		self.start = out.tell()
		out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")

	def _object(self, body: bytes, stream: bytes | None = None) -> int:
		number = self.next_number
		self.next_number += 1
		self._write(number, body, stream)
		return number

	def _write(self, number: int, body: bytes, stream: bytes | None = None) -> None:
		self.offsets[number] = self.out.tell() - self.start
		self.out.write(b"%d 0 obj\n" % number + body)
		if stream is not None:
			self.out.write(b"\nstream\n" + stream + b"\nendstream")
		self.out.write(b"\nendobj\n")

	def add_page(self, key: object, image: tuple[bytes, bytes] | None, width: int, height: int, channels: int) -> None:
		"""Add a page showing a picture of width × height pixels, as encode() gives it.
		Pass image=None to show the picture already added with the same key."""
		if key not in self.images:
			if image is None:
				raise ValueError("no picture for this page")
			data, compression = image
			space = b"/DeviceRGB" if channels == 3 else b"/DeviceGray"
			self.images[key] = self._object(
				b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace %s"
				b" /BitsPerComponent 8 /Filter %s /Length %d >>" % (width, height, space, compression, len(data)),
				data,
			)
		draw = b"q %s 0 0 %s 0 0 cm /Im0 Do Q" % (_num(self.width), _num(self.height))
		contents = self._object(b"<< /Length %d >>" % len(draw), draw)
		self.pages.append(
			self._object(
				b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %s %s] /Contents %d 0 R"
				b" /Resources << /XObject << /Im0 %d 0 R >> >> >>"
				% (_num(self.width), _num(self.height), contents, self.images[key])
			)
		)

	def close(self) -> None:
		kids = b" ".join(b"%d 0 R" % n for n in self.pages)
		self._write(1, b"<< /Type /Catalog /Pages 2 0 R >>")
		self._write(2, b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(self.pages)))
		xref = self.out.tell() - self.start
		size = self.next_number
		lines = [b"xref\n0 %d\n" % size, b"0000000000 65535 f \n"]
		lines += [b"%010d 00000 n \n" % self.offsets[n] for n in range(1, size)]
		self.out.write(b"".join(lines))
		self.out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, xref))


def _num(value: float) -> bytes:
	return (b"%.3f" % value).rstrip(b"0").rstrip(b".")

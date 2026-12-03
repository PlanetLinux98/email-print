"""A small IPP (Internet Printing Protocol) client.

Only what email-print needs: encode a request, send it over HTTP, decode the
response. Works the same on Linux, Windows and macOS because it talks to the
printer directly and does not use the operating system's print system.
"""

from __future__ import annotations

import http.client
import io
import itertools
import ssl
import struct
from dataclasses import dataclass, field
from typing import Any, BinaryIO
from urllib.parse import urlsplit

# Operation ids (RFC 8011 and PWG 5100.x)
PRINT_JOB = 0x0002
VALIDATE_JOB = 0x0004
CANCEL_JOB = 0x0008
GET_JOB_ATTRIBUTES = 0x0009
GET_PRINTER_ATTRIBUTES = 0x000B
IDENTIFY_PRINTER = 0x003C

# Delimiter tags
OPERATION_GROUP = 0x01
JOB_GROUP = 0x02
END_OF_ATTRIBUTES = 0x03
PRINTER_GROUP = 0x04
UNSUPPORTED_GROUP = 0x05

# Value tags
TAG_UNSUPPORTED = 0x10
TAG_UNKNOWN = 0x12
TAG_NO_VALUE = 0x13
TAG_INTEGER = 0x21
TAG_BOOLEAN = 0x22
TAG_ENUM = 0x23
TAG_OCTET_STRING = 0x30
TAG_DATETIME = 0x31
TAG_RESOLUTION = 0x32
TAG_RANGE = 0x33
TAG_BEGIN_COLLECTION = 0x34
TAG_TEXT_WITH_LANGUAGE = 0x35
TAG_NAME_WITH_LANGUAGE = 0x36
TAG_END_COLLECTION = 0x37
TAG_TEXT = 0x41
TAG_NAME = 0x42
TAG_KEYWORD = 0x44
TAG_URI = 0x45
TAG_URI_SCHEME = 0x46
TAG_CHARSET = 0x47
TAG_LANGUAGE = 0x48
TAG_MIME_TYPE = 0x49
TAG_MEMBER_NAME = 0x4A

_STRING_TAGS = {
	TAG_TEXT,
	TAG_NAME,
	TAG_KEYWORD,
	TAG_URI,
	TAG_URI_SCHEME,
	TAG_CHARSET,
	TAG_LANGUAGE,
	TAG_MIME_TYPE,
	TAG_MEMBER_NAME,
}

# Job and printer states
JOB_STATES = {
	3: "pending",
	4: "pending-held",
	5: "processing",
	6: "processing-stopped",
	7: "canceled",
	8: "aborted",
	9: "completed",
}
JOB_FINAL_STATES = {7, 8, 9}
PRINTER_STATES = {3: "idle", 4: "processing", 5: "stopped"}
QUALITY = {"draft": 3, "normal": 4, "high": 5}


class IPPError(Exception):
	"""The printer answered with an error status, or could not be reached."""

	def __init__(self, message: str, status: int | None = None):
		super().__init__(message)
		self.status = status


@dataclass
class Value:
	"""An attribute value with an explicit IPP type, for encoding."""

	tag: int
	value: Any


def keyword(v: str) -> Value:
	return Value(TAG_KEYWORD, v)


def integer(v: int) -> Value:
	return Value(TAG_INTEGER, v)


def enum(v: int) -> Value:
	return Value(TAG_ENUM, v)


def name(v: str) -> Value:
	return Value(TAG_NAME, v)


def mime(v: str) -> Value:
	return Value(TAG_MIME_TYPE, v)


def boolean(v: bool) -> Value:
	return Value(TAG_BOOLEAN, v)


def collection(members: dict[str, Any]) -> Value:
	return Value(TAG_BEGIN_COLLECTION, members)


@dataclass
class Response:
	status: int
	request_id: int
	operation: dict[str, list[Any]] = field(default_factory=dict)
	groups: list[tuple[int, dict[str, list[Any]]]] = field(default_factory=list)

	@property
	def ok(self) -> bool:
		return self.status < 0x0100

	def group(self, tag: int) -> dict[str, list[Any]]:
		"""All attributes from groups with this tag, merged."""
		merged: dict[str, list[Any]] = {}
		for gtag, attrs in self.groups:
			if gtag == tag:
				merged.update(attrs)
		return merged

	@property
	def printer(self) -> dict[str, list[Any]]:
		return self.group(PRINTER_GROUP)

	@property
	def job(self) -> dict[str, list[Any]]:
		return self.group(JOB_GROUP)

	@property
	def unsupported(self) -> dict[str, list[Any]]:
		return self.group(UNSUPPORTED_GROUP)


# --- Encoding -------------------------------------------------------------


def _infer(v: Any) -> Value:
	if isinstance(v, Value):
		return v
	if isinstance(v, bool):
		return Value(TAG_BOOLEAN, v)
	if isinstance(v, int):
		return Value(TAG_INTEGER, v)
	if isinstance(v, dict):
		return Value(TAG_BEGIN_COLLECTION, v)
	if isinstance(v, str):
		return Value(TAG_KEYWORD, v)
	raise TypeError(f"cannot infer IPP type for {v!r}")


def _encode_value(tag: int, v: Any) -> bytes:
	if tag in _STRING_TAGS or tag in (TAG_TEXT_WITH_LANGUAGE, TAG_NAME_WITH_LANGUAGE):
		return v.encode("utf-8")
	if tag in (TAG_INTEGER, TAG_ENUM):
		return struct.pack(">i", v)
	if tag == TAG_BOOLEAN:
		return b"\x01" if v else b"\x00"
	if tag == TAG_OCTET_STRING:
		return bytes(v)
	if tag == TAG_RANGE:
		return struct.pack(">ii", *v)
	if tag == TAG_RESOLUTION:
		x, y, units = v
		return struct.pack(">iib", x, y, units)
	if tag in (TAG_NO_VALUE, TAG_UNKNOWN, TAG_UNSUPPORTED):
		return b""
	raise ValueError(f"cannot encode tag 0x{tag:02x}")


def _encode_attribute(out: io.BytesIO, attr_name: str, values: Any) -> None:
	if not isinstance(values, (list, tuple)) or isinstance(values, Value):
		values = [values]
	for i, raw in enumerate(values):
		val = _infer(raw)
		n = attr_name.encode() if i == 0 else b""
		if val.tag == TAG_BEGIN_COLLECTION:
			out.write(struct.pack(">BH", TAG_BEGIN_COLLECTION, len(n)) + n + b"\x00\x00")
			for member, member_values in val.value.items():
				m = member.encode()
				out.write(struct.pack(">BHH", TAG_MEMBER_NAME, 0, len(m)) + m)
				_encode_member(out, member_values)
			out.write(struct.pack(">BHH", TAG_END_COLLECTION, 0, 0))
		else:
			data = _encode_value(val.tag, val.value)
			out.write(struct.pack(">BH", val.tag, len(n)) + n + struct.pack(">H", len(data)) + data)


def _encode_member(out: io.BytesIO, values: Any) -> None:
	# Members are encoded like attributes with an empty name.
	buf = io.BytesIO()
	_encode_attribute(buf, "x", values)
	raw = buf.getvalue()
	# Strip the placeholder name "x" from the first value.
	tag = raw[0]
	out.write(bytes([tag]) + b"\x00\x00" + raw[4:])


def encode_request(
	operation: int,
	request_id: int,
	operation_attrs: dict[str, Any],
	job_attrs: dict[str, Any] | None = None,
) -> bytes:
	out = io.BytesIO()
	out.write(struct.pack(">BBHI", 2, 0, operation, request_id))
	out.write(bytes([OPERATION_GROUP]))
	for k, v in operation_attrs.items():
		_encode_attribute(out, k, v)
	if job_attrs:
		out.write(bytes([JOB_GROUP]))
		for k, v in job_attrs.items():
			_encode_attribute(out, k, v)
	out.write(bytes([END_OF_ATTRIBUTES]))
	return out.getvalue()


# --- Decoding -------------------------------------------------------------


def _decode_value(tag: int, data: bytes) -> Any:
	if tag in _STRING_TAGS:
		return data.decode("utf-8", "replace")
	if tag in (TAG_INTEGER, TAG_ENUM):
		return struct.unpack(">i", data)[0]
	if tag == TAG_BOOLEAN:
		return data != b"\x00"
	if tag == TAG_RANGE:
		return struct.unpack(">ii", data)
	if tag == TAG_RESOLUTION:
		return struct.unpack(">iib", data)
	if tag in (TAG_TEXT_WITH_LANGUAGE, TAG_NAME_WITH_LANGUAGE):
		lang_len = struct.unpack(">H", data[:2])[0]
		text_len = struct.unpack(">H", data[2 + lang_len : 4 + lang_len])[0]
		return data[4 + lang_len : 4 + lang_len + text_len].decode("utf-8", "replace")
	if tag in (TAG_NO_VALUE, TAG_UNKNOWN, TAG_UNSUPPORTED):
		return None
	return bytes(data)


class _Reader:
	def __init__(self, data: bytes):
		self.data = data
		self.pos = 0

	def take(self, n: int) -> bytes:
		if self.pos + n > len(self.data):
			raise IPPError("truncated IPP response")
		chunk = self.data[self.pos : self.pos + n]
		self.pos += n
		return chunk

	def peek(self) -> int:
		return self.data[self.pos]

	def item(self) -> tuple[int, str, bytes]:
		tag = self.take(1)[0]
		name_len = struct.unpack(">H", self.take(2))[0]
		item_name = self.take(name_len).decode("utf-8", "replace")
		value_len = struct.unpack(">H", self.take(2))[0]
		return tag, item_name, self.take(value_len)


def _read_collection(r: _Reader) -> dict[str, list[Any]]:
	members: dict[str, list[Any]] = {}
	current: str | None = None
	while True:
		tag, _, data = r.item()
		if tag == TAG_END_COLLECTION:
			return members
		if tag == TAG_MEMBER_NAME:
			current = data.decode("utf-8", "replace")
			members[current] = []
			continue
		value = _read_collection(r) if tag == TAG_BEGIN_COLLECTION else _decode_value(tag, data)
		if current is not None:
			members[current].append(value)


def decode_response(data: bytes) -> Response:
	r = _Reader(data)
	_major, _minor, status, request_id = struct.unpack(">BBHI", r.take(8))
	resp = Response(status=status, request_id=request_id)
	attrs: dict[str, list[Any]] | None = None
	last: str | None = None
	while r.pos < len(data):
		tag = r.peek()
		if tag < 0x10:  # delimiter
			r.take(1)
			if tag == END_OF_ATTRIBUTES:
				break
			attrs = {}
			resp.groups.append((tag, attrs))
			continue
		tag, attr_name, value_data = r.item()
		value = _read_collection(r) if tag == TAG_BEGIN_COLLECTION else _decode_value(tag, value_data)
		if attrs is None:
			continue
		if attr_name:
			last = attr_name
			attrs[attr_name] = [value]
		elif last is not None:
			attrs[last].append(value)
	for gtag, g in resp.groups:
		if gtag == OPERATION_GROUP:
			resp.operation.update(g)
	return resp


# --- Transport ------------------------------------------------------------

_request_ids = itertools.count(1)


class Client:
	"""Sends IPP requests to one printer URI (ipp:// or ipps://)."""

	def __init__(self, uri: str, timeout: float = 30.0, user: str = "email-print"):
		parts = urlsplit(uri)
		if parts.scheme not in ("ipp", "ipps"):
			raise ValueError(f"not an IPP URI: {uri}")
		self.uri = uri
		self.host = parts.hostname or ""
		self.port = parts.port or 631
		self.path = parts.path or "/ipp/print"
		self.secure = parts.scheme == "ipps"
		self.timeout = timeout
		self.user = user

	def _connection(self, timeout: float) -> http.client.HTTPConnection:
		if self.secure:
			# Printers use self-signed certificates; encryption still protects the
			# document on the network even though the certificate can't be verified.
			ctx = ssl.create_default_context()
			ctx.check_hostname = False
			ctx.verify_mode = ssl.CERT_NONE
			return http.client.HTTPSConnection(self.host, self.port, timeout=timeout, context=ctx)
		return http.client.HTTPConnection(self.host, self.port, timeout=timeout)

	def request(
		self,
		operation: int,
		operation_attrs: dict[str, Any] | None = None,
		job_attrs: dict[str, Any] | None = None,
		document: BinaryIO | None = None,
		document_length: int = 0,
		timeout: float | None = None,
	) -> Response:
		attrs: dict[str, Any] = {
			"attributes-charset": Value(TAG_CHARSET, "utf-8"),
			"attributes-natural-language": Value(TAG_LANGUAGE, "en"),
			"printer-uri": Value(TAG_URI, self.uri),
			"requesting-user-name": name(self.user),
		}
		attrs.update(operation_attrs or {})
		header = encode_request(operation, next(_request_ids), attrs, job_attrs)
		conn = self._connection(timeout or self.timeout)
		try:
			conn.putrequest("POST", self.path)
			conn.putheader("Content-Type", "application/ipp")
			conn.putheader("Content-Length", str(len(header) + document_length))
			conn.endheaders()
			conn.send(header)
			if document is not None:
				while chunk := document.read(1 << 20):
					conn.send(chunk)
			reply = conn.getresponse()
			body = reply.read()
			if reply.status != 200:
				raise IPPError(f"printer answered HTTP {reply.status} {reply.reason}")
		except OSError as e:
			raise IPPError(f"could not reach the printer at {self.host}: {e}") from e
		finally:
			conn.close()
		return decode_response(body)

	def get_printer_attributes(self, requested: list[str] | None = None) -> dict[str, list[Any]]:
		req = [keyword(a) for a in (requested or ["all", "media-col-database"])]
		resp = self.request(GET_PRINTER_ATTRIBUTES, {"requested-attributes": req})
		if not resp.ok:
			raise IPPError(f"Get-Printer-Attributes failed (status 0x{resp.status:04x})", resp.status)
		return resp.printer

	def get_job_attributes(self, job_id: int) -> dict[str, list[Any]]:
		resp = self.request(GET_JOB_ATTRIBUTES, {"job-id": integer(job_id)})
		if not resp.ok:
			raise IPPError(f"Get-Job-Attributes failed (status 0x{resp.status:04x})", resp.status)
		return resp.job


def first(attrs: dict[str, list[Any]], key: str, default: Any = None) -> Any:
	values = attrs.get(key)
	return values[0] if values else default

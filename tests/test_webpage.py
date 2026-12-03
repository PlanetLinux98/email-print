"""Formatted (HTML) emails: rebuilt safely before the web engine sees them."""

import io
import os
import re

import pytest
from PIL import Image

from emailprint import render, webpage
from emailprint.render import LETTER


def png(w: int = 4, h: int = 4) -> bytes:
	buf = io.BytesIO()
	Image.new("RGB", (w, h), (0, 128, 0)).save(buf, "PNG")
	return buf.getvalue()


def no_fetch(urls):
	return {}


def build(html: str, **kw) -> str:
	return webpage.build_document(html, LETTER, fetch=kw.pop("fetch", no_fetch), **kw)


def test_scripts_frames_and_forms_are_removed():
	doc = build(
		'<p onclick="steal()">Hi <b>there</b></p><script>alert(1)</script>'
		'<iframe src="file:///etc/passwd">inside</iframe><object data="x.swf">obj</object>'
		'<form action="https://evil.example"><input name="q"></form><noscript>ns</noscript>'
		"<svg><image href='file:///home/x.jpg'/></svg><p>after</p>"
	)
	body = doc.split("<body>", 1)[1]
	assert "<p>Hi <b>there</b></p>" in body
	assert "<p>after</p>" in body
	for word in (
		"script",
		"alert",
		"iframe",
		"passwd",
		"inside",
		"object",
		"form",
		"evil",
		"noscript",
		"svg",
		"onclick",
	):
		assert word not in body, word


def test_pictures_become_part_of_the_page():
	inline = {"logo@x": ("image/png", png())}
	remote = {"https://cdn.example.com/a.png": ("image/png", png(8, 8))}
	doc = build(
		'<img src="cid:logo@x" alt="Logo"><img src="https://cdn.example.com/a.png">'
		'<img src="file:///home/me/secret.jpg"><img src="http://10.0.0.142/status.png"><img src="cid:missing">',
		inline=inline,
		fetch=lambda urls: {u: remote[u] for u in urls if u in remote},
	)
	srcs = re.findall(r'src="([^"]*)"', doc)
	assert len(srcs) == 2 and all(s.startswith("data:image/png;base64,") for s in srcs)
	assert "file:" not in doc and "10.0.0.142" not in doc and 'alt="Logo"' in doc


def test_styles_keep_formatting_but_load_nothing():
	doc = build(
		"<style>@import url(https://evil.example/x.css); p { color: red; background: url('file:///etc/x.png') }"
		" td { background-image: image-set('https://x' 1x) } .a { b\\61ckground: u\\72l(https://x) }</style>"
		'<p style="color: blue; background:url(http://192.168.1.1/x.png)">x</p><table background="https://x/bg.png">'
	)
	assert "color: red" in doc and "color: blue" in doc
	for word in ("@import", "evil", "file:", "192.168", "https://x", "background=", "\\"):
		assert word not in doc.split("</style>", 1)[1] if word == "background=" else word not in doc, word


def test_header_is_escaped():
	doc = build("<p>Body</p>", header=[("From", "Sam <sam@example.com>"), ("Subject", "<b>Hi</b>")])
	assert "Sam &lt;sam@example.com&gt;" in doc and "&lt;b&gt;Hi&lt;/b&gt;" in doc


def test_page_size_follows_the_paper():
	assert "size: 215.9mm 279.4mm" in build("<p>x</p>")


def test_only_public_addresses_are_fetched():
	for host in ("127.0.0.1", "localhost", "10.0.0.142", "192.168.1.1", "169.254.1.1", "[::1]", "0.0.0.0"):
		assert webpage.public_address(host.strip("[]"), 80) is None, host
	assert webpage.fetch_image("file:///etc/passwd") is None
	assert webpage.fetch_image("http://127.0.0.1:631/") is None
	assert webpage.fetch_image("http://10.0.0.142/") is None


def test_fetch_limits(monkeypatch):
	monkeypatch.setattr(webpage, "MAX_IMAGES", 3)
	seen = []

	def fake(url):
		seen.append(url)
		return ("image/png", png())

	found = webpage.fetch_images([f"https://x.example/{i}.png" for i in range(5)] + ["ftp://x/y.png"], fake)
	assert len(found) == 3 and len(seen) == 3


needs_engine = pytest.mark.skipif(not render.find_browser(), reason="needs the web engine")


@needs_engine
def test_real_layout(tmp_path):
	doc = build("<h1>Boarding pass</h1><p>Seat 12A</p>", header=[("Subject", "Trip")])
	pdf = webpage.to_pdf(doc, tmp_path / "out.pdf")
	page = render.PdfDocument(pdf)
	assert len(page) == 1
	w, h = page.pdf[0].get_size()
	assert (round(w), round(h)) == (612, 792)
	text = page.pdf[0].get_textpage().get_text_range()
	assert "Boarding pass" in text and "Seat 12A" in text and "Subject: Trip" in text


def test_page_forbids_scripts_frames_and_loading():
	head = build("<p>x</p>").split("</head>", 1)[0]
	assert "Content-Security-Policy" in head and "default-src 'none'" in head and "img-src data:" in head


@needs_engine
def test_page_policy_stops_what_slips_past_the_rebuild(tmp_path):
	secret = tmp_path / "secret.txt"
	secret.write_text("TOP SECRET")
	slipped = (
		f'<iframe src="{secret.as_uri()}"></iframe><object data="{secret.as_uri()}"></object>'
		"<script>document.write('SCRIPT RAN')</script><p>end</p>"
	)
	doc = build("<p>start</p>").replace("</body>", slipped + "</body>")
	text = render.PdfDocument(webpage.to_pdf(doc, tmp_path / "out.pdf")).pdf[0].get_textpage().get_text_range()
	assert "start" in text and "end" in text
	assert "TOP SECRET" not in text and "SCRIPT RAN" not in text


@needs_engine
def test_engine_has_no_network(tmp_path):
	# Even a page with no policy at all can't fetch anything, not even from this computer.
	import http.server
	import threading

	requests = []

	class Handler(http.server.BaseHTTPRequestHandler):
		def do_GET(self):
			requests.append(self.path)
			self.send_response(404)
			self.end_headers()

		def log_message(self, *args):
			pass

	server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
	threading.Thread(target=server.serve_forever, daemon=True).start()
	try:
		url = f"http://127.0.0.1:{server.server_port}"
		page = tmp_path / "raw.html"
		page.write_text(f'<p>start</p><img src="{url}/a.png"><iframe src="{url}/frame"></iframe>')
		render.html_to_pdf(page, tmp_path / "raw.pdf", offline=True)
	finally:
		server.shutdown()
	assert (tmp_path / "raw.pdf").stat().st_size > 0
	assert requests == []


def test_pictures_fit_on_a_page_with_room_for_a_short_message():
	# Letter: 279.4 mm tall, less 20 mm of margins, and 70% of that.
	assert "max-height: 182mm" in build("<p>x</p>")


def test_pictures_left_out_leave_a_note():
	doc = build(
		'<p>Hi</p><img src="cid:a@x"><img src="cid:b@x">',
		inline={"b@x": ("image/png", png())},
		notes={"a@x": "Photo <a>.jpg: printed on a sheet of its own."},
	)
	body = doc.split("<body>", 1)[1]
	assert '<span class="email-print-note">Photo &lt;a&gt;.jpg: printed on a sheet of its own.</span>' in body
	assert body.count("data:image/png") == 1


@pytest.mark.skipif(os.name != "posix", reason="the stand-in engine is a shell script")
def test_a_failed_layout_says_what_the_engine_said(tmp_path):
	"""The reason in the reply stays plain; what the engine said is kept for the log."""
	engine = tmp_path / "engine"
	engine.write_text("#!/bin/sh\necho 'starting' >&2\necho >&2\necho 'No usable sandbox!' >&2\nexit 1\n")
	engine.chmod(0o755)
	page = tmp_path / "page.html"
	page.write_text("<p>x</p>")
	with pytest.raises(render.RenderError) as caught:
		render.html_to_pdf(page, tmp_path / "out.pdf", str(engine))
	assert str(caught.value) == "the page couldn't be laid out for printing"
	assert caught.value.__notes__ == ["The web engine said:\nstarting\nNo usable sandbox!"]


def test_chrome_s_fatal_line_is_kept_rather_than_its_crash_dump(tmp_path):
	log = tmp_path / "engine.log"
	log.write_text(
		"[1:1:1203/225106.1:ERROR:bus.cc(407)] Failed to connect to the bus\n"
		"[1:1:1203/225106.2:FATAL:zygote_host_impl_linux.cc(132)] No usable sandbox!\n"
		+ "".join(f"#{i} 0x56b97b36602a frame\n" for i in range(20))
		+ "  r8: 0000000000000016  r9: 00000000000006e5\n"
	)
	assert render.last_lines(log) == "[1:1:1203/225106.2:FATAL:zygote_host_impl_linux.cc(132)] No usable sandbox!"

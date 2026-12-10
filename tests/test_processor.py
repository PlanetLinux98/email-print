"""The whole path from an email arriving to what prints and the replies sent,
with a stand-in printer that records jobs instead of printing."""

import io
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from types import SimpleNamespace

import pytest
from PIL import Image

from emailprint import config, render, service
from emailprint.options import MONO
from emailprint.printer import Capabilities, JobResult, Printer
from emailprint.processor import ARCHIVE, NOT_PRINTED, PRINTED, WAITING, PrinterUnavailable, Processor, parse
from emailprint.render import RenderError
from emailprint.state import State

ME = "printer@gmail.com"
OWNER = "owner@example.org"


class FakePrinter(Printer):
	def __init__(self) -> None:
		super().__init__("ipp://localhost:1/ipp/print")
		self._caps = Capabilities(
			name="Test Printer",
			make_model="",
			media=render.LETTER,
			formats={"image/pwg-raster", "image/jpeg"},
			raster_dpi=300,
			raster_types={"srgb_8", "sgray_8"},
			sheet_back="rotated",
			sides={"one-sided", "two-sided-long-edge"},
			color_modes={"color", "monochrome"},
			qualities={3, 4, 5},
			media_types={"stationery", "photographic"},
			max_copies=99,
		)
		self.jobs: list[SimpleNamespace] = []

	def print_pages(self, source, indexes, opts, job_name, progress=None, wait=True):
		text = "\n".join("\n".join(p) for p in source.pages) if isinstance(source, render.TextDocument) else None
		self.jobs.append(SimpleNamespace(kind="pages", name=job_name, pages=list(indexes), opts=opts, text=text))
		return JobResult(len(self.jobs), "completed", pages=len(indexes))

	def print_jpeg(self, data, opts, job_name, progress=None, wait=True):
		self.jobs.append(SimpleNamespace(kind="photo", name=job_name, pages=[0], opts=opts, text=None))
		return JobResult(len(self.jobs), "completed", pages=1)


def pdf(pages: int) -> bytes:
	buf = io.BytesIO()
	images = [Image.new("RGB", (85, 110), "white") for _ in range(pages)]
	images[0].save(buf, "PDF", save_all=True, append_images=images[1:])
	return buf.getvalue()


def jpeg(w: int = 1600, h: int = 1200) -> bytes:
	buf = io.BytesIO()
	Image.new("RGB", (w, h), (30, 90, 200)).save(buf, "JPEG")
	return buf.getvalue()


def email(
	subject: str = "Hello",
	text: str = "Hi there",
	sender: str = "Sam <sam@example.com>",
	auth: str = "pass",
	attachments: tuple = (),
	**headers: str,
) -> bytes:
	m = EmailMessage()
	domain = parseaddr(sender)[1].rpartition("@")[2]
	if auth == "pass":
		m["Authentication-Results"] = f"mx.google.com; dkim=pass header.i=@{domain}; dmarc=pass header.from={domain}"
	elif auth == "fail":
		m["Authentication-Results"] = f"mx.google.com; dkim=fail header.i=@{domain}; dmarc=fail header.from={domain}"
	m["From"] = sender
	m["To"] = ME
	m["Subject"] = subject
	m["Date"] = formatdate(localtime=True)
	m["Message-ID"] = make_msgid()
	for k, v in headers.items():
		m[k.replace("_", "-")] = v
	m.set_content(text)
	for name, data in attachments:
		maintype, subtype = {"pdf": ("application", "pdf"), "jpg": ("image", "jpeg")}[name.rsplit(".", 1)[1]]
		m.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
	return m.as_bytes()


@pytest.fixture
def env(tmp_path, monkeypatch):
	monkeypatch.setenv("EMAIL_PRINT_CONFIG", str(tmp_path / "config.toml"))
	cfg = config.Config()
	cfg.mail.address = ME
	cfg.mail.owner = OWNER
	config.save(cfg)
	printer = FakePrinter()
	sent: list[EmailMessage] = []
	proc = Processor(cfg, State(tmp_path / "state"), lambda: printer, sent.append, log=lambda _: None)
	return SimpleNamespace(cfg=cfg, printer=printer, sent=sent, proc=proc)


def to(sent: list[EmailMessage], address: str) -> list[EmailMessage]:
	return [m for m in sent if m["To"] == address]


def body(m: EmailMessage) -> str:
	return m.get_content()


# Printing --------------------------------------------------------------------------


def test_text_email_prints_with_a_short_header(env):
	out = env.proc.handle(email("Shopping list #bw", "Milk\nEggs"))
	assert out.folder == PRINTED
	(job,) = env.printer.jobs
	assert "From: Sam <sam@example.com>" in job.text
	assert "Subject: Shopping list\n" in job.text  # option words are left out
	assert "Milk\nEggs" in job.text
	assert job.opts.color == MONO

	(reply,) = to(env.sent, "sam@example.com")
	assert reply["Subject"] == "Re: Shopping list #bw"
	assert reply["In-Reply-To"] and reply["Auto-Submitted"] == "auto-replied"
	# One page needs only one side.
	assert "Printed on Test Printer (greyscale, one-sided, normal quality):" in body(reply)
	assert "- the message (1 page)" in body(reply)
	# Anyone can print, so the owner gets a copy.
	(copy,) = to(env.sent, OWNER)
	assert "sam@example.com" in copy["Subject"]


def test_attachments_print_without_the_message_unless_body(env):
	env.proc.handle(email("Report", "See attached", attachments=[("report.pdf", pdf(3))]))
	assert [j.name for j in env.printer.jobs] == ["Report - report.pdf"]
	assert "(colour, double-sided, normal quality)" in body(to(env.sent, "sam@example.com")[0])
	env.printer.jobs.clear()
	env.proc.handle(email("Report #body #pages1-2", "See attached", attachments=[("report.pdf", pdf(3))]))
	assert [(j.name, j.pages) for j in env.printer.jobs] == [
		("Report - the message", [0]),
		("Report - report.pdf", [0, 1]),
	]


def test_photos(env):
	env.proc.handle(email("Holiday #photo", "", attachments=[("beach.jpg", jpeg())]))
	(job,) = env.printer.jobs
	assert job.kind == "photo" and job.opts.photo
	reply = to(env.sent, "sam@example.com")[0]
	assert "(colour, one-sided, high quality, photo paper)" in body(reply)


def test_latest_leaves_out_quoted_replies(env):
	text = "Here you go.\n\nOn Tue, Dec 2, 2026 at 9:00 AM Alex <alex@example.net> wrote:\n> Can you print this?"
	env.proc.handle(email("Re: notes #latest", text))
	env.proc.handle(email("Re: notes", text))
	trimmed, full = (j.text for j in env.printer.jobs)
	assert "Here you go." in trimmed and "Can you print this?" not in trimmed
	assert "Can you print this?" in full


def test_unprintable_attachment_and_unknown_word(env):
	msg = parse(email("Stuff #shiny", "Files", attachments=[("a.pdf", pdf(1))]))
	msg.add_attachment(b"PK\x03\x04", maintype="application", subtype="zip", filename="files.zip")
	out = env.proc.handle(msg.as_bytes())
	assert out.folder == PRINTED
	text = body(to(env.sent, "sam@example.com")[0])
	assert "Not printed:\n- files.zip: .zip files can't be printed" in text
	assert "#shiny isn't one of the option words" in text


def test_printer_waiting_on_paper(env):
	def stuck(source, indexes, opts, job_name, progress=None, wait=True):
		return JobResult(7, "processing-stopped", message="waiting for the printer: it has no paper")

	env.printer.print_pages = stuck
	assert env.proc.handle(email("Notes")).folder == PRINTED
	text = body(to(env.sent, "sam@example.com")[0])
	assert "Sent to Test Printer, but not finished yet:" in text
	assert "- the message (1 page): waiting for the printer: it has no paper" in text


def test_a_job_canceled_at_the_printer_says_so(env):
	env.printer.print_pages = lambda *a, **k: JobResult(7, "canceled")
	out = env.proc.handle(email("Notes"))
	assert out.folder == NOT_PRINTED
	assert out.note == "Not printed: the printer didn't print the email from sam@example.com (the message: canceled)"
	assert "- the message: the printer didn't print it (canceled)" in body(to(env.sent, "sam@example.com")[0])


def test_nothing_to_print(env):
	out = env.proc.handle(email("", ""))
	assert out.folder == NOT_PRINTED and not env.printer.jobs
	assert "nothing to print" in body(to(env.sent, "sam@example.com")[0])


def test_same_email_prints_once(env):
	raw = email()
	assert env.proc.handle(raw).folder == PRINTED
	assert env.proc.handle(raw).folder == PRINTED
	assert len(env.printer.jobs) == 1


def test_printer_unreachable_leaves_the_email_for_later(env):
	def gone():
		raise service.PrinterNotFound("not on the network")

	env.proc.get_printer = gone
	raw = email()
	with pytest.raises(PrinterUnavailable):
		env.proc.handle(raw)
	env.proc.get_printer = lambda: env.printer
	assert env.proc.handle(raw).folder == PRINTED


# Who can print -----------------------------------------------------------------------


def test_unconfirmed_senders_and_bulk_mail_are_ignored(env):
	assert env.proc.handle(email(auth="fail")).folder == NOT_PRINTED
	assert env.proc.handle(email(auth="none")).folder == NOT_PRINTED
	assert env.proc.handle(email(List_Unsubscribe="<mailto:x@example.com>")).folder == NOT_PRINTED
	assert env.proc.handle(email(sender=f"Me <{ME}>")).folder == ARCHIVE
	assert not env.printer.jobs and not env.sent


def test_approved_senders_only(env):
	env.cfg.mail.who_can_print = "approved"
	env.cfg.mail.approved = ["friend@example.com"]
	assert env.proc.handle(email()).folder == NOT_PRINTED
	assert "only prints email from senders its owner has approved" in body(env.sent[0])
	env.sent.clear()
	assert env.proc.handle(email(sender="Friend <friend@example.com>")).folder == PRINTED
	assert env.proc.handle(email(sender=f"Owner <{OWNER}>")).folder == PRINTED
	assert not to(env.sent, OWNER)[1:]  # no copies for approved senders; just the owner's own confirmation


def test_ask_the_owner_then_always(env):
	env.cfg.mail.who_can_print = "ask"
	raw = email("Tickets", attachments=[("tickets.pdf", pdf(2))])
	out = env.proc.handle(raw)
	assert out.folder == WAITING and not env.printer.jobs
	(request,) = to(env.sent, OWNER)
	assert request["Subject"].startswith("Print request ")
	assert "tickets.pdf (2 pages)" in body(request)
	assert "waiting for the printer's owner" in body(to(env.sent, "sam@example.com")[0])

	env.sent.clear()
	answer = email(
		f"Re: {request['Subject']}",
		f"Always\n\nOn Wed, Dec 3, 2026 at 1:05 PM Email to Print <{ME}> wrote:\n> Reply with one word",
		sender=f"Owner <{OWNER}>",
		In_Reply_To=request["Message-ID"],
	)
	out = env.proc.handle(answer)
	assert out.folder == ARCHIVE
	assert out.moves and out.moves[0][1:] == (WAITING, PRINTED)
	assert [j.name for j in env.printer.jobs] == ["Tickets - tickets.pdf"]
	assert "Printed on Test Printer" in body(to(env.sent, "sam@example.com")[0])
	assert "sam@example.com can now print without asking" in body(to(env.sent, OWNER)[0])
	assert config.load().mail.approved == ["sam@example.com"]
	assert not env.proc.state.pending

	env.sent.clear()
	assert env.proc.handle(email("Again")).folder == PRINTED  # no need to ask now


def test_ask_the_owner_no(env):
	env.cfg.mail.who_can_print = "ask"
	env.proc.handle(email("Tickets"))
	(request,) = to(env.sent, OWNER)
	env.sent.clear()
	code = request["Subject"].split()[2]
	out = env.proc.handle(email(f"Re: Print request {code}", "no thanks", sender=f"Owner <{OWNER}>"))
	assert out.moves[0][1:] == (WAITING, NOT_PRINTED)
	assert not env.printer.jobs
	assert "wasn't printed" in body(to(env.sent, "sam@example.com")[0])
	assert config.load().mail.approved == []


def test_unclear_answer_and_expired_request(env):
	env.cfg.mail.who_can_print = "ask"
	env.proc.handle(email("Tickets"))
	(request,) = to(env.sent, OWNER)
	env.sent.clear()
	code = request["Subject"].split()[2]
	env.proc.handle(email(f"Re: Print request {code}", "hmm", sender=f"Owner <{OWNER}>"))
	assert "one word: yes, always or no" in body(env.sent[0])
	assert code in env.proc.state.pending

	env.sent.clear()
	env.proc.state.pending[code]["requested"] = time.time() - 8 * 86400
	moves = env.proc.expire_requests()
	assert moves and moves[0][1:] == (WAITING, NOT_PRINTED)
	assert "within 7 days" in body(to(env.sent, "sam@example.com")[0])


# Help, tests and limits ------------------------------------------------------------------


def test_help(env):
	out = env.proc.handle(email("#help"))
	assert out.folder == ARCHIVE and not env.printer.jobs
	(reply,) = env.sent
	assert "Emails sent here print on Test Printer." in body(reply)
	assert "#pages1-3: print only pages 1 to 3" in body(reply)


def test_test_only(env):
	out = env.proc.handle(email("Report #test #copies2", attachments=[("report.pdf", pdf(3))]))
	assert out.folder == ARCHIVE and not env.printer.jobs
	reply = env.sent[0]
	text = reply.get_body(("plain",)).get_content()
	assert text.startswith("Test only: nothing was printed.")
	assert "That's 6 pages in total." in text
	assert "The attached preview.pdf shows the pages as they'll print (one copy)." in text
	(preview,) = reply.iter_attachments()
	assert preview.get_filename() == "preview.pdf"
	assert len(pdf_pages(preview.get_content())) == 3


def pdf_pages(data: bytes) -> list:
	import pypdfium2

	doc = pypdfium2.PdfDocument(data)
	return [doc[i].get_size() for i in range(len(doc))]


def test_preview_of_a_text_email_in_greyscale(env):
	env.proc.handle(email("Notes #test #bw", "Line one\nLine two"))
	(preview,) = env.sent[0].iter_attachments()
	(size,) = pdf_pages(preview.get_content())
	assert [round(v) for v in size] == [612, 792]  # Letter, in points


def test_page_limits(env):
	env.cfg.mail.pages_per_email = 2
	out = env.proc.handle(email("Big", attachments=[("big.pdf", pdf(3))]))
	assert out.folder == NOT_PRINTED and not env.printer.jobs
	assert "the limit is 2 pages per email" in body(env.sent[0])
	# The owner has no limits.
	assert env.proc.handle(email("Big", sender=f"Owner <{OWNER}>", attachments=[("big.pdf", pdf(3))])).folder == PRINTED

	env.cfg.mail.pages_per_email = 0
	env.cfg.mail.pages_per_day = 4
	env.sent.clear()
	assert env.proc.handle(email("One", attachments=[("a.pdf", pdf(3))])).folder == PRINTED
	assert env.proc.handle(email("Two", attachments=[("b.pdf", pdf(3))])).folder == NOT_PRINTED
	assert "only 1 more can be printed today" in body(to(env.sent, "sam@example.com")[-1])


# Formatted (HTML) messages --------------------------------------------------------------


def html_email(subject: str, plain: str, html: str, related: tuple = ()) -> bytes:
	m = parse(email(subject, plain))
	m.add_alternative(html, subtype="html")
	for cid, data in related:
		m.get_payload()[1].add_related(data, "image", "jpeg", cid=f"<{cid}>", filename=f"{cid}.jpeg")
	return m.as_bytes()


@pytest.fixture
def engine(monkeypatch):
	"""Pretend the web engine is installed: it 'lays out' a one-page PDF and keeps the page it was given."""
	pages: list[str] = []

	def to_pdf(document, out_pdf, browser=None):
		pages.append(document)
		out_pdf.write_bytes(pdf(1))
		return out_pdf

	monkeypatch.setattr(render, "find_browser", lambda configured=None: "/fake/engine")
	monkeypatch.setattr("emailprint.webpage.to_pdf", to_pdf)
	monkeypatch.setattr("emailprint.webpage.fetch_images", lambda urls: {})
	return pages


def test_formatted_message_prints_as_it_looks(env, engine):
	env.proc.handle(html_email("Menu", "Soup\nBread", "<h1>Menu</h1><p>Soup</p><p>Bread</p>"))
	(job,) = env.printer.jobs
	assert job.text is None  # a laid-out PDF, not plain text
	(page,) = engine
	assert "<h1>Menu</h1>" in page and "<b>From:</b> Sam &lt;sam@example.com&gt;" in page


def test_a_layout_stopped_by_the_sandbox_says_how_to_fix_it(env, engine, monkeypatch):
	def to_pdf(document, out_pdf, browser=None):
		err = RenderError("the page couldn't be laid out for printing")
		err.add_note("The web engine said:\n[FATAL:zygote_host_impl_linux.cc(132)] No usable sandbox!")
		raise err

	monkeypatch.setattr("emailprint.webpage.to_pdf", to_pdf)
	logged: list[str] = []
	env.proc.log = logged.append
	env.proc.handle(html_email("Menu", "Soup\nBread", "<h1>Menu</h1><p>Soup</p>"))
	(job,) = env.printer.jobs
	assert job.text and "Soup" in job.text  # printed as plain text
	assert "To let the web engine start its sandbox on this computer: email-print web-engine --fix" in logged


def test_latest_uses_plain_text(env, engine):
	env.proc.handle(html_email("Re: Menu #latest", "OK\n\nOn Tue, Dec 2, 2026 Al wrote:\n> Menu?", "<p>OK</p>"))
	(job,) = env.printer.jobs
	assert job.text and "OK" in job.text and "Menu?" not in job.text
	assert not engine


def test_photo_email_prints_the_photos(env, engine):
	env.proc.handle(html_email("Look", "Look!", '<p>Look!</p><img src="cid:p1">', related=[("p1", jpeg())]))
	assert [j.kind for j in env.printer.jobs] == ["photo"]
	assert not engine


def test_long_message_with_photos_prints_the_message_and_then_the_photos(env, engine):
	text = "We had a great day at the lake. " * 20
	env.proc.handle(html_email("Trip", text, f'<p>{text}</p><img src="cid:p1">', related=[("p1", jpeg())]))
	assert [j.kind for j in env.printer.jobs] == ["pages", "photo"]
	assert "data:image" not in engine[0]
	assert "Photo p1.jpeg: printed on a sheet of its own." in engine[0]


def test_without_the_engine_photos_follow_the_plain_message(env, monkeypatch):
	monkeypatch.setattr(render, "find_browser", lambda configured=None: None)
	text = "We had a great day at the lake. " * 20
	env.proc.handle(html_email("Trip", text, f'<p>{text}</p><img src="cid:p1">', related=[("p1", jpeg())]))
	assert [j.kind for j in env.printer.jobs] == ["pages", "photo"]


def test_photo_email_with_body_prints_the_message_and_the_photo_on_its_own_sheet(env, engine):
	# What an iPhone sends: the photo placed in the message. It was sent to be printed, so it
	# gets a sheet of its own, and the message (asked for with #body) notes where it was.
	env.proc.handle(html_email("Look #body", "Look!", '<p>Look!</p><img src="cid:p1">', related=[("p1", jpeg())]))
	assert [j.kind for j in env.printer.jobs] == ["pages", "photo"]
	assert "data:image" not in engine[0] and "Look!" in engine[0] and "Photo p1.jpeg" in engine[0]


def test_small_pictures_stay_in_the_message(env, engine):
	text = "Thanks for coming. " * 30
	env.proc.handle(html_email("Thanks", text, f'<p>{text}</p><img src="cid:logo">', related=[("logo", jpeg(300, 80))]))
	assert [j.kind for j in env.printer.jobs] == ["pages"]
	assert "data:image/jpeg;base64," in engine[0]


def test_photo_still_prints_if_the_formatted_message_fails(env, engine, monkeypatch):
	def broken(document, out_pdf, browser=None):
		out_pdf.write_bytes(b"not a pdf")
		return out_pdf

	monkeypatch.setattr("emailprint.webpage.to_pdf", broken)
	env.proc.handle(html_email("Look #body", "Look!", '<p>Look!</p><img src="cid:p1">', related=[("p1", jpeg())]))
	assert [j.kind for j in env.printer.jobs] == ["pages", "photo"]
	assert env.printer.jobs[0].text and "Look!" in env.printer.jobs[0].text
	assert "Couldn't print" not in body(to(env.sent, "sam@example.com")[-1])

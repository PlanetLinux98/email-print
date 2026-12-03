"""Reading emails: is the sender genuine, is it bulk mail, and what's in it."""

import io
from email.message import EmailMessage

from PIL import Image

from emailprint import content, trust

GOOD = (
	"mx.google.com; dkim=pass header.i=@example.com header.s=s1 header.b=abc; "
	"spf=pass (google.com: domain of sam@example.com designates 192.0.2.1 as permitted sender) "
	"smtp.mailfrom=sam@example.com; dmarc=pass (p=NONE sp=NONE dis=NONE) header.from=example.com"
)


def msg(auth: list[str] | None = None, sender: str = "Sam <sam@example.com>", **headers) -> EmailMessage:
	m = EmailMessage()
	for value in auth if auth is not None else [GOOD]:
		m["Authentication-Results"] = value
	m["From"] = sender
	m["Subject"] = "Hello"
	for k, v in headers.items():
		m[k.replace("_", "-")] = v
	m.set_content("Hi")
	return m


def jpeg(w: int, h: int) -> bytes:
	buf = io.BytesIO()
	Image.new("RGB", (w, h), (200, 30, 30)).save(buf, "JPEG")
	return buf.getvalue()


# Sender checks ---------------------------------------------------------------


def test_dmarc_pass_is_genuine():
	s = trust.sender_of(msg())
	assert (s.address, s.name, s.genuine) == ("sam@example.com", "Sam", True)


def test_dmarc_fail_is_not_genuine():
	s = trust.sender_of(
		msg(["mx.google.com; dkim=fail header.i=@example.com; dmarc=fail (p=REJECT) header.from=example.com"])
	)
	assert not s.genuine and "DMARC" in s.reason


def test_only_gmails_own_header_counts():
	# Gmail puts its header on top; a "pass" lower down came with the email and could be forged.
	forged = msg(["mx.google.com; dmarc=fail (p=NONE) header.from=example.com", GOOD])
	assert not trust.sender_of(forged).genuine
	assert not trust.sender_of(msg(["evil.example; dmarc=pass header.from=example.com"])).genuine
	assert not trust.sender_of(msg([])).genuine


def test_dkim_or_spf_for_the_same_domain_without_dmarc():
	dkim = msg(
		["mx.google.com; dkim=pass header.i=@mail.example.com header.s=x; spf=neutral smtp.mailfrom=x@other.net"]
	)
	assert trust.sender_of(dkim).genuine
	spf = msg(["mx.google.com; spf=pass smtp.mailfrom=bounce@example.com"])
	assert trust.sender_of(spf).genuine
	other = msg(["mx.google.com; dkim=pass header.i=@other.net; spf=pass smtp.mailfrom=x@other.net"])
	assert not trust.sender_of(other).genuine


def test_bulk_and_automatic_mail():
	assert trust.automatic_reason(msg()) is None
	assert trust.automatic_reason(msg(Auto_Submitted="auto-replied"))
	assert trust.automatic_reason(msg(Auto_Submitted="no")) is None
	assert trust.automatic_reason(msg(Precedence="bulk"))
	assert trust.automatic_reason(msg(List_Unsubscribe="<mailto:unsub@example.com>"))
	assert trust.automatic_reason(msg(List_Id="<news.example.com>"))


def test_no_replies_to_no_reply_addresses():
	ok = trust.Sender("", "sam@example.com", True)
	assert trust.may_reply_to(ok)
	assert not trust.may_reply_to(trust.Sender("", "no-reply@example.com", True))
	assert not trust.may_reply_to(trust.Sender("", "mailer-daemon@example.com", True))
	assert not trust.may_reply_to(trust.Sender("", "sam@example.com", False))


# What's in an email ------------------------------------------------------------


def test_plain_text_and_attachments():
	m = msg()
	m.add_attachment(b"%PDF-1.4 fake", maintype="application", subtype="pdf", filename="report.pdf")
	m.add_attachment(b"sig", maintype="application", subtype="pkcs7-signature", filename="smime.p7s")
	m.add_attachment(b"BEGIN:VCALENDAR", maintype="text", subtype="calendar", filename="invite.ics")
	c = content.extract(m)
	assert c.text == "Hi"
	assert [a.filename for a in c.attachments] == ["report.pdf"]
	assert len(c.skipped) == 2


def test_iphone_photo_in_the_message_prints_but_logos_dont():
	m = msg()
	m.set_content("Here's the photo")
	m.add_alternative('<p>Here\'s the photo</p><img src="cid:p1"><img src="cid:logo">', subtype="html")
	html = m.get_payload()[1]
	html.add_related(jpeg(1600, 1200), "image", "jpeg", cid="<p1>", filename="IMG_0001.jpeg", disposition="inline")
	html.add_related(jpeg(120, 40), "image", "jpeg", cid="<logo>", filename="logo.jpg", disposition="inline")
	c = content.extract(m)
	assert c.text == "Here's the photo"
	assert not c.attachments
	assert [a.filename for a in c.photos] == ["IMG_0001.jpeg"]  # the logo isn't a photo
	assert set(c.inline) == {"p1", "logo"}  # but both show in the formatted version
	assert content.is_photo_email(c)


def test_long_message_with_a_photo_is_a_message():
	m = msg()
	m.set_content("Trip report. " * 40)
	m.add_alternative('<p>Trip report.</p><img src="cid:p1">', subtype="html")
	m.get_payload()[1].add_related(jpeg(1600, 1200), "image", "jpeg", cid="<p1>", filename="IMG_0002.jpeg")
	c = content.extract(m)
	assert [a.filename for a in c.photos] == ["IMG_0002.jpeg"]
	assert not content.is_photo_email(c)


def test_pictures_without_html_are_attachments():
	# Apple Mail without formatting: text, a picture, more text.
	m = msg()
	m.make_mixed()
	m.add_attachment(jpeg(1600, 1200), "image", "jpeg", filename="IMG_0003.jpeg", disposition="inline", cid="<x>")
	m.add_attachment(jpeg(60, 60), "image", "jpeg", filename="tiny.jpg", disposition="inline")
	c = content.extract(m)
	assert [a.filename for a in c.attachments] == ["IMG_0003.jpeg"]
	assert any("tiny.jpg" in s for s in c.skipped)


def test_html_only_message():
	m = msg()
	m.set_content(
		"<html><head><style>p{color:red}</style></head><body><h1>Trip</h1><p>Day one:<br>beach</p>"
		"<ul><li>sun cream</li><li>hat</li></ul></body></html>",
		subtype="html",
	)
	c = content.extract(m)
	assert c.from_html
	assert c.text == "Trip\n\nDay one:\nbeach\n\n• sun cream\n• hat"


def test_forwarded_as_attachment():
	inner = msg(sender="Alex <alex@example.net>")
	del inner["Subject"]
	inner["Subject"] = "Tickets"
	inner.add_attachment(b"%PDF-1.4 fake", maintype="application", subtype="pdf", filename="tickets.pdf")
	outer = msg()
	outer.add_attachment(inner)
	c = content.extract(outer)
	assert [a.label for a in c.attachments] == ["forwarded email “Tickets”", "tickets.pdf"]
	text = c.attachments[0].data.decode()
	assert "From: Alex <alex@example.net>" in text and "Subject: Tickets" in text and "Hi" in text


def test_safe_filenames():
	assert content.safe_filename("../../etc/passwd", "text/plain", 1) == "passwd.txt"
	assert content.safe_filename(None, "image/jpeg", 3) == "attachment-3.jpg"
	assert content.safe_filename("scan", "application/pdf", 1) == "scan.pdf"


# Leaving out quoted replies ---------------------------------------------------


def test_trim_gmail_reply():
	text = "Sounds good!\n\nOn Wed, Dec 3, 2026 at 1:05 PM Sam Smith <\nsam@example.com> wrote:\n\n> Lunch?\n> Sam"
	assert content.trim_quoted(text) == "Sounds good!"


def test_trim_apple_and_outlook_replies():
	apple = "Yes\n\nSent from my iPhone\n\nOn Dec 3, 2026, at 1:05 PM, Sam <sam@example.com> wrote:\n\n> Print?"
	assert content.trim_quoted(apple) == "Yes\n\nSent from my iPhone"
	outlook = "Done.\n\n-----Original Message-----\nFrom: Sam\nSent: Wednesday\nSubject: Report"
	assert content.trim_quoted(outlook) == "Done."
	outlook2 = "Done.\n\nFrom: Sam Smith <sam@example.com>\nSent: Wednesday, December 3, 2026\nTo: Me\nSubject: Re"
	assert content.trim_quoted(outlook2) == "Done."


def test_forwarded_messages_are_kept():
	text = (
		"See below\n\n---------- Forwarded message ---------\nFrom: Alex\nSubject: Tickets\n\n"
		"Here they are.\n\nOn Tue, Dec 2, 2026 Sam wrote:\n> Send them?"
	)
	trimmed = content.trim_quoted(text)
	assert trimmed.startswith("See below")
	assert "Here they are." in trimmed and "Forwarded message" in trimmed
	outlook_forward = "FYI\n\nFrom: Alex <alex@example.net>\nSent: Tuesday\nTo: Sam\nSubject: Tickets\n\nHere."
	assert "Here." in content.trim_quoted(outlook_forward, "FW: Tickets")
	assert content.trim_quoted(outlook_forward, "RE: Tickets") == "FYI"


def test_quoted_lines_without_a_marker():
	assert content.trim_quoted("Agreed.\n> earlier text\n> more\nThanks") == "Agreed.\nThanks"

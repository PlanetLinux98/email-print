"""Reading print options from an email's subject line.

Options are words starting with #, in any case, anywhere in the subject:
"Boarding pass #single #bw" or "#pages1,3,5-7 #copies2 Report".
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

COLOR = "color"
MONO = "monochrome"
DOUBLE = "two-sided-long-edge"
SINGLE = "one-sided"
QUALITIES = ("draft", "normal", "high")
MAX_COPIES = 99

# Every way of writing a dash that phones and keyboards produce.
_DASH = "-‐‑‒–—―−"
_DASH_CLASS = "[" + re.escape(_DASH) + "]"


@dataclass(frozen=True)
class PageSelection:
	"""Pages to print, as 1-based inclusive ranges. end=None means "to the last page"."""

	ranges: tuple[tuple[int, int | None], ...]

	def resolve(self, page_count: int) -> tuple[list[int], list[int]]:
		"""Return (0-based page indexes to print in document order, requested pages past the end)."""
		wanted: set[int] = set()
		missing: set[int] = set()
		for start, end in self.ranges:
			last = page_count if end is None else end
			for p in range(start, last + 1):
				if p <= page_count:
					wanted.add(p - 1)
				else:
					missing.add(p)
			if end is None and start > page_count:
				missing.add(start)
		return sorted(wanted), sorted(missing)

	def describe(self) -> str:
		parts = []
		for start, end in sorted(self.ranges, key=lambda r: r[0]):
			if end is None:
				parts.append(f"{start} to the end")
			elif end == start:
				parts.append(str(start))
			else:
				parts.append(f"{start}-{end}")
		return ", ".join(parts)


@dataclass(frozen=True)
class PrintOptions:
	color: str = COLOR
	sides: str = DOUBLE
	quality: str = "normal"
	copies: int = 1
	pages: PageSelection | None = None
	photo: bool = False
	body: bool = False
	latest: bool = False
	test: bool = False
	help: bool = False

	def describe(self) -> str:
		"""A short plain-language summary for confirmation emails."""
		parts = [
			"colour" if self.color == COLOR else "greyscale",
			"double-sided" if self.sides == DOUBLE and not self.photo else "one-sided",
			"high quality" if self.photo else f"{self.quality} quality",
		]
		if self.photo:
			parts.append("photo paper")
		if self.copies > 1:
			parts.append(f"{self.copies} copies")
		if self.pages:
			parts.append(f"pages {self.pages.describe()}")
		return ", ".join(parts)


@dataclass
class ParsedSubject:
	options: PrintOptions
	subject: str  # the subject with option words removed
	unknown: list[str] = field(default_factory=list)
	problems: list[str] = field(default_factory=list)


# Option words, compared after lowercasing and removing "-" and "_".
_FLAGS: dict[str, dict] = {}


def _flag(names: str, **changes) -> None:
	for n in names.split():
		_FLAGS[n] = changes


_flag("colour color colours colors", color=COLOR)
_flag("bw b&w blackandwhite blackwhite grey gray greyscale grayscale mono monochrome", color=MONO)
_flag("single singlesided onesided 1sided simplex", sides=SINGLE)
_flag("double doublesided twosided 2sided duplex", sides=DOUBLE)
_flag("draft", quality="draft")
_flag("normal standard", quality="normal")
_flag("high best highquality hq", quality="high")
_flag("photo photos", photo=True)
_flag("body message", body=True)
_flag("latest noreplies noquotes", latest=True)
_flag("replies quotes", latest=False)
_flag("test preview", test=True)
_flag("help", help=True)

_NUM_RANGE = rf"\d+\s*(?:(?:{_DASH_CLASS}|\bto\b)\s*\d*)?|(?:{_DASH_CLASS})\s*\d+"
_PAGE_SPEC = rf"(?:{_NUM_RANGE})(?:\s*[,;]\s*(?:{_NUM_RANGE}))*"
_PAGES_RE = re.compile(rf"#pages?\s*[=:]?\s*(?P<spec>{_PAGE_SPEC})", re.IGNORECASE)
_PAGES_BARE_RE = re.compile(r"#pages?\b", re.IGNORECASE)
_COPIES_RE = re.compile(
	r"#(?:copies|copy|x)\s*[=:]?\s*(?P<n>\d+)\b|#(?P<n2>\d+)\s*(?:copies|copy|x)\b",
	re.IGNORECASE,
)
_TAG_RE = re.compile(r"#(?P<word>[A-Za-z][\w&-]*)")


def parse_page_spec(spec: str) -> PageSelection:
	"""Parse "1,3,5-7", "1, 3, 5,6-7", "5-" or "-3" into a PageSelection."""
	ranges: list[tuple[int, int | None]] = []
	for item in re.split(r"\s*[,;]\s*", spec.strip()):
		if not item:
			continue
		item = re.sub(rf"\s*(?:{_DASH_CLASS}|\bto\b)\s*", "-", item, flags=re.IGNORECASE)
		if item.startswith("-"):
			start, end = 1, int(item[1:])
		elif item.endswith("-"):
			start, end = int(item[:-1]), None
		elif "-" in item:
			a, b = item.split("-", 1)
			start, end = int(a), int(b)
		else:
			start = end = int(item)
		start = max(start, 1)
		if end is not None and end < start:
			start, end = end, start
		ranges.append((start, end))
	if not ranges:
		raise ValueError("no pages given")
	return PageSelection(tuple(ranges))


def parse_subject(subject: str, defaults: PrintOptions | None = None) -> ParsedSubject:
	"""Read option words from a subject line, starting from the given defaults."""
	opts = defaults or PrintOptions()
	problems: list[str] = []
	unknown: list[str] = []
	spans: list[tuple[int, int]] = []

	def taken(start: int) -> bool:
		return any(a <= start < b for a, b in spans)

	for m in _PAGES_RE.finditer(subject):
		try:
			opts = replace(opts, pages=parse_page_spec(m.group("spec")))
		except ValueError:
			problems.append(f"couldn't read the page list in {m.group(0).strip()!r}")
		spans.append(m.span())
	for m in _PAGES_BARE_RE.finditer(subject):
		if not taken(m.start()):
			problems.append("#pages needs a list of pages, such as #pages1-3")
			spans.append(m.span())

	for m in _COPIES_RE.finditer(subject):
		if taken(m.start()):
			continue
		n = int(m.group("n") or m.group("n2"))
		if n < 1:
			problems.append("copies must be at least 1")
		elif n > MAX_COPIES:
			problems.append(f"at most {MAX_COPIES} copies can be printed; printing {MAX_COPIES}")
			opts = replace(opts, copies=MAX_COPIES)
		else:
			opts = replace(opts, copies=n)
		spans.append(m.span())

	for m in _TAG_RE.finditer(subject):
		if taken(m.start()):
			continue
		word = m.group("word")
		key = word.lower().replace("-", "").replace("_", "")
		if key in _FLAGS:
			opts = replace(opts, **_FLAGS[key])
			spans.append(m.span())
		elif key in ("copies", "copy"):
			problems.append("#copies needs a number, such as #copies2")
			spans.append(m.span())
		else:
			unknown.append("#" + word)

	clean = subject
	for a, b in sorted(spans, reverse=True):
		clean = clean[:a] + " " + clean[b:]
	clean = re.sub(r"\s+", " ", clean).strip()
	return ParsedSubject(options=opts, subject=clean, unknown=unknown, problems=problems)


# The #help reply, in sections. Each entry is (key, words, what it does). The key
# names an option some printers can't do; None means every printer can.
_HELP: tuple[tuple[str, tuple[tuple[str | None, str, str], ...]], ...] = (
	(
		"Colour",
		(
			("colour", "#colour or #color", "print in colour"),
			(None, "#bw, #grey or #mono", "print in greyscale"),
		),
	),
	(
		"Sides",
		(
			("double", "#double or #duplex", "print on both sides of the paper"),
			(None, "#single", "print on one side"),
		),
	),
	(
		"Quality",
		(
			("draft", "#draft", "faster, uses less ink"),
			(None, "#normal", "normal quality"),
			("high", "#high or #best", "best quality"),
			(
				"photo",
				"#photo",
				"when photo paper is loaded, print with the photo paper setting at best quality, one-sided",
			),
		),
	),
	(
		"Copies and pages",
		(
			(None, "#copies2", "print 2 copies (also #copies 2 or #2copies)"),
			(None, "#pages1-3", "print only pages 1 to 3"),
			(None, "#pages1,3,5-7", "any mix of pages and ranges"),
			(None, "#pages5-", "page 5 to the end"),
		),
	),
	(
		"The email itself",
		(
			(None, "#body", "also print the message when there are attachments or photos"),
			(None, "#latest", "leave out earlier messages quoted in a reply"),
		),
	),
	(
		"Other",
		(
			(None, "#test", "don't print; reply with what would print"),
			(None, "#help", "reply with this list"),
		),
	),
)


def help_text(
	printer: str | None = None,
	defaults: str | None = None,
	unsupported: Mapping[str, str] | None = None,
	borderless: bool = False,
) -> str:
	"""The #help reply.

	Options the printer can do come first, by section. Options it can't do are
	listed last, under their own heading, with what printing does instead.
	`unsupported` maps option keys ("colour", "double", "draft", "high", "photo")
	to that explanation. `borderless` says #photo prints photos to the paper's edges.
	"""
	unsupported = unsupported or {}
	lines = []
	if printer:
		lines.append(f"Emails sent here print on {printer}.")
	lines.append(
		"Add any of these words to the subject line to change how your email prints. "
		"Upper or lower case both work, and they can go anywhere in the subject."
	)
	if defaults:
		lines.append(f"With no words added, emails print like this: {defaults}.")
	for section, entries in _HELP:
		shown = [
			f"{words}: {what}" + (", photos fill the paper to its edges" if key == "photo" and borderless else "")
			for key, words, what in entries
			if key not in unsupported
		]
		if shown:
			lines += ["", section, *shown]
	missing = [
		f"{words}: {unsupported[key]}" for _, entries in _HELP for key, words, _ in entries if key in unsupported
	]
	if missing:
		lines += [
			"",
			f"Not supported on {printer or 'this printer'}",
			"These words won't stop an email printing. This is what happens instead:",
			*missing,
		]
	return "\n".join(lines) + "\n"

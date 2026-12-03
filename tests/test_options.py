import pytest

from emailprint.options import (
	COLOR,
	DOUBLE,
	MONO,
	SINGLE,
	PageSelection,
	PrintOptions,
	parse_page_spec,
	parse_subject,
)


def pages(spec, count=10):
	return [i + 1 for i in parse_page_spec(spec).resolve(count)[0]]


def test_defaults_without_options():
	p = parse_subject("Boarding pass")
	assert p.options == PrintOptions()
	assert p.subject == "Boarding pass"
	assert not p.unknown and not p.problems


@pytest.mark.parametrize(
	"word,field,value",
	[
		("#bw", "color", MONO),
		("#B&W", "color", MONO),
		("#grey", "color", MONO),
		("#gray", "color", MONO),
		("#Mono", "color", MONO),
		("#colour", "color", COLOR),
		("#color", "color", COLOR),
		("#single", "sides", SINGLE),
		("#single-sided", "sides", SINGLE),
		("#double", "sides", DOUBLE),
		("#duplex", "sides", DOUBLE),
		("#draft", "quality", "draft"),
		("#normal", "quality", "normal"),
		("#high", "quality", "high"),
		("#BEST", "quality", "high"),
		("#photo", "photo", True),
		("#body", "body", True),
		("#latest", "latest", True),
		("#test", "test", True),
		("#help", "help", True),
	],
)
def test_flags(word, field, value):
	start = PrintOptions(
		color=COLOR if value == MONO else MONO,
		sides=SINGLE if value == DOUBLE else DOUBLE,
		quality="draft" if value != "draft" else "high",
	)
	p = parse_subject(f"Report {word} final", start)
	assert getattr(p.options, field) == value
	assert p.subject == "Report final"


def test_options_override_changed_defaults():
	defaults = PrintOptions(color=MONO, sides=SINGLE, quality="draft")
	p = parse_subject("#colour #double #normal", defaults)
	assert (p.options.color, p.options.sides, p.options.quality) == (COLOR, DOUBLE, "normal")


@pytest.mark.parametrize(
	"spec,expected",
	[
		("1-3", [1, 2, 3]),
		("1,3", [1, 3]),
		("1,3,5-7", [1, 3, 5, 6, 7]),
		("1,3,5,6-7", [1, 3, 5, 6, 7]),
		("1, 3, 5 - 7", [1, 3, 5, 6, 7]),
		("7-5", [5, 6, 7]),
		("5-", [5, 6, 7, 8, 9, 10]),
		("-3", [1, 2, 3]),
		("3,1,2-3", [1, 2, 3]),
		("2–4", [2, 3, 4]),  # en dash, as phones type it
		("2—4", [2, 3, 4]),  # em dash
		("2 to 4", [2, 3, 4]),
		("1;4", [1, 4]),
	],
)
def test_page_specs(spec, expected):
	assert pages(spec) == expected


def test_pages_past_the_end():
	wanted, missing = parse_page_spec("2,9-11,20-").resolve(10)
	assert [i + 1 for i in wanted] == [2, 9, 10]
	assert missing == [11, 20]


@pytest.mark.parametrize(
	"subject",
	[
		"#pages1,3,5-7 Report",
		"#pages 1, 3, 5-7 Report",
		"#Pages=1,3,5-7 Report",
		"Report #pages1,3,5,6-7",
		"#page1,3,5-7 Report",
	],
)
def test_pages_in_subject(subject):
	p = parse_subject(subject)
	assert [i + 1 for i in p.options.pages.resolve(10)[0]] == [1, 3, 5, 6, 7]
	assert p.subject == "Report"


def test_pages_stop_at_words_and_years():
	p = parse_subject("#pages1-3 2024 budget")
	assert [i + 1 for i in p.options.pages.resolve(3000)[0]] == [1, 2, 3]
	assert p.subject == "2024 budget"


def test_pages_without_numbers_is_a_problem():
	p = parse_subject("Report #pages")
	assert p.options.pages is None
	assert p.problems


@pytest.mark.parametrize("subject", ["#copies2", "#copies 2", "#Copies=2", "#2copies", "#2 copies", "#x2"])
def test_copies(subject):
	p = parse_subject(f"Flyer {subject}")
	assert p.options.copies == 2
	assert p.subject == "Flyer"


def test_too_many_copies_is_capped():
	p = parse_subject("#copies500")
	assert p.options.copies == 99
	assert p.problems


def test_unknown_words_are_reported_and_kept():
	p = parse_subject("Order #12345 #urgent #bw")
	assert p.unknown == ["#urgent"]
	assert p.subject == "Order #12345 #urgent"
	assert p.options.color == MONO


def test_last_option_wins():
	assert parse_subject("#bw #colour").options.color == COLOR


def test_describe():
	opts = parse_subject("#bw #single #copies3 #pages2-4").options
	assert opts.describe() == "greyscale, one-sided, normal quality, 3 copies, pages 2-4"


def test_page_selection_describe():
	assert PageSelection(((5, None), (1, 1), (2, 3))).describe() == "1, 2-3, 5 to the end"

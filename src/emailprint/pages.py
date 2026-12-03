"""The settings page's HTML.

Plain pages and forms, with no scripts, that work with a keyboard and screen
readers: one h1 per page, a skip link, every field labelled with its hint and
error tied to it, errors listed at the top with links to their fields, and
messages announced as they appear. The layout follows the browser's text size
and its light or dark mode.

Every value shown is escaped here; `hint` and `body` arguments are HTML, so
callers escape what goes into them.
"""

from __future__ import annotations

from collections.abc import Sequence
from html import escape

WHO_OPTIONS = (
	("anyone", "Anyone"),
	("ask", "Approved senders. Asks approval for others."),
	("approved", "Approved senders only"),
)

NAV = (
	("/", "Settings"),
	("/approvals", "Waiting for approval"),
	("/printer", "Printer"),
	("/mailbox", "Mailbox"),
	("/background", "Background"),
)


def e(value: object) -> str:
	return escape(str(value), quote=True)


def layout(
	title: str,
	body: str,
	current: str | None = None,
	waiting: int = 0,
	notice: tuple[str, str] | None = None,
	errors: Sequence[tuple[str, str]] = (),
	caption: str = "",
) -> str:
	"""A whole page. `current` is the page's path in the navigation (None: no navigation).
	`notice` is (kind, text), kind "done" or "problem". `errors` are (field id, message).
	`caption` goes before the heading, as in "Step 2 of 6"."""
	nav = ""
	if current is not None:
		items = []
		for path, label in NAV:
			text = f"{label} ({waiting})" if path == "/approvals" and waiting else label
			here = ' aria-current="page"' if path == current else ""
			items.append(f'<li><a href="{path}"{here}>{e(text)}</a></li>')
		nav = f'<nav aria-label="Pages"><ul>{"".join(items)}</ul></nav>'
	top = ""
	if errors:
		links = "".join(f'<li><a href="#{e(field)}">{e(message)}</a></li>' for field, message in errors)
		top = (
			'<div class="error-summary" role="alert" aria-labelledby="error-summary-title" tabindex="-1">'
			f'<h2 id="error-summary-title">There’s a problem</h2><ul>{links}</ul></div>'
		)
	elif notice:
		kind, text = notice
		role = "alert" if kind == "problem" else "status"
		top = f'<div class="notice {e(kind)}" role="{role}"><p>{e(text)}</p></div>'
	site = "" if "email-print" in title else " – email-print"
	full_title = f"{'Error: ' if errors else ''}{title}{f' ({caption.lower()})' if caption else ''}{site}"
	heading = f'<span class="caption">{e(caption)}</span> {e(title)}' if caption else e(title)
	return (
		'<!doctype html><html lang="en"><head><meta charset="utf-8">'
		'<meta name="viewport" content="width=device-width, initial-scale=1">'
		f'<title>{e(full_title)}</title><link rel="stylesheet" href="/style.css"></head><body>'
		'<a class="skip" href="#main">Skip to main content</a>'
		f'<header><p class="site">email-print</p>{nav}</header>'
		f'<main id="main" tabindex="-1"><h1>{heading}</h1>{top}{body}</main></body></html>'
	)


# Form parts ---------------------------------------------------------------


def form(action: str, token: str, inner: str, label: str = "") -> str:
	labelled = f' aria-label="{e(label)}"' if label else ""
	return (
		f'<form method="post" action="{e(action)}"{labelled}>'
		f'<input type="hidden" name="token" value="{e(token)}">{inner}</form>'
	)


def button(text: str, name: str = "", value: str = "", secondary: bool = False) -> str:
	attrs = f' name="{e(name)}" value="{e(value)}"' if name else ""
	return f'<button type="submit"{attrs} class="{"secondary" if secondary else "primary"}">{e(text)}</button>'


def _described(field: str, hint: str, error: str) -> str:
	ids = [i for i, on in ((f"{field}-hint", hint), (f"{field}-error", error)) if on]
	return (f' aria-describedby="{" ".join(ids)}"' if ids else "") + (' aria-invalid="true"' if error else "")


def _hint_and_error(field: str, hint: str, error: str) -> str:
	out = f'<p class="hint" id="{field}-hint">{hint}</p>' if hint else ""
	if error:
		out += f'<p class="error" id="{field}-error"><span class="visually-hidden">Error: </span>{e(error)}</p>'
	return out


def text_field(
	field: str, label: str, value: object, hint: str = "", error: str = "", kind: str = "text", attrs: str = ""
) -> str:
	return (
		f'<div class="field{" has-error" if error else ""}"><label for="{field}">{e(label)}</label>'
		f"{_hint_and_error(field, hint, error)}"
		f'<input id="{field}" name="{field}" type="{kind}" value="{e(value)}"{_described(field, hint, error)} {attrs}>'
		"</div>"
	)


def textarea(field: str, label: str, value: str, hint: str = "", error: str = "", rows: int = 5) -> str:
	return (
		f'<div class="field{" has-error" if error else ""}"><label for="{field}">{e(label)}</label>'
		f"{_hint_and_error(field, hint, error)}"
		f'<textarea id="{field}" name="{field}" rows="{rows}" spellcheck="false" autocapitalize="none"'
		f"{_described(field, hint, error)}>{e(value)}</textarea></div>"
	)


def radios(
	field: str, legend: str, options: Sequence[tuple[str, str]], checked: str, hint: str = "", error: str = ""
) -> str:
	"""Radio buttons. The field's id (for error links) is the first option's."""
	items = []
	for n, (value, label) in enumerate(options):
		ident = field if n == 0 else f"{field}-{value}"
		mark = " checked" if value == checked else ""
		items.append(
			f'<div class="radio"><input type="radio" id="{ident}" name="{field}" value="{e(value)}"{mark}>'
			f'<label for="{ident}">{e(label)}</label></div>'
		)
	return (
		f'<fieldset class="field{" has-error" if error else ""}"{_described(field, hint, error)}>'
		f"<legend>{e(legend)}</legend>{_hint_and_error(field, hint, error)}{''.join(items)}</fieldset>"
	)


def paragraphs(*lines: str) -> str:
	return "".join(f"<p>{e(line)}</p>" for line in lines if line)


def paper_name(keyword: str) -> str:
	"""A paper size as people know it: na_letter_8.5x11in is Letter (8.5 × 11 in)."""
	parts = keyword.split("_")
	if len(parts) < 3:
		return keyword
	name, size = parts[1].replace("-", " "), parts[-1]
	name = name.upper() if len(name) <= 3 else name.capitalize()
	for unit in ("in", "mm"):
		if size.endswith(unit) and "x" in size:
			width, height = size[: -len(unit)].split("x", 1)
			return f"{name} ({width} × {height} {unit})"
	return name


STYLE = """
:root {
	--text: #1b1b1b; --muted: #4a4a4a; --background: #ffffff; --panel: #f3f4f6; --line: #8a8a8a;
	--link: #0b57d0; --button: #0b57d0; --button-text: #ffffff; --focus: #b04500;
	--error: #b3261e; --done: #146c2e;
	color-scheme: light dark;
}
@media (prefers-color-scheme: dark) {
	:root {
		--text: #e8e8e8; --muted: #c4c4c4; --background: #121212; --panel: #1e1f22; --line: #8f8f8f;
		--link: #8ab4f8; --button: #8ab4f8; --button-text: #0b1b33; --focus: #ffb870;
		--error: #f2b8b5; --done: #8fd19e;
	}
}
* { box-sizing: border-box; }
body {
	margin: 0; background: var(--background); color: var(--text);
	font: 1.0625rem/1.55 system-ui, -apple-system, "Segoe UI", Roboto, Ubuntu, sans-serif;
}
header, main { max-width: 44rem; margin: 0 auto; padding: 0 1rem; }
header { padding-top: 1rem; border-bottom: 1px solid var(--line); }
.site { margin: 0; font-weight: 700; }
nav ul { list-style: none; margin: .5rem 0 0; padding: 0; display: flex; flex-wrap: wrap; gap: .25rem 1.25rem; }
nav a { display: inline-block; padding: .5rem 0; }
nav a[aria-current="page"] { font-weight: 700; color: var(--text); text-decoration-thickness: .2em; }
main { padding-bottom: 3rem; }
main:focus { outline: none; }
h1 { font-size: 2rem; line-height: 1.2; margin: 1.5rem 0 1rem; }
h2 { font-size: 1.4rem; margin: 2.25rem 0 .75rem; }
h3 { font-size: 1.15rem; margin: 1.5rem 0 .5rem; }
a { color: var(--link); text-underline-offset: .15em; }
.skip { position: absolute; left: -999rem; }
.skip:focus { position: static; display: inline-block; margin: .5rem 1rem; }
:focus-visible { outline: 3px solid var(--focus); outline-offset: 3px; }
.visually-hidden {
	position: absolute !important; width: 1px; height: 1px; overflow: hidden;
	clip: rect(0 0 0 0); clip-path: inset(50%); white-space: nowrap;
}
section { border-top: 1px solid var(--line); margin-top: 2rem; }
section:first-of-type { border-top: none; margin-top: 0; }
.field { margin: 0 0 1.5rem; }
fieldset { border: none; padding: 0; }
legend, label { font-weight: 600; }
fieldset label { font-weight: 400; }
legend { padding: 0; margin-bottom: .25rem; }
.hint { color: var(--muted); margin: .1rem 0 .4rem; }
input[type="text"], input[type="email"], input[type="password"], input[type="number"], textarea {
	display: block; width: 100%; max-width: 30rem; margin-top: .25rem; padding: .5rem .6rem;
	font: inherit; color: var(--text); background: var(--background);
	border: 2px solid var(--line); border-radius: .25rem;
}
input[type="number"] { max-width: 8rem; }
.has-error input, .has-error textarea { border-color: var(--error); }
.has-error { border-left: 4px solid var(--error); padding-left: .9rem; }
.error { color: var(--error); font-weight: 600; margin: .1rem 0 .3rem; }
.radio { display: flex; align-items: flex-start; gap: .6rem; margin: .4rem 0; }
.radio input { width: 1.3rem; height: 1.3rem; margin: .2rem 0 0; flex: none; accent-color: var(--button); }
button {
	font: inherit; font-weight: 600; padding: .55rem 1.1rem; border-radius: .3rem; cursor: pointer;
	border: 2px solid var(--button); margin: 0 .75rem .75rem 0;
}
button.primary, a.button { background: var(--button); color: var(--button-text); }
a.button {
	display: inline-block; font-weight: 600; padding: .55rem 1.1rem; border-radius: .3rem;
	border: 2px solid var(--button); text-decoration: none; margin: 0 .75rem .75rem 0;
}
.caption { display: block; font-size: 1.1rem; font-weight: 400; color: var(--muted); margin-bottom: .25rem; }
ol.steps li { margin: .3rem 0; }
button.secondary { background: transparent; color: var(--link); }
.notice, .error-summary { border: 3px solid var(--done); padding: .25rem 1rem; margin: 0 0 1.5rem; }
.notice.problem, .error-summary { border-color: var(--error); }
.error-summary h2 { margin-top: .5rem; font-size: 1.2rem; }
.error-summary a { color: var(--error); font-weight: 600; }
.panel { background: var(--panel); padding: .75rem 1rem; border-radius: .3rem; margin: 0 0 1.5rem; }
dl { display: grid; grid-template-columns: max-content 1fr; gap: .25rem 1rem; margin: .5rem 0 1rem; }
dt { font-weight: 600; }
dd { margin: 0; }
table { border-collapse: collapse; margin: .5rem 0 1rem; }
caption { text-align: left; font-weight: 600; padding-bottom: .25rem; }
th, td { text-align: left; padding: .35rem 1.5rem .35rem 0; border-bottom: 1px solid var(--line); }
.log { padding-left: 1.25rem; }
.log li { margin: .2rem 0; }
"""

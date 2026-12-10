# Contributing to email-print

Bug reports and suggestions are welcome in the [issue tracker](https://github.com/PlanetLinux98/email-print/issues).
To report a security problem, see [SECURITY.md](SECURITY.md) instead.
[How it works, and why](docs/design.md) explains the design and the decisions already made.

## Getting started

You need Python 3.11 or newer, and CUPS's `ippeveprinter` for the printing tests (in Debian and Ubuntu's `cups-ipp-utils` package).

```
python -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/pytest
```

To run your copy as `email-print` in any terminal:

```
ln -s "$PWD/.venv/bin/email-print" ~/.local/bin/
```

## Tests

The printing tests run against `ippeveprinter`, CUPS's virtual printer, on localhost.
It keeps every job, so the tests can check exactly what was sent.
The web engine tests run only when the web engine is installed.

To try an email from start to finish without printing or sending anything:

```
email-print preview message.eml --save out
```

## Style

Check and format the code before committing:

```
.venv/bin/ruff check src tests
.venv/bin/ruff format src tests
```

The code uses tabs and 120 columns.
Use example.com addresses in tests, never real ones.

User-facing text, such as the README, the changelog and the program's messages, should be clear and to the point.
Write to the reader as "you", in short sentences.
In the README and changelog, put each sentence on its own line, and use full GitHub links, since PyPI shows the README and can't follow links within the repository.

## Changes

Add each change users will notice to [CHANGELOG.md](CHANGELOG.md), under the next version.
Group them under New features, Changes and Bug fixes.

If a change comes from an issue or pull request, end its entry with a full link to it.
If someone outside the project reported or fixed it, thank them by their GitHub name.
For example:

```
- Several copies of a one-page document now print one-sided. ([#12](https://github.com/PlanetLinux98/email-print/issues/12), thanks to @someone)
```

In a pull request that fixes an issue, write "Fixes #12" in its description, and GitHub closes the issue when the pull request is merged.

## Continuous integration

On GitHub, every push runs the tests on Python 3.11 to 3.14, and with Python 3.14 on 64-bit ARM, as in a Raspberry Pi.
It also checks the code's style with ruff, and builds the package and installs it on its own.
A separate job checks the web engine on real Ubuntu, on both kinds of processor, with its user namespace restriction on.

## Releasing (for maintainers)

Only maintainers make releases, so contributors can skip this part.

To release:

1. Set the version in `pyproject.toml`, and move the changelog's entries under it.
2. Publish a release on GitHub, tagged with the version, such as `v0.1.0`, with that version's changelog entries as its notes.

Publishing the release runs the tests again, then publishes the package to PyPI by trusted publishing.

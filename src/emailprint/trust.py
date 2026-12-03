"""Is an email really from who it says, and did a person send it?

Gmail checks every incoming email's sender (SPF, DKIM and DMARC) and records
the result in an Authentication-Results header at the top of the message. Only
that first header is trusted: anything below it came with the email and could
have been written by anyone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import getaddresses

AUTHSERV = "mx.google.com"

_NO_REPLY = re.compile(
	r"^(mailer-daemon|postmaster|no-?reply|do-?not-?reply|donotreply|bounces?|notifications?)([+._-][^@]*)?@",
	re.IGNORECASE,
)


@dataclass
class Sender:
	name: str
	address: str  # lower case
	genuine: bool
	reason: str = ""  # why it couldn't be confirmed, for the log

	@property
	def domain(self) -> str:
		return self.address.rpartition("@")[2]

	@property
	def display(self) -> str:
		return f"{self.name} <{self.address}>" if self.name else self.address


def _strip_comments(text: str) -> str:
	previous = None
	while previous != text:
		previous = text
		text = re.sub(r"\([^()]*\)", " ", text)
	return text


def parse_authentication_results(value: str) -> tuple[str, list[tuple[str, str, dict[str, str]]]]:
	"""Split an Authentication-Results header into (server, [(method, result, properties)])."""
	parts = [p.strip() for p in _strip_comments(" ".join(value.split())).split(";")]
	server = parts[0].split()[0].lower() if parts and parts[0] else ""
	results = []
	for part in parts[1:]:
		tokens = part.split()
		if not tokens or "=" not in tokens[0]:
			continue
		method, _, result = tokens[0].partition("=")
		props = {}
		for token in tokens[1:]:
			key, eq, val = token.partition("=")
			if eq:
				props[key.lower()] = val.strip('"').lower()
		results.append((method.lower(), result.lower(), props))
	return server, results


def _aligned(a: str, b: str) -> bool:
	"""Same domain, or one is a subdomain of the other (mail.example.com and example.com)."""
	a, b = a.lower().strip("."), b.lower().strip(".")
	return bool(a and b) and (a == b or a.endswith("." + b) or b.endswith("." + a))


def sender_of(msg: EmailMessage) -> Sender:
	addresses = [(n, a) for n, a in getaddresses([str(h) for h in msg.get_all("From", [])]) if a]
	if len(addresses) != 1 or "@" not in addresses[0][1]:
		return Sender("", "", False, "the From line doesn't have exactly one address")
	name, address = addresses[0][0].strip(), addresses[0][1].strip().lower()
	sender = Sender(name, address, False)

	headers = msg.get_all("Authentication-Results", [])
	if not headers:
		sender.reason = "Gmail didn't record a sender check"
		return sender
	server, results = parse_authentication_results(str(headers[0]))
	if server != AUTHSERV:
		sender.reason = "Gmail didn't record a sender check"
		return sender

	for method, result, props in results:
		if method == "dmarc":
			if result == "pass" and props.get("header.from") == sender.domain:
				sender.genuine = True
				return sender
			if result in ("fail", "quarantine", "reject"):
				sender.reason = f"the sender check (DMARC) failed for {sender.domain}"
				return sender
	# No DMARC policy for the domain: accept a passing DKIM signature or SPF check for the same domain.
	for method, result, props in results:
		if result != "pass":
			continue
		if method == "dkim":
			domain = props.get("header.d") or props.get("header.i", "").rpartition("@")[2]
		elif method == "spf":
			domain = props.get("smtp.mailfrom", "").rpartition("@")[2]
		else:
			continue
		if _aligned(domain, sender.domain):
			sender.genuine = True
			return sender
	sender.reason = f"no sender check passed for {sender.domain}"
	return sender


def automatic_reason(msg: EmailMessage) -> str | None:
	"""Why this looks like bulk or automatic mail rather than something a person sent, or None."""
	auto = str(msg.get("Auto-Submitted", "")).strip().lower()
	if auto and auto != "no":
		return "it was sent automatically"
	if msg.get("X-Autoreply") or msg.get("X-Autorespond"):
		return "it's an automatic reply"
	if str(msg.get("Precedence", "")).strip().lower() in ("bulk", "list", "junk", "auto_reply"):
		return "it's bulk mail"
	if msg.get("List-Id") or msg.get("List-Unsubscribe"):
		return "it's from a mailing list or newsletter"
	if msg.get_content_type() == "multipart/report":
		return "it's a delivery report"
	return None


def may_reply_to(sender: Sender) -> bool:
	"""Replies only go to confirmed senders, and never to addresses that don't take replies."""
	return sender.genuine and not _NO_REPLY.match(sender.address)

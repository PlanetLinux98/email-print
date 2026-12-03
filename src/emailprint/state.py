"""The program's working records, kept in a small JSON file.

- where it got to in the inbox (so emails that arrive while it's off are still handled)
- which emails it has already handled (so nothing prints twice)
- emails waiting for the owner's approval, with a copy of each
- pages printed today, for the daily limit
- recent replies, so it never floods anyone with email
- the day it last tidied the mailbox
"""

from __future__ import annotations

import contextlib
import json
import secrets
import time
from datetime import date
from pathlib import Path
from typing import Any

from . import config

_KEEP_HANDLED = 2000


class State:
	def __init__(self, folder: Path | None = None):
		self.folder = folder or config.state_dir()
		self.path = self.folder / "state.json"
		self.held_dir = self.folder / "held"
		self.data: dict[str, Any] = {}
		if self.path.exists():
			with contextlib.suppress(ValueError):
				self.data = json.loads(self.path.read_text(encoding="utf-8"))
		self.data.setdefault("handled", {})
		self.data.setdefault("pending", {})
		self.data.setdefault("pages", {})
		self.data.setdefault("replies", {})

	def save(self) -> None:
		self.folder.mkdir(parents=True, exist_ok=True)
		tmp = self.path.with_suffix(".tmp")
		tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
		tmp.replace(self.path)

	# Where it got to in the inbox

	@property
	def uidvalidity(self) -> int | None:
		return self.data.get("uidvalidity")

	@property
	def last_uid(self) -> int:
		return self.data.get("last_uid", 0)

	def start_from(self, uidvalidity: int, last_uid: int) -> None:
		self.data["uidvalidity"] = uidvalidity
		self.data["last_uid"] = last_uid
		self.save()

	def advance(self, uid: int) -> None:
		self.data["last_uid"] = max(self.last_uid, uid)
		self.save()

	# Emails already handled

	def handled(self, message_id: str) -> str | None:
		return self.data["handled"].get(message_id)

	def mark_handled(self, message_id: str, folder: str) -> None:
		handled = self.data["handled"]
		handled.pop(message_id, None)
		handled[message_id] = folder
		while len(handled) > _KEEP_HANDLED:
			handled.pop(next(iter(handled)))
		self.save()

	# Pages printed per day

	def pages_today(self) -> int:
		return self.data["pages"].get(date.today().isoformat(), 0)

	def add_pages(self, n: int) -> None:
		today = date.today().isoformat()
		self.data["pages"] = {today: self.pages_today() + n}
		self.save()

	# Replies, so no address gets more than a few an hour

	def may_reply(self, address: str, per_hour: int = 15) -> bool:
		now = time.time()
		recent = [t for t in self.data["replies"].get(address, []) if now - t < 3600]
		self.data["replies"][address] = recent
		return len(recent) < per_hour

	def note_reply(self, address: str) -> None:
		self.data["replies"].setdefault(address, []).append(time.time())
		for addr in [a for a, times in self.data["replies"].items() if not times]:
			del self.data["replies"][addr]
		self.save()

	# Tidying the mailbox, once a day

	def tidied_today(self) -> bool:
		return self.data.get("tidied") == date.today().isoformat()

	def mark_tidied(self) -> None:
		self.data["tidied"] = date.today().isoformat()
		self.save()

	# Emails waiting for the owner's approval

	@property
	def pending(self) -> dict[str, dict[str, Any]]:
		return self.data["pending"]

	def hold(self, raw: bytes, info: dict[str, Any]) -> str:
		"""Keep a copy of an email until the owner answers; returns its request number."""
		code = ""
		while not code or code in self.pending:
			code = f"{secrets.randbelow(9000) + 1000}"
		self.held_dir.mkdir(parents=True, exist_ok=True)
		(self.held_dir / f"{code}.eml").write_bytes(raw)
		self.pending[code] = {**info, "requested": time.time()}
		self.save()
		return code

	def held_email(self, code: str) -> bytes | None:
		try:
			return (self.held_dir / f"{code}.eml").read_bytes()
		except FileNotFoundError:
			return None

	def release(self, code: str) -> None:
		self.pending.pop(code, None)
		with contextlib.suppress(FileNotFoundError):
			(self.held_dir / f"{code}.eml").unlink()
		self.save()

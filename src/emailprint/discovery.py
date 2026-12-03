"""Finding printers on the local network (DNS-SD / Bonjour), on any operating system."""

from __future__ import annotations

import time
from dataclasses import dataclass

IPP = "_ipp._tcp.local."
IPPS = "_ipps._tcp.local."


@dataclass
class FoundPrinter:
	name: str  # the name the printer announces, e.g. "Canon GX2000 series"
	uri: str
	address: str
	model: str
	uuid: str
	secure: bool


def browse(seconds: float = 4.0) -> list[FoundPrinter]:
	from zeroconf import ServiceBrowser, ServiceListener, Zeroconf

	found: dict[tuple[str, str], None] = {}

	class Listener(ServiceListener):
		def add_service(self, zc: Zeroconf, type_: str, name: str) -> None:
			found[(type_, name)] = None

		def update_service(self, zc: Zeroconf, type_: str, name: str) -> None:
			found[(type_, name)] = None

		def remove_service(self, zc: Zeroconf, type_: str, name: str) -> None:
			pass

	zc = Zeroconf()
	try:
		ServiceBrowser(zc, [IPP, IPPS], Listener())
		time.sleep(seconds)
		results: dict[str, FoundPrinter] = {}
		for type_, service in list(found):
			info = zc.get_service_info(type_, service, timeout=3000)
			if not info:
				continue
			addresses = info.parsed_addresses()
			v4 = [a for a in addresses if ":" not in a]
			address = (v4 or addresses or [""])[0]
			if not address:
				continue
			props = {
				k.decode(errors="replace").lower(): (v or b"").decode(errors="replace")
				for k, v in info.properties.items()
			}
			name = service[: -len(type_) - 1] if service.endswith("." + type_) else service
			secure = type_ == IPPS
			rp = props.get("rp", "ipp/print")
			host = f"[{address}]" if ":" in address else address
			uri = f"{'ipps' if secure else 'ipp'}://{host}:{info.port}/{rp}"
			uuid = props.get("uuid", "")
			key = uuid or name
			# Prefer the encrypted (ipps) listing when a printer offers both.
			if key not in results or secure:
				results[key] = FoundPrinter(name, uri, address, props.get("ty", ""), uuid, secure)
		return sorted(results.values(), key=lambda p: p.name.lower())
	finally:
		zc.close()


def resolve(name: str = "", uuid: str = "", seconds: float = 4.0) -> FoundPrinter | None:
	"""Find a printer's current address by its announced name or UUID."""
	for p in browse(seconds):
		if (uuid and p.uuid.lower() == uuid.lower()) or (name and p.name.lower() == name.lower()):
			return p
	return None

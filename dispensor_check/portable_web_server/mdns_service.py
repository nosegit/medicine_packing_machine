"""
mDNS (.local) Advertiser for Dispenser Mobile Web Control Server.

Allows browsers on phones and PCs on the same LAN to open a fixed URL such as
``http://dispenser.local:8080`` instead of looking up a changing DHCP IP address.

Uses ``python-zeroconf`` when installed (supporting both ``_http._tcp.local.``
service discovery and ``<hostname>.local.`` A-record resolution), and falls back
to a built-in pure-stdlib RFC 6762 UDP/5353 responder if ``zeroconf`` is not
installed in the current Python environment.
"""

import ipaddress
import re
import socket
import struct
import threading
import time
from typing import Callable, List, Optional, Sequence, Tuple

MDNS_MCAST_ADDR = "224.0.0.251"
MDNS_PORT = 5353
DNS_TYPE_A = 1
DNS_TYPE_ANY = 255
DNS_CLASS_IN = 1
DNS_CLASS_ANY = 255
DNS_CACHE_FLUSH_FLAG = 0x8000

_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def normalize_mdns_hostname(name: str) -> str:
    """
    Normalize a user-supplied mDNS hostname (with or without ``.local``).

    Examples:
        ``"dispenser"`` -> ``"dispenser"``
        ``"Dispenser.local."`` -> ``"dispenser"``
    """
    cleaned = (name or "").strip().lower().rstrip(".")
    if cleaned.endswith(".local"):
        cleaned = cleaned[:-6].rstrip(".")
    if not cleaned or not _LABEL_RE.match(cleaned):
        raise ValueError(
            f"Invalid mDNS hostname {name!r}. Use 1-63 letters, digits, or hyphens (e.g. 'dispenser')."
        )
    return cleaned


def format_mdns_url(hostname: str, http_port: int) -> str:
    """Format the fixed ``http://<hostname>.local[:port]`` URL."""
    host = normalize_mdns_hostname(hostname)
    if http_port == 80:
        return f"http://{host}.local"
    return f"http://{host}.local:{http_port}"


def _is_usable_lan_ipv4(ip: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    return not addr.is_loopback and not addr.is_unspecified and not addr.is_multicast


def select_mdns_ipv4_addresses(
    host: str,
    lan_ips: Sequence[str],
    primary_ip: Optional[str] = None,
) -> List[str]:
    """
    Choose IPv4 address(es) to advertise via mDNS.

    If ``host`` is bound to a specific non-wildcard IPv4 address, only that IP
    is advertised. Otherwise, if ``primary_ip`` (the default-route LAN IP) is
    known, it is preferred alone so virtual adapters (WSL/Hyper-V/Docker) do
    not pollute mobile DNS resolution.
    """
    cleaned_host = (host or "").strip()
    if cleaned_host and cleaned_host not in ("0.0.0.0", "::", "localhost"):
        if _is_usable_lan_ipv4(cleaned_host):
            return [cleaned_host]

    if primary_ip and _is_usable_lan_ipv4(primary_ip):
        return [primary_ip]

    non_link_local: List[str] = []
    link_local: List[str] = []
    for ip in lan_ips:
        if not _is_usable_lan_ipv4(ip) or ip in non_link_local or ip in link_local:
            continue
        if ipaddress.IPv4Address(ip).is_link_local:
            link_local.append(ip)
        else:
            non_link_local.append(ip)

    return non_link_local or link_local


def encode_dns_name(fqdn: str) -> bytes:
    """Encode a domain name into DNS wire-format length-prefixed labels."""
    parts = [p for p in fqdn.strip().rstrip(".").split(".") if p]
    out = bytearray()
    for part in parts:
        raw = part.encode("utf-8")
        if len(raw) > 63:
            raise ValueError(f"DNS label exceeds 63 bytes: {part!r}")
        out.append(len(raw))
        out.extend(raw)
    out.append(0)
    return bytes(out)


def decode_dns_name(packet: bytes, offset: int) -> Tuple[str, int]:
    """
    Decode a DNS name from ``packet`` starting at ``offset``, handling compression pointers.

    Returns ``(lowercase_name_without_trailing_dot, next_offset_after_name)``.
    """
    labels: List[str] = []
    pos = offset
    next_offset: Optional[int] = None
    jumps = 0
    pkt_len = len(packet)

    while True:
        if pos >= pkt_len:
            raise ValueError("Truncated DNS name")
        length = packet[pos]
        if length == 0:
            pos += 1
            if next_offset is None:
                next_offset = pos
            break
        if (length & 0xC0) == 0xC0:
            if pos + 1 >= pkt_len:
                raise ValueError("Truncated DNS pointer")
            ptr = ((length & 0x3F) << 8) | packet[pos + 1]
            if ptr >= pkt_len:
                raise ValueError("Out-of-bounds DNS pointer")
            if next_offset is None:
                next_offset = pos + 2
            pos = ptr
            jumps += 1
            if jumps > 16:
                raise ValueError("DNS compression pointer loop")
            continue
        if (length & 0xC0) != 0:
            raise ValueError("Invalid DNS label prefix")
        pos += 1
        if pos + length > pkt_len:
            raise ValueError("Truncated DNS label")
        labels.append(packet[pos : pos + length].decode("utf-8", errors="replace"))
        pos += length

    return ".".join(labels).lower(), (next_offset if next_offset is not None else pos)


def parse_mdns_queries(packet: bytes) -> Tuple[int, List[Tuple[str, int, int, bool]]]:
    """
    Parse an mDNS UDP packet and return ``(tx_id, [(qname, qtype, qclass, unicast_requested), ...])``.

    Returns ``(0, [])`` for response packets or malformed data.
    """
    if len(packet) < 12:
        return 0, []
    tx_id, flags, qdcount, _ancount, _nscount, _arcount = struct.unpack("!HHHHHH", packet[:12])
    if (flags & 0x8000) != 0 or qdcount == 0:
        return tx_id, []

    queries: List[Tuple[str, int, int, bool]] = []
    pos = 12
    for _ in range(qdcount):
        try:
            qname, pos = decode_dns_name(packet, pos)
        except ValueError:
            return tx_id, []
        if pos + 4 > len(packet):
            return tx_id, []
        qtype, raw_qclass = struct.unpack("!HH", packet[pos : pos + 4])
        pos += 4
        unicast_requested = bool(raw_qclass & DNS_CACHE_FLUSH_FLAG)
        qclass = raw_qclass & 0x7FFF
        queries.append((qname, qtype, qclass, unicast_requested))

    return tx_id, queries


def build_mdns_a_response(
    fqdn: str,
    ipv4_addresses: Sequence[str],
    ttl: int = 120,
    tx_id: int = 0,
    cache_flush: bool = True,
) -> bytes:
    """Build an authoritative RFC 6762 mDNS response packet containing A records."""
    valid_ips = [ip for ip in ipv4_addresses if _is_usable_lan_ipv4(ip)]
    if not valid_ips:
        return b""

    name_wire = encode_dns_name(fqdn)
    rr_class = DNS_CLASS_IN | (DNS_CACHE_FLUSH_FLAG if cache_flush else 0)
    header = struct.pack("!HHHHHH", tx_id & 0xFFFF, 0x8400, 0, len(valid_ips), 0, 0)

    records = bytearray()
    for ip in valid_ips:
        records.extend(name_wire)
        records.extend(struct.pack("!HHIH", DNS_TYPE_A, rr_class, max(0, int(ttl)), 4))
        records.extend(socket.inet_aton(ip))

    return header + bytes(records)


class _StdlibMDNSResponder:
    """Minimal RFC 6762 UDP/5353 A-record responder using Python's standard library."""

    def __init__(
        self,
        hostname: str,
        addresses: Sequence[str],
        log_fn: Callable[[str, str], None],
    ):
        self.hostname = hostname
        self.fqdn = f"{hostname}.local"
        self.addresses = list(addresses)
        self._log = log_fn
        self._sock: Optional[socket.socket] = None
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            sock.bind(("", MDNS_PORT))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)

            joined_any = False
            for ip in self.addresses:
                try:
                    mreq = struct.pack(
                        "=4s4s",
                        socket.inet_aton(MDNS_MCAST_ADDR),
                        socket.inet_aton(ip),
                    )
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
                    joined_any = True
                except OSError:
                    pass

            if not joined_any:
                mreq = struct.pack(
                    "=4s4s",
                    socket.inet_aton(MDNS_MCAST_ADDR),
                    socket.inet_aton("0.0.0.0"),
                )
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)

            sock.settimeout(0.5)
        except Exception:
            sock.close()
            raise

        self._sock = sock
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._serve_loop,
            name="mdns-stdlib-responder",
            daemon=True,
        )
        self._thread.start()
        self._send_multicast_announcement(ttl=120)

    def _send_multicast_announcement(self, ttl: int) -> None:
        if self._sock is None:
            return
        pkt = build_mdns_a_response(self.fqdn, self.addresses, ttl=ttl, tx_id=0, cache_flush=True)
        if not pkt:
            return
        for ip in self.addresses:
            try:
                self._sock.setsockopt(
                    socket.IPPROTO_IP,
                    socket.IP_MULTICAST_IF,
                    socket.inet_aton(ip),
                )
                self._sock.sendto(pkt, (MDNS_MCAST_ADDR, MDNS_PORT))
            except OSError:
                pass

    def _serve_loop(self) -> None:
        assert self._sock is not None
        while not self._stop_event.is_set():
            try:
                data, addr = self._sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break

            tx_id, queries = parse_mdns_queries(data)
            if not queries:
                continue

            matched = False
            unicast = False
            for qname, qtype, qclass, qu_bit in queries:
                if (
                    qname == self.fqdn
                    and qtype in (DNS_TYPE_A, DNS_TYPE_ANY)
                    and qclass in (DNS_CLASS_IN, DNS_CLASS_ANY)
                ):
                    matched = True
                    if qu_bit:
                        unicast = True

            if not matched:
                continue

            legacy_unicast = addr[1] != MDNS_PORT
            pkt = build_mdns_a_response(
                self.fqdn,
                self.addresses,
                ttl=120,
                tx_id=tx_id if (unicast or legacy_unicast) else 0,
                cache_flush=not legacy_unicast,
            )
            if not pkt:
                continue

            target = addr if (unicast or legacy_unicast) else (MDNS_MCAST_ADDR, MDNS_PORT)
            try:
                self._sock.sendto(pkt, target)
            except OSError as exc:
                self._log(f"mDNS reply error: {exc}", "WARN")

    def stop(self) -> None:
        self._stop_event.set()
        try:
            self._send_multicast_announcement(ttl=0)
        except Exception:
            pass
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None


class MDNSAdvertiser:
    """
    Cross-platform mDNS advertiser that publishes ``<hostname>.local`` on the LAN.

    Prefers ``zeroconf`` when installed and falls back to ``_StdlibMDNSResponder``
    otherwise. Failures are caught and reported cleanly so the HTTP server never
    crashes if UDP/5353 is unavailable.
    """

    def __init__(
        self,
        hostname: str = "dispenser",
        port: int = 8080,
        addresses: Optional[Sequence[str]] = None,
        log_callback: Optional[Callable[[str, str], None]] = None,
    ):
        self.hostname = normalize_mdns_hostname(hostname)
        self.port = int(port)
        self.addresses = [ip for ip in (addresses or []) if _is_usable_lan_ipv4(ip)]
        self.url = format_mdns_url(self.hostname, self.port)
        self.backend = ""
        self.last_error = ""
        self._log_cb = log_callback
        self._zc = None
        self._zc_info = None
        self._stdlib: Optional[_StdlibMDNSResponder] = None

    def _log(self, msg: str, level: str = "INFO") -> None:
        if self._log_cb is not None:
            self._log_cb(msg, level)

    def start(self) -> Tuple[bool, str]:
        if not self.addresses:
            self.last_error = "No non-loopback LAN IPv4 address found for mDNS."
            self._log(self.last_error, "WARN")
            return False, self.last_error

        # 1. Try python-zeroconf first (handles _http._tcp.local. + <hostname>.local.)
        try:
            from zeroconf import IPVersion, ServiceInfo, Zeroconf

            zc = Zeroconf(ip_version=IPVersion.V4Only)
            info = ServiceInfo(
                type_="_http._tcp.local.",
                name=f"{self.hostname}._http._tcp.local.",
                addresses=[socket.inet_aton(ip) for ip in self.addresses],
                port=self.port,
                properties={"path": "/"},
                server=f"{self.hostname}.local.",
            )
            try:
                zc.register_service(info)
            except Exception:
                zc.close()
                raise

            self._zc = zc
            self._zc_info = info
            self.backend = "zeroconf"
            self.last_error = ""
            self._log(
                f"mDNS active via zeroconf: {self.url} -> {', '.join(self.addresses)}",
                "INFO",
            )
            return True, self.backend
        except ImportError:
            pass
        except Exception as exc:
            self.last_error = f"zeroconf mDNS failed ({exc}); trying built-in fallback"
            self._log(self.last_error, "WARN")

        # 2. Fallback to built-in stdlib RFC 6762 responder
        try:
            responder = _StdlibMDNSResponder(
                hostname=self.hostname,
                addresses=self.addresses,
                log_fn=self._log,
            )
            responder.start()
            self._stdlib = responder
            self.backend = "stdlib"
            self.last_error = ""
            self._log(
                f"mDNS active via built-in responder: {self.url} -> {', '.join(self.addresses)}",
                "INFO",
            )
            return True, self.backend
        except Exception as exc:
            self.backend = ""
            self.last_error = f"mDNS unavailable: {exc}"
            self._log(self.last_error, "WARN")
            return False, self.last_error

    def stop(self) -> None:
        if self._zc is not None:
            try:
                if self._zc_info is not None:
                    self._zc.unregister_service(self._zc_info)
                    time.sleep(0.05)
            except Exception:
                pass
            try:
                self._zc.close()
            except Exception:
                pass
            self._zc = None
            self._zc_info = None

        if self._stdlib is not None:
            self._stdlib.stop()
            self._stdlib = None
        self.backend = ""

"""Local network discovery without optional Ubuntu packages."""
import ipaddress
import json
import pathlib
import re
import socket
import subprocess
import sys
import threading
import time

AVAHI_ESTABLISHED = 2


def device_name(ip, agent):
    """A readable fallback when the LAN does not publish a computer name."""
    if "Android" in agent:
        label = "Android phone" if "Mobile" in agent else "Android tablet"
    elif "iPad" in agent:
        label = "iPad"
    elif "iPhone" in agent:
        label = "iPhone"
    elif "Windows" in agent:
        label = "Windows PC"
    elif "Linux" in agent or "Ubuntu" in agent:
        label = "Linux PC"
    elif "Macintosh" in agent or "Mac" in agent:
        label = "Mac"
    else:
        label = "Computer"
    address = ipaddress.ip_address(ip)
    suffix = str(address).rsplit(".", 1)[-1] if address.version == 4 else str(address)
    return label + " · " + suffix


def clean_hostname(value):
    value = value.rstrip(".")
    try:
        ipaddress.ip_address(value)
        return None
    except ValueError:
        pass
    name = value.split(".", 1)[0]
    if name.lower() in {"localhost", "localhost6", "ip6-localhost", "unknown", "(none)"}:
        return None
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9])?", name):
        return None
    return name[:48]


class NetworkNames:
    """Cached reverse lookup with at most four daemon workers; never blocks chat."""
    def __init__(self, host, lookup=None):
        self.host = host
        self.lookup = lookup or socket.gethostbyaddr
        self.local_name = clean_hostname(socket.gethostname())
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(4)
        self.cache = {}
        self.pending = set()

    def get(self, ip):
        if ip == self.host:
            return self.local_name
        with self.lock:
            cached, expires = self.cache.get(ip, (None, 0))
            if expires > time.monotonic() or ip in self.pending:
                return cached
            if not self.slots.acquire(blocking=False):
                return cached
            self.pending.add(ip)
        threading.Thread(target=self._resolve, args=(ip,), daemon=True).start()
        return cached

    def _resolve(self, ip):
        try:
            try:
                name = clean_hostname(self.lookup(ip)[0])
            except (OSError, ValueError, UnicodeError):
                name = None
            with self.lock:
                if len(self.cache) >= 256 and ip not in self.cache:
                    self.cache.pop(next(iter(self.cache)))
                self.cache[ip] = (name, time.monotonic() + 300)
        finally:
            with self.lock:
                self.pending.discard(ip)
            self.slots.release()


def run(command):
    return subprocess.run(command, capture_output=True, text=True, timeout=5, check=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout


def linux_addresses():
    return json.loads(run(["ip", "-j", "-4", "address", "show", "up"]))


def publish_mdns(hostname, address):
    """Keep an IPv4 hostname registered on the interface serving LAN Messenger."""
    import dbus

    interface = next((item["ifindex"] for item in linux_addresses()
                      if any(entry["local"] == address for entry in item.get("addr_info", []))), None)
    if interface is None:
        raise ValueError(f"No interface has the messenger address {address}.")
    bus = dbus.SystemBus()
    service = "org.freedesktop.Avahi"
    server = dbus.Interface(bus.get_object(service, "/"), service + ".Server")
    group = dbus.Interface(bus.get_object(service, server.EntryGroupNew(timeout=3)), service + ".EntryGroup")
    # Publish only on the LAN interface and leave the machine's reverse DNS alone.
    group.AddAddress(interface, 0, 16, hostname, address, timeout=3)
    group.Commit(timeout=3)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = group.GetState(timeout=3)
        if state == AVAHI_ESTABLISHED:
            return group
        if state in (3, 4):
            raise ValueError(f"Avahi could not register {hostname}. Check for another device using that name.")
        time.sleep(0.1)
    raise TimeoutError(f"Avahi did not register {hostname} in time.")


def detect_host(network=None):
    allowed = ipaddress.ip_network(network, strict=False) if network else None
    if sys.platform.startswith("linux"):
        try:
            candidates = []
            for interface in linux_addresses():
                name = interface["ifname"]
                physical = name.startswith(("en", "eth", "wl"))
                for address in interface.get("addr_info", []):
                    ip = ipaddress.ip_address(address["local"])
                    if address.get("scope") != "global" or ip.is_loopback or (allowed and ip not in allowed):
                        continue
                    candidates.append((not physical, not ip.is_private, name, str(ip)))
            if candidates:
                return min(candidates)[-1]
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            pass
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((str(next(allowed.hosts())) if allowed else "198.51.100.1", 80))
        host = probe.getsockname()[0]
    if allowed and ipaddress.ip_address(host) not in allowed:
        raise ValueError("No LAN adapter is available in " + str(allowed))
    return host


def detect_network(host):
    if sys.platform.startswith("linux"):
        try:
            for interface in linux_addresses():
                for address in interface.get("addr_info", []):
                    if address["local"] == host:
                        return ipaddress.ip_network(host + "/" + str(address["prefixlen"]), strict=False)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            pass
    return ipaddress.ip_network(host + "/24", strict=False)


def network_neighbors(host, network):
    if sys.platform.startswith("linux"):
        try:
            text = run(["ip", "-4", "neigh", "show"])
            text = "\n".join(line for line in text.splitlines() if not any(state in line for state in ("FAILED", "INCOMPLETE")))
        except (OSError, subprocess.SubprocessError):
            text = pathlib.Path("/proc/net/arp").read_text()
    else:
        text = run(["arp", "-a"])
    addresses = set(re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", text))
    valid = []
    for value in addresses:
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            continue
        if address in network and value != host and address not in (network.network_address, network.broadcast_address):
            valid.append(value)
    return sorted(valid, key=ipaddress.ip_address)

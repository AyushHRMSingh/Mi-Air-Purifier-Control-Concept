"""Shared helpers for local miIO control: config, Wi-Fi switching, discovery.

Everything device-specific lives in .env so the other scripts stay generic.
The miIO protocol work itself is done by python-miio; this module only handles
the surrounding plumbing (raw discovery packets, macOS Wi-Fi juggling, retries).
"""
import os
import re
import socket
import struct
import subprocess
import time

ENV_PATH = os.environ.get("MIIO_ENV", ".env")

# A miIO "hello": 32 bytes, 0x2131 magic, length 0x0020, rest 0xff.
# Any miIO device answers with a header carrying its device id and, when
# unprovisioned, its token. See docs/PROTOCOL section of README.md.
HELLO = bytes.fromhex("21310020" + "ff" * 28)
MIIO_PORT = 54321

# A token of all zeros or all ff means "not being advertised", not a real key.
NULL_TOKENS = ("0" * 32, "f" * 32)

DEFAULTS = {
    "MIIO_IP": "",
    "MIIO_TOKEN": "",
    "MIIO_DEVICE_ID": "56476999",
    "MIIO_MAC": "34:ce:00:83:e7:e8",
    "MIIO_AP_SSID": "zhimi-airpurifier-m1_miape7e8",
    "MIIO_AP_IP": "192.168.13.1",
    "MIIO_AP_SUBNET": "192.168.13.",
    "MIIO_HOME_GW": "192.168.1.1",
    "MIIO_LAN_BROADCAST": "192.168.1.255",
    "MIIO_IFACE": "en0",
}


def load_env(path=None):
    """Read .env into a dict, filling in DEFAULTS for anything absent."""
    cfg = dict(DEFAULTS)
    try:
        with open(path or ENV_PATH) as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    cfg[key.strip()] = value.strip()
    except FileNotFoundError:
        pass
    # Environment variables win, so one-off overrides are possible.
    for key in list(cfg):
        if os.environ.get(key):
            cfg[key] = os.environ[key]
    return cfg


def save_env(updates, path=None):
    """Merge updates into .env, preserving unrelated keys and comments."""
    path = path or ENV_PATH
    lines, seen = [], set()
    try:
        with open(path) as fh:
            for line in fh:
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and "=" in stripped:
                    key = stripped.split("=", 1)[0].strip()
                    if key in updates:
                        lines.append(f"{key}={updates[key]}\n")
                        seen.add(key)
                        continue
                lines.append(line)
    except FileNotFoundError:
        pass
    for key, value in updates.items():
        if key not in seen:
            lines.append(f"{key}={value}\n")
    with open(path, "w") as fh:
        fh.writelines(lines)
    os.chmod(path, 0o600)


def is_real_token(token):
    return bool(token) and len(token) == 32 and token not in NULL_TOKENS


# ---------------------------------------------------------------- networking

def sh(*args):
    return subprocess.run(args, capture_output=True, text=True).stdout.strip()


def current_ssid(iface):
    match = re.search(r"\bSSID\s*:\s*(.+)", sh("ipconfig", "getsummary", iface))
    return match.group(1).strip() if match else ""


def current_ip(iface):
    return sh("ipconfig", "getifaddr", iface)


def gateway_reachable(gateway):
    return subprocess.run(
        ["ping", "-c", "1", "-W", "1000", gateway], capture_output=True
    ).returncode == 0


def join_network(iface, ssid, password=None):
    """Ask macOS to associate with an SSID.

    networksetup exits 0 even when the SSID cannot be found and reports the
    problem on stdout, so callers must verify association separately.
    """
    args = ["networksetup", "-setairportnetwork", iface, ssid]
    if password:
        args.append(password)
    result = subprocess.run(args, capture_output=True, text=True)
    return (result.stdout + result.stderr).strip()


def join_ap(cfg, attempts=10, settle=5, log=print):
    """Join the device's setup AP and confirm we actually landed on it.

    Returns our IP on the AP, or "" if association never happened.
    """
    iface, ssid = cfg["MIIO_IFACE"], cfg["MIIO_AP_SSID"]
    for attempt in range(1, attempts + 1):
        message = join_network(iface, ssid)
        if message:
            log(f"  networksetup: {message}")
        time.sleep(settle)
        ip = current_ip(iface)
        if current_ssid(iface) == ssid or ip.startswith(cfg["MIIO_AP_SUBNET"]):
            return ip
        log(f"  attempt {attempt}/{attempts}: not on the AP yet "
            f"(ssid={current_ssid(iface) or 'none'}, ip={ip or 'none'})")
    return ""


def restore_network(cfg, home_ssid, log=print):
    """Return to the home network.

    macOS adds the purifier's open AP to the preferred list on join and will
    happily re-associate with it, so drop it first, then fall back to a power
    cycle which forces auto-join of the real network.
    """
    iface, gateway = cfg["MIIO_IFACE"], cfg["MIIO_HOME_GW"]
    log("restoring the home network")
    subprocess.run(
        ["networksetup", "-removepreferredwirelessnetwork", iface, cfg["MIIO_AP_SSID"]],
        capture_output=True,
    )
    join_network(iface, home_ssid)
    for _ in range(10):
        time.sleep(3)
        if gateway_reachable(gateway):
            log(f"restored: {current_ip(iface)}")
            return True
    log("direct rejoin stalled, power cycling Wi-Fi")
    subprocess.run(["networksetup", "-setairportpower", iface, "off"], capture_output=True)
    time.sleep(4)
    subprocess.run(["networksetup", "-setairportpower", iface, "on"], capture_output=True)
    for _ in range(12):
        time.sleep(4)
        if gateway_reachable(gateway):
            log(f"restored: {current_ip(iface)}")
            return True
    log("could not auto restore; reconnect Wi-Fi from the menu bar")
    return False


# ------------------------------------------------------------- miIO discovery

def handshake(ip, timeout=5):
    """Send a miIO hello. Returns (device_id, token_hex, uptime_s) or None."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(HELLO, (ip, MIIO_PORT))
        data, _ = sock.recvfrom(1024)
        if len(data) >= 32 and data[:2] == b"\x21\x31":
            return (
                struct.unpack(">I", data[8:12])[0],
                data[16:32].hex(),
                struct.unpack(">I", data[12:16])[0],
            )
    except (socket.timeout, OSError):
        return None
    finally:
        sock.close()
    return None


def discover(cfg, timeout=6):
    """Broadcast a hello and collect responders: {ip: (device_id, token)}."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(2)
    for target in ("255.255.255.255", cfg["MIIO_LAN_BROADCAST"]):
        try:
            sock.sendto(HELLO, (target, MIIO_PORT))
        except OSError:
            pass
    found, deadline = {}, time.time() + timeout
    while time.time() < deadline:
        try:
            data, addr = sock.recvfrom(1024)
        except socket.timeout:
            break
        if len(data) >= 32 and data[:2] == b"\x21\x31":
            found[addr[0]] = (struct.unpack(">I", data[8:12])[0], data[16:32].hex())
    sock.close()
    return found


def find_device(cfg, timeout=6):
    """Locate our specific device on the LAN. Returns its IP or ""."""
    wanted = int(cfg["MIIO_DEVICE_ID"])
    for ip, (device_id, _) in discover(cfg, timeout).items():
        if device_id == wanted:
            return ip
    return ""


# ------------------------------------------------------------------ device io

def connect(cfg):
    """Build a python-miio Device from config."""
    from miio import Device

    if not cfg.get("MIIO_IP") or not is_real_token(cfg.get("MIIO_TOKEN", "")):
        raise SystemExit("MIIO_IP / MIIO_TOKEN missing or invalid in .env")
    return Device(cfg["MIIO_IP"], cfg["MIIO_TOKEN"])


def retry(device, method, params=None, tries=5, delay=1.0):
    """Call a miIO method, retrying transient UDP loss.

    The purifier drops packets often enough that single shot calls fail a few
    percent of the time; every call in this project goes through here.
    """
    last = None
    for attempt in range(tries):
        try:
            return device.send(method, params or [])
        except Exception as exc:  # noqa: BLE001 - surface the final error
            last = exc
            time.sleep(delay + attempt * 0.5)
    raise last

#!/usr/bin/env python3
"""Pair the purifier with your Wi-Fi over miIO, keeping a token you control.

Read the "Pairing logic" section of README.md before running this. The short
version: the device only reveals its token while it is unprovisioned and
serving its own setup AP, and it re-keys once it can reach Xiaomi's servers.
So we capture the token from the AP, then join it to a network where it has a
DHCP lease but no route to the internet.

Prerequisites, in this order:
  1. Router: deny the purifier the INTERNET but allow DHCP and LAN traffic.
     Block by domain or by WAN firewall rule, never by MAC. A MAC filter
     blocks the DHCP exchange itself and the device can never join.
  2. Purifier: factory reset it (hold the two front buttons until it beeps and
     the LED blinks orange) only if there is no usable token in .env already.

Then:

    ./.venv/bin/python pair.py

You are prompted for your Wi-Fi password with hidden input. It is never
written to disk, never logged, and never passed as a command argument, so it
does not reach `ps` output or shell history.
"""
import getpass
import sys
import time

import miiolan as m

LOG_PATH = "pair-log.txt"
POLL_SECONDS = 300
POLL_INTERVAL = 15


def log(message):
    line = f"[{time.strftime('%H:%M:%S')}] {message}"
    print(line, flush=True)
    with open(LOG_PATH, "a") as fh:
        fh.write(line + "\n")


def token_works(cfg, ip, token):
    """Try an authenticated call. Returns (ok, detail).

    A successful read proves the token: miIO replies are AES encrypted and
    checksummed with a key derived from it, so a wrong token cannot produce a
    parseable response.
    """
    from miio import Device

    device = Device(ip, token)
    detail = ""
    for method, params in (("miIO.info", []), ("get_prop", ["power"])):
        try:
            return True, f"{method} -> {device.send(method, params)}"
        except Exception as exc:  # noqa: BLE001
            detail = f"{type(exc).__name__}: {str(exc)[:70]}"
    return False, detail


def confirm(cfg):
    saved = cfg.get("MIIO_TOKEN", "")
    print("Confirm before continuing:")
    print("  1. The router denies this device the internet but still allows")
    print("     it to complete DHCP and talk on the LAN.")
    if m.is_real_token(saved):
        print("  2. The purifier's setup AP is visible in your Wi-Fi menu.")
        print(f"     Do NOT factory reset: .env already holds {saved[:8]}...,")
        print("     and a reset would replace it for no reason.")
    else:
        print("  2. The purifier is factory reset (LED blinking orange, AP up).")
        print("     No usable token in .env, so we need a fresh one.")
    return input("Ready? [y/N]: ").strip().lower() == "y"


def main():
    cfg = m.load_env()
    if not confirm(cfg):
        print("Sort those out first, then rerun.")
        return 1

    iface = cfg["MIIO_IFACE"]
    home_ssid = m.current_ssid(iface)
    if not home_ssid:
        print("Could not detect the current Wi-Fi. Connect to it first.")
        return 1

    print(f"\nHome network detected: {home_ssid}")
    print("The purifier is 2.4GHz only. If your 2.4GHz band uses a different")
    print("SSID than the one above, enter that one instead.")
    typed = input(f"SSID to join the purifier to [{home_ssid}]: ").strip()
    target_ssid = typed or home_ssid

    log(f"=== pairing run, target SSID {target_ssid!r} ===")
    log(f"joining {cfg['MIIO_AP_SSID']}; the internet drops for about a minute")

    ap_ip = m.join_ap(cfg, log=log)
    if not ap_ip:
        log("never associated with the setup AP.")
        log("It can take a minute to appear after a reset, and it goes away")
        log("again once the device gives up. Reset and rerun promptly.")
        m.restore_network(cfg, home_ssid, log=log)
        return 1
    log(f"on the AP as {ap_ip}")

    result = m.handshake(cfg["MIIO_AP_IP"])
    if not result:
        log("no miIO handshake from the device in AP mode")
        m.restore_network(cfg, home_ssid, log=log)
        return 1

    device_id, advertised, uptime = result
    log(f"handshake: device_id={device_id} uptime={uptime}s token={advertised}")
    if str(device_id) != cfg["MIIO_DEVICE_ID"]:
        log(f"warning: expected device_id {cfg['MIIO_DEVICE_ID']}")

    if m.is_real_token(advertised):
        token = advertised
        m.save_env({"MIIO_TOKEN": token, "MIIO_IP": cfg["MIIO_AP_IP"]})
        log("saved the advertised token to .env before doing anything else")
    else:
        # The device stops advertising its token the moment it considers
        # itself configured, which happens as soon as config_router lands,
        # even if it then fails to join and falls back to the AP. A token
        # saved on an earlier run is still the live one.
        token = cfg.get("MIIO_TOKEN", "")
        if not m.is_real_token(token):
            log("token not advertised and none saved in .env: factory reset needed")
            m.restore_network(cfg, home_ssid, log=log)
            return 1
        log(f"token not advertised (device already configured); "
            f"reusing saved {token[:8]}...")

    password = getpass.getpass(f"\nPassword for {target_ssid} (hidden): ")
    if not password:
        log("no password entered, aborting")
        m.restore_network(cfg, home_ssid, log=log)
        return 1

    from miio import Device
    from miio.exceptions import PayloadDecodeException

    log(f"sending miIO.config_router for {target_ssid!r}")
    try:
        reply = Device(cfg["MIIO_AP_IP"], token).configure_wifi(target_ssid, password)
        log(f"device replied: {reply}")
    except PayloadDecodeException:
        # Some firmware acks config_router with a payload python-miio cannot
        # parse even though the command took effect. Whether it joins the LAN
        # is the real test, so this is not fatal.
        log("reply was unparseable (seen on this model); continuing")
    except Exception as exc:  # noqa: BLE001
        log(f"pairing failed: {type(exc).__name__}: {exc}")
        m.restore_network(cfg, home_ssid, log=log)
        return 1
    finally:
        del password

    m.restore_network(cfg, home_ssid, log=log)

    log("waiting for the purifier to appear on the LAN")
    lan_ip = ""
    for attempt in range(1, 19):
        time.sleep(10)
        lan_ip = m.find_device(cfg)
        if lan_ip:
            break
        log(f"  not yet ({attempt * 10}s)")

    if not lan_ip:
        log("it never appeared on the LAN.")
        log("Run diag.py to read miIO.wifi_assoc_state from the device: it")
        log("reports auth_fail_count, conn_fail_count and dhcp_fail_count and")
        log("will say whether this is credentials or the router refusing DHCP.")
        return 1

    log(f"on the LAN at {lan_ip}")
    m.save_env({"MIIO_IP": lan_ip, "MIIO_TOKEN": token})

    # The experiment: does the token survive now that the device is on a real
    # network? It should, as long as it cannot reach Xiaomi.
    log(f"polling token validity for {POLL_SECONDS // 60} minutes")
    ever_valid = False
    deadline = time.time() + POLL_SECONDS
    while time.time() < deadline:
        ok, detail = token_works(cfg, lan_ip, token)
        if ok:
            ever_valid = True
            log(f"token valid: {detail[:90]}")
        else:
            log(f"token rejected: {detail}")
            if ever_valid:
                log("the token was valid and then changed, so the device")
                log("reached Xiaomi. The router rule has a hole in it.")
                break
        time.sleep(POLL_INTERVAL)

    print()
    if ever_valid:
        log("RESULT: paired. .env holds a working IP and token.")
        log("Verify with: ./.venv/bin/python purifier.py status")
        return 0
    log("RESULT: the token was never valid on the LAN.")
    log(f"Full log in {LOG_PATH}")
    return 1


if __name__ == "__main__":
    sys.exit(main())

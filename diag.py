#!/usr/bin/env python3
"""Diagnostics for the purifier, on the LAN or over its setup AP.

    ./.venv/bin/python diag.py            # probe it on the LAN
    ./.venv/bin/python diag.py --ap       # join the setup AP and probe there

The AP mode needs no Wi-Fi password: it only joins the device's open network
and issues read-only calls, then restores your connection.

The probe that matters most is miIO.wifi_assoc_state. It reports the device's
own view of joining your network:

    auth_fail_count   nonzero means a wrong Wi-Fi password
    conn_fail_count   nonzero means association failed (often wrong band)
    dhcp_fail_count   nonzero means the router refused a DHCP lease

That single call distinguishes "wrong credentials" from "router is blocking
it", which is otherwise very hard to tell apart.
"""
import argparse
import sys

import miiolan as m

# (method, params, why it matters)
PROBES = [
    ("get_prop", ["power"], "basic authenticated read"),
    ("get_prop", ["power", "mode", "aqi", "temp_dec", "humidity"], "live sensor data"),
    ("miIO.info", [], "device info, includes the token it believes it has"),
    ("miIO.wifi_assoc_state", [], "the device's own view of joining your Wi-Fi"),
]

PROPERTY_SWEEP = [
    "power", "mode", "aqi", "average_aqi", "humidity", "temp_dec",
    "favorite_level", "filter1_life", "f1_hour_used", "f1_hour", "use_time",
    "motor1_speed", "motor2_speed", "purify_volume", "led", "led_b", "bright",
    "buzzer", "child_lock", "volume", "act_det", "act_sleep", "sleep_mode",
    "sleep_time", "rfid_product_id", "rfid_tag", "app_extra", "button_pressed",
]


def probe(device, target_ip):
    print(f"\nauthenticated probes against {target_ip}")
    print("-" * 66)
    any_ok = False
    for method, params, why in PROBES:
        try:
            result = m.retry(device, method, params, tries=3)
            any_ok = True
            text = str(result)
            print(f"  ok    {method:22} {text[:150]}")
            print(f"        {'':22} ({why})")
        except Exception as exc:  # noqa: BLE001
            print(f"  FAIL  {method:22} {type(exc).__name__}: {str(exc)[:60]}")
            print(f"        {'':22} ({why})")
    return any_ok


def sweep(device):
    print("\nproperty support sweep")
    print("-" * 66)
    supported, unsupported = [], []
    for prop in PROPERTY_SWEEP:
        try:
            value = m.retry(device, "get_prop", [prop], tries=2)[0]
        except Exception:  # noqa: BLE001
            value = None
        if value is None:
            unsupported.append(prop)
        else:
            supported.append((prop, value))
    for prop, value in supported:
        print(f"  {prop:18} {value}")
    print(f"\n  not implemented by this firmware: {', '.join(unsupported)}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ap", action="store_true",
                        help="join the setup AP instead of using the LAN")
    parser.add_argument("--sweep", action="store_true",
                        help="also list which properties this firmware supports")
    args = parser.parse_args()

    cfg = m.load_env()
    token = cfg.get("MIIO_TOKEN", "")
    if not m.is_real_token(token):
        print("No usable token in .env. Run pair.py first.")
        return 1
    print(f"token under test: {token[:8]}...")

    from miio import Device

    if not args.ap:
        ip = cfg.get("MIIO_IP") or m.find_device(cfg)
        if not ip:
            print("Device not found on the LAN. Is it powered and paired?")
            return 1
        result = m.handshake(ip)
        if not result:
            print(f"No miIO handshake from {ip}: the endpoint is not answering.")
            return 1
        device_id, advertised, uptime = result
        print(f"handshake: device_id={device_id} uptime={uptime}s "
              f"token_field={advertised}")
        device = Device(ip, token)
        ok = probe(device, ip)
        if args.sweep and ok:
            sweep(device)
        print("\n" + ("comms confirmed; the token is valid." if ok else
                      "every authenticated call failed; the token is wrong."))
        return 0 if ok else 1

    # AP mode
    iface = cfg["MIIO_IFACE"]
    home_ssid = m.current_ssid(iface)
    if not home_ssid:
        print("Connect to your normal Wi-Fi first.")
        return 1
    print(f"joining {cfg['MIIO_AP_SSID']}")
    if not m.join_ap(cfg):
        print("Never joined the setup AP. Is it still broadcasting?")
        m.restore_network(cfg, home_ssid)
        return 1

    ap_ip = cfg["MIIO_AP_IP"]
    result = m.handshake(ap_ip)
    if not result:
        print("No handshake in AP mode; the endpoint is dead.")
        m.restore_network(cfg, home_ssid)
        return 1
    device_id, advertised, uptime = result
    print(f"handshake: device_id={device_id} uptime={uptime}s "
          f"token_field={advertised}")

    device = Device(ap_ip, token)
    ok = probe(device, ap_ip)
    if args.sweep and ok:
        sweep(device)
    print("\n" + ("comms confirmed; the token is valid." if ok else
                  "every authenticated call failed; the token is wrong."))
    m.restore_network(cfg, home_ssid)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

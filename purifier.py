#!/usr/bin/env python3
"""Command line control for the Mi Air Purifier 2 over the LAN.

    ./.venv/bin/python purifier.py status
    ./.venv/bin/python purifier.py on
    ./.venv/bin/python purifier.py off
    ./.venv/bin/python purifier.py mode auto|silent|favorite|idle
    ./.venv/bin/python purifier.py fan 0..16      switches to favorite mode
    ./.venv/bin/python purifier.py led on|off
    ./.venv/bin/python purifier.py brightness bright|dim|off
    ./.venv/bin/python purifier.py buzzer on|off
    ./.venv/bin/python purifier.py lock on|off
    ./.venv/bin/python purifier.py raw <method> [args...]

Reads MIIO_IP and MIIO_TOKEN from .env. If the IP has changed, pass
--rediscover to look the device up by its miIO device id and update .env.
"""
import sys

import miiolan as m

MODES = ("auto", "silent", "favorite", "idle")
BRIGHTNESS = {"bright": 0, "dim": 1, "off": 2}

STATUS_FIELDS = [
    ("power", "power", None),
    ("mode", "mode", None),
    ("aqi", "PM2.5", None),
    ("average_aqi", "average PM2.5", None),
    ("temp_dec", "temperature", lambda v: f"{v / 10.0:.1f} C"),
    ("humidity", "humidity", lambda v: f"{v}%"),
    ("favorite_level", "fan level", lambda v: f"{v}/16"),
    ("motor1_speed", "fan speed", lambda v: f"{v} rpm"),
    ("filter1_life", "filter remaining", lambda v: f"{v}%"),
    ("f1_hour_used", "filter hours used", lambda v: f"{v} h"),
    ("purify_volume", "air purified", lambda v: f"{v / 1000:.0f} m3"),
    ("led", "led", None),
    ("led_b", "led brightness", lambda v: {0: "bright", 1: "dim", 2: "off"}.get(v, v)),
    ("buzzer", "buzzer", None),
    ("child_lock", "child lock", None),
]


def usage(message=None):
    if message:
        print(f"error: {message}\n", file=sys.stderr)
    print(__doc__.strip(), file=sys.stderr)
    return 2


def show_status(device):
    props = [field for field, _, _ in STATUS_FIELDS]
    values = dict(zip(props, m.retry(device, "get_prop", props)))
    width = max(len(label) for _, label, _ in STATUS_FIELDS)
    for field, label, formatter in STATUS_FIELDS:
        value = values.get(field)
        if value is None:
            continue
        text = formatter(value) if formatter else value
        print(f"  {label:>{width}} : {text}")


def set_fan(device, level):
    """Fan speed on this model is favorite_level, effective only in favorite
    mode, so switch modes first. This mirrors what the phone app does."""
    level = max(0, min(16, int(level)))
    if m.retry(device, "get_prop", ["mode"])[0] != "favorite":
        m.retry(device, "set_mode", ["favorite"])
    return m.retry(device, "set_level_favorite", [level])


def main(argv):
    if "--rediscover" in argv:
        argv.remove("--rediscover")
        cfg = m.load_env()
        ip = m.find_device(cfg)
        if not ip:
            print("device not found on the LAN")
            return 1
        m.save_env({"MIIO_IP": ip})
        print(f"updated .env: MIIO_IP={ip}")

    cfg = m.load_env()
    if not argv:
        return usage()

    device = m.connect(cfg)
    command, args = argv[0], argv[1:]

    try:
        if command == "status":
            show_status(device)
        elif command in ("on", "off"):
            print(m.retry(device, "set_power", [command]))
        elif command == "mode":
            if not args or args[0] not in MODES:
                return usage(f"mode needs one of: {' '.join(MODES)}")
            print(m.retry(device, "set_mode", [args[0]]))
        elif command == "fan":
            if not args:
                return usage("fan needs a level from 0 to 16")
            print(set_fan(device, args[0]))
        elif command == "led":
            if not args or args[0] not in ("on", "off"):
                return usage("led needs on or off")
            print(m.retry(device, "set_led", [args[0]]))
        elif command == "brightness":
            if not args or args[0] not in BRIGHTNESS:
                return usage(f"brightness needs one of: {' '.join(BRIGHTNESS)}")
            print(m.retry(device, "set_led_b", [BRIGHTNESS[args[0]]]))
        elif command == "buzzer":
            if not args or args[0] not in ("on", "off"):
                return usage("buzzer needs on or off")
            print(m.retry(device, "set_buzzer", [args[0]]))
        elif command == "lock":
            if not args or args[0] not in ("on", "off"):
                return usage("lock needs on or off")
            print(m.retry(device, "set_child_lock", [args[0]]))
        elif command == "raw":
            if not args:
                return usage("raw needs a method name")
            print(m.retry(device, args[0], args[1:]))
        else:
            return usage(f"unknown command: {command}")
    except Exception as exc:  # noqa: BLE001
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        print("\nIf this is a checksum error the token is wrong. If it is a "
              "discovery error the device may have changed IP: retry with "
              "--rediscover.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

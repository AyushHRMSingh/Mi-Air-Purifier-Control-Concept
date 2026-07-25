# Local control for the Xiaomi Mi Air Purifier 2

Cloud free control of a `zhimi.airpurifier.m1` over the LAN. No Mi account, no
Mi Home app, no internet access for the device at any point after setup.

Provides a command line tool, a small web UI, a pairing script, and
diagnostics.

## Credits

The entire miIO protocol implementation used here comes from
**[python-miio](https://github.com/rytilahti/python-miio)** by Teemu Rytilahti
and contributors, released under the GPL-3.0 licence. That project does the
real work: packet framing, AES encryption, token handling, device classes, and
the `configure_wifi` call that pairing depends on.

Nothing in this repository reimplements the protocol. These scripts are a thin
layer around python-miio that adds:

- raw discovery packets, used before a `Device` object can exist
- macOS Wi-Fi switching, so pairing can be automated
- retry and locking around a device that drops UDP packets
- a pairing procedure that keeps the token under local control
- a web UI

If this is useful, the credit belongs upstream. Please report protocol bugs to
python-miio, not here.

Reference material on the protocol comes from the
[OpenMiHome](https://github.com/OpenMiHome/mihome-binary-protocol) notes and
the python-miio documentation.

## Contents

1. [Device facts](#device-facts)
2. [How miIO works](#how-miio-works)
3. [Pairing logic](#pairing-logic)
4. [Reproducible setup](#reproducible-setup)
5. [Project layout](#project-layout)
6. [Usage](#usage)
7. [Fan control on this model](#fan-control-on-this-model)
8. [Troubleshooting](#troubleshooting)
9. [Maintenance notes](#maintenance-notes)

## Device facts

| Property | Value |
|---|---|
| Model | `zhimi.airpurifier.m1` (Mi Air Purifier 2) |
| Firmware | `1.4.3_100`, hardware `MC200` |
| miIO device id | `56476999` (`0x035dc547`) |
| MAC | `34:ce:00:83:e7:e8` |
| Setup AP SSID | `zhimi-airpurifier-m1_miape7e8` |
| Setup AP subnet | `192.168.13.0/24`, device on `192.168.13.1` |
| Endpoint | miIO over UDP port 54321 |

The device id appears in the mDNS hostname as `..._miio56476999`, and the AP
SSID suffix is the last two octets of the MAC. Both are useful for confirming
that a responder really is your unit.

A TCP sweep of ports 22, 23, 80, 443, 554, 1883, 5000, 5555, 6668, 8080, 8081,
8443, 8888, 9999, 23779 and 54321 found nothing listening. There is no web
interface and no MQTT broker on the device. UDP 54321 is the entire local API.

Note the setup AP uses `192.168.13.x`, not the `192.168.31.x` that most Xiaomi
documentation mentions. Do not hardcode the subnet; read it from the DHCP lease.

## How miIO works

miIO is a request/response protocol over UDP 54321.

**Discovery.** A 32 byte "hello" packet (`0x2131`, length `0x0020`, then 28
bytes of `0xff`) makes any miIO device reply with a header containing its
device id, an uptime counter, and a 16 byte token field. The hello is
unauthenticated, so discovery works without credentials, and it can be
broadcast to find devices whose address you do not know.

**Commands.** Everything else is JSON-RPC (`{"id":…,"method":…,"params":[…]}`)
encrypted with AES-128-CBC. The key and IV are derived by MD5 from the 16 byte
token. Replies carry a checksum computed over the token.

The security consequence matters for everything below: **the token is the only
credential.** Anyone holding it has full control on the LAN, and anyone without
it can do nothing beyond discovery. There is no password, no pairing secret,
and no certificate.

This also gives a reliable test for token correctness. A wrong token cannot
produce a parseable reply, so python-miio raises a checksum error. If a command
returns real data, the token is right. There is no ambiguity to interpret.

## Pairing logic

This is the part worth understanding, because the obvious approach fails and
the reason is not documented anywhere obvious.

### The token lifecycle

1. **Factory reset.** The device generates a new random token and starts its
   own open access point. Any previously known token is now dead.
2. **Unprovisioned, in AP mode.** The device advertises its token in cleartext
   in the hello response. This is the only moment it is readable locally, and
   it is how the Mi Home app learns the token in the first place.
3. **Configured.** As soon as the device accepts `miIO.config_router`, it
   considers itself provisioned and stops advertising the token. The hello
   response token field becomes all zeros. This happens even if the device then
   fails to join the network and falls back to AP mode.
4. **Cloud contact.** Once the device reaches Xiaomi's servers, it re-keys. The
   token changes to a new value that only the cloud knows. Locally you are
   locked out, and recovering the token then requires binding the device to a
   Mi account and reading it back from the cloud API.

Step 4 is the trap. Pairing the normal way produces a device you cannot control
locally, which is why so many guides tell you to extract the token from the
cloud. That is a real option, but it requires a Mi account.

### The approach used here

Capture the token at step 2, then prevent step 4 from ever happening:

1. Factory reset, so the device advertises a token.
2. Join the setup AP and read the token from the hello response. Save it before
   doing anything else.
3. Ensure the router will give the device a DHCP lease but no route to the
   internet.
4. Send `miIO.config_router` with the Wi-Fi credentials.
5. The device joins the LAN. Because it cannot reach Xiaomi, it never re-keys,
   and the token from step 2 stays valid indefinitely.

This was tested and confirmed on this unit. The token survived the network
join, and the same value continues to authenticate.

### Why the router rule must not be a MAC filter

This detail costs the most time if you get it wrong.

A MAC based access control rule usually blocks the DHCP exchange itself. The
device then associates with the access point, never receives an address, and
retries forever. From the outside it looks identical to a wrong Wi-Fi password:
the device simply never appears on the LAN.

The device can tell you which it is. `miIO.wifi_assoc_state` returns its own
view of the situation:

```
{'state': 'CONNECTING', 'auth_fail_count': 0,
 'conn_fail_count': 0, 'dhcp_fail_count': 7}
```

Read it as:

| Field | Nonzero means |
|---|---|
| `auth_fail_count` | wrong Wi-Fi password |
| `conn_fail_count` | association failed, often the wrong band |
| `dhcp_fail_count` | the router refused a lease |

In the capture above the password and band were both correct and the router was
refusing DHCP. Run `diag.py --ap` to read this at any time; it needs no Wi-Fi
password.

Block the device by **domain or WAN firewall rule**, never by MAC:

- domain or URL filter for `*.mi.com`, `*.xiaomi.com`, `*.miio.io`
- or a firewall rule denying its IP outbound to the internet
- or a static DHCP reservation with no usable gateway

The requirement is simply that DHCP and LAN traffic keep working.

### Other constraints

- The purifier is **2.4GHz only**. If your bands use separate SSIDs, pair it to
  the 2.4GHz one. A 5GHz SSID fails the same way a wrong password does.
- `miIO.config_router` replying `ok` means the command was received, not that
  the join succeeded. It is an encrypted authenticated call, so `ok` does prove
  the token is valid, but the join must be verified separately.
- Some firmware acks `config_router` with a payload python-miio cannot parse.
  That is not a failure; check whether the device appears on the LAN.

## Reproducible setup

### 0. Install

```bash
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt
./.venv/bin/python patch_miio.py
```

The `click<8.2` pin in `requirements.txt` is required. python-miio 0.5.12's CLI
crashes on newer click with `TypeError: argument of type 'bool' is not a
container`.

`patch_miio.py` is explained in [Maintenance notes](#maintenance-notes). Run it
after any reinstall of python-miio.

Copy `.env.example` to `.env` and fill in the device specific values (AP SSID,
device id, MAC, and your gateway and broadcast addresses).

### 1. Configure the router first

Set up the internet block described above **before** pairing, and confirm the
rule still allows DHCP. Doing this afterwards risks the device reaching Xiaomi
and re-keying in the gap.

### 2. Factory reset the purifier

Hold the two front buttons until it beeps and the LED blinks orange. Confirm
the setup AP appears in your Wi-Fi menu before continuing; it takes up to a
minute and disappears again if the device gives up.

Skip this step if `.env` already holds a working token.

### 3. Pair

```bash
./.venv/bin/python pair.py
```

The script joins the setup AP, reads and saves the token, prompts for your
Wi-Fi password with hidden input, sends `miIO.config_router`, restores your
network, waits for the device on the LAN, then polls token validity for five
minutes to confirm it did not re-key. Progress is written to `pair-log.txt`.

Your Wi-Fi password is never stored, logged, or passed as a command argument,
so it does not reach `ps` output or shell history.

### 4. Verify

```bash
./.venv/bin/python purifier.py status
```

Live sensor values mean everything works. A checksum error means the token is
wrong.

### 5. Keep it blocked

Leave the router rule in place permanently. Giving the device internet access
will very likely re-key it, and recovery means repeating this whole procedure.

## Project layout

| File | Purpose |
|---|---|
| `miiolan.py` | Shared helpers: config, Wi-Fi switching, discovery, retry |
| `pair.py` | Pairing procedure described above |
| `diag.py` | Read-only diagnostics, on the LAN or over the setup AP |
| `purifier.py` | Command line control |
| `webui.py` | Local web UI |
| `patch_miio.py` | Reapplies a fix to python-miio, idempotent |
| `.env` | Device address, token, and identifiers, not committed |
| `.env.example` | Template |

## Usage

### Command line

```bash
./.venv/bin/python purifier.py status
./.venv/bin/python purifier.py on
./.venv/bin/python purifier.py off
./.venv/bin/python purifier.py mode auto|silent|favorite|idle
./.venv/bin/python purifier.py fan 0..16
./.venv/bin/python purifier.py led on|off
./.venv/bin/python purifier.py brightness bright|dim|off
./.venv/bin/python purifier.py buzzer on|off
./.venv/bin/python purifier.py lock on|off
./.venv/bin/python purifier.py raw <method> [args...]
```

If DHCP moves the device, `--rediscover` finds it by device id and updates
`.env`:

```bash
./.venv/bin/python purifier.py --rediscover status
```

A static DHCP reservation avoids the problem entirely.

### Web UI

```bash
./.venv/bin/python webui.py
```

Then open `http://127.0.0.1:8765`. Live stats refresh every five seconds, and
power, mode, fan speed, LED, LED brightness, buzzer and child lock are all
controllable.

It binds to localhost by default because it exposes unauthenticated control of
a physical device. Use `--host 0.0.0.0` only if you want it reachable from the
rest of the LAN, and understand that anyone on that network can then control
the purifier.

### Diagnostics

```bash
./.venv/bin/python diag.py            # probe over the LAN
./.venv/bin/python diag.py --ap       # join the setup AP and probe there
./.venv/bin/python diag.py --sweep    # also list supported properties
```

## Fan control on this model

There is no `fan_level` property on `zhimi.airpurifier.m1`. What the phone app
presents as fan speed is `favorite_level`, an integer from 0 to 16 that only
takes effect in Favorite mode. Both `purifier.py fan` and the web UI slider
switch to Favorite automatically, which is what the app does too.

Measured on this unit:

| favorite_level | motor1_speed |
|---|---|
| 1 | 649 rpm |
| 6 | 1085 rpm |
| 14 | about 2000 rpm |

### Supported properties

Settable: `power`, `mode` (auto, silent, favorite, idle), `favorite_level`,
`led`, `led_b` (0 bright, 1 dim, 2 off), `buzzer`, `child_lock`.

Readable: the above plus `aqi`, `average_aqi`, `humidity`, `temp_dec` (tenths
of a degree Celsius), `motor1_speed`, `filter1_life` (percent),
`f1_hour_used`, `f1_hour`, `use_time`, `purify_volume` (litres).

Not implemented by this firmware, returning `None` regardless of how they are
set: `motor2_speed`, `bright`, `volume`, `act_det`, `act_sleep`, `sleep_mode`,
`sleep_time`, `rfid_product_id`, `rfid_tag`, `button_pressed`. No software,
local or cloud, can change these on this hardware.

Note `motor1_speed` can report a stale nonzero value shortly after the device
is powered off. It is the device reporting, not a decoding error.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `Got checksum error which indicates use of an invalid token` | The token is wrong. If the device ever reached the internet it has re-keyed; factory reset and pair again. |
| `Unable to discover the device <ip>` | Either a transient dropped UDP packet, which the retry logic normally absorbs, or the address changed. Try `--rediscover`. |
| `UnboundLocalError: cannot access local variable 'decoded'` | The python-miio patch is not applied. Run `patch_miio.py`. |
| Device never appears on the LAN after pairing | Run `diag.py --ap` and read `wifi_assoc_state`. `dhcp_fail_count` rising means the router is refusing a lease, usually a MAC filter. |
| Hello response token field is all zeros | Normal for a configured device. Only an unprovisioned device in AP mode advertises its token. |
| Pairing script never joins the setup AP | The AP takes up to a minute to appear after a reset and disappears when the device gives up. Reset and rerun promptly. |
| Commands fail intermittently | Expected. The device drops UDP packets; all calls go through `miiolan.retry`. |

## Maintenance notes

### The python-miio patch

`miio/protocol.py` in version 0.5.12 assigns `decoded` inside a `try` block and
then references it from the exception handler. When `.decode("utf-8")` is what
raised, which is exactly what happens when a payload was decrypted with the
wrong token, `decoded` was never bound and Python raises

```
UnboundLocalError: cannot access local variable 'decoded'
```

masking the real `PayloadDecodeException`. `patch_miio.py` pre-initialises the
variable and logs the raw bytes instead, so the true cause surfaces. It is
idempotent and safe to rerun.

Any `pip install --force-reinstall python-miio` silently reverts it.

### Reading the token back

Once you can authenticate, `miIO.info` returns the device's own view of its
token in cleartext, which is a convenient way to confirm what it thinks its
token is:

```bash
./.venv/bin/python purifier.py raw miIO.info
```

### Security

- `.env` holds the token and is created with mode 600. It is gitignored.
  Treat it as a credential: anyone with it has full control of the device.
- The web UI has no authentication. It binds to localhost for that reason.
- The device has no transport security beyond the token. Anyone who can capture
  the token during the AP phase can control the purifier.

---

Vibecoded with Disdain

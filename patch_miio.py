#!/usr/bin/env python3
"""Reapply the local fix to python-miio's payload parser.

Why this exists
---------------
In python-miio 0.5.12, miio/protocol.py assigns `decoded` inside a try block:

    for i, quirk in enumerate(decrypted_quirks):
        try:
            decoded = quirk(decrypted).decode("utf-8")
            return json.loads(decoded)
        except Exception as ex:
            if i == len(decrypted_quirks) - 1:
                _LOGGER.debug("Unable to parse json '%s': %s", decoded, ex)

If .decode("utf-8") itself raises (which is what happens when the payload was
decrypted with the wrong token, so the plaintext is binary garbage) then
`decoded` is never bound, and the error handler raises

    UnboundLocalError: cannot access local variable 'decoded'

That masks the real PayloadDecodeException and sends you debugging a phantom.
This patch pre-initialises `decoded` and logs the raw bytes instead, so the
true cause surfaces.

Idempotent: safe to run repeatedly. Rerun after any
`pip install --force-reinstall python-miio`, which silently reverts it.

    ./.venv/bin/python patch_miio.py
"""
import sys

MARKER = "LOCAL PATCH"

ORIGINAL = '''        for i, quirk in enumerate(decrypted_quirks):
            try:
                decoded = quirk(decrypted).decode("utf-8")
                return json.loads(decoded)
            except Exception as ex:
                # log the error when decrypted bytes couldn't be loaded
                # after trying all quirk adaptions
                if i == len(decrypted_quirks) - 1:
                    _LOGGER.debug("Unable to parse json '%s': %s", decoded, ex)
                    raise PayloadDecodeException(
                        "Unable to parse message payload"
                    ) from ex'''

PATCHED = '''        # LOCAL PATCH: upstream assigns `decoded` inside the try, so a failure in
        # .decode("utf-8") leaves it unbound and the handler below raises
        # UnboundLocalError, masking the real cause (usually a wrong token).
        decoded = None
        for i, quirk in enumerate(decrypted_quirks):
            try:
                decoded = quirk(decrypted).decode("utf-8")
                return json.loads(decoded)
            except Exception as ex:
                # log the error when decrypted bytes couldn't be loaded
                # after trying all quirk adaptions
                if i == len(decrypted_quirks) - 1:
                    _LOGGER.debug(
                        "Unable to parse json '%s': %s",
                        decoded if decoded is not None else decrypted.hex(),
                        ex,
                    )
                    raise PayloadDecodeException(
                        "Unable to parse message payload -- this usually means "
                        "the token is wrong for this device"
                    ) from ex'''


def main():
    try:
        import miio.protocol as protocol
    except ImportError:
        print("python-miio is not installed in this interpreter")
        return 1

    path = protocol.__file__
    source = open(path).read()

    if MARKER in source:
        print(f"already patched: {path}")
        return 0
    if ORIGINAL not in source:
        print(f"could not find the expected block in {path}")
        print("python-miio may have changed; patch by hand or skip it.")
        return 1

    open(path, "w").write(source.replace(ORIGINAL, PATCHED))
    print(f"patched: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Which strings FreeIPA takes as an SSH public key.

This follows `SSHPublicKey` in FreeIPA's `ipapython/ssh.py`, so a form can name a bad key without
refusing one the server accepts. There is no list of key types: any type whose name the key blob
repeats is taken, security keys and certificates included.
"""

import base64
import re

_TYPED_KEY_RE = re.compile(
    r"^[\t ]*(?P<keytype>[^\x00\n\r]+?) [\t ]*(?P<key>[^\x00\n\r]+?)(?:[\t ]+(?P<comment>[^\x00\n\r]*?)[\t ]*)?$"
)
_OPTION_RE = re.compile(r'[-0-9A-Za-z]+(?:="(?:\\"|[^\x00\n\r"])*")?')


def _blob_key_type(encoded: str) -> str | None:
    """The type a base64 key blob names at its start, or None when it is no key blob."""
    try:
        blob = base64.b64decode(encoded)
    except ValueError:
        return None
    if len(blob) < 4:
        return None
    length = int.from_bytes(blob[:4])
    if not 0 < length <= len(blob) - 4:
        return None
    try:
        return blob[4 : 4 + length].decode("ascii")
    except UnicodeDecodeError:
        return None


def _is_typed_key(line: str) -> bool:
    match = _TYPED_KEY_RE.match(line)
    return match is not None and _blob_key_type(match["key"]) == match["keytype"]


def is_ssh_public_key(line: str) -> bool:
    """Whether FreeIPA accepts `line`: "type key [comment]", with options before it, or the bare key."""
    if _blob_key_type(line) is not None or _is_typed_key(line):
        return True
    rest = line.lstrip("\t ")
    separator = ","
    while separator == ",":
        option = _OPTION_RE.match(rest)
        if option is None:
            return False
        rest = rest[option.end() :]
        separator, rest = rest[:1], rest[1:]
    return _is_typed_key(rest)

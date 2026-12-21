import re

# A bare hostname with an optional port. A scheme, path or space would be spliced into
# `https://{host}/ipa/...` and silently point at the wrong place.
_HOST_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*(?::\d{1,5})?")


def parse_freeipa_hosts(value: str) -> tuple[str, ...]:
    """Split the comma-separated FREEIPA_HOST into its ordered, validated hosts.

    Raises ValueError for an empty entry, anything but a bare hostname[:port], or a duplicate
    (which would only cost another connect timeout).
    """
    hosts = tuple(entry.strip() for entry in value.split(","))
    for host in hosts:
        if not _HOST_RE.fullmatch(host):
            raise ValueError(f"{host!r} is not a bare hostname (no scheme, path or empty entry) in {value!r}")
    if len(set(hosts)) != len(hosts):
        raise ValueError(f"duplicate host in {value!r}")
    return hosts

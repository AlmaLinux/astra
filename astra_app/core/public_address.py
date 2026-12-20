import ipaddress
import logging
import socket
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)


class PublicAddressError(RuntimeError):
    """A URL's host cannot be reached at a public address; `category` says why, for logs and users."""

    def __init__(self, *, category: str) -> None:
        super().__init__(category)
        self.category = category


class UnsafeAddressError(PublicAddressError):
    """The host resolves to a private, loopback, link-local or otherwise non-public address."""


class MalformedHostError(PublicAddressError):
    """The URL has no usable host."""


class UnreachableHostError(PublicAddressError):
    """The host does not resolve, or resolves to nothing usable."""


def resolve_public_ip_addresses(url: str) -> tuple[str, ...]:
    """Resolve `url`'s host and return its addresses, refusing any host that resolves to a non-public one.

    DNS resolution is the trust boundary for outbound requests the server makes on behalf of an
    operator or a user (mirror validation, Mattermost webhooks).
    """
    split = urlsplit(url)
    hostname = split.hostname
    if hostname is None:
        raise MalformedHostError(category="missing_hostname")

    port = split.port or (443 if split.scheme == "https" else 80)
    try:
        address_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise UnreachableHostError(category="dns_lookup_failed") from None
    except UnicodeError:
        # getaddrinfo IDNA-encodes the name first; over-long labels fail there, not as gaierror.
        raise MalformedHostError(category="invalid_hostname") from None

    addresses: list[str] = []
    for family, _socktype, _proto, _canonname, sockaddr in address_info:
        if family not in {socket.AF_INET, socket.AF_INET6}:
            continue
        address = sockaddr[0]
        ip = ipaddress.ip_address(address)
        # is_global also excludes ranges the individual flags miss, such as carrier-grade NAT
        # 100.64.0.0/10 (multicast can still count as global).
        if not ip.is_global or ip.is_multicast:
            logger.debug("public_address.unsafe_target host=%s resolved_to=%s", hostname, address)
            raise UnsafeAddressError(category="unsafe_target")
        addresses.append(address)

    if not addresses:
        raise UnreachableHostError(category="no_public_address")
    return tuple(addresses)

import socket
from unittest.mock import patch

from django.test import SimpleTestCase

from core.public_address import (
    MalformedHostError,
    UnreachableHostError,
    UnsafeAddressError,
    resolve_public_ip_addresses,
)


def _addresses(*addresses: str) -> list[tuple[int, int, int, str, tuple[str, int]]]:
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443)) for address in addresses]


class ResolvePublicIpAddressesTests(SimpleTestCase):
    def test_returns_the_public_addresses_of_the_host(self) -> None:
        with patch("core.public_address.socket.getaddrinfo", return_value=_addresses("93.184.216.34")):
            self.assertEqual(resolve_public_ip_addresses("https://example.org/hook"), ("93.184.216.34",))

    def test_one_non_public_answer_refuses_the_host(self) -> None:
        with patch("core.public_address.socket.getaddrinfo", return_value=_addresses("93.184.216.34", "10.0.0.5")):
            with self.assertRaises(UnsafeAddressError) as ctx:
                resolve_public_ip_addresses("https://example.org/hook")
        self.assertEqual(ctx.exception.category, "unsafe_target")

    def test_a_host_without_an_ip_address_is_unreachable(self) -> None:
        answer = [(socket.AF_UNIX, socket.SOCK_STREAM, 0, "", "/run/socket")]
        with patch("core.public_address.socket.getaddrinfo", return_value=answer):
            with self.assertRaises(UnreachableHostError) as ctx:
                resolve_public_ip_addresses("https://example.org/hook")
        self.assertEqual(ctx.exception.category, "no_public_address")

    def test_rejects_carrier_grade_nat_address(self) -> None:
        with self.assertRaises(UnsafeAddressError):
            resolve_public_ip_addresses("https://100.64.0.1")

    def test_turns_unencodable_hostname_into_malformed_error(self) -> None:
        with self.assertRaises(MalformedHostError) as ctx:
            resolve_public_ip_addresses(f"https://{'中' * 58}.com")
        self.assertEqual(ctx.exception.category, "invalid_hostname")

    def test_a_url_without_a_host_is_malformed(self) -> None:
        with self.assertRaises(MalformedHostError) as ctx:
            resolve_public_ip_addresses("https:///path")
        self.assertEqual(ctx.exception.category, "missing_hostname")

    def test_a_host_that_does_not_resolve_is_unreachable(self) -> None:
        with patch("core.public_address.socket.getaddrinfo", side_effect=socket.gaierror):
            with self.assertRaises(UnreachableHostError) as ctx:
                resolve_public_ip_addresses("https://nowhere.example.org")
        self.assertEqual(ctx.exception.category, "dns_lookup_failed")

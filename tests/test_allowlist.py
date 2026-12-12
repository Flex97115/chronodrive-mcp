"""The client may read the account and change cart quantities; it must never be able to order or pay."""
import re
from pathlib import Path

import pytest

from chronodrive_mcp.client import ChronodriveError, Client, Credentials
from tests.fakes import FakeChronodrive

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = re.compile(r"checkout|/slots|payment|promocode|_launch-orders|/deliveries|/coupons", re.IGNORECASE)


@pytest.mark.parametrize("method,path", [
    ("POST", "/v1/checkout"),
    ("POST", "/v1/orders"),
    ("POST", "/v1/orders/_launch-orders"),
    ("PUT", "/v1/slots/x"),
    ("GET", "/v1/customers/me/payment-means"),
    ("PATCH", "/v1/customers/me"),
    ("DELETE", "/v1/carts/abc"),
])
def test_forbidden_paths_refused(tmp_path, method, path):
    fake = FakeChronodrive()
    client = Client(fake, lambda: Credentials("a@b.fr", "pw"), tmp_path, clock=lambda: 0.0, sleep=lambda s: None)
    with pytest.raises(ChronodriveError):
        client._request(method, path, "customers")
    assert fake.api_calls() == []


def test_no_forbidden_strings_in_sources():
    found = []
    for path in sorted((ROOT / "src" / "chronodrive_mcp").glob("*.py")):
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if FORBIDDEN.search(line) and "FORBIDDEN-OK" not in line:
                found.append(f"{path.name}:{n}: {line.strip()}")
    assert not found, "order/payment/slot strings in src/chronodrive_mcp/:\n" + "\n".join(found)


def test_scanner_catches_call_sites():
    assert FORBIDDEN.search('self._request("POST", "/v1/checkout")')
    assert FORBIDDEN.search("url = API + '/v1/slots'")
    assert not FORBIDDEN.search('self._request("GET", "/v1/products")')

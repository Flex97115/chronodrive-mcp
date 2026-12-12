import subprocess

import pytest

from chronodrive_mcp import config
from chronodrive_mcp.check import report, run_check
from chronodrive_mcp.client import AuthError
from tests.world import World


def test_credentials_from_env():
    creds = config.credentials({"CHRONODRIVE_EMAIL": "a@b.fr", "CHRONODRIVE_PASSWORD": "pw"})
    assert creds == ("a@b.fr", "pw")


def test_credentials_from_command():
    def run(cmd, **kw):
        assert cmd == ["op", "read", "op://Vault/Chronodrive/password"]
        return subprocess.CompletedProcess(cmd, 0, stdout="pw\n", stderr="")
    env = {"CHRONODRIVE_EMAIL": "a@b.fr", "CHRONODRIVE_PASSWORD_CMD": 'op read "op://Vault/Chronodrive/password"'}
    assert config.credentials(env, run=run).password == "pw"


def test_missing_credentials():
    with pytest.raises(AuthError):
        config.credentials({})


def test_site_override():
    assert config.site({"CHRONODRIVE_SITE_ID": "1234", "CHRONODRIVE_SITE_MODE": "DRIVE"}) == ("1234", "DRIVE")
    assert config.site({}) is None


def test_check_all_green(tmp_path):
    world = World(tmp_path)
    world.fake.routes[("GET", "/v1/customers/me/orders/")] = lambda _: {
        "id": "x", "status": "DELIVERED", "createdAt": "2026-11-21", "items": [{"productId": "100001", "quantity": 1}]}
    steps = run_check(world.client(), "beurre")
    assert [s.name for s in steps if not s.ok] == []
    assert world.cart_lines == {"100030": 0}
    assert "✅" in report(steps)


def test_check_reports_vanished_fields(tmp_path):
    world = World(tmp_path)
    world.search_results = {"content": [{"id": "1", "labels": {}, "prices": {}}]}
    steps = run_check(world.client())
    failed = {s.name: s.detail for s in steps if not s.ok}
    assert "recherche produit" in failed and "stock" in failed["recherche produit"]


def test_check_refuses_roundtrip_on_non_empty_cart(tmp_path):
    world = World(tmp_path)
    world.cart_lines = {"100001": 2}
    steps = run_check(world.client(), "beurre")
    assert not steps[-1].ok and "panier non vide" in steps[-1].detail
    assert world.cart_lines == {"100001": 2}


def test_check_stops_when_site_config_missing(tmp_path):
    world = World(tmp_path)
    original = world.fake.__call__
    world.fake.__class__ = type("Broken", (world.fake.__class__,), {
        "__call__": lambda self, m, u, h, b: (200, {}, "<html></html>") if u == "https://www.chronodrive.com/"
        else original(m, u, h, b)})
    steps = run_check(world.client())
    assert len(steps) == 1 and not steps[0].ok and "API_AUTH_CLIENT_ID" in steps[0].detail


def test_blocked_access_is_not_a_site_change(tmp_path):
    world = World(tmp_path)
    original = world.fake.__call__
    world.fake.__class__ = type("Blocked", (world.fake.__class__,), {
        "__call__": lambda self, m, u, h, b: (403, {}, "<html>Attention Required</html>")
        if u == "https://www.chronodrive.com/" else original(m, u, h, b)})
    steps = run_check(world.client())
    assert steps[0].blocked is True and "accès bloqué" in steps[0].detail.lower()

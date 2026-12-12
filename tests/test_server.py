import asyncio
import json

import pytest

from chronodrive_mcp.server import build_server
from tests.world import World


@pytest.fixture
def server(tmp_path):
    world = World(tmp_path)
    return world, build_server(world.service)


def call(server, name, args=None):
    """(is_error, text): a tool failure either raises here or comes back as an is_error result."""
    try:
        result = asyncio.run(server.call_tool(name, args or {}))
    except Exception as e:  # noqa: BLE001 — surfaced to the client as an error result by the protocol layer
        return True, str(e)
    return bool(result.is_error), "".join(getattr(c, "text", "") for c in result.content)


def test_tools_and_annotations(server):
    _, srv = server
    tools = {t.name: t for t in asyncio.run(srv.list_tools())}
    assert set(tools) == {"sync_history", "search_products", "product_alternatives", "get_cart",
                          "set_cart_quantities", "undo_last_cart_change", "record_feedback", "query_history",
                          "product_details", "get_store", "list_stores", "set_store", "update_cart_lines"}
    assert "lignes(" in tools["query_history"].description
    for name in ("sync_history", "search_products", "product_alternatives", "get_cart", "query_history",
                 "product_details", "get_store", "list_stores"):
        assert tools[name].annotations.read_only_hint is True
    assert tools["set_cart_quantities"].annotations.read_only_hint is False
    assert not any(word in name for name in tools for word in ("order", "checkout", "pay", "slot"))


def test_instructions_say_user_orders(server):
    _, srv = server
    assert "cannot order" in srv.instructions and "staples" in srv.instructions


def test_set_cart_quantities_through_mcp(server):
    world, srv = server
    is_error, text = call(srv, "set_cart_quantities",
                          {"items": [{"product_id": "100001", "quantity": 2, "reason": "habituel"}]})
    assert not is_error
    assert world.cart_lines == {"100001": 2}
    assert json.loads(text)["applied"][0]["after"] == 2


def test_schema_refuses_bad_quantity(server):
    world, srv = server
    is_error, _ = call(srv, "set_cart_quantities", {"items": [{"product_id": "100001", "quantity": 500}]})
    assert is_error
    assert world.fake.api_calls() == []


def test_chronodrive_error_becomes_tool_error(server):
    world, srv = server
    world.fake.always_401 = True
    is_error, text = call(srv, "search_products", {"query": "beurre"})
    assert is_error and "Connexion à Chronodrive refusée" in text


def test_query_history_through_mcp(server):
    world, srv = server
    world.service.sync()
    sql = "SELECT count(*) AS n FROM commandes WHERE statut = 'DELIVERED'"
    is_error, text = call(srv, "query_history", {"sql": sql})
    assert not is_error and json.loads(text)["rows"] == [[5]]
    is_error, text = call(srv, "query_history", {"sql": "DELETE FROM orders"})
    assert is_error and "refusée" in text


def test_update_cart_lines_through_mcp(server):
    world, srv = server
    world.cart_lines = {"100001": 3}
    is_error, text = call(srv, "update_cart_lines", {"items": [{"product_id": "100001", "quantity": 0}]})
    assert not is_error and world.cart_lines == {"100001": 0}
    assert tuple(srv.instructions.split("update_cart_lines")[1:2])  # instructions mention it

import datetime as dt

from chronodrive_mcp.cart import (
    JournalRow,
    Line,
    Want,
    journal_valid,
    merge_wants,
    owner,
    plan_add,
    plan_exact,
    plan_undo,
    stale_agent_lines,
)

CART = "00000000-0000-4000-8000-000000000001"
NOW = dt.datetime(2026, 12, 12, 10, 0)


def row(pid, before, after, batch="b1", at=NOW, cart=CART):
    return JournalRow(cart, pid, before, after, at, batch)


def changes(actions):
    return {a.product_id: (a.before, a.after) for a in actions}


def test_target_total_not_increment():
    assert plan_add(CART, [Line("100001", 2)], [], [Want("100001", 2, "habituel")]) == []


def test_raise_to_target_with_note():
    actions = plan_add(CART, [Line("100011", 1)], [], [Want("100011", 2, "habituel")])
    assert changes(actions) == {"100011": (1, 2)}
    assert "1 → 2" in actions[0].note


def test_new_line_added():
    assert changes(plan_add(CART, [], [], [Want("100001", 2, "habituel")])) == {"100001": (0, 2)}


def test_never_lowers():
    assert plan_add(CART, [Line("100001", 3)], [], [Want("100001", 1, "habituel")]) == []


def test_recipe_and_habit_summed():
    wants = merge_wants([Want("100002", 1, "habituel"), Want("100002", 1, "curry pour 4")])
    assert [(w.product_id, w.quantity) for w in wants] == [("100002", 2)]
    assert "habituel" in wants[0].reason and "curry pour 4" in wants[0].reason


def test_user_edit_makes_line_theirs():
    journal = [row("100001", 0, 2)]
    assert owner(Line("100001", 3), journal) == "user"
    assert owner(Line("100001", 2), journal) == "agent"
    assert plan_undo(CART, [Line("100001", 3)], journal) == []


def test_undo_restores_previous_quantity():
    journal = [row("100011", 1, 2), row("100001", 0, 2)]
    actions = plan_undo(CART, [Line("100011", 2), Line("100001", 2)], journal)
    assert changes(actions) == {"100011": (2, 1), "100001": (2, 0)}


def test_undo_only_last_batch():
    journal = [row("100001", 0, 2, batch="b1"), row("100002", 0, 1, batch="b2", at=NOW + dt.timedelta(minutes=5))]
    actions = plan_undo(CART, [Line("100001", 2), Line("100002", 1)], journal)
    assert changes(actions) == {"100002": (1, 0)}


def test_app_batch_lines_belong_to_the_user():
    assert owner(Line("100001", 2), [row("100001", 0, 2, batch="ui-3f2a")]) == "user"
    old = [row("100001", 0, 2, batch="ui-3f2a", at=NOW - dt.timedelta(days=8))]
    assert stale_agent_lines(old, [Line("100001", 2)], NOW) == []


def test_undo_skips_app_batches():
    journal = [row("100001", 0, 2, batch="b1"),
               row("100002", 0, 1, batch="ui-3f2a", at=NOW + dt.timedelta(minutes=5))]
    actions = plan_undo(CART, [Line("100001", 2), Line("100002", 1)], journal)
    assert changes(actions) == {"100001": (2, 0)}  # the latest agent batch, never the app gesture
    assert plan_undo(CART, [Line("100002", 1)], [row("100002", 0, 1, batch="ui-3f2a")]) == []


def test_journal_reset_on_new_cart_id():
    assert journal_valid("other-cart", [Line("100001", 2)], [row("100001", 0, 2)]) is False
    assert journal_valid(CART, [Line("100001", 2)], [row("100001", 0, 2)]) is True


def test_journal_reset_on_empty_cart():
    assert journal_valid(CART, [], [row("100001", 0, 2)]) is False


def test_stale_lines_after_7_days():
    journal = [row("100001", 0, 2, at=NOW - dt.timedelta(days=8)), row("100002", 0, 1, at=NOW - dt.timedelta(days=2))]
    lines = [Line("100001", 2), Line("100002", 1)]
    assert stale_agent_lines(journal, lines, NOW) == ["100001"]
    assert stale_agent_lines(journal, [Line("100001", 5), Line("100002", 1)], NOW) == []  # the user took it over


def test_plan_exact_lowers_and_removes():
    lines = [Line("100001", 3), Line("100002", 1)]
    actions = plan_exact(lines, [("100001", 1), ("100002", 0), ("100003", 2)])
    assert changes(actions) == {"100001": (3, 1), "100002": (1, 0), "100003": (0, 2)}


def test_plan_exact_skips_unchanged_and_absent_removal():
    assert plan_exact([Line("100001", 2)], [("100001", 2), ("100009", 0)]) == []

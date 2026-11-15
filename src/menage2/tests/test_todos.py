import datetime
import json

import pytest

from menage2.dateparse import RecurrenceSpec
from menage2.models.item import (
    HOLD_DURATION,
    item_holds,
    ItemAttachment,  # noqa: F401  -- registers the mapper
    ItemLink,
    RecurrenceKind,
    RecurrenceRule,
    RecurrenceUnit,
    TodoStatus,
)
from menage2.models.todo import Todo
from menage2.recurrence import spawn_after
from menage2.views.todo import (
    _batch_postpone,
    _bump_due_date,
    _format_date_group,
    add_todo,
    build_tag_tree,
    list_todos,
    parse_link,
    parse_todo_input,
    render_note_html,
    todo_batch_action,
    todo_undo,
    todo_update,
    todos_activate_all_on_hold,
    todos_done,
    todos_hold,
)


def _now():
    return datetime.datetime.now(datetime.UTC)


def _today():
    return datetime.date.today()


def _next_request(app_request):
    """Give `app_request` a fresh response, as a second HTTP call would get.

    HXTrigger refuses to set the same trigger twice — correct for one response,
    wrong when a test drives two views through the one request fixture.
    """
    from pyramid.response import Response

    from menage2.utils import HXTrigger

    app_request.response = Response()
    app_request.response.hx_trigger = HXTrigger(app_request.response)
    return app_request


def _json_post(app_request, body: dict):
    """Configure app_request for a JSON POST — how htmx posts with form-json."""
    app_request.method = "POST"
    app_request.content_type = "application/json"
    app_request.body = json.dumps(body).encode()
    return app_request


def _hold(dbsession, todo, user_id, held_at=None):
    """Put `todo` on `user_id`'s hold list (as of `held_at`, default now)."""
    dbsession.execute(
        item_holds.insert().values(
            item_id=todo.id, user_id=user_id, held_at=held_at or _now()
        )
    )
    dbsession.flush()


def _holds(dbsession, todo):
    return {
        row.user_id
        for row in dbsession.execute(
            item_holds.select().where(item_holds.c.item_id == todo.id)
        )
    }


def _todo(text="Test", tags=None, status=TodoStatus.todo, owner_id=1, **kwargs):
    """Helper to build an unsaved Todo."""
    return Todo(
        text=text,
        tags=tags if tags is not None else set(),
        status=status,
        created_at=_now(),
        owner_id=owner_id,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Pure function tests (no DB)
# ---------------------------------------------------------------------------


def test_parse_todo_input_extracts_tags():
    parsed = parse_todo_input("Buy milk #shopping #food:dairy")
    assert parsed.text == "Buy milk"
    assert parsed.tags == {"shopping", "food:dairy"}
    assert parsed.due_date is None


def test_parse_todo_input_collapses_whitespace():
    parsed = parse_todo_input("  Get  #a  bread  ")
    assert parsed.text == "Get bread"


def test_parse_todo_input_no_tags():
    parsed = parse_todo_input("plain text")
    assert parsed.text == "plain text"
    assert parsed.tags == set()


def test_parse_todo_input_dashes_and_special_chars():
    parsed = parse_todo_input("Buy things #einkaufen:bio-laden #to-do")
    assert parsed.text == "Buy things"
    assert parsed.tags == {"einkaufen:bio-laden", "to-do"}


def test_parse_todo_input_only_tags():
    parsed = parse_todo_input("#foo #bar")
    assert parsed.text == ""
    assert parsed.tags == {"foo", "bar"}


def test_parse_todo_input_extracts_simple_date():
    today = datetime.date(2026, 4, 29)
    parsed = parse_todo_input("Buy bread ^tomorrow", today=today)
    assert parsed.text == "Buy bread"
    assert parsed.due_date == datetime.date(2026, 4, 30)


def test_parse_todo_input_extracts_multiword_date_before_tag():
    today = datetime.date(2026, 4, 29)
    parsed = parse_todo_input("Buy bread ^next week #shopping", today=today)
    assert parsed.text == "Buy bread"
    assert parsed.tags == {"shopping"}
    assert parsed.due_date == datetime.date(2026, 5, 4)  # next Monday


def test_parse_todo_input_unparseable_date_kept_as_text():
    today = datetime.date(2026, 4, 29)
    parsed = parse_todo_input("Buy ^next week bread", today=today)
    # Whole "^next week bread" fragment fails to parse → leave it in text.
    assert parsed.due_date is None
    assert "^next week bread" in parsed.text


def test_parse_todo_input_iso_date():
    today = datetime.date(2026, 4, 29)
    parsed = parse_todo_input("Pay rent ^2026-05-01", today=today)
    assert parsed.text == "Pay rent"
    assert parsed.due_date == datetime.date(2026, 5, 1)


def test_parse_todo_input_extracts_note():
    parsed = parse_todo_input("Check fridge ~look in the back")
    assert parsed.text == "Check fridge"
    assert parsed.note == "look in the back"


def test_parse_todo_input_note_with_tags():
    parsed = parse_todo_input("Check fridge #shopping ~behind the yogurt")
    assert parsed.text == "Check fridge"
    assert parsed.tags == {"shopping"}
    assert parsed.note == "behind the yogurt"


def test_parse_todo_input_no_note():
    parsed = parse_todo_input("Buy bread #food")
    assert parsed.note == ""


# ---------------------------------------------------------------------------
# Link extraction tests
# ---------------------------------------------------------------------------


def _link_pairs(parsed):
    """parse_todo_input returns ItemLink rows; compare them as (label, url) pairs."""
    return [(link.label, link.url) for link in parsed.links]


def test_parse_todo_input_extracts_single_link():
    parsed = parse_todo_input("task [My Link](https://a.com)")
    assert _link_pairs(parsed) == [("My Link", "https://a.com")]
    assert parsed.text == "task"


def test_parse_todo_input_extracts_multiple_links():
    parsed = parse_todo_input("task [A](https://a.com) [B](https://b.com)")
    assert _link_pairs(parsed) == [("A", "https://a.com"), ("B", "https://b.com")]
    assert [link.position for link in parsed.links] == [0, 1]
    assert parsed.text == "task"


def test_parse_todo_input_inline_note_link_not_extracted():
    parsed = parse_todo_input("task ~see [docs](https://d.com)")
    assert parsed.links == []
    assert parsed.note == "see [docs](https://d.com)"


def test_parse_todo_input_standalone_link_and_note_inline_link():
    parsed = parse_todo_input("task [L](https://l.com) ~note [i](https://i.com)")
    assert _link_pairs(parsed) == [("L", "https://l.com")]
    assert parsed.note == "note [i](https://i.com)"


def test_parse_todo_input_url_fragment_not_a_tag():
    parsed = parse_todo_input("task [X](https://x.com#anchor)")
    assert parsed.tags == set()
    assert _link_pairs(parsed) == [("X", "https://x.com#anchor")]


def test_parse_todo_input_link_without_a_label_is_named_after_its_url():
    parsed = parse_todo_input("task [](https://a.com/some/page?ref=x)")
    assert _link_pairs(parsed) == [("a.com/some/page", "https://a.com/some/page?ref=x")]
    assert parsed.text == "task"


def test_parse_todo_input_custom_scheme_link():
    parsed = parse_todo_input("task [Note](obsidian://open?vault=x)")
    assert _link_pairs(parsed) == [("Note", "obsidian://open?vault=x")]
    assert parsed.text == "task"


def test_parse_todo_input_bare_domain_gets_http():
    parsed = parse_todo_input("task [Site](example.org/path)")
    assert _link_pairs(parsed) == [("Site", "http://example.org/path")]
    assert parsed.text == "task"


def test_parse_todo_input_no_links():
    parsed = parse_todo_input("plain task #foo")
    assert parsed.links == []


# ---------------------------------------------------------------------------
# render_note_html tests
# ---------------------------------------------------------------------------


def test_render_note_html_plain_text():
    result = render_note_html("hello world")
    assert result == "hello world"


def test_render_note_html_keeps_line_breaks():
    result = render_note_html("eggs\nmilk\r\n[shop](https://example.com)")
    assert result.split("<br>")[:2] == ["eggs", "milk"]
    assert result.split("<br>")[2].startswith('<a href="https://example.com"')


def test_render_note_html_single_line_for_a_preview():
    assert render_note_html("eggs\nmilk", single_line=True) == "eggs milk"


def test_render_note_html_escapes_html():
    result = render_note_html("<script>alert(1)</script>")
    assert "<script>" not in result
    assert "&lt;script&gt;" in result


def test_render_note_html_renders_inline_link():
    result = render_note_html("see [docs](https://example.com) here")
    assert '<a href="https://example.com"' in result
    assert "docs" in result
    assert 'target="_blank"' in result


def test_render_note_html_blocks_javascript_url():
    result = render_note_html("[evil](javascript:alert(1))")
    assert "<a" not in result


def test_render_note_html_renders_custom_scheme():
    result = render_note_html("open [note](obsidian://open?vault=x)")
    assert '<a href="obsidian://open?vault=x"' in result
    assert "note" in result


def test_render_note_html_empty_label_uses_url():
    result = render_note_html("[](https://example.com)")
    assert 'href="https://example.com"' in result
    assert "https://example.com" in result


# ---------------------------------------------------------------------------
# parse_link tests
# ---------------------------------------------------------------------------


def test_parse_link_with_label():
    label, url = parse_link("[My Link](https://example.com)")
    assert label == "My Link"
    assert url == "https://example.com"


def test_parse_link_empty_label_falls_back_to_a_short_form_of_the_url():
    label, url = parse_link("[](https://www.example.com/docs/guide?v=2)")
    assert label == "example.com/docs/guide"
    assert url == "https://www.example.com/docs/guide?v=2"


def test_parse_link_invalid_returns_original():
    label, url = parse_link("not-a-link")
    assert label == "not-a-link"
    assert url == ""


def test_parse_link_custom_scheme():
    label, url = parse_link("[My Note](obsidian://open?vault=x)")
    assert label == "My Note"
    assert url == "obsidian://open?vault=x"


def test_parse_link_bare_domain_gets_http():
    label, url = parse_link("[Site](example.org/path)")
    assert label == "Site"
    assert url == "http://example.org/path"


def test_render_note_html_bare_domain_gets_http():
    result = render_note_html("see [site](example.org) here")
    assert '<a href="http://example.org"' in result


def test_build_tag_tree_single_level():
    t1 = _todo("A", {"shopping"})
    t2 = _todo("B", {"work"})
    flat = build_tag_tree([t1, t2])
    names = [g["name"] for g in flat]
    assert "shopping" in names
    assert "work" in names
    shopping = next(g for g in flat if g["name"] == "shopping")
    assert shopping["depth"] == 0
    assert t1 in shopping["items"]


def test_build_tag_tree_nested():
    t = _todo("X", {"food:dairy"})
    flat = build_tag_tree([t])
    assert flat[0]["name"] == "food"
    assert flat[0]["depth"] == 0
    assert flat[0]["items"] == []
    assert flat[1]["name"] == "dairy"
    assert flat[1]["depth"] == 1
    assert t in flat[1]["items"]


def test_build_tag_tree_unlimited_depth():
    t = _todo("X", {"a:b:c:d"})
    flat = build_tag_tree([t])
    assert [r["depth"] for r in flat] == [0, 1, 2, 3]
    assert t in flat[3]["items"]


def test_build_tag_tree_untagged_last():
    t_tagged = _todo("A", {"z"})
    t_untagged = _todo("B", set())
    flat = build_tag_tree([t_tagged, t_untagged])
    assert flat[-1]["name"] == "(untagged)"
    assert t_untagged in flat[-1]["items"]


def test_build_tag_tree_empty():
    assert build_tag_tree([]) == []


def test_build_tag_tree_total_count_includes_descendants():
    t1 = _todo("A", {"food:dairy"})
    t2 = _todo("B", {"food:meat"})
    flat = build_tag_tree([t1, t2])
    food = next(g for g in flat if g["name"] == "food")
    assert food["total_count"] == 2
    dairy = next(g for g in flat if g["name"] == "dairy")
    assert dairy["total_count"] == 1


def test_build_tag_tree_parent_tag():
    t = _todo("X", {"food:dairy"})
    flat = build_tag_tree([t])
    dairy = next(g for g in flat if g["name"] == "dairy")
    assert dairy["parent_tag"] == "food"
    food = next(g for g in flat if g["name"] == "food")
    assert food["parent_tag"] == ""


def test_build_tag_tree_untagged_has_stable_full_tag():
    t = _todo("X", set())
    flat = build_tag_tree([t])
    assert flat[-1]["full_tag"] == "(untagged)"
    assert flat[-1]["parent_tag"] == ""


def test_build_tag_tree_multiple_tags_per_todo():
    t = _todo("X", {"shopping", "urgent"})
    flat = build_tag_tree([t])
    items_with_todo = [g for g in flat if t in g["items"]]
    assert len(items_with_todo) == 2


def test_build_tag_tree_prefix_tag_not_duplicated():
    # todo with both #einkaufen and #einkaufen:obst should only appear under :obst
    t = _todo("X", {"einkaufen", "einkaufen:obst"})
    flat = build_tag_tree([t])
    items_with_todo = [g for g in flat if t in g["items"]]
    assert len(items_with_todo) == 1
    assert items_with_todo[0]["name"] == "obst"


def test_build_tag_tree_prefix_parent_node_is_empty():
    # parent "einkaufen" node has no items when only :obst tag is present
    t = _todo("X", {"einkaufen:obst"})
    flat = build_tag_tree([t])
    parent = next(g for g in flat if g["name"] == "einkaufen")
    assert parent["items"] == []
    child = next(g for g in flat if g["name"] == "obst")
    assert t in child["items"]


# ---------------------------------------------------------------------------
# Postpone interval math
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "current,interval,expected",
    [
        # Undated → snap to today, then bump
        (None, "1d", "2026-04-30"),
        (None, "1w", "2026-05-06"),
        (None, "1mo", "2026-05-29"),
        # Future-dated → bump from current
        (datetime.date(2026, 5, 5), "1d", "2026-05-06"),
        (datetime.date(2026, 5, 5), "2w", "2026-05-19"),
        # Overdue → snap to today first
        (datetime.date(2026, 4, 1), "1d", "2026-04-29"),
        (datetime.date(2026, 4, 1), "1w", "2026-05-05"),
        # Today → bump from today
        (datetime.date(2026, 4, 29), "3d", "2026-05-02"),
    ],
)
def test_bump_due_date(current, interval, expected):
    today = datetime.date(2026, 4, 29)
    assert _bump_due_date(current, today, interval) == datetime.date.fromisoformat(
        expected
    )


# ---------------------------------------------------------------------------
# View tests (with DB)
# ---------------------------------------------------------------------------


def test_add_todo_creates_record(app_request, dbsession, admin_user):
    app_request.method = "POST"
    app_request.POST["text"] = "Buy milk #shopping"
    add_todo(app_request)
    todo = dbsession.query(Todo).one()
    assert todo.text == "Buy milk"
    assert todo.tags == {"shopping"}
    assert todo.status == TodoStatus.todo
    assert todo.created_at is not None
    assert todo.created_at.tzinfo is not None
    assert todo.due_date is None


def test_add_todo_persists_due_date(app_request, dbsession, admin_user):
    app_request.method = "POST"
    app_request.POST["text"] = "Pay rent ^2030-05-01"
    add_todo(app_request)
    todo = dbsession.query(Todo).one()
    assert todo.text == "Pay rent"
    assert todo.due_date == datetime.date(2030, 5, 1)


def test_add_todo_empty_text_redirects(app_request, dbsession, admin_user):
    app_request.method = "POST"
    app_request.POST["text"] = "  "
    response = add_todo(app_request)
    assert response.status_int == 303
    assert dbsession.query(Todo).count() == 0


def test_add_todo_only_tags_returns_error(app_request, dbsession, admin_user):
    app_request.method = "POST"
    app_request.POST["text"] = "#foo #bar"
    response = add_todo(app_request)
    assert response.status_int == 422
    assert response.headers["HX-Reswap"] == "none"
    trigger = json.loads(response.headers["HX-Trigger"])
    assert "showAddTodoError" in trigger
    assert trigger["showAddTodoError"]["input"] == "#foo #bar"
    assert dbsession.query(Todo).count() == 0


def test_todos_done_sets_status_and_timestamp(app_request, dbsession, admin_user):
    todo = _todo()
    dbsession.add(todo)
    dbsession.flush()
    app_request.method = "POST"
    app_request.POST["todo_ids"] = str(todo.id)
    todos_done(app_request)
    dbsession.flush()
    dbsession.refresh(todo)
    assert todo.status == TodoStatus.done
    assert todo.done_at is not None
    assert todo.done_at.tzinfo is not None


def test_todos_done_response_has_hx_trigger(app_request, dbsession, admin_user):
    todo = _todo()
    dbsession.add(todo)
    dbsession.flush()
    app_request.method = "POST"
    app_request.POST["todo_ids"] = str(todo.id)
    todos_done(app_request)
    trigger = json.loads(app_request.response.headers["HX-Trigger"])
    assert "showUndoToast" in trigger
    assert trigger["showUndoToast"]["action"] == "completed"
    assert trigger["showUndoToast"]["label"] == "Test"
    # The snapshot travels as a JSON string and describes the pre-change state.
    entries = json.loads(trigger["showUndoToast"]["entries"])
    assert entries == [
        {"id": todo.id, "status": "todo", "due_date": None, "on_hold": False}
    ]


def test_todos_hold_records_a_hold_for_the_user(app_request, dbsession, admin_user):
    todo = _todo()
    dbsession.add(todo)
    dbsession.flush()
    app_request.method = "POST"
    app_request.POST["todo_ids"] = str(todo.id)
    todos_hold(app_request)
    dbsession.flush()
    dbsession.refresh(todo)
    assert todo.status == TodoStatus.todo
    assert _holds(dbsession, todo) == {admin_user.id}


def test_hold_is_per_user(app_request, dbsession, admin_user):
    from menage2.views.todo import list_todo_groups

    todo = _todo("Shared", owner_id=admin_user.id)
    dbsession.add(todo)
    dbsession.flush()
    _hold(dbsession, todo, admin_user.id + 1000)  # somebody else's hold
    info = list_todo_groups(app_request)
    assert [i.text for g in info["groups"] for i in g["items"]] == ["Shared"]


def test_hold_lapses_after_an_hour(app_request, dbsession, admin_user):
    from menage2.views.todo import list_todo_groups

    fresh = _todo("Fresh", owner_id=admin_user.id)
    stale = _todo("Stale", owner_id=admin_user.id)
    dbsession.add_all([fresh, stale])
    dbsession.flush()
    _hold(dbsession, fresh, admin_user.id)
    _hold(
        dbsession,
        stale,
        admin_user.id,
        _now() - HOLD_DURATION - datetime.timedelta(minutes=1),
    )
    info = list_todo_groups(app_request)
    assert [i.text for g in info["groups"] for i in g["items"]] == ["Stale"]


def test_todos_postpone_sets_due_date_one_day_default(dbsession, admin_user):
    todo = _todo()
    dbsession.add(todo)
    dbsession.flush()
    _batch_postpone(dbsession, [todo.id], "1d", _today())
    dbsession.refresh(todo)
    assert todo.due_date == _today() + datetime.timedelta(days=1)
    assert todo.status == TodoStatus.todo  # status untouched


def test_todos_postpone_with_interval(dbsession, admin_user):
    todo = _todo()
    dbsession.add(todo)
    dbsession.flush()
    _batch_postpone(dbsession, [todo.id], "1w", _today())
    dbsession.refresh(todo)
    assert todo.due_date == _today() + datetime.timedelta(days=7)


def test_todos_postpone_overdue_snaps_to_today_first(dbsession, admin_user):
    todo = _todo(due_date=_today() - datetime.timedelta(days=5))
    dbsession.add(todo)
    dbsession.flush()
    _batch_postpone(dbsession, [todo.id], "1d", _today())
    dbsession.refresh(todo)
    # Overdue items snap to today, then +1 day.
    assert todo.due_date == _today()


def test_todos_done_marks_multiple(app_request, dbsession, admin_user):
    todos = [_todo(f"T{i}") for i in range(3)]
    for t in todos:
        dbsession.add(t)
    dbsession.flush()
    app_request.method = "POST"
    app_request.POST["todo_ids"] = ",".join(str(t.id) for t in todos)
    todos_done(app_request)
    dbsession.flush()
    for t in todos:
        dbsession.refresh(t)
        assert t.status == TodoStatus.done


def test_todos_activate_all_on_hold(app_request, dbsession, admin_user):
    todos = [_todo(f"H{i}", owner_id=admin_user.id) for i in range(2)]
    for t in todos:
        dbsession.add(t)
    dbsession.flush()
    for t in todos:
        _hold(dbsession, t, admin_user.id)
    todos_activate_all_on_hold(app_request)
    dbsession.flush()
    for t in todos:
        assert _holds(dbsession, t) == set()


def test_todo_undo_reverts_done_to_todo(app_request, dbsession, admin_user):
    todo = _todo(status=TodoStatus.done, done_at=_now(), owner_id=admin_user.id)
    dbsession.add(todo)
    dbsession.flush()
    _json_post(app_request, {"entries": [{"id": todo.id, "status": "todo"}]})
    todo_undo(app_request)
    dbsession.flush()
    dbsession.refresh(todo)
    assert todo.status == TodoStatus.todo
    assert todo.done_at is None


def test_todo_undo_reverts_on_hold_to_todo(app_request, dbsession, admin_user):
    todo = _todo(owner_id=admin_user.id)
    dbsession.add(todo)
    dbsession.flush()
    _hold(dbsession, todo, admin_user.id)
    _json_post(app_request, {"entries": [{"id": todo.id, "status": "todo"}]})
    todo_undo(app_request)
    dbsession.flush()
    dbsession.refresh(todo)
    assert todo.status == TodoStatus.todo
    assert _holds(dbsession, todo) == set()


def test_todo_undo_returns_list_html_with_confirm_trigger(
    app_request, dbsession, admin_user
):
    todo = _todo(
        "Undo me", status=TodoStatus.done, done_at=_now(), owner_id=admin_user.id
    )
    dbsession.add(todo)
    dbsession.flush()
    _json_post(app_request, {"entries": [{"id": todo.id, "status": "todo"}]})
    todo_undo(app_request)
    assert app_request.response.content_type == "text/html"
    trigger = json.loads(app_request.response.headers["HX-Trigger"])
    assert "showUndoConfirm" in trigger
    assert trigger["showUndoConfirm"]["label"] == "Undo me"


def test_list_todos_only_shows_active(app_request, dbsession, admin_user):
    t_active = _todo("Active")
    t_done = _todo("Done", status=TodoStatus.done, done_at=_now())
    t_held = _todo("Held", owner_id=admin_user.id)
    dbsession.add_all([t_active, t_done, t_held])
    dbsession.flush()
    _hold(dbsession, t_held, admin_user.id)
    from menage2.views.todo import list_todo_groups

    info = list_todo_groups(app_request)
    all_items = [item for g in info["groups"] for item in g["items"]]
    assert len(all_items) == 1
    assert all_items[0].text == "Active"


def test_list_todos_hides_future_dated(app_request, dbsession, admin_user):
    today = _today()
    visible = _todo("Visible", due_date=today)
    overdue = _todo("Overdue", due_date=today - datetime.timedelta(days=2))
    future = _todo("Future", due_date=today + datetime.timedelta(days=3))
    undated = _todo("Undated")
    dbsession.add_all([visible, overdue, future, undated])
    dbsession.flush()
    from menage2.views.todo import list_todo_groups

    info = list_todo_groups(app_request)
    all_items = [item for g in info["groups"] for item in g["items"]]
    texts = {t.text for t in all_items}
    assert texts == {"Visible", "Overdue", "Undated"}


def test_list_todos_counts(app_request, dbsession, admin_user):
    today = _today()
    held = [_todo("H1", owner_id=admin_user.id), _todo("H2", owner_id=admin_user.id)]
    dbsession.add_all(held)
    dbsession.add(_todo("S1", due_date=today + datetime.timedelta(days=2)))
    dbsession.flush()
    for t in held:
        _hold(dbsession, t, admin_user.id)
    info = list_todos(app_request)
    assert "status" in info
    assert "filter_mode" in info
    assert "form_html" in info


def test_list_todos_sorted_due_first_then_undated(app_request, dbsession, admin_user):
    today = _today()
    a_undated = _todo("A_undated", tags={"x"})
    b_due_today = _todo("B_today", tags={"x"}, due_date=today)
    c_overdue = _todo(
        "C_overdue", tags={"x"}, due_date=today - datetime.timedelta(days=3)
    )
    dbsession.add_all([a_undated, b_due_today, c_overdue])
    dbsession.flush()
    from menage2.views.todo import list_todo_groups

    info = list_todo_groups(app_request)
    items = info["groups"][0]["items"]
    # Most overdue first, then today, then undated.
    assert [t.text for t in items] == ["C_overdue", "B_today", "A_undated"]


# ---------------------------------------------------------------------------
# Integration tests (WebTest)
# ---------------------------------------------------------------------------


def test_get_todos_page(authenticated_testapp):
    res = authenticated_testapp.get("/todos", status=200)
    assert b'id="todo-form"' in res.body
    assert b'id="input-add-todo-text"' in res.body


def test_add_todo_workflow(authenticated_testapp, dbsession):
    authenticated_testapp.post("/todos/add", {"text": "Walk dog #chores"}, status=303)
    res = authenticated_testapp.get(
        "/todos/groups?status=active&filter=personal", status=200
    )
    assert b"Walk dog" in res.body
    assert b"chores" in res.body


def test_done_view_shows_completed(authenticated_testapp, dbsession, admin_user):
    todo = _todo(
        "Completed", status=TodoStatus.done, done_at=_now(), owner_id=admin_user.id
    )
    dbsession.add(todo)
    dbsession.flush()
    res = authenticated_testapp.get(
        "/todos/groups?status=done&filter=personal", status=200
    )
    assert b"Completed" in res.body


def test_scheduled_view_lists_future_items(
    authenticated_testapp, dbsession, admin_user
):
    todo = _todo(
        "Pay rent",
        due_date=_today() + datetime.timedelta(days=5),
        owner_id=admin_user.id,
    )
    dbsession.add(todo)
    dbsession.flush()
    res = authenticated_testapp.get(
        "/todos/groups?status=scheduled&filter=personal", status=200
    )
    assert b"Pay rent" in res.body


def test_activate_on_hold_restores(authenticated_testapp, dbsession, admin_user):
    todo = _todo("HeldItem", owner_id=admin_user.id)
    dbsession.add(todo)
    dbsession.flush()
    _hold(dbsession, todo, admin_user.id)
    authenticated_testapp.post("/todos/activate-on-hold", status=303)
    dbsession.flush()
    assert _holds(dbsession, todo) == set()


def test_batch_done_endpoint(authenticated_testapp, dbsession):
    todos = [_todo(f"Batch{i}") for i in range(2)]
    for t in todos:
        dbsession.add(t)
    dbsession.flush()
    authenticated_testapp.post(
        "/todos/done-items",
        [("todo_ids", str(t.id)) for t in todos],
        status=200,
    )
    for t in todos:
        dbsession.refresh(t)
        assert t.status == TodoStatus.done


def test_postpone_endpoint_bumps_due_date(authenticated_testapp, dbsession):
    todo = _todo("Bump me")
    dbsession.add(todo)
    dbsession.flush()
    authenticated_testapp.post(
        "/todos/postpone-items",
        [("todo_ids", str(todo.id)), ("interval", "2w")],
        status=200,
    )
    dbsession.refresh(todo)
    assert todo.due_date == _today() + datetime.timedelta(days=14)


# ---------------------------------------------------------------------------
# todo_batch_action — postpone (relative) and edit (absolute + field updates)
# ---------------------------------------------------------------------------


def _batch_request(app_request, body: dict):
    """Configure app_request for a JSON POST to todo_batch_action."""
    return _json_post(app_request, body)


def test_batch_postpone_single_item_relative(dbsession, admin_user):
    todo = _todo("Bump me", due_date=_today())
    dbsession.add(todo)
    dbsession.flush()
    _batch_postpone(dbsession, [todo.id], "1w", _today())
    dbsession.refresh(todo)
    assert todo.due_date == _today() + datetime.timedelta(days=7)


def test_batch_postpone_multiple_items_each_bumped_individually(dbsession, admin_user):
    today = _today()
    t1 = _todo("A", due_date=today)
    t2 = _todo("B", due_date=today + datetime.timedelta(days=3))
    dbsession.add_all([t1, t2])
    dbsession.flush()
    _batch_postpone(dbsession, [t1.id, t2.id], "2d", today)
    dbsession.refresh(t1)
    dbsession.refresh(t2)
    assert t1.due_date == today + datetime.timedelta(days=2)
    assert t2.due_date == today + datetime.timedelta(days=5)


def test_batch_edit_sets_absolute_due_date_single(app_request, dbsession, admin_user):
    todo = _todo("Task")
    dbsession.add(todo)
    dbsession.flush()
    target = _today() + datetime.timedelta(days=10)
    _batch_request(
        app_request,
        {
            "action": "edit",
            "todo_ids": [todo.id],
            "todo": {"due_date": target.isoformat()},
        },
    )
    todo_batch_action(app_request)
    dbsession.flush()
    dbsession.refresh(todo)
    assert todo.due_date == target


def test_batch_edit_sets_absolute_due_date_multiple(app_request, dbsession, admin_user):
    t1 = _todo("X")
    t2 = _todo("Y")
    dbsession.add_all([t1, t2])
    dbsession.flush()
    target = _today() + datetime.timedelta(days=5)
    _batch_request(
        app_request,
        {
            "action": "edit",
            "todo_ids": [t1.id, t2.id],
            "todo": {"due_date": target.isoformat()},
        },
    )
    todo_batch_action(app_request)
    dbsession.flush()
    dbsession.refresh(t1)
    dbsession.refresh(t2)
    assert t1.due_date == target
    assert t2.due_date == target


def test_batch_edit_sets_tags(app_request, dbsession, admin_user):
    t1 = _todo("A", tags={"old"})
    t2 = _todo("B", tags={"old"})
    dbsession.add_all([t1, t2])
    dbsession.flush()
    _batch_request(
        app_request,
        {
            "action": "edit",
            "todo_ids": [t1.id, t2.id],
            "todo": {"tags": ["grocery", "errand"]},
        },
    )
    todo_batch_action(app_request)
    dbsession.flush()
    dbsession.refresh(t1)
    dbsession.refresh(t2)
    assert t1.tags == {"grocery", "errand"}
    assert t2.tags == {"grocery", "errand"}


def test_batch_edit_sets_assignees(app_request, dbsession, admin_user, cast):
    t1 = _todo("A")
    t2 = _todo("B")
    dbsession.add_all([t1, t2])
    dbsession.flush()
    _batch_request(
        app_request,
        {
            "action": "edit",
            "todo_ids": [t1.id, t2.id],
            "todo": {"assignees": ["alice"]},
        },
    )
    todo_batch_action(app_request)
    dbsession.flush()
    dbsession.refresh(t1)
    dbsession.refresh(t2)
    assert t1.assignees == {"alice"}
    assert t2.assignees == {"alice"}


def test_batch_postpone_missing_interval_returns_400(
    app_request, dbsession, admin_user
):
    todo = _todo("T")
    dbsession.add(todo)
    dbsession.flush()
    _batch_request(app_request, {"action": "postpone", "todo_ids": [todo.id]})
    todo_batch_action(app_request)
    assert app_request.response.status_int == 400


def test_batch_action_accepts_repeated_action(app_request, dbsession, admin_user):
    """iOS 15 Safari posts the submitter's value twice; that must still work."""
    todo = _todo("Bump me", due_date=_today())
    dbsession.add(todo)
    dbsession.flush()
    _batch_request(
        app_request,
        {
            "todo_ids": [str(todo.id)],
            "interval": "1d",
            "action": ["postpone", "postpone"],
        },
    )
    todo_batch_action(app_request)
    dbsession.flush()
    dbsession.refresh(todo)
    # Compared as text: `due_date` is an untyped Column, so `==` reads as SQL.
    assert str(todo.due_date) == (_today() + datetime.timedelta(days=1)).isoformat()
    assert app_request.response.status_int == 200


def test_batch_action_rejects_conflicting_actions(app_request, dbsession, admin_user):
    todo = _todo("T")
    dbsession.add(todo)
    dbsession.flush()
    _batch_request(
        app_request,
        {"todo_ids": [todo.id], "action": ["done", "hold"]},
    )
    todo_batch_action(app_request)
    assert app_request.response.status_int == 422


def test_batch_edit_missing_todo_returns_400(app_request, dbsession, admin_user):
    todo = _todo("T")
    dbsession.add(todo)
    dbsession.flush()
    _batch_request(app_request, {"action": "edit", "todo_ids": [todo.id]})
    todo_batch_action(app_request)
    assert app_request.response.status_int == 400


def test_add_todo_saves_note(app_request, dbsession, admin_user):
    app_request.method = "POST"
    app_request.POST["text"] = "Buy milk ~get organic"
    add_todo(app_request)
    todo = dbsession.query(Todo).one()
    assert todo.text == "Buy milk"
    assert todo.note == "get organic"


# ---------------------------------------------------------------------------
# Recurrence — parse_todo_input + add/edit/done flows
# ---------------------------------------------------------------------------


def test_parse_todo_input_extracts_recurrence():
    parsed = parse_todo_input("Water plants *every week #garden")
    assert parsed.text == "Water plants"
    assert parsed.tags == {"garden"}
    assert parsed.recurrence == RecurrenceSpec(
        kind="every", interval_value=1, interval_unit="week"
    )


def test_parse_todo_input_extracts_after_recurrence():
    parsed = parse_todo_input("Vacuum *after 10 days")
    assert parsed.text == "Vacuum"
    assert parsed.recurrence == RecurrenceSpec(
        kind="after", interval_value=10, interval_unit="day"
    )


def test_parse_todo_input_extracts_weekday_recurrence():
    parsed = parse_todo_input("Yoga *every wednesday #fitness")
    assert parsed.text == "Yoga"
    assert parsed.recurrence == RecurrenceSpec(
        kind="every", interval_value=1, interval_unit="week", weekdays=[2]
    )


def test_parse_todo_input_unparseable_recurrence_kept_as_text():
    parsed = parse_todo_input("nope *blah blah")
    assert parsed.recurrence is None
    assert "*blah blah" in parsed.text


def test_add_todo_creates_recurrence_rule(app_request, dbsession, admin_user):
    app_request.method = "POST"
    app_request.POST["text"] = "Water plants *every week"
    add_todo(app_request)
    todo = dbsession.query(Todo).one()
    assert todo.text == "Water plants"
    assert todo.recurrence_id is not None
    rule = dbsession.get(RecurrenceRule, todo.recurrence_id)
    assert rule.kind == RecurrenceKind.every
    assert rule.interval_unit == RecurrenceUnit.week
    assert rule.interval_value == 1


def test_add_todo_repeats_on_several_weekdays(app_request, dbsession, admin_user):
    app_request.method = "POST"
    app_request.POST["text"] = "Gym *every mon, wed, fri"
    add_todo(app_request)
    todo = dbsession.query(Todo).one()
    assert todo.text == "Gym"
    assert todo.recurrence.weekdays == [0, 2, 4]
    assert todo.recurrence.label == "every Monday, Wednesday, Friday"


def test_add_todo_repeats_on_a_day_of_the_year(app_request, dbsession, admin_user):
    app_request.method = "POST"
    app_request.POST["text"] = "Carve pumpkin *every october 31st"
    add_todo(app_request)
    todo = dbsession.query(Todo).one()
    assert todo.text == "Carve pumpkin"
    assert (todo.recurrence.month, todo.recurrence.month_day) == (10, 31)
    assert todo.recurrence.interval_unit == RecurrenceUnit.year
    assert todo.recurrence.label == "every October 31st"


def test_todos_done_spawns_after_instance(app_request, dbsession, admin_user):
    rule = RecurrenceRule(
        kind=RecurrenceKind.after,
        interval_value=1,
        interval_unit=RecurrenceUnit.week,
    )
    dbsession.add(rule)
    dbsession.flush()
    todo = _todo("Vacuum", recurrence_id=rule.id)
    dbsession.add(todo)
    dbsession.flush()
    app_request.method = "POST"
    app_request.POST["todo_ids"] = str(todo.id)
    todos_done(app_request)
    dbsession.flush()
    dbsession.refresh(todo)
    assert todo.recurred_into_id is not None
    children = [dbsession.get(Todo, todo.recurred_into_id)]
    assert children[0].text == "Vacuum"
    assert children[0].recurrence_id == rule.id
    assert children[0].due_date == _today() + datetime.timedelta(days=7)


def test_todos_done_spawns_every_instance(app_request, dbsession, admin_user):
    """Completing the only active in an every-chain must spawn the next."""
    rule = RecurrenceRule(
        kind=RecurrenceKind.every,
        interval_value=1,
        interval_unit=RecurrenceUnit.week,
        weekdays=[_today().weekday()],
    )
    dbsession.add(rule)
    dbsession.flush()
    todo = _todo("Weekly", recurrence_id=rule.id, due_date=_today())
    dbsession.add(todo)
    dbsession.flush()
    app_request.method = "POST"
    app_request.POST["todo_ids"] = str(todo.id)
    todos_done(app_request)
    dbsession.flush()
    pending = (
        dbsession.query(Todo)
        .filter(
            Todo.recurrence_id == rule.id,
            Todo.status == TodoStatus.todo,
        )
        .all()
    )
    assert len(pending) == 1
    assert pending[0].due_date == _today() + datetime.timedelta(days=7)
    dbsession.refresh(todo)
    assert todo.recurred_into_id == pending[0].id


def test_recurrence_clone_preserves_assignees(app_request, dbsession, admin_user, cast):
    """Spawning a recurrence preserves assignees."""
    rule = RecurrenceRule(
        kind=RecurrenceKind.after,
        interval_value=1,
        interval_unit=RecurrenceUnit.week,
    )
    dbsession.add(rule)
    dbsession.flush()
    parent = _todo("Task", recurrence_id=rule.id, assignees={"alice", "bob"})
    dbsession.add(parent)
    dbsession.flush()

    child = spawn_after(parent, _today(), _now(), dbsession)
    dbsession.flush()

    assert child is not None
    assert child.assignees == {"alice", "bob"}


def test_recurrence_clone_preserves_links(app_request, dbsession, admin_user):
    """Spawning a recurrence preserves ItemLink rows."""
    rule = RecurrenceRule(
        kind=RecurrenceKind.after,
        interval_value=1,
        interval_unit=RecurrenceUnit.week,
    )
    dbsession.add(rule)
    dbsession.flush()
    parent = _todo("Task", recurrence_id=rule.id)
    dbsession.add(parent)
    dbsession.flush()

    # Add a link to the parent
    link = ItemLink(
        item_id=parent.id,
        label="Docs",
        url="https://example.com/docs",
        position=0,
    )
    dbsession.add(link)
    dbsession.flush()

    child = spawn_after(parent, _today(), _now(), dbsession)
    dbsession.flush()

    assert child is not None
    assert len(child.links) == 1
    assert child.links[0].label == "Docs"
    assert child.links[0].url == "https://example.com/docs"


def test_recurrence_history_returns_chain(authenticated_testapp, dbsession):
    rule = RecurrenceRule(
        kind=RecurrenceKind.every,
        interval_value=1,
        interval_unit=RecurrenceUnit.week,
    )
    dbsession.add(rule)
    dbsession.flush()
    a = _todo("A", recurrence_id=rule.id, status=TodoStatus.done, done_at=_now())
    dbsession.add(a)
    dbsession.flush()
    b = _todo("B", recurrence_id=rule.id)
    dbsession.add(b)
    dbsession.flush()
    a.recurred_into_id = b.id
    dbsession.flush()
    res = authenticated_testapp.get(f"/todos/{b.id}/history", status=200)
    assert b"A" in res.body
    assert b"B" in res.body
    assert b"every Monday" not in res.body  # rule label is "every a week" here
    assert b"Repetition history" in res.body


def test_stop_repeating_takes_the_rule_off_the_whole_chain(
    app_request, dbsession, admin_user
):
    """One item left carrying the rule is enough for it to carry on."""
    from menage2.views.todo import todo_stop_repeating

    rule = RecurrenceRule(
        kind=RecurrenceKind.every,
        interval_value=1,
        interval_unit=RecurrenceUnit.week,
    )
    dbsession.add(rule)
    dbsession.flush()
    first = _todo("Bins", recurrence_id=rule.id, status=TodoStatus.done, done_at=_now())
    dbsession.add(first)
    dbsession.flush()
    second = _todo("Bins", recurrence_id=rule.id)
    dbsession.add(second)
    dbsession.flush()
    first.recurred_into_id = second.id
    dbsession.flush()

    app_request.matchdict = {"id": str(second.id)}
    todo_stop_repeating(app_request)
    dbsession.flush()

    assert first.recurrence_id is None
    assert second.recurrence_id is None
    # What it produced is still there, and still in order.
    assert first.recurred_into_id == second.id
    assert first.status == TodoStatus.done


def test_a_stopped_repetition_spawns_nothing_more(app_request, dbsession, admin_user):
    """The point of stopping, checked through the two things that spawn."""
    from menage2.recurrence import run_sweep
    from menage2.views.todo import todo_stop_repeating

    rule = RecurrenceRule(
        kind=RecurrenceKind.every,
        interval_value=1,
        interval_unit=RecurrenceUnit.week,
    )
    dbsession.add(rule)
    dbsession.flush()
    todo = _todo(
        "Bins",
        recurrence_id=rule.id,
        due_date=_today() - datetime.timedelta(days=14),
    )
    dbsession.add(todo)
    dbsession.flush()

    app_request.matchdict = {"id": str(todo.id)}
    todo_stop_repeating(app_request)
    dbsession.flush()
    before = dbsession.query(Todo).count()

    # The catch-up finds nothing to anchor on ...
    assert run_sweep(dbsession, _today(), _now()) == 0
    # ... and neither does completing what is left.
    app_request.method = "POST"
    app_request.POST["todo_ids"] = str(todo.id)
    todos_done(app_request)
    dbsession.flush()
    assert dbsession.query(Todo).count() == before


def test_listing_todos_does_not_spawn_anything(app_request, dbsession, admin_user):
    """Looking at the list is not a reason to write to the database.

    Sweeping from whichever request arrived first meant several of them
    sweeping at once, which is how the chains came to branch. The sweep is a
    command on a schedule now; opening the list only reads.
    """
    rule = RecurrenceRule(
        kind=RecurrenceKind.every,
        interval_value=1,
        interval_unit=RecurrenceUnit.week,
    )
    dbsession.add(rule)
    dbsession.flush()
    today = _today()
    # Overdue anchor: this is precisely the case a sweep would act on.
    anchor = _todo(
        "Sweep", recurrence_id=rule.id, due_date=today - datetime.timedelta(days=14)
    )
    dbsession.add(anchor)
    dbsession.flush()
    before = dbsession.query(Todo).count()

    list_todos(app_request)
    dbsession.flush()

    assert dbsession.query(Todo).count() == before
    assert anchor.recurred_into_id is None


def test_the_sweep_is_what_catches_that_up(app_request, dbsession, admin_user):
    """The other half of the bargain: nothing is lost, it just waits."""
    from menage2.recurrence import run_sweep

    rule = RecurrenceRule(
        kind=RecurrenceKind.every,
        interval_value=1,
        interval_unit=RecurrenceUnit.week,
    )
    dbsession.add(rule)
    dbsession.flush()
    today = _today()
    anchor = _todo(
        "Sweep", recurrence_id=rule.id, due_date=today - datetime.timedelta(days=14)
    )
    dbsession.add(anchor)
    dbsession.flush()

    run_sweep(dbsession, today, _now())
    dbsession.flush()

    actives = (
        dbsession.query(Todo)
        .filter(Todo.recurrence_id == rule.id, Todo.due_date >= today)
        .all()
    )
    assert len(actives) == 1


# ---------------------------------------------------------------------------
# todo_update (JSON PATCH endpoint used by the details panel pickers)
# ---------------------------------------------------------------------------


def _json_request(app_request, todo_id, body: dict):
    """Configure app_request for a JSON POST to todo_update."""
    app_request.matchdict = {"id": str(todo_id)}
    return _json_post(app_request, body)


def test_todo_update_sets_note(app_request, dbsession, admin_user):
    todo = _todo("Buy milk")
    dbsession.add(todo)
    dbsession.flush()
    _json_request(app_request, todo.id, {"note": "get organic"})
    todo_update(app_request)
    dbsession.flush()
    dbsession.refresh(todo)
    assert todo.note == "get organic"


def test_todo_update_clears_note(app_request, dbsession, admin_user):
    todo = _todo("Buy milk", note="old note")
    dbsession.add(todo)
    dbsession.flush()
    _json_request(app_request, todo.id, {"note": ""})
    todo_update(app_request)
    dbsession.flush()
    dbsession.refresh(todo)
    assert todo.note == ""


def test_todo_update_sets_assignees(app_request, dbsession, admin_user, cast):
    todo = _todo("Fix bug")
    dbsession.add(todo)
    dbsession.flush()
    _json_request(app_request, todo.id, {"assignees": ["alice", "bob"]})
    todo_update(app_request)
    dbsession.flush()
    dbsession.refresh(todo)
    assert todo.assignees == {"alice", "bob"}


def test_todo_update_clears_assignees(app_request, dbsession, admin_user, cast):
    todo = _todo("Deploy", assignees={"carol"})
    dbsession.add(todo)
    dbsession.flush()
    _json_request(app_request, todo.id, {"assignees": []})
    todo_update(app_request)
    dbsession.flush()
    dbsession.refresh(todo)
    assert todo.assignees == set()


def test_todo_update_sets_links(app_request, dbsession, admin_user):
    from menage2.models.item import ItemLink

    todo = _todo("Read docs")
    dbsession.add(todo)
    dbsession.flush()
    _json_request(
        app_request,
        todo.id,
        {"links": [{"url": "https://example.com", "label": "Example"}]},
    )
    todo_update(app_request)
    dbsession.flush()
    links = (
        dbsession.execute(
            __import__("sqlalchemy").select(ItemLink).where(ItemLink.item_id == todo.id)
        )
        .scalars()
        .all()
    )
    assert len(links) == 1
    assert links[0].url == "https://example.com"
    assert links[0].label == "Example"


def test_todo_update_replaces_links(app_request, dbsession, admin_user):
    from menage2.models.item import ItemLink

    todo = _todo("Check ticket")
    dbsession.add(todo)
    dbsession.flush()
    dbsession.add(
        ItemLink(
            item_id=todo.id, url="https://old.example.com", label="Old", position=0
        )
    )
    dbsession.flush()

    _json_request(
        app_request,
        todo.id,
        {"links": [{"url": "https://new.example.com", "label": "New"}]},
    )
    todo_update(app_request)
    dbsession.flush()

    from sqlalchemy import select as sa_select

    links = (
        dbsession.execute(sa_select(ItemLink).where(ItemLink.item_id == todo.id))
        .scalars()
        .all()
    )
    assert len(links) == 1
    assert links[0].url == "https://new.example.com"
    assert links[0].label == "New"


def test_todo_update_keeps_the_label_it_was_given(app_request, dbsession, admin_user):
    """Whatever the link editor posts is what gets stored.

    The panel shortens a URL as it is typed, by asking `link_picker_label`, so
    by the time it posts the label is already the one on screen. Setting one
    by hand through the link's own editor has to survive too — including
    setting it back to the URL.
    """
    from menage2.models.item import ItemLink

    todo = _todo("Read up")
    dbsession.add(todo)
    dbsession.flush()

    url = "https://www.example.com/blog/2024/a-long-enough-title?utm=x"
    _json_request(app_request, todo.id, {"links": [{"url": url, "label": url}]})
    todo_update(app_request)
    dbsession.flush()

    from sqlalchemy import select as sa_select

    links = (
        dbsession.execute(sa_select(ItemLink).where(ItemLink.item_id == todo.id))
        .scalars()
        .all()
    )
    assert links[0].url == url
    assert links[0].label == url


def test_link_label_endpoint_names_a_url(app_request):
    """What the panel's link field asks for as you type."""
    from menage2.views.todo import link_picker_label

    app_request.GET["url"] = "https://www.example.com/blog/2024/a-title?utm=x"
    response = link_picker_label(app_request)
    assert response.text == "example.com/blog/2024/a-title"
    assert response.content_type == "text/plain"


def test_link_label_endpoint_copes_with_nothing_to_name(app_request):
    from menage2.views.todo import link_picker_label

    assert link_picker_label(app_request).text == ""


def test_todo_update_clears_links(app_request, dbsession, admin_user):
    from menage2.models.item import ItemLink

    todo = _todo("Review PR")
    dbsession.add(todo)
    dbsession.flush()
    dbsession.add(
        ItemLink(item_id=todo.id, url="https://github.com/pr/1", label="PR", position=0)
    )
    dbsession.flush()

    _json_request(app_request, todo.id, {"links": []})
    todo_update(app_request)
    dbsession.flush()

    from sqlalchemy import select as sa_select

    links = (
        dbsession.execute(sa_select(ItemLink).where(ItemLink.item_id == todo.id))
        .scalars()
        .all()
    )
    assert links == []


def test_todo_update_partial_only_note_not_text(app_request, dbsession, admin_user):
    todo = _todo("Original text")
    dbsession.add(todo)
    dbsession.flush()
    _json_request(app_request, todo.id, {"note": "added later"})
    todo_update(app_request)
    dbsession.flush()
    dbsession.refresh(todo)
    assert todo.text == "Original text"
    assert todo.note == "added later"


def test_todo_update_unknown_id_returns_404(app_request):
    _json_request(app_request, 99999, {"note": "test"})
    response = todo_update(app_request)
    assert response.status_int == 404


def test_todo_update_invalid_body_returns_400(app_request, dbsession, admin_user):
    todo = _todo("Test")
    dbsession.add(todo)
    dbsession.flush()
    app_request.matchdict = {"id": str(todo.id)}
    app_request.method = "POST"
    app_request.content_type = "application/json"
    app_request.body = b"not json"
    response = todo_update(app_request)
    assert response.status_int == 400


def test_todo_update_htmx_redirects_to_details_panel(
    app_request, dbsession, admin_user
):
    todo = _todo("Buy bread")
    dbsession.add(todo)
    dbsession.flush()
    _json_request(app_request, todo.id, {"note": "sourdough"})
    app_request.headers["HX-Request"] = "true"
    response = todo_update(app_request)
    assert response.status_int == 303
    location = response.location
    assert location is not None
    assert "/todos/details-panel" in location
    assert f"todo_ids%5B%5D={todo.id}" in location


def test_todo_update_redirect_shows_updated_todo(authenticated_testapp, dbsession):
    """Following the redirect after a save shows the todo again, not the empty panel."""
    todo = _todo("Buy bread")
    dbsession.add(todo)
    dbsession.flush()
    res = authenticated_testapp.put_json(
        f"/todos/{todo.id}", {"note": "sourdough"}, status=303
    )
    res = res.follow()
    assert "todo-updated" in res.headers["HX-Trigger"]
    assert 'id="todo-edit-form"' in res.text
    assert "sourdough" in res.text


def test_todo_update_redirect_closes_mobile_sheet(authenticated_testapp, dbsession):
    """On a phone the redirect after a save renders the empty panel, closing the sheet."""
    todo = _todo("Buy bread")
    dbsession.add(todo)
    dbsession.flush()
    headers = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)"}
    res = authenticated_testapp.put_json(
        f"/todos/{todo.id}", {"note": "sourdough"}, headers=headers, status=303
    )
    res = res.follow(headers=headers)
    assert "todo-updated" in res.headers["HX-Trigger"]
    assert "mobile-edit-form" not in res.text
    assert "#mobile-edit-close.click()" in res.text


# Format tests
# ---------------------------------------------------------------------------


def test_format_date_group_today():
    today = datetime.date(2026, 5, 7)
    assert _format_date_group(today, today) == "Today, 07.05.2026"


def test_format_date_group_tomorrow():
    today = datetime.date(2026, 5, 7)
    tomorrow = today + datetime.timedelta(days=1)
    assert _format_date_group(tomorrow, today) == "Tomorrow, 08.05.2026"


def test_format_date_group_yesterday():
    today = datetime.date(2026, 5, 7)
    yesterday = today - datetime.timedelta(days=1)
    assert _format_date_group(yesterday, today) == "Yesterday, 06.05.2026"


def test_format_date_group_future_within_week():
    today = datetime.date(2026, 5, 7)  # Thursday
    date = today + datetime.timedelta(days=3)  # Sunday
    assert _format_date_group(date, today) == "Sunday, 10.05.2026 (in 3 days)"


def test_format_date_group_future_beyond_week():
    today = datetime.date(2026, 5, 7)  # Thursday
    date = today + datetime.timedelta(days=10)
    formatted = _format_date_group(date, today)
    assert formatted == "Sunday, 17.05.2026 (in 1 week)"


def test_format_date_group_past_within_week():
    today = datetime.date(2026, 5, 7)  # Thursday
    date = today - datetime.timedelta(days=3)  # Monday
    formatted = _format_date_group(date, today)
    assert formatted == "Monday, 04.05.2026 (3 days ago)"


def test_format_date_group_past_beyond_week():
    today = datetime.date(2026, 5, 7)  # Thursday
    date = today - datetime.timedelta(days=10)
    formatted = _format_date_group(date, today)
    assert formatted == "Monday, 27.04.2026 (1 week ago)"


# ---------------------------------------------------------------------------
# Undo snapshots — one mechanism for every batch action
# ---------------------------------------------------------------------------


def test_batch_postpone_offers_an_undo(app_request, dbsession, admin_user):
    today = _today()
    todo = _todo("Bump me", due_date=today, owner_id=admin_user.id)
    dbsession.add(todo)
    dbsession.flush()
    _batch_request(
        app_request, {"action": "postpone", "todo_ids": [todo.id], "interval": "1w"}
    )
    todo_batch_action(app_request)
    trigger = json.loads(app_request.response.headers["HX-Trigger"])
    assert trigger["showUndoToast"]["action"] == "postponed"
    entries = json.loads(trigger["showUndoToast"]["entries"])
    assert entries == [{"id": todo.id, "status": "todo", "due_date": today.isoformat()}]


def test_undo_restores_the_previous_due_date(app_request, dbsession, admin_user):
    today = _today()
    todo = _todo("Bump me", due_date=today, owner_id=admin_user.id)
    dbsession.add(todo)
    dbsession.flush()
    _batch_postpone(dbsession, [todo.id], "1w", today)
    dbsession.refresh(todo)
    assert todo.due_date == today + datetime.timedelta(days=7)

    _json_post(
        app_request,
        {"entries": [{"id": todo.id, "status": "todo", "due_date": today.isoformat()}]},
    )
    todo_undo(app_request)
    dbsession.flush()
    dbsession.refresh(todo)
    assert todo.due_date == today


def test_undo_restores_an_undated_todo_to_undated(app_request, dbsession, admin_user):
    """A postpone that gave an undated item a date has to be able to clear it."""
    today = _today()
    todo = _todo("Was undated", owner_id=admin_user.id)
    dbsession.add(todo)
    dbsession.flush()
    _batch_postpone(dbsession, [todo.id], "1d", today)
    dbsession.refresh(todo)
    assert todo.due_date is not None

    _json_post(
        app_request, {"entries": [{"id": todo.id, "status": "todo", "due_date": None}]}
    )
    todo_undo(app_request)
    dbsession.flush()
    dbsession.refresh(todo)
    assert todo.due_date is None


def test_undo_restores_each_item_to_its_own_previous_state(
    app_request, dbsession, admin_user
):
    """A mixed batch undoes item by item, which one shared status could not do."""
    was_done = _todo("Was done", status=TodoStatus.done, done_at=_now(), owner_id=1)
    was_held = _todo("Was held", owner_id=admin_user.id)
    dbsession.add_all([was_done, was_held])
    dbsession.flush()
    _hold(dbsession, was_held, admin_user.id)
    _batch_request(
        app_request,
        {"action": "activate", "todo_ids": [was_done.id, was_held.id]},
    )
    todo_batch_action(app_request)
    dbsession.flush()
    trigger = json.loads(app_request.response.headers["HX-Trigger"])
    entries = json.loads(trigger["showUndoToast"]["entries"])
    assert {e["id"]: (e["status"], e["on_hold"]) for e in entries} == {
        was_done.id: ("done", False),
        was_held.id: ("todo", True),
    }

    _json_post(_next_request(app_request), {"entries": entries})
    todo_undo(app_request)
    dbsession.flush()
    dbsession.refresh(was_done)
    dbsession.refresh(was_held)
    assert was_done.status == TodoStatus.done
    assert _holds(dbsession, was_held) == {admin_user.id}


def test_date_groups_carry_breadcrumbs_like_tag_groups(
    app_request, dbsession, admin_user
):
    """Both groupings produce the same dict shape.

    The mobile template reads `breadcrumbs` unconditionally, so a date group
    without it took the done and scheduled views down with a KeyError.
    """
    todo = _todo(
        "Finished",
        status=TodoStatus.done,
        done_at=_now(),
        owner_id=admin_user.id,
    )
    dbsession.add(todo)
    dbsession.flush()
    app_request.GET["status"] = "done"
    from menage2.views.todo import list_todo_groups

    groups = list_todo_groups(app_request)["groups"]
    assert groups
    for group in groups:
        assert group["breadcrumbs"] == group["name"]


# ---------------------------------------------------------------------------
# Ordering — decided once, never re-sorted downstream
# ---------------------------------------------------------------------------


def test_list_todos_ties_on_due_date_are_broken_by_id(
    app_request, dbsession, admin_user
):
    today = _today()
    first = _todo("first", tags={"x"}, due_date=today)
    second = _todo("second", tags={"x"}, due_date=today)
    dbsession.add_all([first, second])
    dbsession.flush()
    from menage2.views.todo import list_todo_groups

    items = list_todo_groups(app_request)["groups"][0]["items"]
    assert [t.id for t in items] == sorted(t.id for t in items)


def test_done_list_orders_by_completion_time_newest_first(
    app_request, dbsession, admin_user
):
    """The done list sorts on a different date than the open lists do."""
    now = _now()
    # Ids ascend while completion times descend, so ordering on the wrong
    # column — or on id alone — reverses the expected result.
    first_done = _todo(
        "first_done",
        status=TodoStatus.done,
        done_at=now - datetime.timedelta(hours=3),
        owner_id=admin_user.id,
    )
    later_done = _todo(
        "later_done",
        status=TodoStatus.done,
        done_at=now - datetime.timedelta(hours=1),
        owner_id=admin_user.id,
    )
    dbsession.add_all([first_done, later_done])
    dbsession.flush()
    app_request.GET["status"] = "done"
    from menage2.views.todo import list_todo_groups

    groups = list_todo_groups(app_request)["groups"]
    items = [t.text for g in groups for t in g["items"]]
    assert items == ["later_done", "first_done"]


def test_done_list_ties_on_completion_time_are_broken_by_id(
    app_request, dbsession, admin_user
):
    now = _now()
    a = _todo("a", status=TodoStatus.done, done_at=now, owner_id=admin_user.id)
    b = _todo("b", status=TodoStatus.done, done_at=now, owner_id=admin_user.id)
    dbsession.add_all([a, b])
    dbsession.flush()
    app_request.GET["status"] = "done"
    from menage2.views.todo import list_todo_groups

    groups = list_todo_groups(app_request)["groups"]
    items = [t.id for g in groups for t in g["items"]]
    assert items == sorted(items)


def test_open_lists_still_order_by_due_date(app_request, dbsession, admin_user):
    """Only the done list swaps the date column; the rest are unaffected."""
    today = _today()
    soon = _todo("soon", tags={"x"}, due_date=today - datetime.timedelta(days=1))
    later = _todo("later", tags={"x"}, due_date=today)
    dbsession.add_all([later, soon])
    dbsession.flush()
    from menage2.views.todo import list_todo_groups

    items = list_todo_groups(app_request)["groups"][0]["items"]
    assert [t.text for t in items] == ["soon", "later"]


def test_tag_grouping_does_not_resort_items(app_request, dbsession, admin_user):
    """Grouping buckets items; it must not impose an order of its own.

    The ids here run opposite to the due dates, so an id sort anywhere
    downstream would show up immediately.
    """
    today = _today()
    soonest = _todo("soonest", tags={"x"}, due_date=today - datetime.timedelta(days=5))
    middle = _todo("middle", tags={"x"}, due_date=today - datetime.timedelta(days=2))
    latest = _todo("latest", tags={"x"}, due_date=today)
    # Insert latest-due first so it gets the lowest id.
    dbsession.add_all([latest, middle, soonest])
    dbsession.flush()
    from menage2.views.todo import list_todo_groups

    items = list_todo_groups(app_request)["groups"][0]["items"]
    assert [t.text for t in items] == ["soonest", "middle", "latest"]


def test_assigning_to_nobody_is_refused(app_request, dbsession, admin_user):
    """An assignee is a reference now, so `@nobdoy` has to be told about.

    Dropping it quietly would leave a task that looks handed off and is
    not, which is the failure this change exists to stop.
    """
    from menage2.views.todo import add_todo

    app_request.method = "POST"
    app_request.POST["text"] = "Take the bins out @nobdoy"

    response = add_todo(app_request)

    assert response.status_int == 422
    assert "nobdoy" in response.headers["HX-Trigger"]
    assert dbsession.query(Todo).count() == 0


def test_assigning_to_somebody_real_still_works(
    app_request, dbsession, admin_user, cast
):
    from menage2.views.todo import add_todo

    app_request.method = "POST"
    app_request.POST["text"] = "Take the bins out @alice"

    add_todo(app_request)
    dbsession.flush()

    assert dbsession.query(Todo).one().assignees == {"alice"}


# ---------------------------------------------------------------------------
# Done list — read a page of whole days at a time
# ---------------------------------------------------------------------------


def _finished_on(day_offset: int, count: int, admin_user) -> list[Todo]:
    """`count` items finished around noon (UTC), `day_offset` days ago."""
    noon = datetime.datetime.combine(
        _today() - datetime.timedelta(days=day_offset),
        datetime.time(12),
        tzinfo=datetime.UTC,
    )
    return [
        _todo(
            f"day{day_offset}-{i}",
            status=TodoStatus.done,
            done_at=noon + datetime.timedelta(seconds=i),
            owner_id=admin_user.id,
        )
        for i in range(count)
    ]


def _done_page_texts(info) -> list[str]:
    return [t.text for g in info["groups"] for t in g["items"]]


def test_done_list_pages_end_on_a_whole_day(app_request, dbsession, admin_user):
    from urllib.parse import parse_qs, urlparse

    from menage2.views.todo import DONE_PAGE_SIZE, list_todo_groups

    # Page size falls in the middle of the second day.
    first_day = _finished_on(1, 60, admin_user)
    second_day = _finished_on(2, 60, admin_user)
    third_day = _finished_on(3, 10, admin_user)
    dbsession.add_all(first_day + second_day + third_day)
    dbsession.flush()
    assert len(first_day) < DONE_PAGE_SIZE < len(first_day) + len(second_day)

    app_request.GET["status"] = "done"
    info = list_todo_groups(app_request)
    texts = _done_page_texts(info)
    # The whole of the second day, not just as much of it as fit.
    assert len(texts) == 120
    assert {t.text for t in third_day}.isdisjoint(texts)
    assert info["continues"] is False
    assert info["more_url"] is not None

    query = parse_qs(urlparse(info["more_url"]).query)
    assert query["status"] == ["done"]
    app_request.GET["before"] = query["before"][0]
    info = list_todo_groups(app_request)
    assert sorted(_done_page_texts(info)) == sorted(t.text for t in third_day)
    assert info["continues"] is True
    assert info["more_url"] is None


def test_done_list_fitting_one_page_offers_no_more(app_request, dbsession, admin_user):
    from menage2.views.todo import list_todo_groups

    dbsession.add_all(_finished_on(1, 5, admin_user))
    dbsession.flush()
    app_request.GET["status"] = "done"
    info = list_todo_groups(app_request)
    assert len(_done_page_texts(info)) == 5
    assert info["more_url"] is None


def test_done_list_unreadable_cursor_starts_over(app_request, dbsession, admin_user):
    from menage2.views.todo import list_todo_groups

    dbsession.add_all(_finished_on(1, 5, admin_user))
    dbsession.flush()
    app_request.GET["status"] = "done"
    app_request.GET["before"] = "not a date"
    info = list_todo_groups(app_request)
    assert len(_done_page_texts(info)) == 5
    assert info["continues"] is False


def test_done_list_renders_a_loader_for_the_next_page(
    authenticated_testapp, dbsession, admin_user
):
    dbsession.add_all(
        _finished_on(1, 60, admin_user)
        + _finished_on(2, 60, admin_user)
        + _finished_on(3, 10, admin_user)
    )
    dbsession.flush()
    res = authenticated_testapp.get("/todos/groups?status=done", status=200)
    loader = res.html.select_one('[hx-trigger="intersect once"]')
    assert loader is not None
    assert "before=" in loader["hx-get"]

    res = authenticated_testapp.get(loader["hx-get"], status=200)
    assert res.html.select_one('[hx-trigger="intersect once"]') is None
    assert "Nothing to do!" not in res.text
    assert len(res.html.select(".todo-item")) == 10
    
def test_item_hold_is_per_user_and_lapses(dbsession, admin_user):
    from menage2.models.item import HOLD_DURATION

    todo = _todo()
    dbsession.add(todo)
    dbsession.flush()
    other = type("U", (), {"id": admin_user.id + 1000})()
    now = _now()

    todo.hold(admin_user, now)
    assert todo.is_held_by(admin_user, now)
    assert not todo.is_held_by(other, now)
    assert not todo.is_held_by(admin_user, now + HOLD_DURATION)

    todo.release(admin_user)
    assert not todo.is_held_by(admin_user, now)


def test_sweep_purges_lapsed_holds(dbsession, admin_user):
    from menage2.models.item import HOLD_DURATION, purge_lapsed_holds

    old, fresh = _todo("old"), _todo("fresh")
    dbsession.add_all([old, fresh])
    dbsession.flush()
    now = _now()
    old.hold(admin_user, now - HOLD_DURATION - datetime.timedelta(minutes=1))
    fresh.hold(admin_user, now)

    assert purge_lapsed_holds(dbsession, now) == 1
    assert _holds(dbsession, old) == set()
    assert _holds(dbsession, fresh) == {admin_user.id}

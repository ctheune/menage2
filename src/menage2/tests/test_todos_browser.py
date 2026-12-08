"""Browser tests for the todo feature.

The add form is a plain text input; everything that used to need a picker
(tags, due date, recurrence, note, links, assignees) is expressed with the
inline markers `#`, `^`, `*`, `~`, `[label](url)` and `@` that
``parse_todo_input`` understands.  Views are selected via the ``status`` query
parameter on ``/todos``, and the details pane is the server-rendered
``_todo_details_panel.pt`` form.
"""

import datetime
import io

import pytest
from PIL import Image

from ._browser_helpers import select_row

STATUS_ACTIVE = "/todos?status=active"
STATUS_HOLD = "/todos?status=on_hold"
STATUS_SCHEDULED = "/todos?status=scheduled"
STATUS_DONE = "/todos?status=done"


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args, live_server):
    return {
        **browser_context_args,
        "base_url": live_server,
        "viewport": {"width": 1280, "height": 900},
    }


@pytest.fixture(autouse=True)
def login(page, context, browser_admin_user, live_server):
    resp = context.request.post(
        f"{live_server}/login",
        form={
            "username": browser_admin_user["username"],
            "password": browser_admin_user["password"],
            "came_from": "/todos",
        },
        max_redirects=0,
    )
    assert resp.status == 303, f"Login failed with HTTP {resp.status}"
    cookie_header = resp.headers.get("set-cookie", "")
    cookie_part = cookie_header.split(";")[0]
    name, value = cookie_part.split("=", 1)
    context.add_cookies(
        [
            {
                "name": name.strip(),
                "value": value.strip(),
                "domain": "localhost",
                "path": "/",
            }
        ]
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _item(text: str) -> str:
    """Selector for the row of the todo whose stored text is `text`."""
    return f'.todo-item[data-todo-text="{text}"]'


def _js_item_count(text: str) -> str:
    """JS expression counting the rows for `text` (for wait_for_function)."""
    escaped = text.replace('"', '\\"')
    return (
        "document.querySelectorAll("
        f"'.todo-item[data-todo-text=\\\"{escaped}\\\"]').length"
    )


def _add_todo(page, raw: str, expect: str | None = None) -> None:
    """Submit the add form and wait until the resulting row is rendered.

    `expect` is the text the todo ends up with once the markers in `raw` have
    been stripped; it defaults to `raw` for marker-free input.
    """
    inp = page.locator("#input-add-todo-text")
    inp.fill(raw)
    inp.press("Enter")
    page.wait_for_selector(_item(expect if expect is not None else raw), timeout=10000)


def _select(page, text: str) -> None:
    """Select a row, open the details pane, and release focus.

    Blurring matters: the list-level shortcuts are bound `from body` and bail
    out while an input or contenteditable has focus.
    """
    select_row(page, _item(text), "#details-panel #todo-edit-form")
    page.evaluate("document.activeElement && document.activeElement.blur()")


def _wait_gone(page, text: str) -> None:
    page.wait_for_function(f"{_js_item_count(text)} === 0", timeout=10000)


# ---------------------------------------------------------------------------
# Adding todos — plain input plus inline markers
# ---------------------------------------------------------------------------


def test_add_todo_plain_text(page):
    page.goto(STATUS_ACTIVE)
    count_before = page.locator(".todo-item").count()
    _add_todo(page, "Buy bread")
    assert page.locator(".todo-item").count() == count_before + 1


def test_add_todo_with_inline_tag(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Buy milk #shopping", "Buy milk")
    assert page.locator('.tag-group-header[data-tag="shopping"]').count() == 1
    assert (
        page.locator('#tag-list-shopping .todo-item[data-todo-text="Buy milk"]').count()
        == 1
    )


def test_add_todo_only_tags_shows_error(page):
    page.goto(STATUS_ACTIVE)
    inp = page.locator("#input-add-todo-text")
    inp.fill("#shopping")
    inp.press("Enter")
    page.wait_for_selector("#error-toast", timeout=5000)
    assert page.locator("#error-toast").is_visible()


def test_add_todo_with_note_marker(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Call plumber ~ask about the boiler", "Call plumber")
    note = page.locator(f"{_item('Call plumber')} .todo-note-display")
    assert "boiler" in note.inner_text()


def test_add_todo_with_link_shows_badge(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Read article [Example](https://example.com)", "Read article")
    badge = page.locator(f"{_item('Read article')} .todo-link-badge")
    assert badge.count() == 1
    assert badge.first.get_attribute("href") == "https://example.com"
    assert "Example" in badge.first.inner_text()


def test_add_todo_with_due_date_marker_lands_in_scheduled(page):
    page.goto(STATUS_ACTIVE)
    inp = page.locator("#input-add-todo-text")
    inp.fill("Renew passport ^next week")
    inp.press("Enter")
    page.goto(STATUS_SCHEDULED)
    page.wait_for_selector(_item("Renew passport"), timeout=10000)
    assert page.locator(f"{_item('Renew passport')} .todo-due").count() == 1


def test_add_todo_with_recurrence_marker_shows_badge(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Water plants *every week", "Water plants")
    item = page.locator(_item("Water plants"))
    assert item.locator(".todo-recurrence").count() == 1
    assert "every week" in item.locator(".todo-recurrence-label").inner_text()


# ---------------------------------------------------------------------------
# Details pane
# ---------------------------------------------------------------------------


def test_click_row_opens_details_pane(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Pane subject")
    _select(page, "Pane subject")
    assert page.locator("#details-pane").is_visible()
    assert page.locator("#field-title h5").inner_text().strip() == "Pane subject"


def test_escape_closes_details_pane(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Escape subject")
    _select(page, "Escape subject")
    page.keyboard.press("Escape")
    page.wait_for_selector("#details-pane.d-none", state="attached", timeout=5000)


def test_details_pane_shows_existing_tags(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Tagged subject #garden", "Tagged subject")
    _select(page, "Tagged subject")
    page.wait_for_function(
        '!!document.querySelector(\'#field-tags input[name="tags[]"][value="garden"]\')',
        timeout=5000,
    )


def test_details_pane_shows_existing_links(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(
        page, "Link subject [Restore](https://restore.example.com)", "Link subject"
    )
    _select(page, "Link subject")
    page.wait_for_selector("#field-links a", timeout=5000)
    link = page.locator("#field-links a").first
    assert "Restore" in link.inner_text()
    assert link.get_attribute("href") == "https://restore.example.com"


def test_typing_a_link_names_it_straight_away(page):
    """The label has to be there while the panel is still open.

    It is the only chance to change it: once a save closes the panel, a
    label that only appeared then would be out of reach.
    """
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Read later")
    _select(page, "Read later")
    page.wait_for_selector("#field-links .new-link", state="attached", timeout=5000)

    # The entry span is empty and has no size; the box around it hands the
    # focus on, which is what a click on the field does for a person too.
    page.locator("#field-links > .form-control").click()
    page.keyboard.type("https://www.example.com/blog/2024/the-article?utm_source=x")
    page.keyboard.press("Enter")

    link = page.locator("#field-links .badge a").first
    page.wait_for_selector("#field-links .badge a", timeout=5000)
    assert link.inner_text() == "example.com/blog/2024/the-article"
    # The URL itself is untouched — only what you read of it is shortened.
    assert link.get_attribute("href") == (
        "https://www.example.com/blog/2024/the-article?utm_source=x"
    )


def test_leaving_the_link_field_takes_what_was_typed(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Read on the train")
    _select(page, "Read on the train")
    page.wait_for_selector("#field-links .new-link", state="attached", timeout=5000)
    page.locator("#field-links > .form-control").click()
    page.keyboard.type("https://example.com/train")
    page.keyboard.press("Tab")

    page.wait_for_selector(
        '#field-links .badge a[href="https://example.com/train"]', timeout=5000
    )
    assert page.locator("#field-links .new-link").inner_text() == ""
    # And it is saved: the row in the list has it too.
    page.wait_for_selector(
        f'{_item("Read on the train")}[data-todo-links*="https://example.com/train"]',
        timeout=10000,
    )


def test_a_link_label_can_still_be_changed_by_hand(page):
    """Naming it automatically must not take the naming away."""
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Rename my link")
    _select(page, "Rename my link")
    page.wait_for_selector("#field-links .new-link", state="attached", timeout=5000)

    page.locator("#field-links > .form-control").click()
    page.keyboard.type("https://example.com/some/page")
    page.keyboard.press("Enter")
    page.wait_for_selector("#field-links .badge a", timeout=5000)

    page.locator("#field-links .bi-pencil").first.click()
    label_field = page.locator('#field-links input[name="link.label"]')
    label_field.wait_for(state="visible", timeout=5000)
    label_field.fill("The good bit")
    page.locator("#field-links button:has-text('Set')").click()

    page.wait_for_function(
        """() => {
            const a = document.querySelector('#field-links .badge a');
            return a && a.textContent.trim() === 'The good bit';
        }""",
        timeout=5000,
    )


def test_a_link_can_be_removed_again(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Drop my link")
    _select(page, "Drop my link")
    page.wait_for_selector("#field-links .new-link", state="attached", timeout=5000)

    page.locator("#field-links > .form-control").click()
    page.keyboard.type("https://example.com/keep")
    page.keyboard.press("Enter")
    page.keyboard.type("https://example.com/drop")
    page.keyboard.press("Enter")
    page.wait_for_function(
        "document.querySelectorAll('#field-links .badge').length === 2", timeout=5000
    )

    page.locator('#field-links [aria-label="Remove link"]').last.click()
    page.wait_for_function(
        "document.querySelectorAll('#field-links .badge').length === 1", timeout=5000
    )
    # The one that went is the one whose cross was clicked.
    assert page.locator("#field-links .badge a").first.get_attribute("href") == (
        "https://example.com/keep"
    )

    # And it stays gone once saved.
    page.locator("#todo-edit-form input[type='submit']").click()
    _select(page, "Drop my link")
    page.wait_for_selector("#field-links .badge", timeout=5000)
    assert page.locator("#field-links .badge").count() == 1


def test_removing_the_only_link_clears_them(page):
    """A different path: with none left the widget posts `clear_fields`
    rather than a shorter list."""
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Had one link [Docs](https://example.com/docs)", "Had one link")
    _select(page, "Had one link")
    page.wait_for_selector("#field-links .badge", timeout=5000)

    page.locator('#field-links [aria-label="Remove link"]').first.click()
    page.wait_for_function(
        "document.querySelectorAll('#field-links .badge').length === 0", timeout=5000
    )

    page.locator("#todo-edit-form input[type='submit']").click()
    _select(page, "Had one link")
    page.wait_for_selector("#field-links .new-link", state="attached", timeout=5000)
    assert page.locator("#field-links .badge").count() == 0


def test_stopping_a_repetition_leaves_the_item_alone(page):
    """The item stays, it just stops being a repetition."""
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Bins *every week", "Bins")
    _select(page, "Bins")
    page.wait_for_selector("#stop-repeating", timeout=5000)

    page.locator("#stop-repeating").click()

    # The row is still there, without the repeat mark, and the panel no
    # longer offers to stop what is no longer happening.
    page.wait_for_function(
        f"document.querySelectorAll('{_item('Bins')} .todo-recurrence').length === 0",
        timeout=10000,
    )
    page.wait_for_selector("#stop-repeating", state="detached", timeout=5000)
    assert page.locator(_item("Bins")).count() == 1


def test_an_item_that_does_not_repeat_is_not_offered_the_button(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Just the once")
    _select(page, "Just the once")
    page.wait_for_selector("#todo-edit-form", timeout=5000)
    assert page.locator("#stop-repeating").count() == 0


def test_details_pane_shows_recurrence_label(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Rec subject *every month", "Rec subject")
    _select(page, "Rec subject")
    value = page.locator("#field-recurrence input[name='recurrence']").input_value()
    assert "every month" in value


def test_details_pane_shows_due_date(page):
    page.goto(STATUS_ACTIVE)
    inp = page.locator("#input-add-todo-text")
    inp.fill("Due subject ^tomorrow")
    inp.press("Enter")
    page.goto(STATUS_SCHEDULED)
    page.wait_for_selector(_item("Due subject"), timeout=10000)
    _select(page, "Due subject")
    assert page.locator("#field-due-date input[name='due_date']").input_value() != ""


def test_selecting_two_items_shows_multi_panel(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Multi one")
    _add_todo(page, "Multi two")
    page.wait_for_selector(_item("Multi one"), timeout=10000)
    page.locator(f"{_item('Multi one')} .todo-checkbox").click()
    page.locator(f"{_item('Multi two')} .todo-checkbox").click()
    page.wait_for_selector("#details-panel:has-text('2 selected')", timeout=5000)


# ---------------------------------------------------------------------------
# Editing through the details pane
# ---------------------------------------------------------------------------


def test_e_key_focuses_title(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Focus title subject")
    _select(page, "Focus title subject")
    page.keyboard.press("e")
    page.wait_for_function(
        "document.activeElement === document.querySelector('#field-title h5')",
        timeout=5000,
    )


def test_d_key_focuses_due_date(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Focus due subject")
    _select(page, "Focus due subject")
    page.keyboard.press("d")
    page.wait_for_function(
        "document.activeElement === "
        "document.querySelector('#field-due-date input[name=\"due_date\"]')",
        timeout=5000,
    )


def test_f_key_focuses_recurrence(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Focus rec subject")
    _select(page, "Focus rec subject")
    page.keyboard.press("f")
    page.wait_for_function(
        "document.activeElement === "
        "document.querySelector('#field-recurrence input[name=\"recurrence\"]')",
        timeout=5000,
    )


def test_edit_title_updates_row_without_duplicating(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "rename me")
    count_before = page.locator(".todo-item").count()
    _select(page, "rename me")
    title = page.locator("#field-title h5")
    title.click()
    title.press("ControlOrMeta+a")
    title.type("renamed")
    title.press("Enter")
    page.locator("#todo-edit-form input[type='submit']").click()
    page.wait_for_selector(_item("renamed"), timeout=10000)
    _wait_gone(page, "rename me")
    assert page.locator(".todo-item").count() == count_before


def test_leaving_a_field_saves_without_replacing_the_panel(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "keep my focus")
    _select(page, "keep my focus")
    # Tag the form node: a swapped-in panel is a new node without it.
    page.evaluate("document.querySelector('#todo-edit-form').dataset.marker = 'kept'")
    note = page.locator("#todo-edit-form textarea[name='note']")
    note.click()
    note.fill("sourdough")
    note.press("Tab")
    page.wait_for_selector(
        f'{_item("keep my focus")}[data-todo-note="sourdough"]', timeout=10000
    )
    assert page.evaluate(
        "document.querySelector('#todo-edit-form').dataset.marker"
    ) == ("kept")
    assert page.evaluate(
        "!!document.activeElement.closest('#todo-edit-form')"
        " && document.activeElement !== document.querySelector('#item-note')"
    )


def test_leaving_the_tag_field_saves_the_tags(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "tag me later")
    _select(page, "tag me later")
    entry = page.locator("#field-tags .new-tag")
    # The entry is empty and so has no width: click its box, as a person would.
    page.locator("#field-tags .form-control").click()
    entry.type("errand")
    entry.press("Enter")
    page.wait_for_selector(
        '#field-tags input[name="tags[]"][value="errand"]', state="attached"
    )
    entry.press("Tab")
    page.wait_for_selector(
        f'{_item("tag me later")}[data-todo-tags="errand"]', timeout=10000
    )


def test_picking_a_due_date_saves_it(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "pick a day")
    _select(page, "pick a day")
    page.locator("#field-due-date input[name='due_date']").click()
    option = page.locator("#field-due-date .picker li[data-picker-value]").first
    option.wait_for(timeout=5000)
    picked = option.get_attribute("data-picker-value")
    option.click()
    page.wait_for_function(
        "[...document.querySelectorAll('.todo-item')].every("
        "el => el.dataset.todoText !== 'pick a day')"
        f" || document.querySelector('.todo-item[data-due-date=\"{picked}\"]')",
        timeout=10000,
    )
    # Not saved twice and not swapped: the form is still the one we had.
    assert page.locator("#todo-edit-form").count() == 1


def test_set_recurrence_from_details_pane(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "repeat me")
    _select(page, "repeat me")
    rec = page.locator("#field-recurrence input[name='recurrence']")
    rec.fill("every week")
    rec.blur()
    page.locator("#todo-edit-form input[type='submit']").click()
    page.wait_for_selector(f"{_item('repeat me')} .todo-recurrence", timeout=10000)


def test_set_due_date_from_details_pane_moves_to_scheduled(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "schedule me")
    _select(page, "schedule me")
    due = page.locator("#field-due-date input[name='due_date']")
    due.fill("next week")
    due.blur()
    page.locator("#todo-edit-form input[type='submit']").click()
    _wait_gone(page, "schedule me")
    page.goto(STATUS_SCHEDULED)
    page.wait_for_selector(_item("schedule me"), timeout=10000)


# ---------------------------------------------------------------------------
# List actions (batch buttons driven by keyboard shortcuts)
# ---------------------------------------------------------------------------


def test_c_key_marks_selected_done(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Done me")
    _select(page, "Done me")
    page.keyboard.press("c")
    _wait_gone(page, "Done me")
    page.goto(STATUS_DONE)
    page.wait_for_selector(_item("Done me"), timeout=10000)


def test_undo_toast_appears_and_u_restores(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Undo me")
    _select(page, "Undo me")
    page.keyboard.press("c")
    page.wait_for_selector("#undo-toast", timeout=5000)
    _wait_gone(page, "Undo me")
    page.keyboard.press("u")
    page.wait_for_selector(_item("Undo me"), timeout=10000)


def test_clicking_the_undo_toast_puts_it_back(page):
    """The toast is the control, not just a notice."""
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Undo me")
    _select(page, "Undo me")
    page.keyboard.press("c")
    toast = page.locator("#undo-toast")
    toast.wait_for(state="visible", timeout=5000)
    assert "Undo" in toast.inner_text()
    _wait_gone(page, "Undo me")

    toast.click()

    page.wait_for_selector(_item("Undo me"), timeout=10000)


def test_the_toast_says_when_the_undo_worked(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Undo me")
    _select(page, "Undo me")
    page.keyboard.press("c")
    page.locator("#undo-toast").wait_for(state="visible", timeout=5000)
    _wait_gone(page, "Undo me")

    page.keyboard.press("u")

    page.wait_for_function(
        """() => {
            const toast = document.getElementById('undo-toast');
            return toast && toast.textContent.includes('UNDO OK');
        }""",
        timeout=10000,
    )
    # And it stops offering something that has already happened.
    assert page.locator("#undo-toast.alert-success").count() == 1
    assert page.locator("#undo-toast.alert-warning").count() == 0


def test_h_key_puts_selected_on_hold(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Hold me")
    _select(page, "Hold me")
    page.keyboard.press("h")
    _wait_gone(page, "Hold me")
    page.goto(STATUS_HOLD)
    page.wait_for_selector(_item("Hold me"), timeout=10000)


def test_a_key_activates_from_hold(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Reactivate me")
    _select(page, "Reactivate me")
    page.keyboard.press("h")
    _wait_gone(page, "Reactivate me")

    page.goto(STATUS_HOLD)
    _select(page, "Reactivate me")
    page.keyboard.press("a")
    _wait_gone(page, "Reactivate me")
    page.goto(STATUS_ACTIVE)
    page.wait_for_selector(_item("Reactivate me"), timeout=10000)


def test_shift_p_postpones_selected_by_one_day(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Postpone me")
    _select(page, "Postpone me")
    page.keyboard.press("Shift+P")
    _wait_gone(page, "Postpone me")
    page.goto(STATUS_SCHEDULED)
    row = page.locator(_item("Postpone me"))
    assert row.count() == 1
    tomorrow = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
    assert row.first.get_attribute("data-due-date") == tomorrow


def test_postpone_with_an_unparsable_interval_shows_an_error(page):
    """A bad interval reaches the user as a toast, not a silent 400."""
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Bad interval")
    _select(page, "Bad interval")
    page.evaluate("document.getElementById('interval').value = 'not-a-date-at-all'")
    page.keyboard.press("Shift+P")
    page.wait_for_selector("#error-toast", timeout=5000)
    assert "not-a-date-at-all" in page.locator("#error-toast").inner_text()
    # And the todo stayed put.
    assert page.locator(_item("Bad interval")).count() == 1


def test_collapsing_a_tag_group_hides_its_items(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Mow lawn #garden", "Mow lawn")
    header = page.locator('.tag-group-header[data-tag="garden"]')
    header.click()
    page.wait_for_selector(f"{_item('Mow lawn')}", state="hidden", timeout=5000)
    assert header.get_attribute("data-open") == "false"
    header.click()
    page.wait_for_selector(f"{_item('Mow lawn')}", state="visible", timeout=5000)
    assert header.get_attribute("data-open") == "true"


def test_bracket_keys_collapse_and_expand_all_groups(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Mow lawn #garden", "Mow lawn")
    _add_todo(page, "Buy nails #diy", "Buy nails")
    page.evaluate("document.activeElement && document.activeElement.blur()")
    page.keyboard.press("[")
    page.wait_for_selector(_item("Mow lawn"), state="hidden", timeout=5000)
    page.wait_for_selector(_item("Buy nails"), state="hidden", timeout=5000)
    page.keyboard.press("]")
    page.wait_for_selector(_item("Mow lawn"), state="visible", timeout=5000)
    page.wait_for_selector(_item("Buy nails"), state="visible", timeout=5000)


@pytest.mark.flaky(reruns=2)
def test_activate_all_on_hold_button(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Bulk activate me")
    _select(page, "Bulk activate me")
    page.keyboard.press("h")
    _wait_gone(page, "Bulk activate me")

    page.goto(STATUS_HOLD)
    page.wait_for_selector(_item("Bulk activate me"), timeout=10000)
    page.get_by_role("button", name="Activate all").click()
    page.wait_for_url("**/todos", timeout=10000)
    page.goto(STATUS_ACTIVE)
    page.wait_for_selector(_item("Bulk activate me"), timeout=10000)


# ---------------------------------------------------------------------------
# Recurrence history
# ---------------------------------------------------------------------------


@pytest.mark.flaky(reruns=2)
def test_recurrence_history_panel_opens_on_badge_click(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Yoga *every month", "Yoga")
    page.wait_for_selector(f"{_item('Yoga')} .todo-recurrence", timeout=10000)
    page.locator(f"{_item('Yoga')} .todo-recurrence").click()
    page.wait_for_selector(".todo-history-panel", timeout=5000)
    assert page.locator(".todo-history-entry").count() >= 1
    page.locator(".todo-history-close").click()
    page.wait_for_selector(".todo-history-panel", state="detached", timeout=5000)


def test_recurrence_badge_toggles_the_history_panel(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Pilates *every week", "Pilates")
    badge = page.locator(f"{_item('Pilates')} .todo-recurrence")
    badge.wait_for(timeout=10000)
    badge.click()
    page.wait_for_selector(".todo-history-panel", timeout=5000)
    # Clicking the same badge again closes it rather than re-fetching.
    badge.click()
    page.wait_for_selector(".todo-history-panel", state="detached", timeout=5000)
    badge.click()
    page.wait_for_selector(".todo-history-panel", timeout=5000)


def test_another_items_badge_replaces_the_open_history_panel(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Pilates *every week", "Pilates")
    _add_todo(page, "Sauna *every month", "Sauna")
    page.locator(f"{_item('Pilates')} .todo-recurrence").click()
    page.wait_for_selector(".todo-history-panel", timeout=5000)
    page.locator(f"{_item('Sauna')} .todo-recurrence").click()
    page.wait_for_selector(".todo-history-panel:has-text('Sauna')", timeout=5000)
    assert page.locator(".todo-history-panel").count() == 1


# ---------------------------------------------------------------------------
# Help overlay
# ---------------------------------------------------------------------------


def _open_help(page):
    """Press `?` and wait until the overlay is properly open.

    Two waits, both real: the key does nothing until hyperscript has wired
    the handler, and Escape does nothing until Bootstrap has moved the focus
    onto the modal at the end of its animation.
    """
    page.wait_for_function(
        """() => {
            const button = document.getElementById('kbd-help-open');
            return button && button.hasAttribute('data-hyperscript-powered');
        }""",
        timeout=10000,
    )
    page.keyboard.press("?")
    page.wait_for_selector("#kbd-help-overlay.show", timeout=5000)
    page.wait_for_function(
        "() => document.activeElement"
        " && document.activeElement.id === 'kbd-help-overlay'",
        timeout=5000,
    )


@pytest.mark.parametrize(
    "url", [STATUS_ACTIVE, STATUS_HOLD, STATUS_SCHEDULED, STATUS_DONE]
)
def test_help_overlay_opens_with_question_mark(page, url):
    page.goto(url)
    _open_help(page)
    page.keyboard.press("Escape")
    page.wait_for_selector("#kbd-help-overlay", state="hidden", timeout=5000)


def test_help_overlay_persists_after_htmx_swap(page):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "after-swap probe")
    page.evaluate("document.activeElement && document.activeElement.blur()")
    page.keyboard.press("?")
    page.wait_for_selector("#kbd-help-overlay", state="visible", timeout=5000)


def test_a_refused_add_says_why(page):
    """The server answers with an HX-Trigger rather than a page, and the
    toast that shows it is declared in the layout now, not built in JS."""
    page.goto(STATUS_ACTIVE)
    inp = page.locator("#input-add-todo-text")
    inp.fill("#foo #bar")
    inp.press("Enter")

    toast = page.locator("#error-toast")
    toast.wait_for(state="visible", timeout=5000)
    assert "needs text" in toast.inner_text()


def test_the_toast_goes_away_again(page):
    page.goto(STATUS_ACTIVE)
    inp = page.locator("#input-add-todo-text")
    inp.fill("#foo #bar")
    inp.press("Enter")
    page.locator("#error-toast").wait_for(state="visible", timeout=5000)

    page.wait_for_selector("#error-toast", state="hidden", timeout=10000)


def test_a_newer_complaint_replaces_the_older_one(page):
    """Two in a row: the second must not be cleared by the first's timer."""
    page.goto(STATUS_ACTIVE)
    inp = page.locator("#input-add-todo-text")
    inp.fill("#foo #bar")
    inp.press("Enter")
    page.locator("#error-toast").wait_for(state="visible", timeout=5000)

    page.wait_for_timeout(3000)
    inp.fill("#baz")
    inp.press("Enter")

    # Three seconds after the second one the first's timer has long fired.
    page.wait_for_timeout(3000)
    assert page.locator("#error-toast").is_visible()


# ---------------------------------------------------------------------------
# Looking at the pictures
# ---------------------------------------------------------------------------


def _attach(context, live_server, todo_id: int, *names: str) -> None:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), color=(30, 90, 200)).save(buf, format="JPEG")
    jpeg = buf.getvalue()
    for name in names:
        resp = context.request.post(
            f"{live_server}/items/{todo_id}/attachments",
            multipart={
                "files[]": {"name": name, "mimeType": "image/jpeg", "buffer": jpeg}
            },
        )
        assert resp.ok, f"Uploading {name} failed: {resp.status}"


def _with_pictures(page, context, live_server, text, *names):
    page.goto(STATUS_ACTIVE)
    _add_todo(page, text)
    # The desktop row carries the id in its element id, not a data attribute.
    row_id = page.locator(_item(text)).first.get_attribute("id")
    todo_id = int(row_id.removeprefix("todo-"))
    _attach(context, live_server, todo_id, *names)
    page.reload()
    page.wait_for_selector(f"{_item(text)} .todo-attachment-thumb", timeout=10000)
    # The container carries the click handler; a click before hyperscript has
    # wired it goes nowhere.
    page.wait_for_function(
        """(selector) => {
            const box = document.querySelector(selector);
            return box && box.hasAttribute('data-hyperscript-powered');
        }""",
        arg=f"{_item(text)} .todo-attachment-thumbs",
        timeout=10000,
    )


def test_clicking_a_picture_opens_it_instead_of_the_row(
    page, context, live_server, attachments_dir
):
    """The row opens the details pane; a picture must not do both."""
    _with_pictures(page, context, live_server, "Look at this", "holiday.jpg")

    page.locator(f"{_item('Look at this')} .todo-attachment-thumb").first.click()

    page.wait_for_selector("#attachmentModal.show", timeout=5000)
    assert page.locator("#attachmentModalImage").get_attribute("src").endswith("/full")
    assert page.locator("#details-pane.d-none").count() == 1


def test_one_picture_offers_nothing_to_page_through(
    page, context, live_server, attachments_dir
):
    _with_pictures(page, context, live_server, "Just one", "only.jpg")

    page.locator(f"{_item('Just one')} .todo-attachment-thumb").first.click()
    page.wait_for_selector("#attachmentModal.show", timeout=5000)

    assert not page.locator("#attachmentModalNext").is_visible()
    assert page.locator("#attachmentModalCounter").inner_text() == ""


def test_paging_through_a_row_of_pictures(page, context, live_server, attachments_dir):
    _with_pictures(
        page,
        context,
        live_server,
        "Three of them",
        "first.jpg",
        "second.jpg",
        "third.jpg",
    )

    page.locator(f"{_item('Three of them')} .todo-attachment-thumb").nth(1).click()
    page.wait_for_selector("#attachmentModal.show", timeout=5000)
    assert page.locator("#attachmentModalCounter").inner_text() == "2 / 3"

    page.locator("#attachmentModalNext").click()
    page.wait_for_function(
        "() => document.getElementById('attachmentModalCounter').textContent"
        " === '3 / 3'",
        timeout=5000,
    )
    # Past the last it comes back round rather than dead-ending.
    page.locator("#attachmentModalNext").click()
    page.wait_for_function(
        "() => document.getElementById('attachmentModalCounter').textContent"
        " === '1 / 3'",
        timeout=5000,
    )


def test_the_arrow_keys_page_through_too(page, context, live_server, attachments_dir):
    _with_pictures(page, context, live_server, "Two of them", "first.jpg", "second.jpg")

    page.locator(f"{_item('Two of them')} .todo-attachment-thumb").first.click()
    page.wait_for_selector("#attachmentModal.show", timeout=5000)

    page.keyboard.press("ArrowRight")
    page.wait_for_function(
        "() => document.getElementById('attachmentModalCounter').textContent"
        " === '2 / 2'",
        timeout=5000,
    )
    page.keyboard.press("ArrowLeft")
    page.wait_for_function(
        "() => document.getElementById('attachmentModalCounter').textContent"
        " === '1 / 2'",
        timeout=5000,
    )


def test_the_help_overlay_opens_and_closes(page):
    """It is markup in the page now, not a string built in JavaScript."""
    page.goto(STATUS_ACTIVE)
    assert not page.locator("#kbd-help-overlay").is_visible()

    _open_help(page)

    assert (
        "keyboard shortcuts" in page.locator("#kbd-help-overlay").inner_text().lower()
    )

    # Closing is Bootstrap's business now, not another key handler of ours.
    page.keyboard.press("Escape")
    page.wait_for_selector("#kbd-help-overlay.show", state="detached", timeout=5000)


def test_typing_a_question_mark_does_not_open_it(page):
    page.goto(STATUS_ACTIVE)
    inp = page.locator("#input-add-todo-text")
    inp.click()
    inp.type("what? ")

    assert not page.locator("#kbd-help-overlay").is_visible()
    assert inp.input_value() == "what? "


def test_every_shortcut_it_lists_is_one_we_bind(page):
    """The overlay is the one place these are written down twice."""
    import pathlib
    import re

    page.goto(STATUS_ACTIVE)
    _open_help(page)

    listed = set(
        page.locator("#kbd-help-overlay kbd").evaluate_all(
            "keys => keys.map(k => k.textContent.trim())"
        )
    )
    single_letters = {k for k in listed if re.fullmatch(r"[a-z]", k)}
    assert single_letters, "no single-letter shortcuts found to check"

    templates = pathlib.Path(__file__).parent.parent / "templates"
    bound = set()
    for path in templates.rglob("*.pt"):
        for match in re.finditer(r"key is '([a-z])'", path.read_text()):
            bound.add(match.group(1))

    # `j`, `k` and `t` belong to the protocol run, which is not a template
    # binding yet — everything else the overlay claims is one.
    assert single_letters - bound <= {"j", "k", "t"}, single_letters - bound


def test_removing_a_picture_takes_it_off_the_todo(
    page, context, live_server, attachments_dir
):
    """The upload endpoint had a delete counterpart nothing ever called."""
    _with_pictures(page, context, live_server, "Two of these", "one.jpg", "two.jpg")

    select_row(page, _item("Two of these"), "#details-panel #todo-edit-form")
    grid = page.locator("#field-attachments")
    grid.wait_for(state="visible", timeout=10000)
    assert grid.locator("img").count() == 2

    grid.locator("[aria-label='Remove file']").first.click()

    # The picture leaves the panel at once; the row catches up on reload,
    # which is also what proves the server agreed rather than just the page.
    page.wait_for_function(
        "() => document.querySelectorAll('#field-attachments img').length === 1",
        timeout=5000,
    )
    page.reload()
    page.wait_for_selector(f"{_item('Two of these')} .todo-attachment-thumb")
    assert page.locator(f"{_item('Two of these')} .todo-attachment-thumb").count() == 1


def test_a_note_keeps_its_line_breaks(page):
    """Typed over two lines in the pane, kept as two lines; the list's
    preview has room for one, so it shows them run together."""
    page.goto(STATUS_ACTIVE)
    _add_todo(page, "Shopping run")
    _select(page, "Shopping run")
    page.locator("#item-note").fill("eggs\nmilk")
    page.locator("#todo-edit-form input[type='submit']").click()
    note = page.locator(f"{_item('Shopping run')} .todo-note-display")
    note.wait_for(timeout=10000)
    assert note.inner_text() == "eggs milk"

    _select(page, "Shopping run")
    assert page.locator("#item-note").input_value() == "eggs\nmilk"


# ---------------------------------------------------------------------------
# Done list — older days load as they are scrolled to
# ---------------------------------------------------------------------------


def _finish_many(dbengine, days: dict[int, int]) -> None:
    """Put `count` finished items on each of `days` (days ago -> count)."""
    from sqlalchemy import select
    from sqlalchemy.orm import sessionmaker

    from menage2.models.item import TodoStatus
    from menage2.models.todo import Todo
    from menage2.models.user import User

    session = sessionmaker(bind=dbengine)()
    owner = session.scalars(select(User).where(User.username == "admin")).one()
    now = datetime.datetime.now(datetime.UTC)
    for ago, count in days.items():
        noon = datetime.datetime.combine(
            datetime.date.today() - datetime.timedelta(days=ago),
            datetime.time(12),
            tzinfo=datetime.UTC,
        )
        for i in range(count):
            session.add(
                Todo(
                    text=f"old {ago}-{i}",
                    tags=set(),
                    status=TodoStatus.done,
                    created_at=now,
                    done_at=noon + datetime.timedelta(seconds=i),
                    owner_id=owner.id,
                )
            )
    session.commit()
    session.close()


def test_done_list_loads_older_days_when_scrolled_to(page, dbengine):
    _finish_many(dbengine, {1: 60, 2: 60, 3: 10})
    page.goto(STATUS_DONE)
    page.wait_for_selector(_item("old 2-0"), timeout=10000)
    # The first page stops at the end of a day; the third is not there yet.
    assert page.locator(".todo-item").count() == 120
    assert page.locator(_item("old 3-0")).count() == 0

    page.locator(_item("old 2-0")).scroll_into_view_if_needed()
    page.mouse.wheel(0, 10000)
    page.wait_for_selector(_item("old 3-0"), timeout=10000)
    assert page.locator(".todo-item").count() == 130
    # Each day has one heading, and nothing more is offered.
    assert page.locator(".tag-group-header").count() == 3
    assert page.locator('[hx-trigger="intersect once"]').count() == 0

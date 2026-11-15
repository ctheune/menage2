"""Pydantic schemas for request/response validation."""

import datetime as _dt
import json
from datetime import date, datetime
from enum import Enum
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
)

from menage2.dateparse import RecurrenceSpec, parse_recurrence
from menage2.dateparse import parse_date as _parse_date


class TodoStatus(str, Enum):
    todo = "todo"
    done = "done"


class TodoLinkCreate(BaseModel):
    """Schema for creating a todo link."""

    label: str | None = None
    url: str


class TodoLinkUpdate(BaseModel):
    """Schema for updating a todo link."""

    label: str | None = None
    url: str | None = None


class TodoLink(BaseModel):
    """Schema for a todo link."""

    id: int
    label: str | None
    url: str
    position: int

    model_config = ConfigDict(from_attributes=True)


TagString = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[\p{Letter}0-9:\-]+$")
]

#: One principal's name. No whitespace and no `@`: production carried 211
#: assignees spelled "eltern @matti" -- two names posted as one pill by the
#: field's Enter fallback -- and a name that is really two names addresses
#: nobody.
AssigneeString = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[\p{Letter}0-9_\-]+$")
]


class ItemUpdate(BaseModel):
    """Schema for updating a todo - all fields optional for partial updates.

    `clear_fields` names fields the client wants explicitly cleared, since
    form-json simply omits absent inputs and the view otherwise can't
    distinguish "not sent" from "set to empty". Sent from the form as
    indexed inputs (`clear_fields.0`, `clear_fields.1`, …).
    """

    text: str | None = None
    tags: set[TagString] | None = None
    assignees: set[AssigneeString] | None = None
    note: str | None = None
    links: list[TodoLinkCreate] | None = None
    attachments: set[str] | None = None
    clear_fields: set[str] = Field(default_factory=set)

    @field_validator("tags", "assignees", mode="before")
    @classmethod
    def split_words(cls, v: object) -> object:
        """Accept a plain text field as well as a list.

        The desktop panel posts `tags[]` once per pill; a phone has one text
        input for the lot, so `"#shop garden"` has to mean the same thing. The
        marker character is optional — typing it is the habit the add box
        teaches.
        """
        if isinstance(v, str):
            v = [v]
        if isinstance(v, (list, set, tuple)):
            # Each entry is split too, not just a bare string: the desktop
            # field's Enter fallback has posted whole typed lines as single
            # pills, which is where "eltern @matti" came from.
            return {
                word.lstrip("#@")
                for entry in v
                if isinstance(entry, str)
                for word in entry.split()
                if word.strip("#@")
            }
        return v


class RecurringUpdate(ItemUpdate):
    """An item that can repeat: a todo, and a checklist that spawns runs."""

    recurrence: RecurrenceSpec | None = None

    @field_validator("recurrence", mode="before")
    @classmethod
    def parse_recurrence(cls, v: object) -> RecurrenceSpec | None:
        if not v:
            return None
        if isinstance(v, RecurrenceSpec):
            return v
        if isinstance(v, str):
            parsed = parse_recurrence(v)
            if parsed:
                return parsed
        raise ValueError(f"Cannot parse recurrence: {v!r}")


class TodoUpdate(RecurringUpdate):
    due_date: date | None = None

    @field_validator("due_date", mode="before")
    @classmethod
    def parse_due_date(cls, v: object) -> date | None:
        if not v:
            return None
        if isinstance(v, date):
            return v
        if isinstance(v, str):
            parsed = _parse_date(v, _dt.date.today())
            if parsed:
                return parsed.date
        raise ValueError(f"Cannot parse date: {v!r}")


class TodoCreate(BaseModel):
    """Schema for creating a new todo."""

    text: str
    tags: set[str] = Field(default_factory=set)
    assignees: set[str] = Field(default_factory=set)
    due_date: date | None = None
    recurrence: RecurrenceSpec | None = None
    note: str | None = None
    links: list[TodoLinkCreate] = Field(default_factory=list)


class TodoResponse(BaseModel):
    """Schema for todo response."""

    id: int
    text: str
    tags: set[str]
    assignees: set[str]
    status: TodoStatus
    due_date: date | None
    note: str | None
    recurrence: RecurrenceSpec | None
    links: list[TodoLink]
    created_at: datetime
    done_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class BatchAction(BaseModel):
    """Schema for batch actions on todos.

    Every caller posts `todo_ids[]` through form-json, so this is always a real
    array — the comma-separated spelling that used to need unpicking here went
    away with the undo payload.
    """

    action: Literal["done", "hold", "postpone", "activate", "edit"]
    todo_ids: list[int]
    interval: str | None = None  # "1d", "1w", "1mo", etc. — used by postpone
    todo: TodoUpdate | None = None  # used by edit

    @field_validator("action", mode="before")
    @classmethod
    def collapse_repeated_action(cls, v: object) -> object:
        """Accept the submitter's value repeated, as iOS 15 Safari sends it.

        Its `new FormData(form)` already includes the clicked submit button
        while htmx appends the button's value once more, so the action arrives
        as e.g. ``["postpone", "postpone"]``. Differing values stay a list and
        fail validation: there is no telling which one was meant.
        """
        if isinstance(v, list) and v and all(item == v[0] for item in v):
            return v[0]
        return v


class UndoEntry(BaseModel):
    """One todo as it looked before the action being undone."""

    id: int
    status: TodoStatus = TodoStatus.todo
    due_date: date | None = None
    #: Whether the user undoing this had it on hold.
    on_hold: bool = False

    @field_validator("status", mode="before")
    @classmethod
    def default_status(cls, v: object) -> object:
        """An absent or unrecognised status puts the todo back on the active list."""
        if not v:
            return TodoStatus.todo
        try:
            return TodoStatus(v)
        except ValueError:
            return TodoStatus.todo


class UndoAction(BaseModel):
    """Schema for undoing the last batch action.

    The undo form carries the whole snapshot in one hidden field, so it arrives
    as a JSON string inside the form-json body.
    """

    entries: list[UndoEntry] = Field(default_factory=list)

    @field_validator("entries", mode="before")
    @classmethod
    def decode_entries(cls, v: object) -> object:
        if isinstance(v, str):
            return json.loads(v) if v.strip() else []
        return v


def validate_request(request, schema):
    """Parse the JSON body against `schema`.

    Returns ``None`` when the payload is unusable, having already set up the
    error response — the caller then returns ``request.response`` unchanged.
    """
    try:
        body = request.json_body
    except (ValueError, AttributeError):
        validation_error(request, "Could not read the request.", status=400)
        return None
    if not isinstance(body, dict):
        validation_error(request, "Expected a JSON object.", status=400)
        return None
    try:
        return schema(**body)
    except ValidationError as e:
        # A toast has room for one problem, not pydantic's full report.
        first = e.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or "request"
        validation_error(request, f"{where}: {first['msg']}")
        return None
    except (TypeError, ValueError) as e:
        validation_error(request, str(e))
        return None


def validation_error(request, message: str, status: int = 422):
    """Answer with an error toast rather than a bare status code.

    ``HX-Reswap: none`` stops htmx from swapping the empty error body into the
    request's target; the message is raised by the ``showValidationError``
    listener on the error toast in ``macros/errors.pt``.
    """
    request.response.status_int = status
    request.response.headers["HX-Reswap"] = "none"
    request.response.hx_trigger("showValidationError", {"message": message})
    return request.response

"""
Private results: customer and people data that an agent tool retrieves on the user's behalf and
that must NOT reach Claude.

The problem. A tool result is handed back to the model as a ``tool_result``. For "list the email
addresses of everyone on the Siemens account" that put every customer contact and teammate address
into a prompt, although the user only wanted them on screen (or in a CSV). Nothing about that task
needs Claude to read them.

The contract (CLAUDE.md "Private data: customer and people data never reaches Claude"):

* Every registered tool declares a ``data_class`` on its decorator:

  - ``"public"``  nothing customer- or people-specific in its result (the user's own action items,
                  reminders, time totals, a created record's id). Returned to the model as before.
  - ``"private"`` the whole result is customer/people data. The dispatcher moves it into a
                  ``PrivateResult`` and the model gets a handle.
  - ``"mixed"``   mostly public, with named ``private_fields`` (e.g. an attendee's ``email``). Those keys
                  are removed from what the model sees and the records that carried them become a
                  ``PrivateResult``.
  - ``"dynamic"`` the tool decides per call and returns ``PrivateResult`` objects itself (the data
                  tools, ``resolve_skill_keywords``).

* ``MCPServer.dispatch`` calls ``finalize_sync`` on every result, so a tool author cannot forget. A
  deny-list backstop (``BACKSTOP_KEYS``) strips contact fields from any other tool's result and logs
  that it did, so a new tool that starts returning an email address does not silently reach Claude.
* The model-visible replacement is ``handle()``: id, title, row count and column LABELS. Never a value.
* The rows are stored (``StoredPrivateResult``, owner only, short-lived), streamed to the user as a
  ``PRIVATE_RESULT`` frame and offered over REST. Users can filter, dedupe, sort, count, join and
  export them without a model in the loop (``transform``).
* The only road to Claude is ``send_private_result_to_claude``, which is in CONFIRM_REQUIRED and
  VOICE_CONFIRM_TOOLS: the live user approves that specific send each time.

This module never logs a cell value and never puts one in an exception message.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Iterable

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

# ── Classification ────────────────────────────────────────────────────────────

DATA_CLASSES = ("public", "private", "mixed", "dynamic")

# Contact-style keys that must never appear in a model-visible tool result, whatever the tool says
# about itself. This is the safety net behind the per-tool declarations, not a substitute for them:
# a name here is stripped (and logged by tool name only) from ANY tool's result.
BACKSTOP_KEYS = frozenset({
    "email", "emails", "email_address", "contact_email", "additional_emails",
    "phone", "phone_number", "mobile",
    "attendees", "attendee_emails", "guests",
    "gong_notes", "zoom_notes",
})

SEND_TOOL = "send_private_result_to_claude"

# Statuses a private tool can return that carry no records (a refusal, a miss, a question back to the
# user). Passed through so the model can still say "I couldn't find that account".
PASS_THROUGH_STATUSES = frozenset({
    "error", "not_found", "ambiguous", "no_email", "confirmation_required", "partial_failure",
})

MODEL_NOTE = (
    "The data was shown to the user directly. You cannot see it. To work on it use the data tools "
    "(transform_private_result, describe_private_result, export_private_result); to read it yourself "
    "the user must approve send_private_result_to_claude."
)

# ── Limits (settings override the defaults) ───────────────────────────────────

MAX_CELL_CHARS = 20_000


def _cfg(name: str, default: int) -> int:
    return int(getattr(settings, name, default))


def max_rows() -> int:
    return _cfg("PRIVATE_RESULT_MAX_ROWS", 5000)


def max_bytes() -> int:
    return _cfg("PRIVATE_RESULT_MAX_BYTES", 2_000_000)


def inline_rows() -> int:
    return _cfg("PRIVATE_RESULT_INLINE_ROWS", 500)


def ttl_days() -> int:
    return _cfg("PRIVATE_RESULT_TTL_DAYS", 7)


# ── The contract a tool returns ───────────────────────────────────────────────


@dataclass
class PrivateResult:
    """
    A table of private rows. ``columns`` is ``[{"key", "label"}]`` (bare strings are accepted and
    labelled automatically); ``rows`` are dicts keyed by column key. ``title`` and ``account_label``
    are shown to the model, so build them from names the user already typed, never from row values.
    """

    title: str
    columns: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    source_tool: str = ""
    account_label: str = ""
    kind: str = ""
    truncated: bool = False

    def normalised(self) -> "PrivateResult":
        """Cells reduced to JSON scalars, columns made explicit, caps applied."""
        columns = _normalise_columns(self.columns, self.rows)
        keys = [c["key"] for c in columns]
        rows: list[dict] = []
        used = 0
        truncated = bool(self.truncated)
        limit_rows, limit_bytes = max_rows(), max_bytes()
        for raw in self.rows or []:
            if not isinstance(raw, dict):
                continue
            row = {k: _cell(raw.get(k)) for k in keys}
            size = len(json.dumps(row, default=str))
            if len(rows) >= limit_rows or used + size > limit_bytes:
                truncated = True
                break
            used += size
            rows.append(row)
        return PrivateResult(
            title=(self.title or "Private result")[:200], columns=columns, rows=rows,
            source_tool=self.source_tool[:100], account_label=(self.account_label or "")[:200],
            kind=(self.kind or "")[:60], truncated=truncated,
        )


def _label_for(key: str) -> str:
    return re.sub(r"[_\s]+", " ", str(key)).strip().title() or str(key)


def _normalise_columns(columns: Iterable, rows: list) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for col in columns or []:
        if isinstance(col, dict):
            key, label = str(col.get("key", "")), str(col.get("label") or "")
        else:
            key, label = str(col), ""
        if not key or key in seen:
            continue
        seen.add(key)
        out.append({"key": key[:60], "label": (label or _label_for(key))[:80]})
    if not out:  # derive from the rows, in first-seen order
        for row in rows or []:
            for key in (row if isinstance(row, dict) else {}):
                if key not in seen:
                    seen.add(key)
                    out.append({"key": str(key)[:60], "label": _label_for(key)[:80]})
    return out[:40]


def _scalar_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "; ".join(t for t in (_scalar_text(v) for v in value) if t)
    if isinstance(value, dict):
        return ", ".join(f"{k}: {_scalar_text(v)}" for k, v in value.items() if _scalar_text(v))
    return str(value)


def _cell(value: Any):
    """A JSON scalar: numbers and booleans stay as they are, everything else becomes capped text."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _scalar_text(value)[:MAX_CELL_CHARS]


# ── Storing, loading, expiring ────────────────────────────────────────────────


def store(user, result: PrivateResult, *, session_id: int | None = None, run_id=None):
    """Persist a normalised result for ``user``. Returns the ``StoredPrivateResult``."""
    from .models import StoredPrivateResult

    pr = result.normalised()
    now = timezone.now()
    rec = StoredPrivateResult.objects.create(
        user=user, session_id=session_id, run_id=run_id,
        title=pr.title, kind=pr.kind, account_label=pr.account_label, source_tool=pr.source_tool,
        columns=pr.columns, rows=pr.rows, row_count=len(pr.rows), truncated=pr.truncated,
        expires_at=now + timedelta(days=ttl_days()),
    )
    _remember_meta(rec)
    return rec


def get_for_user(user, result_id):
    """
    The caller's own, unexpired result, else None. One answer for "does not exist", "is someone
    else's" and "has expired", so an id cannot be used to probe another user's results.
    """
    from .models import StoredPrivateResult

    if not user or not getattr(user, "pk", None):
        return None
    try:
        rid = uuid.UUID(str(result_id))
    except (ValueError, AttributeError, TypeError):
        return None
    rec = StoredPrivateResult.objects.filter(pk=rid, user=user).first()
    if rec is None:
        return None
    if rec.expires_at <= timezone.now():
        rec.delete()  # purge on read
        return None
    return rec


def purge_expired() -> int:
    from .models import StoredPrivateResult

    deleted, _ = StoredPrivateResult.objects.filter(expires_at__lte=timezone.now()).delete()
    return deleted


def attach_run(result_ids: Iterable, run_id) -> None:
    """Tie lookups made while assembling a skill run to that run (after the run row exists)."""
    from .models import StoredPrivateResult

    ids = [i for i in result_ids if i]
    if ids and run_id:
        StoredPrivateResult.objects.filter(pk__in=ids, run_id__isnull=True).update(run_id=run_id)


def attach_run_to_session(run_id, session_id) -> list:
    """A chat turn that claims a skill run brings that run's results into the session. Returns the records."""
    from .models import StoredPrivateResult

    qs = StoredPrivateResult.objects.filter(run_id=run_id, session_id__isnull=True)
    ids = list(qs.values_list("pk", flat=True))
    if ids:
        qs.update(session_id=session_id)
    return list(StoredPrivateResult.objects.filter(pk__in=ids).order_by("created_at"))


def attach_message(result_ids: Iterable, message_id: int) -> None:
    from .models import StoredPrivateResult

    ids = [i for i in result_ids if i]
    if ids:
        StoredPrivateResult.objects.filter(pk__in=ids).update(message_id=message_id)


# ── Shapes: what the model sees, what the user sees ───────────────────────────


def handle(rec) -> dict:
    """The ONLY description of a private result a model ever receives. No value, no sample row."""
    return {
        "id": str(rec.pk),
        "title": rec.title,
        "kind": rec.kind,
        "row_count": rec.row_count,
        "columns": [c["label"] for c in rec.columns],
        "truncated": bool(rec.truncated),
        "note": MODEL_NOTE,
    }


def frame(rec, *, include_rows: bool = True) -> dict:
    """
    The user-facing shape: the PRIVATE_RESULT stream frame and the REST representation.

    Up to ``PRIVATE_RESULT_INLINE_ROWS`` rows travel inline. A bigger result sends ``rows: []`` with
    ``truncated: true`` and the client fetches ``GET /agents/private-results/<id>/``.
    """
    too_big = rec.row_count > inline_rows()
    inline = include_rows and not too_big
    return {
        "id": str(rec.pk),
        "title": rec.title,
        "source_tool": rec.source_tool,
        "kind": rec.kind,
        "account_label": rec.account_label,
        "message_id": rec.message_id,
        "columns": rec.columns,
        "rows": rec.rows if inline else [],
        "row_count": rec.row_count,
        "truncated": bool(rec.truncated or (include_rows and too_big)),
        "created_at": rec.created_at.isoformat(),
        "expires_at": rec.expires_at.isoformat(),
    }


def detail(rec) -> dict:
    """Full rows (up to the stored cap) for ``GET /agents/private-results/<id>/``."""
    out = frame(rec, include_rows=False)
    out["rows"] = rec.rows
    out["truncated"] = bool(rec.truncated)
    return out


def handles_in(result: Any, _depth: int = 0) -> list[dict]:
    """Every model-visible handle inside a dispatch result (so chat/voice can deliver the rows)."""
    found: list[dict] = []
    if _depth > 4:
        return found
    if isinstance(result, dict):
        h = result.get("private_result")
        if isinstance(h, dict) and h.get("id"):
            found.append(h)
        for key, value in result.items():
            if key != "private_result":
                found.extend(handles_in(value, _depth + 1))
    elif isinstance(result, (list, tuple)):
        for value in result:
            found.extend(handles_in(value, _depth + 1))
    return found


def kind_phrase(rec_or_meta) -> str:
    """A short plural noun for speech and prompts: "meeting notes", "contacts" ("rows" when unknown)."""
    kind = (rec_or_meta.get("kind") if isinstance(rec_or_meta, dict) else rec_or_meta.kind) or ""
    return kind.replace("_", " ").strip() or "rows"


def spoken_line(rec) -> str:
    """What the server says when a call produced a private result. Deterministic; never a value.
    ``rec`` is a stored result or a model-visible handle (both carry row_count and kind)."""
    n = rec["row_count"] if isinstance(rec, dict) else rec.row_count
    noun = kind_phrase(rec)
    if noun == "rows":
        noun = "row" if n == 1 else "rows"
    elif n == 1 and noun.endswith("ses"):
        noun = noun[:-2]
    elif n == 1 and noun.endswith("s"):
        noun = noun[:-1]
    return f"I found {n} {noun} and put {'it' if n == 1 else 'them'} in your chat session."


# The voice confirmation prompt is built synchronously from the call's arguments alone; the cache is
# how it learns how many rows and what kind (never any value) without a database read on the event loop.
def _meta_key(rid) -> str:
    return f"private-result-meta:{rid}"


def _remember_meta(rec) -> None:
    try:
        from django.core.cache import cache

        cache.set(_meta_key(rec.pk), {"title": rec.title, "kind": rec.kind, "row_count": rec.row_count,
                                      "account": rec.account_label}, timeout=ttl_days() * 86400)
    except Exception:  # noqa: BLE001 - a cache outage must not lose a stored result
        logger.debug("private result meta cache skipped")


def meta_for_speech(result_id) -> dict | None:
    try:
        from django.core.cache import cache

        return cache.get(_meta_key(result_id))
    except Exception:  # noqa: BLE001
        return None


def effective_send_cap(arguments: dict | None) -> int:
    """How many rows an approved send of these arguments may hand the model."""
    return max(1, min(int((arguments or {}).get("max_rows") or send_max_rows()), send_max_rows()))


def confirmation_payload(user, arguments: dict) -> dict:
    """
    What a confirmation prompt for ``send_private_result_to_claude`` adds to its refusal: a readable
    ``summary`` for the model to put to the user, and ``private_send`` (id, title, row count, column
    labels) which the stream turns into the UI's "Send N ... to Claude?" prompt. Never a value.
    """
    rec = get_for_user(user, (arguments or {}).get("result_id"))
    out = {"summary": confirmation_summary(user, arguments)}
    if rec is not None:
        out["private_send"] = {"result_id": str(rec.pk), "title": rec.title,
                               "row_count": min(rec.row_count, effective_send_cap(arguments)),
                               "total_rows": rec.row_count, "columns": [c["label"] for c in rec.columns]}
    return out


def confirmation_summary(user, arguments: dict) -> str:
    """Human-readable consent text for ``send_private_result_to_claude`` (title, count, columns)."""
    rec = get_for_user(user, (arguments or {}).get("result_id"))
    if rec is None:
        return "Send a private result to Claude (it could not be found, so nothing would be sent)."
    count = min(rec.row_count, effective_send_cap(arguments))
    noun = kind_phrase(rec)
    scope = f" ({rec.account_label})" if rec.account_label else ""
    cols = ", ".join(c["label"] for c in rec.columns)
    return (f"Send {count} {noun}{scope} to Claude so it can read them"
            f"{': ' + arguments['reason'] if (arguments or {}).get('reason') else ''}? "
            f"Columns: {cols}. Title: {rec.title}.")


def send_max_rows() -> int:
    return _cfg("PRIVATE_SEND_MAX_ROWS", 200)


def send_max_chars() -> int:
    return _cfg("PRIVATE_SEND_MAX_CHARS", 60_000)


# ── CSV ───────────────────────────────────────────────────────────────────────

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def csv_safe(value: Any) -> Any:
    """Neutralise spreadsheet formulas: a text cell that starts with = + - @ gets a leading quote."""
    if isinstance(value, str) and value.startswith(_FORMULA_START):
        return "'" + value
    return value


def to_csv(rec) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow([csv_safe(c["label"]) for c in rec.columns])
    for row in rec.rows:
        writer.writerow(["" if row.get(c["key"]) is None else csv_safe(row.get(c["key"])) for c in rec.columns])
    return out.getvalue()


def csv_filename(rec) -> str:
    slug = re.sub(r"-{2,}", "-", re.sub(r"[^A-Za-z0-9._-]+", "-", rec.title)).strip("-")[:80] or "private-result"
    return f"{slug}.csv"


# ── Transforms (a closed set; no eval, bounded arguments) ─────────────────────

TRANSFORM_OPS = ("select", "filter", "dedupe", "sort", "limit", "count_by", "join_text", "concat")
FILTER_MATCHES = ("contains", "equals", "not_equals", "not_empty", "empty", "domain")


class TransformError(ValueError):
    """A refusal safe to show the model (names columns and ops, never cell values)."""


def _col_key(rec, name: str | None, *, required: bool = True) -> str | None:
    if not name:
        if required:
            raise TransformError("This operation needs a column.")
        return None
    for col in rec.columns:
        if name == col["key"] or name.casefold() == col["label"].casefold():
            return col["key"]
    raise TransformError(f"There is no column called '{name[:60]}'. Columns: "
                         + ", ".join(c["label"] for c in rec.columns) + ".")


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def transform(rec, op: str, *, column: str | None = None, columns: list | None = None, value: str | None = None,
              match: str | None = None, descending: bool = False, n: int | None = None,
              delimiter: str | None = None, other=None) -> PrivateResult:
    """Apply one closed-set operation to a stored result and return a NEW ``PrivateResult``."""
    if op not in TRANSFORM_OPS:
        raise TransformError(f"op must be one of: {', '.join(TRANSFORM_OPS)}.")
    cols = list(rec.columns)
    rows = [dict(r) for r in rec.rows]
    title = f"{rec.title} - {op.replace('_', ' ')}"

    if op == "select":
        if not columns:
            raise TransformError("select needs the columns to keep.")
        keys = [_col_key(rec, c) for c in columns]
        cols = [c for k in keys for c in rec.columns if c["key"] == k]
        rows = [{k: r.get(k) for k in keys} for r in rows]
    elif op == "filter":
        key = _col_key(rec, column)
        if match not in FILTER_MATCHES:
            raise TransformError(f"match must be one of: {', '.join(FILTER_MATCHES)}.")
        needle = _text(value).casefold()
        if match in ("contains", "equals", "not_equals", "domain") and not needle:
            raise TransformError(f"{match} needs a value to compare with.")

        def keep(r) -> bool:
            cell = _text(r.get(key)).casefold()
            if match == "contains":
                return needle in cell
            if match == "equals":
                return cell == needle
            if match == "not_equals":
                return cell != needle
            if match == "not_empty":
                return bool(cell)
            if match == "empty":
                return not cell
            return "@" in cell and cell.rsplit("@", 1)[-1] == needle.lstrip("@")

        rows = [r for r in rows if keep(r)]
    elif op == "dedupe":
        key = _col_key(rec, column, required=False) or (cols[0]["key"] if cols else None)
        seen: set[str] = set()
        kept = []
        for r in rows:
            ident = _text(r.get(key)).casefold() if key else json.dumps(r, sort_keys=True, default=str)
            if ident in seen:
                continue
            seen.add(ident)
            kept.append(r)
        rows = kept
    elif op == "sort":
        key = _col_key(rec, column)

        present = [r for r in rows if r.get(key) is not None]
        missing = [r for r in rows if r.get(key) is None]
        present.sort(key=lambda r: (isinstance(r.get(key), str), r.get(key).casefold()
                                    if isinstance(r.get(key), str) else r.get(key)), reverse=bool(descending))
        rows = present + missing
    elif op == "limit":
        if not isinstance(n, int) or isinstance(n, bool) or n < 1:
            raise TransformError("limit needs n (a whole number of at least 1).")
        rows = rows[: min(n, max_rows())]
    elif op == "count_by":
        key = _col_key(rec, column)
        counts: dict[str, int] = {}
        shown: dict[str, Any] = {}
        for r in rows:
            ident = _text(r.get(key)).casefold()
            counts[ident] = counts.get(ident, 0) + 1
            shown.setdefault(ident, r.get(key))
        cols = [{"key": "value", "label": rec_label(rec, key)}, {"key": "count", "label": "Count"}]
        rows = [{"value": shown[i], "count": c} for i, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    elif op == "join_text":
        key = _col_key(rec, column)
        sep = "; " if delimiter is None else delimiter
        if len(sep) > 10:
            raise TransformError("delimiter can be at most 10 characters.")
        parts = [t for t in (_text(r.get(key)) for r in rows) if t]
        cols = [{"key": "text", "label": rec_label(rec, key)}]
        rows = [{"text": sep.join(parts)}]
    elif op == "concat":
        if other is None:
            raise TransformError("concat needs other_result_id (another of your results).")
        merged = list(cols)
        have = {c["key"] for c in merged}
        for c in other.columns:
            if c["key"] not in have:
                merged.append(c)
                have.add(c["key"])
        cols = merged
        rows = rows + [dict(r) for r in other.rows]
        title = f"{rec.title} + {other.title}"

    return PrivateResult(
        title=title, columns=cols, rows=rows, source_tool="transform_private_result",
        account_label=rec.account_label, kind=rec.kind, truncated=rec.truncated,
    )


def rec_label(rec, key: str) -> str:
    return next((c["label"] for c in rec.columns if c["key"] == key), key)


# ── Splitting and scrubbing a tool's result ───────────────────────────────────


def scrub(node: Any, keys: frozenset = BACKSTOP_KEYS) -> tuple[Any, int]:
    """Remove ``keys`` at any depth. Returns (copy, how many were removed)."""
    removed = 0

    def walk(value):
        nonlocal removed
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if k in keys:
                    removed += 1
                    continue
                out[k] = walk(v)
            return out
        if isinstance(value, (list, tuple)):
            return [walk(v) for v in value]
        return value

    return walk(node), removed


def split_private(result: Any, fields: Iterable[str]) -> tuple[Any, list[dict]]:
    """
    Remove ``fields`` from a result at any depth. Returns (model-visible copy, private rows).

    A private row is every record (dict) that carried a private field, with its other scalar fields
    kept for context. A list-valued private field is replaced in the model's copy by ``<field>_count``,
    so the model still knows "3 attendees" without who they are.
    """
    names = frozenset(fields)
    rows: list[dict] = []

    def walk(value):
        if isinstance(value, dict):
            if any(k in names for k in value):
                row = {k: v for k, v in value.items()
                       if k in names or not isinstance(v, (dict, list, tuple)) or _scalar_list(v)}
                if any(_has_content(value.get(k)) for k in names):
                    rows.append(row)
            out = {}
            for k, v in value.items():
                if k in names:
                    if isinstance(v, (list, tuple)):
                        out[f"{k}_count"] = len(v)
                    continue
                out[k] = walk(v)
            return out
        if isinstance(value, (list, tuple)):
            return [walk(v) for v in value]
        return value

    return walk(result), rows


def _scalar_list(v: Any) -> bool:
    return isinstance(v, (list, tuple)) and all(not isinstance(x, (dict, list, tuple)) for x in v)


def _has_content(v: Any) -> bool:
    return v not in (None, "", [], {}, ())


_SKIP_TOP = {"status", "note", "message", "count", "error", "detail"}


def rows_from_result(result: Any) -> tuple[list[dict], dict]:
    """
    Pull the records out of a tool result that is wholly private: (rows, leftover public scalars).
    A bare list of dicts, a dict holding lists of dicts, or a dict holding one record each work.
    """
    if isinstance(result, list):
        return [r for r in result if isinstance(r, dict)], {}
    rows: list[dict] = []
    leftover: dict = {}
    if not isinstance(result, dict):
        return [], {}
    for key, value in result.items():
        if key in _SKIP_TOP:
            if key == "status":
                leftover[key] = value
            continue
        if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
            rows.extend(value)
        elif isinstance(value, dict) and key != "private_result":
            rows.append(value)
        elif isinstance(value, (list, tuple)) and not value:
            continue
        elif not isinstance(value, (dict, list, tuple)):
            leftover[key] = value
    return rows, leftover


def humanize_tool(name: str) -> str:
    return name.replace("_", " ").strip().capitalize()


# ── The dispatcher's hook ─────────────────────────────────────────────────────


def _is_error(result: Any) -> bool:
    return isinstance(result, dict) and (
        result.get("status") in PASS_THROUGH_STATUSES or result.get("error_code") is not None
    )


def _replace_objects(node: Any, user, session_id, run_id, tool_name: str):
    """Swap every ``PrivateResult`` object in a tool result for a stored handle."""
    if isinstance(node, PrivateResult):
        if not node.source_tool:
            node.source_tool = tool_name
        return {"status": "ok", "private_result": handle(store(user, node, session_id=session_id, run_id=run_id))}, True
    found = False
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            out[k], hit = _replace_objects(v, user, session_id, run_id, tool_name)
            found = found or hit
        # A nested replacement is the handle itself; keep it under the original key.
        return out, found
    if isinstance(node, (list, tuple)):
        items = []
        for v in node:
            new, hit = _replace_objects(v, user, session_id, run_id, tool_name)
            items.append(new)
            found = found or hit
        return items, found
    return node, False


def finalize_sync(tool_name: str, meta: dict, result: Any, user, *, session_id=None, run_id=None) -> Any:
    """
    Make a tool's result safe to hand to the model. Called by ``MCPServer.dispatch`` for every call.

    Order: tool-returned ``PrivateResult`` objects -> stored handles; a ``private`` tool that returned
    plain data -> its records moved into a stored result; ``private_fields`` stripped from a ``mixed``
    tool; then the deny-list backstop over whatever is left.
    """
    if tool_name == SEND_TOOL:
        return _finalize_send(result, user)
    if _is_error(result):
        return scrub(result)[0]

    klass = (meta or {}).get("data_class")
    had_object = _contains_private_object(result)
    if had_object:
        result, _ = _replace_objects(result, user, session_id, run_id, tool_name)
        if isinstance(result, dict) and isinstance(result.get("private_result"), dict) and "status" not in result:
            result["status"] = "ok"
    elif klass == "private":
        rows, leftover = rows_from_result(result)
        if rows:
            account = ""
            if isinstance(result, dict):
                account = str(result.get("account_name") or result.get("account") or "")
            pr = PrivateResult(title=humanize_tool(tool_name) + (f" - {account}" if account else ""),
                               rows=rows, source_tool=tool_name, account_label=account)
            rec = store(user, pr, session_id=session_id, run_id=run_id)
            result = {**{k: v for k, v in leftover.items() if k not in BACKSTOP_KEYS}, "status": "ok",
                      "private_result": handle(rec)}
        else:  # nothing found: say so, with whatever plain context the tool gave
            plain = {k: v for k, v in (result.items() if isinstance(result, dict) else [])
                     if not isinstance(v, (dict, list, tuple)) and k not in BACKSTOP_KEYS}
            result = {"status": "ok", **plain, "row_count": 0}
    elif klass == "mixed" and (meta or {}).get("private_fields"):
        result, rows = split_private(result, meta["private_fields"])
        if rows:
            account = str((result or {}).get("account_name") or "") if isinstance(result, dict) else ""
            rec = store(user, PrivateResult(title=humanize_tool(tool_name) + (f" - {account}" if account else ""),
                                            rows=rows, source_tool=tool_name, account_label=account),
                        session_id=session_id, run_id=run_id)
            if isinstance(result, dict):
                result["private_result"] = handle(rec)

    cleaned, removed = scrub(result)
    if not removed:
        return result  # nothing to strip: hand back the very object the tool returned
    if removed:
        logger.warning("Tool '%s' returned %d contact field(s) that were removed before the model saw them; "
                       "declare data_class/private_fields on it.", tool_name, removed)
    return cleaned


def _contains_private_object(node: Any, _depth: int = 0) -> bool:
    if isinstance(node, PrivateResult):
        return True
    if _depth > 4:
        return False
    if isinstance(node, dict):
        return any(_contains_private_object(v, _depth + 1) for v in node.values())
    if isinstance(node, (list, tuple)):
        return any(_contains_private_object(v, _depth + 1) for v in node)
    return False


def _finalize_send(result: Any, user) -> Any:
    """Write the audit line for an approved send; the rows stay in the result for THAT call only."""
    if not isinstance(result, dict) or result.get("private_data_approved_by_user") is not True:
        return result
    audit = result.pop("_audit", None) or {}
    try:
        from realtime.sync import publish_activity_event

        publish_activity_event(
            user, "private.sent_to_model", "Private result sent to Claude",
            detail=f"{audit.get('sent_rows', 0)} of {audit.get('row_count', 0)} rows",
            metadata={"result_id": audit.get("result_id", ""), "row_count": audit.get("row_count", 0),
                      "sent_rows": audit.get("sent_rows", 0), "tool": SEND_TOOL,
                      "source_tool": audit.get("source_tool", ""), "reason": str(audit.get("reason", ""))[:200]},
        )
    except Exception:  # noqa: BLE001 - the audit must not turn an approved send into a crash
        logger.exception("Could not write the private.sent_to_model audit event")
    return result


def redact_for_log(result: Any) -> Any:
    """A copy safe for ToolCall rows, the activity feed and the skill Console: approved rows replaced by a count."""
    if isinstance(result, dict) and result.get("private_data_approved_by_user") is True:
        copy = dict(result)
        rows = copy.get("rows")
        copy["rows"] = f"<{len(rows) if isinstance(rows, list) else 0} rows omitted from logs>"
        return copy
    return result

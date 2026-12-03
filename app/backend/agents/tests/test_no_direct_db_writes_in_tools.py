"""
A standing guard: an agent tool may not write to the database (or a third party) itself.

CLAUDE.md "MCP server and agent tools" rule 2: a tool that creates or changes a user-facing record
calls the app's real endpoint through ``agents.rest_bridge`` so the agent gets exactly the app's
permissions and side effects (Airtable write-back, activity log, account/assignee rules, Google
push). ``create_action_item`` once wrote straight to the ORM and skipped all of that.

This scans the source, with no hand-kept list of tool modules: every module under the backend that
registers a tool (``mcp_server.tool`` / ``@tool``) is parsed, and every tool function - plus every
function in the same module that a tool calls, transitively - is checked for ORM writes
(``.create`` / ``.get_or_create`` / ``.update_or_create`` / ``.bulk_*`` / ``.save`` / ``.delete`` /
queryset ``.update`` / m2m ``.add`` ``.remove`` ``.set`` ``.clear`` / raw SQL). A new tool module is
covered the moment it exists. Reads stay allowed.

``ALLOWED`` is the explicit exception list ({qualified function name: reason}). It must have no
stale entries: an entry that no longer matches a write fails the build.
"""

import ast
from pathlib import Path

from django.test import SimpleTestCase

BACKEND = Path(__file__).resolve().parents[2]
SKIP_PARTS = ("/.venv/", "/migrations/", "/tests/", "/node_modules/", "/site-packages/", "/management/")

ALWAYS_WRITES = {"create", "get_or_create", "update_or_create", "bulk_create", "bulk_update",
                 "save", "delete", "executemany", "raw", "cursor"}
# Only a write when the receiver chain is a model manager / queryset (``dict.update`` is not).
QUERYSET_WRITES = {"update", "add", "remove", "set", "clear", "in_bulk_update"}
QUERYSET_MARKERS = {"objects", "_default_manager", "filter", "exclude", "all", "select_for_update",
                    "select_related", "prefetch_related", "only", "get", "first"}

# {"<module path>::<qualified function>": "why this write is legitimate"}.
ALLOWED = {
    "agents/mcp_server.py::send_sms": (
        "Outbound SMS through Twilio's client (`messages.create`). Not a database record: a third-party "
        "send, which CLAUDE.md rule 4 puts in CONFIRM_REQUIRED / OUTBOUND_TOOLS and VOICE_CONFIRM_TOOLS, "
        "and which only runs after the recipient allow-list check."
    ),
    "agents/mcp_server.py::make_phone_call": (
        "Outbound call through Twilio's client (`calls.create`). A third-party action, not a database "
        "record; gated the same way as send_sms (CONFIRM_REQUIRED, OUTBOUND_TOOLS, VOICE_CONFIRM_TOOLS)."
    ),
}


# Helpers that write on the app's behalf from outside the tool's own module. The same-module scan cannot
# see inside them, so a tool module may not import them at all: call the endpoint that uses them.
WRITER_IMPORT_FRAGMENTS = ("write_back", "write_week", "sync_meeting_notes_from_email", "mirror_action_item",
                           "push_action_item", "google_calendar_gateway")


def _tool_decorated(fn) -> bool:
    for dec in fn.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        text = ast.unparse(target)
        if text.endswith("mcp_server.tool") or text == "tool":
            return True
    return False


def _chain(node) -> list[str]:
    """Names along a receiver expression: ``A.objects.filter(x).first()`` -> [..., 'objects', 'filter', 'first']."""
    names = []
    while True:
        if isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Attribute):
            names.append(node.attr)
            node = node.value
        elif isinstance(node, ast.Name):
            names.append(node.id)
            break
        else:
            break
    return names


def _functions(tree):
    """(qualified name, node) for every function; nested ones are qualified by their parents."""
    out = []

    def visit(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}{child.name}"
                out.append((name, child))
                visit(child, name + ".")
            elif isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")
            else:
                visit(child, prefix)

    visit(tree, "")
    return out


def _calls_by_name(fn) -> set[str]:
    """Names a function calls *or hands on* (``run_in_executor(None, _create)`` runs ``_create``)."""
    names = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            names.add(node.id)
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) \
                and node.value.id in ("self", "cls"):
            names.add(node.attr)
    return names


def tool_modules():
    """Every backend module that registers an agent tool, discovered from the source."""
    mods = []
    for path in sorted(BACKEND.rglob("*.py")):
        rel = path.relative_to(BACKEND).as_posix()
        if any(part in "/" + rel for part in SKIP_PARTS):
            continue
        text = path.read_text()
        if "mcp_server.tool" not in text and "mcp.tool" not in text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        funcs = _functions(tree)
        if any(_tool_decorated(fn) for _, fn in funcs):
            mods.append((rel, funcs))
    return mods


def scan(modules=None):
    """Return ({"path::qualname": [(line, verb)...]} of offending writes, set of tool-reachable keys)."""
    offenders, reachable_keys = {}, set()
    for rel, funcs in modules if modules is not None else tool_modules():
        by_short = {}
        for qual, fn in funcs:
            by_short.setdefault(fn.name, []).append((qual, fn))
        seen, stack = set(), [(q, f) for q, f in funcs if _tool_decorated(f)]
        while stack:
            qual, fn = stack.pop()
            if qual in seen:
                continue
            seen.add(qual)
            for name in _calls_by_name(fn):
                stack.extend(by_short.get(name, []))
        nodes = dict(funcs)
        for qual in seen:
            key = f"{rel}::{qual}"
            reachable_keys.add(key)
            writes = _write_calls_own(nodes[qual])
            if writes:
                offenders[key] = writes
    return offenders, reachable_keys


def _write_calls_own(fn):
    """Writes in `fn` excluding nested function bodies that are reported under their own name."""
    nested = {id(n) for n in ast.walk(fn) if n is not fn and isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    found = []
    # Nested helpers called from this function are scanned as their own reachable function; but nested
    # functions are also part of this body, so attribute each write to its innermost function.
    def walk(node, owner_is_fn):
        for child in ast.iter_child_nodes(node):
            if id(child) in nested:
                continue
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
                attr = child.func.attr
                receiver = set(_chain(child.func.value))
                if attr in ALWAYS_WRITES or (attr in QUERYSET_WRITES and receiver & QUERYSET_MARKERS):
                    found.append((child.lineno, attr))
            walk(child, owner_is_fn)

    walk(fn, True)
    return found


def _parent_covered(key, allowed):
    """A nested function (``send_sms._send``) is covered by its enclosing function's entry."""
    parts = key.split("::")[1].split(".")
    path = key.split("::")[0]
    return any(f"{path}::{'.'.join(parts[:i])}" in allowed for i in range(1, len(parts) + 1))


class NoDirectDbWritesInToolsTests(SimpleTestCase):
    def test_the_scan_finds_the_tool_modules_on_its_own(self):
        rels = {rel for rel, _ in tool_modules()}
        for expected in ("agents/mcp_server.py", "agents/record_tools.py", "agents/people_tools.py",
                         "agents/profile_tools.py", "salesforce_sync/agent_tools.py"):
            self.assertIn(expected, rels)

    def test_no_tool_writes_through_the_orm(self):
        offenders, _ = scan()
        bad = {k: v for k, v in offenders.items() if not _parent_covered(k, ALLOWED)}
        lines = [f"{k}: " + ", ".join(f".{verb}() line {ln}" for ln, verb in v) for k, v in sorted(bad.items())]
        self.assertEqual(
            lines, [],
            "An agent tool (or a helper it calls) writes to the database or a third party directly:\n  "
            + "\n  ".join(lines)
            + "\nCall the app's real endpoint with agents.rest_bridge.call(...) + rest_bridge.check(...) "
              "instead (CLAUDE.md, MCP rule 2). A genuine non-record exception needs a reasoned entry in ALLOWED.",
        )

    def test_tool_modules_do_not_import_out_of_module_writers(self):
        bad = []
        for rel, _ in tool_modules():
            tree = ast.parse((BACKEND / rel).read_text())
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    names = [getattr(node, "module", None) or ""] + [a.name for a in node.names]
                    for n in names:
                        if any(frag in n for frag in WRITER_IMPORT_FRAGMENTS):
                            bad.append(f"{rel}:{node.lineno} imports {n}")
        self.assertEqual(bad, [], "Tools must call the app's endpoint, not import its writers:\n  " + "\n  ".join(bad))

    def test_the_allow_list_has_no_stale_entries(self):
        offenders, reachable = scan()
        for key, reason in ALLOWED.items():
            self.assertTrue(reason.strip(), f"{key} has no documented reason")
            self.assertIn(key, reachable, f"{key} is allow-listed but no such tool function exists any more")
            covered = [k for k in offenders if k == key or k.startswith(key + ".")]
            self.assertTrue(covered, f"{key} is allow-listed but performs no write; remove the entry")

    def test_the_scanner_catches_a_write_in_a_tool_and_in_its_helper(self):
        src = (
            "@mcp_server.tool(group='x')\n"
            "async def t():\n"
            "    Thing.objects.create(a=1)\n"
            "@mcp_server.tool(group='x')\n"
            "async def u():\n"
            "    return _helper()\n"
            "def _helper():\n"
            "    obj.save()\n"
            "@mcp_server.tool(group='x')\n"
            "async def v():\n"
            "    Thing.objects.filter(pk=1).update(a=2)\n"
            "@mcp_server.tool(group='x')\n"
            "async def ok():\n"
            "    d = {}\n    d.update(a=1)\n    return Thing.objects.filter(pk=1).first()\n"
        )
        funcs = _functions(ast.parse(src))
        offenders, _ = scan([("fake.py", funcs)])
        self.assertEqual(set(offenders), {"fake.py::t", "fake.py::_helper", "fake.py::v"})

    def test_a_write_in_a_nested_executor_function_is_attributed_and_caught(self):
        src = (
            "@mcp_server.tool(group='x')\n"
            "async def t():\n"
            "    def _do():\n"
            "        Thing(a=1).save()\n"
            "    return _do()\n"
        )
        offenders, _ = scan([("fake.py", _functions(ast.parse(src)))])
        self.assertIn("fake.py::t._do", offenders)

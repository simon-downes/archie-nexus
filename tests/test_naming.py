"""Naming guard: asyncio handles are not named after "task" (plan 114).

``task`` is reserved for Archie's own task concept, so an ``asyncio.Task`` handle is named for
what it does (``heartbeat``, ``title_jobs``, ``relays``). See CONTRIBUTING.md, "Naming".

The check is static and catches the usual ways the old style comes back:

- a name, attribute or subscript target assigned from an expression containing
  ``create_task(...)`` or ``ensure_future(...)``;
- ``<collection>.add(...)``/``.append(...)`` called with such an expression;
- a variable, attribute or parameter annotated with ``asyncio.Task``;
- ``from asyncio import Task``, which would hide which ``Task`` a module means.

It doesn't follow values through unannotated loop variables or function returns.
"""

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKIP_PARTS = {"__pycache__", ".git", ".venv", ".venv-archie", "node_modules", "_research"}
# Paths renamed so far (plan 114 widens this each milestone, then removes it).
SCANNED = (
    "orchestrator",
    "tests/test_session_tracker.py",
    "tests/test_sessions_feed.py",
    "tests/test_login_web.py",
    "tests/test_orchestrator_metrics.py",
    "tests/test_session_location.py",
    "agent",
    "tests/fake_kiro.py",
    "tests/test_agent_shutdown.py",
    "tests/test_exec_tool.py",
    "tests/test_exec_tools.py",
    "tests/test_harness.py",
    "tests/test_host_config.py",
    "tests/test_kiro_harness.py",
    "tests/test_question_tool.py",
)

_HANDLE_CALLS = {"create_task", "ensure_future"}
_COLLECTION_ADDS = {"add", "append"}
# Matches ``task``, ``tasks``, ``_tasks``, ``title_task``, ``task_positions``; not ``subtask``.
_TASK_WORD = re.compile(r"(?:^|_)tasks?(?:$|_)", re.IGNORECASE)
_ASYNCIO_TASK = re.compile(r"\basyncio\.Task\b")


def _python_files():
    for path in sorted(ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT)
        if SKIP_PARTS.isdisjoint(relative.parts) and str(relative).startswith(SCANNED):
            yield path


def _makes_handle(node: ast.AST) -> bool:
    """Whether ``node`` contains a ``create_task``/``ensure_future`` call."""
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            func = child.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if name in _HANDLE_CALLS:
                return True
    return False


def _target_names(target: ast.AST):
    """Yield the identifier a target binds: ``x``, ``self.x``, ``self.x[key]``, tuple items."""
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, ast.Attribute):
        yield target.attr
    elif isinstance(target, ast.Subscript):
        yield from _target_names(target.value)
    elif isinstance(target, ast.Starred):
        yield from _target_names(target.value)
    elif isinstance(target, ast.Tuple | ast.List):
        for element in target.elts:
            yield from _target_names(element)


def _is_asyncio_task(annotation: ast.AST | None) -> bool:
    return annotation is not None and bool(_ASYNCIO_TASK.search(ast.unparse(annotation)))


def violations(source: str, filename: str = "<string>") -> list[str]:
    """Return ``<line>: <name>`` for each asyncio handle named after "task" in ``source``."""
    found: list[tuple[int, str]] = []

    def check(node: ast.AST, names) -> None:
        found.extend((node.lineno, name) for name in names if _TASK_WORD.search(name))

    for node in ast.walk(ast.parse(source, filename)):
        match node:
            case ast.Assign(targets=targets, value=value) if _makes_handle(value):
                for target in targets:
                    check(node, _target_names(target))
            case ast.AnnAssign(target=target, annotation=annotation, value=value) if (
                _is_asyncio_task(annotation) or (value is not None and _makes_handle(value))
            ):
                check(node, _target_names(target))
            case ast.NamedExpr(target=target, value=value) if _makes_handle(value):
                check(node, _target_names(target))
            case ast.arg(annotation=annotation) if _is_asyncio_task(annotation):
                check(node, [node.arg])
            case ast.Call(func=ast.Attribute(attr=method, value=receiver), args=args) if (
                method in _COLLECTION_ADDS and any(_makes_handle(arg) for arg in args)
            ):
                check(node, _target_names(receiver))
            case ast.ImportFrom(module="asyncio", names=aliases) if any(
                alias.name == "Task" for alias in aliases
            ):
                found.append((node.lineno, "from asyncio import Task"))
    return [f"{line}: {name}" for line, name in sorted(found)]


@pytest.mark.parametrize(
    "source",
    [
        "task = asyncio.create_task(run())",
        "self._title_tasks[key] = asyncio.create_task(run())",
        "tasks = [asyncio.create_task(run(i)) for i in range(3)]",
        "metrics_task = loop.create_task(run())",
        "pending = asyncio.ensure_future(run()); task = asyncio.ensure_future(run())",
        "self._tasks: dict[str, asyncio.Task] = {}",
        "def done(task: asyncio.Task) -> None: ...",
        "self._background.add(asyncio.create_task(run())); self._tasks.add(asyncio.create_task(x))",
        "if (task := asyncio.create_task(run())): ...",
        "from asyncio import Task",
        "a, task = 1, asyncio.create_task(run())",
    ],
)
def test_flags_task_named_handles(source: str) -> None:
    assert violations(source)


@pytest.mark.parametrize(
    "source",
    [
        "relay = asyncio.create_task(run())",
        "self._title_jobs[key] = asyncio.create_task(run())",
        "subtask = asyncio.create_task(run())",
        "self._background: set[asyncio.Task] = set()",
        "def done(job: asyncio.Task) -> None: ...",
        "task = {'agent': 'default', 'prompt': 'hi', 'tier': 'light'}",
        "tasks = item.get('tasks')",
        "self._background.add(asyncio.create_task(run()))",
    ],
)
def test_allows_role_named_handles_and_other_tasks(source: str) -> None:
    assert violations(source) == []


def test_no_task_named_asyncio_handles() -> None:
    problems = []
    for path in _python_files():
        relative = path.relative_to(ROOT)
        problems.extend(f"{relative}:{v}" for v in violations(path.read_text(), str(relative)))
    assert problems == [], "asyncio handles named after 'task':\n" + "\n".join(problems)

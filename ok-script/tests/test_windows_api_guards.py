"""Guard rails against Windows-only APIs leaking into the macOS runtime path.

The macOS port works only while every Windows-only call sits behind a platform
check. A single unguarded ``ctypes.windll`` access is enough to break a feature
at runtime (it raised AttributeError from the Qt main window and again from the
single-instance mutex before they were fixed), and an unguarded ``import win32``
silently drops a whole task from the registry.

These tests scan the source with the AST so a regression fails here instead of on
the user's machine.
"""

import ast
import sys
import unittest
from pathlib import Path

OK_SCRIPT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = OK_SCRIPT_ROOT.parent

WINDOWS_PLATFORM_STRINGS = {'win32', 'nt'}
MAC_PLATFORM_STRINGS = {'darwin'}

# Modules that only exist to implement Windows behaviour. Everything they do is
# unreachable on macOS because nothing imports them there.
WINDOWS_ONLY_MODULES = {
    'ok/alas/platform_windows.py',
    'ok/device/capture_methods/bitblt.py',
    'ok/device/capture_methods/bitblt_utils.py',
    'ok/device/capture_methods/desktop_duplication.py',
    'ok/device/capture_methods/hwnd_window.py',
    'ok/device/capture_methods/nemu_ipc.py',
    'ok/device/capture_methods/windows_graphics.py',
    'ok/device/interaction_methods/genshin.py',
    'ok/device/interaction_methods/post_message.py',
    'ok/device/interaction_methods/pydirect.py',
    'ok/device/interaction_methods/pynput.py',
    'ok/notification/system.py',
    'ok/notification/windows_messenger.py',
    'ok/rotypes/winstring.py',
    'ok/third_party/paperclip.py',
    'ok/ui/overlay/win32_gdi.py',
    'ok/ui/qt/debug/OverlayWidget.py',
    'ok/ui/qt/tasks/RecordScript.py',
    'ok/ui/qt/tasks/schedule_index_sync.py',
    'ok/ui/web/app.py',
    'ok/ui/web/server.py',
    'ok/util/print_hwnd.py',
    'ok/util/windows_schedule.py',
    # Windows-specific application code.
    'ok-ww/src/task/MultiAccountDailyTask.py',
}

SCAN_ROOTS = (
    (OK_SCRIPT_ROOT, 'ok'),
    (REPO_ROOT, 'ok-ww/src'),
    (REPO_ROOT, 'ok-ww/config.py'),
)


def iter_source_files():
    for base, root in SCAN_ROOTS:
        path = base / root
        if path.is_file():
            yield path, root
        elif path.is_dir():
            for child in sorted(path.rglob('*.py')):
                yield child, str(child.relative_to(base))


def platform_strings(node) -> set[str]:
    """Collect the platform literals compared anywhere inside a test expression."""
    found: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            found.add(child.value.lower())
    return found


def is_windows_guard(test, body_contains_node: bool) -> bool:
    """True when the if/else branch that contains the node is the Windows branch."""
    strings = platform_strings(test)
    if not (strings & WINDOWS_PLATFORM_STRINGS):
        return False
    # ``if sys.platform == "win32":`` -> the body is the Windows branch.
    is_equality = any(
        isinstance(node, ast.Compare)
        and isinstance(node.ops[0], ast.Eq)
        for node in ast.walk(test)
        if isinstance(node, ast.Compare)
    )
    return is_equality == body_contains_node


def in_windows_branch(ancestors) -> bool:
    """Walk the ancestor chain looking for a platform guard around the node.

    ``ancestors`` is ordered innermost first (the node's direct parent leads), so
    when an ``ast.If`` is reached the previously visited entry is the branch child
    on the path towards the node.
    """
    child = None
    for parent in ancestors:
        if child is not None and isinstance(parent, ast.If):
            if child in parent.body and is_windows_guard(parent.test, True):
                return True
            if child in parent.orelse and is_windows_guard(parent.test, False):
                return True
        child = parent
    return False


def has_early_windows_guard(function: ast.AST, line: int) -> bool:
    """Detect an early return that keeps non-Windows callers away from the node.

    Both shapes are accepted:

    * ``if sys.platform != 'win32': return ...`` (Windows-only body)
    * ``if sys.platform == 'darwin': ...; return ...`` (macOS handled first)
    """
    if function is None:
        return False
    for node in ast.walk(function):
        if not isinstance(node, ast.If) or node.lineno > line:
            continue
        strings = platform_strings(node.test)
        if not strings & (WINDOWS_PLATFORM_STRINGS | MAC_PLATFORM_STRINGS):
            continue
        comparisons = [child for child in ast.walk(node.test) if isinstance(child, ast.Compare)]
        is_windows_early_return = any(
            isinstance(compare.ops[0], (ast.NotEq, ast.IsNot)) for compare in comparisons
        )
        is_macos_early_return = (
            strings & MAC_PLATFORM_STRINGS
            and any(isinstance(compare.ops[0], ast.Eq) for compare in comparisons)
        )
        if (is_windows_early_return or is_macos_early_return) and any(
            isinstance(child, (ast.Return, ast.Raise)) for child in node.body
        ):
            return True
    return False


def unguarded_windll_usages(path: Path, tree: ast.AST):
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    for node in ast.walk(tree):
        if not (isinstance(node, ast.Attribute) and node.attr == 'windll'):
            continue
        ancestors = []
        current = node
        function = None
        while current in parents:
            current = parents[current]
            ancestors.append(current)
            if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
                function = current
        if in_windows_branch(ancestors) or has_early_windows_guard(function, node.lineno):
            continue
        yield node.lineno


@unittest.skipIf(sys.platform == 'win32', 'macOS port guard checks')
class TestWindowsApiGuards(unittest.TestCase):

    def test_no_unguarded_windll_access_outside_windows_only_modules(self):
        problems = []
        for path, relative in iter_source_files():
            if relative in WINDOWS_ONLY_MODULES:
                continue
            try:
                tree = ast.parse(path.read_text(encoding='utf-8'))
            except SyntaxError as error:  # pragma: no cover - malformed source
                problems.append(f'{relative}: cannot parse ({error})')
                continue
            for line in unguarded_windll_usages(path, tree):
                problems.append(f'{relative}:{line}')
        self.assertEqual(
            [], problems,
            'ctypes.windll is used without a macOS platform guard:\n  '
            + '\n  '.join(problems)
            + '\nEither guard the call with `if sys.platform == "win32"` / an early '
              'return, or add the module to WINDOWS_ONLY_MODULES when nothing '
              'imports it on macOS.'
        )

    def test_scan_covers_the_expected_roots(self):
        files = {relative for _, relative in iter_source_files()}
        self.assertIn('ok/util/process.py', files)
        self.assertIn('ok/device/DeviceManager.py', files)
        self.assertIn('ok/ui/qt/MainWindow.py', files)
        self.assertTrue(any(f.startswith('ok-ww/src/task/') for f in files))

"""兼容边界与内部导入规范的离线检查。"""
import ast
import importlib
from pathlib import Path
import unittest


ALIASES = {
    'agent': 'core.agent', 'cli': 'interfaces.cli',
    'context_budget': 'core.context_budget',
    'context_compression': 'core.context_compression',
    'session_memory': 'storage.session_memory', 'trace': 'storage.trace',
}


class ArchitectureTests(unittest.TestCase):
    def test_legacy_modules_share_implementation(self):
        for old, new in ALIASES.items():
            if old == "session_memory":
                continue
            with self.subTest(module=old):
                self.assertIs(importlib.import_module('src.xinjue.' + old),
                              importlib.import_module('src.xinjue.' + new))
        from src.xinjue.session_memory import with_retrieved_context, validate_messages
        from src.xinjue.core.request_context import with_retrieved_context as canonical
        from src.xinjue.messages import validate_messages as validate
        self.assertIs(with_retrieved_context, canonical)
        self.assertIs(validate_messages, validate)
        from src.xinjue.session_memory import Session
        from src.xinjue.storage.session_memory import Session as CanonicalSession
        self.assertIs(Session, CanonicalSession)

    def test_internal_imports_and_patch_targets_use_canonical_paths(self):
        root = Path(__file__).resolve().parents[1]
        paths = list((root / 'src/xinjue').rglob('*.py')) + list((root / 'tests').glob('*.py'))
        for path in paths:
            if path.resolve() == Path(__file__).resolve():
                continue  # 仅此文件有意覆盖旧导入。
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                targets = []
                if isinstance(node, ast.Import):
                    targets = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    targets = [node.module or '']
                    if node.module == 'src.xinjue':
                        targets += ['src.xinjue.' + a.name for a in node.names]
                elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                    targets = [node.value]
                for target in targets:
                    for old in ALIASES:
                        legacy = 'src.xinjue.' + old
                        self.assertFalse(target == legacy or target.startswith(legacy + '.'),
                                         f'{path}:{node.lineno}: {target}')

    def test_layer_boundaries_include_relative_imports(self):
        root = Path(__file__).resolve().parents[1] / 'src/xinjue'
        forbidden = {'core': {'storage', 'application', 'interfaces'},
                     'storage': {'core', 'application', 'interfaces'},
                     'interfaces': {'storage', 'core', 'knowledge'},
                     'knowledge': {'storage', 'core', 'application', 'interfaces', 'tools', 'models'}}
        for layer, blocked in forbidden.items():
            for path in (root / layer).rglob('*.py'):
                package = 'src.xinjue.' + '.'.join(path.relative_to(root).parts[:-1])
                for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                    names = []
                    if isinstance(node, ast.ImportFrom):
                        name = node.module or ''
                        if node.level:
                            name = importlib.util.resolve_name('.' * node.level + name, package)
                        names = [name] + [name + '.' + alias.name for alias in node.names]
                    elif isinstance(node, ast.Import):
                        names = [alias.name for alias in node.names]
                    for name in names:
                        for other in blocked:
                            prefix = 'src.xinjue.' + other
                            self.assertFalse(name == prefix or name.startswith(prefix + '.'),
                                             f'{path}:{node.lineno}: {name}')

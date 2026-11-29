"""Check dependency direction and the stage IDs shared by the API and browser."""
import ast
from graphlib import TopologicalSorter
from html.parser import HTMLParser
from importlib.util import resolve_name
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


def imports_in(module, source, package):
    """Include both 'from package import module' and relative imports."""
    imports = set()
    for node in ast.walk(source):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            imports.add(base)
            imports.update(f"{base}.{alias.name}" for alias in node.names)
    return imports - {module}


class StageCards(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stages = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "agent-card" in attrs.get("class", "").split():
            self.stages.append(attrs.get("id", ""))


class ArchitectureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.imports = {}
        cls.agents = set()
        for path in (ROOT / "backend").rglob("*.py"):
            # Scan source, including package initializers, without importing the app or credentials.
            relative = path.relative_to(ROOT).with_suffix("")
            module = ".".join(relative.parts)
            package = module.rpartition(".")[0]
            if path.name == "__init__.py":
                module = package
            tree = ast.parse(path.read_text(), filename=str(path))
            cls.imports[module] = imports_in(module, tree, package)
            if package == "backend.agents" and any(isinstance(n, ast.FunctionDef) and n.name == "run" for n in tree.body):
                cls.agents.add(module)

    def test_backend_has_no_import_cycles(self):
        self.assertIn("backend.main", self.imports)
        graph = {module: names & self.imports.keys() for module, names in self.imports.items()}
        tuple(TopologicalSorter(graph).static_order())

    def test_core_is_independent_and_only_pipeline_coordinates_agents(self):
        for module in ("backend.production", "backend.artifacts", "backend.jobs"):
            with self.subTest(module=module):
                allowed = {"backend", "backend.production", "backend.artifacts"} if module == "backend.jobs" else set()
                self.assertFalse((self.imports[module] & self.imports.keys()) - allowed)
                external = {name.split(".")[0] for name in self.imports[module]}
                self.assertFalse(external & {"fastapi", "starlette", "requests", "pydantic", "dotenv", "uvicorn"})
        for module, imports in self.imports.items():
            with self.subTest(module=module):
                if module in self.agents:
                    libraries = {name.split(".")[0] for name in imports}
                    self.assertFalse(libraries & {"fastapi", "starlette", "requests", "uvicorn"})
                    self.assertFalse(imports & {"backend.main", "backend.jobs", "backend.pipeline",
                                                "backend.config.api_session"})
                if module not in {"backend.pipeline", "backend.test_minimax"}:
                    self.assertFalse(imports & (self.agents | {"backend.agents"}))
        self.assertEqual(self.imports["backend.pipeline"] & self.agents, self.agents)

    def test_browser_has_one_card_per_agent(self):
        cards = StageCards()
        cards.feed((ROOT / "frontend/index.html").read_text())
        self.assertIn("backend.agents.editor", self.agents)
        self.assertCountEqual(cards.stages, ["stage-" + name.rsplit(".", 1)[-1] for name in self.agents])

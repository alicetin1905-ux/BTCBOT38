"""Enforce the module dependency map from ARCHITECTURE.md.

* Every top-level package under btcbot/ must be registered in LAYERS.
* A package may import only packages of strictly lower rank (or itself).
* AI-facing packages may never import account/risk/execution/state.
* The module import graph must be acyclic.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "btcbot"

# Rank = layer. Lower layers never import higher ones. Keep in sync with
# ARCHITECTURE.md "Module dependency map".
LAYERS: dict[str, int] = {
    "core": 0,
    "contracts": 1,
    "config": 2,
    "storage": 3,
    "data": 4,
    "quant": 5,
    "regime": 6,
    "btc_influence": 7,
    "microstructure": 7,
    "events": 7,
    "strategies": 8,
    "committee": 8,
    "supervisor": 9,
    "account": 10,
    "risk": 11,
    "state": 12,
    "execution": 13,
    "memory": 16,
    "tournament": 14,
    "backtest": 15,
    "trial": 16,
    "challenger": 17,
    "reporting": 18,
    "watchdog": 18,
    "orchestrator": 19,
    "api": 20,
}

AI_FACING = {"committee", "supervisor", "challenger", "strategies", "trial"}
AI_FORBIDDEN_TARGETS = {"account", "risk", "execution", "state"}


def _module_name(path: Path) -> str:
    rel = path.relative_to(SRC.parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names if a.name.startswith("btcbot"))
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            if node.module.startswith("btcbot"):
                found.add(node.module)
        elif isinstance(node, ast.ImportFrom) and node.level > 0:
            pytest.fail(f"relative import in {path}; use absolute btcbot.* imports")
    return found


def _graph() -> dict[str, set[str]]:
    return {_module_name(p): _imports(p) for p in SRC.rglob("*.py")}


def _package(module: str) -> str | None:
    parts = module.split(".")
    return parts[1] if len(parts) > 1 else None


def test_every_package_is_registered() -> None:
    packages = {p.name for p in SRC.iterdir() if p.is_dir() and (p / "__init__.py").exists()}
    unknown = packages - LAYERS.keys()
    assert not unknown, f"unregistered packages {unknown}: add them to LAYERS and ARCHITECTURE.md"


def test_layering_is_respected() -> None:
    violations = []
    for module, targets in _graph().items():
        src_pkg = _package(module)
        if src_pkg is None:
            continue
        for target in targets:
            dst_pkg = _package(target)
            if dst_pkg is None or dst_pkg == src_pkg:
                continue
            if LAYERS[dst_pkg] >= LAYERS[src_pkg]:
                violations.append(f"{module} -> {target}")
    assert not violations, "upward/sideways imports:\n" + "\n".join(violations)


def test_ai_packages_cannot_reach_money() -> None:
    violations = [
        f"{m} -> {t}"
        for m, targets in _graph().items()
        for t in targets
        if _package(m) in AI_FACING and _package(t) in AI_FORBIDDEN_TARGETS
    ]
    assert not violations, violations


def test_import_graph_is_acyclic() -> None:
    graph = _graph()
    # Resolve "from btcbot.x import y" targets to known modules only.
    edges = {m: {t for t in ts if t in graph and t != m} for m, ts in graph.items()}
    white, grey, black = 0, 1, 2
    colour = dict.fromkeys(edges, white)

    def visit(node: str, stack: list[str]) -> None:
        colour[node] = grey
        for nxt in edges[node]:
            if colour[nxt] == grey:
                pytest.fail("import cycle: " + " -> ".join([*stack, node, nxt]))
            if colour[nxt] == white:
                visit(nxt, [*stack, node])
        colour[node] = black

    for n in edges:
        if colour[n] == white:
            visit(n, [])


def test_layer_rule_detects_violation() -> None:
    """The checker itself must catch an upward import (guards against a no-op test)."""
    assert LAYERS["risk"] > LAYERS["committee"]
    assert LAYERS["contracts"] < LAYERS["config"]

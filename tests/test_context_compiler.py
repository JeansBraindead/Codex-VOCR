from __future__ import annotations

import json
import subprocess
from pathlib import Path

from vocr import context
from vocr.config import Paths


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _repo(root: Path) -> Paths:
    # checkout.ts uses computeTax (defined in a lexically unrelated file, no resolvable import);
    # checkout_banner.ts is lexically similar but unrelated.
    _write(root, "web/checkout.ts", "export function checkoutCart(cart) {\n  return computeTax(cart.total);\n}\n")
    _write(root, "web/rates.ts", "export function computeTax(amount) {\n  return amount * 0.19;\n}\n")
    _write(root, "web/checkout_banner.ts", "export function showBanner() {\n  return 'checkout soon';\n}\n")
    for i in range(6):
        _write(root, f"web/misc{i}.ts", f"export function filler{i}() {{\n  return {i};\n}}\n")
    _write(root, "src/shop/__init__.py", "")
    _write(root, "src/shop/orders.py", "def place_order(order):\n    return Ledger().record(order)\n")
    _write(root, "src/shop/ledger.py", "class Ledger:\n    def record(self, item):\n        return item\n")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    return Paths(root)


def test_reference_edges_and_fields(tmp_path: Path) -> None:
    paths = _repo(tmp_path)
    graph = context.refresh_graph(paths)
    by_path = {n.path: n for n in graph.nodes}
    assert "computeTax" in by_path["web/checkout.ts"].refs
    assert by_path["web/rates.ts"].defs == ["computeTax"]
    assert {"Ledger", "record"} <= set(by_path["src/shop/ledger.py"].defs)
    assert {"Ledger", "record"} <= set(by_path["src/shop/orders.py"].refs)
    assert all(e.kind == "import" for e in graph.edges)  # ref edges are derived, not persisted
    refs = {(e.source, e.target): e.weight for e in context._reference_edges(graph.nodes)}
    assert refs[("web/checkout.ts", "web/rates.ts")] == 1.0
    assert refs[("src/shop/orders.py", "src/shop/ledger.py")] == 2.0  # Ledger + record


def test_pagerank_prefers_definer_over_lexical_lookalike(tmp_path: Path) -> None:
    paths = _repo(tmp_path)
    ranked = context.select_files(paths, "checkout cart", files=2)
    assert ranked == ["web/checkout.ts", "web/rates.ts"]
    pack = context.build_context_pack(paths, "checkout cart", files=2)
    assert context.slice_files(pack) == ["web/checkout.ts", "web/rates.ts"]
    assert "- web/rates.ts (1-hop)" in pack


def test_scope_and_boosts_seed_ranking(tmp_path: Path) -> None:
    paths = _repo(tmp_path)
    ranked = context.select_files(paths, "checkout", scope=["src/shop/**"], files=4)
    assert "src/shop/orders.py" in ranked and "src/shop/ledger.py" in ranked
    boosted = context.select_files(paths, "checkout", files=3, boosts={"web/misc3.ts": 50.0})
    assert boosted[0] == "web/misc3.ts"
    assert context.select_files(paths, "zzzunknownzzz") == []
    assert context.select_files(paths, "checkout", files=3) == context.select_files(paths, "checkout", files=3)


def test_expand_symbols(tmp_path: Path) -> None:
    paths = _repo(tmp_path)
    assert context.expand_symbols(paths, ["computeTax"]) == ["web/rates.ts"]
    assert context.expand_symbols(paths, ["def record", "Ledger.record"]) == ["src/shop/ledger.py"]
    assert context.expand_symbols(paths, ["web/checkout.ts", "computeTax", "nope"]) == [
        "web/checkout.ts",
        "web/rates.ts",
    ]
    assert context.expand_symbols(paths, ["shop/orders.py"]) == ["src/shop/orders.py"]


def test_old_graph_without_refs_loads_and_reparses(tmp_path: Path) -> None:
    paths = _repo(tmp_path)
    graph = context.refresh_graph(paths)
    raw = json.loads(paths.graph.read_text(encoding="utf-8"))
    for node in raw["nodes"]:
        node.pop("refs"), node.pop("defs")
    for edge in raw["edges"]:
        edge.pop("kind"), edge.pop("weight")
    raw["edges"] = [e for e in raw["edges"] if (e["source"], e["target"]) != ("web/checkout.ts", "web/rates.ts")]
    paths.graph.write_text(json.dumps(raw), encoding="utf-8")
    old = context.load_graph(paths)
    assert old is not None and all(n.refs is None for n in old.nodes)
    assert all(e.kind == "import" for e in old.edges)
    assert context.refresh_graph(paths) == graph


def test_slice_files_parses_entries_only() -> None:
    text = "HEADER\nQuery: q\n- a/b.py (seed): x\n    1: code\n- c d.py (graph): y\n- keine passenden Dateien\n\n- memo.py (seed): z"
    assert context.slice_files(text) == ["a/b.py"]

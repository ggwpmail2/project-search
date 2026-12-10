from contextlib import closing

import project_search as ps


def _index_files(tmp_path, monkeypatch, files, kinds=("wiki",)):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"
    root.mkdir()
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    cfg = ps.default_config("p", str(root), list(kinds))
    ps.update(cfg)
    return cfg


def test_wiki_graph_links_and_resolution(tmp_path, monkeypatch, fake_model):
    cfg = _index_files(
        tmp_path,
        monkeypatch,
        {
            "a.md": "# A\n[[b]] [[sub/c|C]] [[nope]] [d](d.md) [[b]] [[a]] [[same]]",
            "b.md": "# B\n[[a]]",
            "sub/c.md": "# C\n",
            "d.md": "# D\n",
            "sub/same.md": "# Same\n",
            "other/same.md": "# Same\n",
        },
    )

    graph = ps.graph(cfg, "wiki")

    assert graph["type"] == "wiki"
    assert {node["id"] for node in graph["nodes"]} == {
        "a.md",
        "b.md",
        "sub/c.md",
        "d.md",
    }
    assert {
        (edge["source"], edge["target"]): edge["weight"] for edge in graph["edges"]
    } == {
        ("a.md", "b.md"): 2,
        ("a.md", "sub/c.md"): 1,
        ("a.md", "d.md"): 1,
        ("b.md", "a.md"): 1,
    }
    assert all(
        node["file"] == node["id"] and node["label"] and node["kind"] == "wiki"
        for node in graph["nodes"]
    )


def test_wiki_graph_includes_text_kind_md(tmp_path, monkeypatch, fake_model):
    cfg = _index_files(
        tmp_path, monkeypatch, {"a.md": "[[b]]", "b.md": "x"}, kinds=("text",)
    )

    graph = ps.graph(cfg, "wiki")

    assert graph["edges"] == [{"source": "a.md", "target": "b.md", "weight": 1}]
    assert {node["kind"] for node in graph["nodes"]} == {"text"}


def test_wiki_graph_counts_link_in_overlapping_chunks_once(
    tmp_path, monkeypatch, fake_model
):
    lines = ["x" * 49] * 120
    lines[20] = "x" * 44 + "[[b]]"
    cfg = _index_files(tmp_path, monkeypatch, {"a.md": "\n".join(lines), "b.md": "B"})

    with closing(ps.db_for(cfg, readonly=True)) as db:
        chunks = db.execute(
            "select l1, l2, body from chunks where path='a.md' order by l1"
        ).fetchall()
    assert len(chunks) >= 2
    assert sum(l1 <= 21 <= l2 and "[[b]]" in body for l1, l2, body in chunks) == 2
    assert ps.graph(cfg)["edges"] == [{"source": "a.md", "target": "b.md", "weight": 1}]


def test_wiki_graph_keeps_distinct_links_after_trimmed_overlap(
    tmp_path, monkeypatch, fake_model
):
    lines = ["x" * 150] * 7 + ["", "x" * 243 + "[[b]]", "[[b]]"]
    cfg = _index_files(tmp_path, monkeypatch, {"a.md": "\n".join(lines), "b.md": "B"})

    assert ps.graph(cfg)["edges"] == [{"source": "a.md", "target": "b.md", "weight": 2}]


def test_wiki_graph_keeps_links_from_full_line_after_truncated_overlap(
    tmp_path, monkeypatch, fake_model
):
    lines = ["x" * 150] * 7 + ["[[b]]" + "x" * 1600 + "[[b]]", "end"]
    cfg = _index_files(tmp_path, monkeypatch, {"a.md": "\n".join(lines), "b.md": "B"})

    assert ps.graph(cfg)["edges"] == [{"source": "a.md", "target": "b.md", "weight": 2}]


def test_wiki_graph_preserves_resolution_precedence(tmp_path, monkeypatch, fake_model):
    cfg = _index_files(
        tmp_path,
        monkeypatch,
        {
            "notes/a.md": "[[local]] [[root.md]] [[unique]] [[deep/target]] [[deep/ambiguous]]",
            "notes/local.md": "Local",
            "other/local.md": "Other local",
            "root.md": "Root",
            "other/unique.md": "Unique",
            "other/deep/target.md": "Target",
            "other/deep/ambiguous.md": "Ambiguous",
            "more/deep/ambiguous.md": "Also ambiguous",
        },
    )

    assert {edge["target"] for edge in ps.graph(cfg)["edges"]} == {
        "notes/local.md",
        "root.md",
        "other/unique.md",
        "other/deep/target.md",
    }


def test_wiki_graph_limits_nodes_and_edges(tmp_path, monkeypatch, fake_model):
    names = [f"n{i:03}.md" for i in range(301)]
    files = {
        name: " ".join(f"[[{names[(i + step) % 301]}]]" for step in range(1, 8))
        for i, name in enumerate(names)
    }
    files["n000.md"] += " [[n001]]"
    cfg = _index_files(tmp_path, monkeypatch, files)

    graph = ps.graph(cfg)

    assert len(graph["nodes"]) == 300
    assert len(graph["edges"]) == 2000
    assert graph["edges"][0] == {"source": "n000.md", "target": "n001.md", "weight": 2}
    ids = {node["id"] for node in graph["nodes"]}
    assert all(
        edge["source"] in ids and edge["target"] in ids for edge in graph["edges"]
    )


def test_graph_empty_without_project():
    assert ps.graph(None, "wiki") == {"type": "wiki", "nodes": [], "edges": []}


def test_graph_empty_without_index(project, monkeypatch):
    def offline(*args):
        raise ps.EmbedDown("сервер недоступен")

    monkeypatch.setattr(ps, "model_id", offline)
    assert ps.graph(project) == {"type": "wiki", "nodes": [], "edges": []}
    assert not ps.cache_dir().exists()


def test_code_graph_imports(tmp_path, monkeypatch, fake_model):
    cfg = _index_files(
        tmp_path,
        monkeypatch,
        {
            "a.py": "import b\nfrom pkg.c import x\nimport nope\n",
            "b.py": "x = 1\n",
            "pkg/c.py": "y = 2\n",
            "app.js": "const d = require('./d');\nimport e from './e.js';\n",
            "d.js": "module.exports = 1;\n",
            "e.js": "export default 2;\n",
            "f.php": "<?php require 'inc.php'; use Pkg\\G;",
            "inc.php": "<?php\n",
            "Pkg/G.php": "<?php\n",
        },
        kinds=("code",),
    )
    g = ps.graph(cfg, "code")
    pairs = {(e["source"], e["target"]) for e in g["edges"]}
    assert ("a.py", "b.py") in pairs
    assert ("a.py", "pkg/c.py") in pairs
    assert ("app.js", "d.js") in pairs and ("app.js", "e.js") in pairs
    assert ("f.php", "inc.php") in pairs and ("f.php", "Pkg/G.php") in pairs
    assert not any(t == "nope.py" for _, t in pairs)


def test_code_graph_resolves_index_paths_without_guessing(
    tmp_path, monkeypatch, fake_model
):
    cfg = _index_files(
        tmp_path,
        monkeypatch,
        {
            "ui/app.ts": (
                "// padding\n" * 31
                + 'import view from "./view";\n'
                + 'const helper = require("../lib/helper");\n'
                + 'const ambiguous = require("module");\n'
                + "// padding\n" * 10
            ),
            "ui/view/index.js": "export default 1;\n",
            "ui/widget.vue": "<script>\nimport helper from '../lib/helper';\n</script>",
            "lib/helper.ts": "export default 1;\n",
            "module.ts": "export default 1;\n",
            "lib/module.ts": "export default 2;\n",
            "main.go": 'package main\nimport "example.com/lib"\nimport (\n "local/util"\n)\n',
            "go/example.com/lib.go": "package lib\n",
            "go/local/util.go": "package util\n",
        },
        kinds=("code",),
    )

    graph = ps.graph(cfg, "code")

    assert graph["type"] == "code"
    assert {
        (edge["source"], edge["target"]): edge["weight"] for edge in graph["edges"]
    } == {
        ("ui/app.ts", "ui/view/index.js"): 1,
        ("ui/app.ts", "lib/helper.ts"): 1,
        ("ui/widget.vue", "lib/helper.ts"): 1,
        ("main.go", "go/example.com/lib.go"): 1,
        ("main.go", "go/local/util.go"): 1,
    }


def test_code_graph_keeps_unique_candidate_with_ambiguous_suffix(
    tmp_path, monkeypatch, fake_model
):
    cfg = _index_files(
        tmp_path,
        monkeypatch,
        {
            "app.js": 'const helper = require("helper.js");',
            "lib/helper.js": "module.exports = 1;",
            "first/helper.js.js": "module.exports = 2;",
            "second/helper.js.js": "module.exports = 3;",
        },
        kinds=("code",),
    )

    assert ps.graph(cfg, "code")["edges"] == [
        {"source": "app.js", "target": "lib/helper.js", "weight": 1}
    ]


def test_entity_graph_filters_noise(tmp_path, monkeypatch, fake_model):
    line = (
        "Иван Петров пришёл. Анна Иванова ждала. "
        "Иван Петров и Анна Иванова говорили. Это текст был скучным.\n"
    )
    cfg = _index_files(
        tmp_path, monkeypatch, {"kniga.txt": "# Глава 1\n" + line * 40}, kinds=("text",)
    )

    graph = ps.graph(cfg, "text")

    ids = {node["id"] for node in graph["nodes"]}
    assert {"иван", "петров", "анн"} <= ids
    assert "текст" not in ids
    pairs = {(edge["source"], edge["target"]) for edge in graph["edges"]}
    assert any({"иван", "анн"} == {a, b} for a, b in pairs)
    node = next(node for node in graph["nodes"] if node["id"] == "иван")
    assert node["label"] == "Иван"
    assert node["file"] == "kniga.txt" and node["kind"] == "text"


def test_entity_graph_counts_wiki_pairs_once_per_chunk(
    tmp_path, monkeypatch, fake_model
):
    cfg = _index_files(
        tmp_path,
        monkeypatch,
        {
            "a.md": "Иван. Лев. Лев.",
            "b.md": "Иваном. " * 5 + "Лев. Лев. Клара. Клара. Клара. Клара. Михаил.",
            "main.py": "# Глеб. Глеб. Глеб. Глеб.",
        },
        kinds=("wiki", "code"),
    )

    graph = ps.graph(cfg, "text")

    nodes = {node["id"]: node for node in graph["nodes"]}
    assert set(nodes) == {"иван", "лев", "клар"}
    assert nodes["иван"] == {
        "id": "иван",
        "label": "Иван",
        "file": "b.md",
        "kind": "text",
    }
    assert graph["edges"] == [{"source": "иван", "target": "лев", "weight": 2}]


def test_entity_graph_filters_sentence_starts_using_lowercase_mentions(
    tmp_path, monkeypatch, fake_model
):
    line = "Текст был скучным. Тут Иван встретил Анну.\n"
    cfg = _index_files(
        tmp_path,
        monkeypatch,
        {"kniga.txt": line * 6 + "В списке были иван и анна; этот текст скучен.\n"},
        kinds=("text",),
    )

    ids = {node["id"] for node in ps.graph(cfg, "text")["nodes"]}

    assert "текст" not in ids
    assert {"иван", "анн"} <= ids


def test_entity_key_preserves_surname_endings():
    assert ps._entity_key("Петров") == ps._entity_key("Петрова") == "петров"
    assert ps._entity_key("Иванов") != ps._entity_key("Иван")
    assert ps._entity_key("Медведев") == ps._entity_key("Медведева") == "медведев"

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

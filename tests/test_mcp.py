import project_search as ps

import mcp_server


def test_recall_by_project_id(project):
    ps.save_registry({"p": project})
    ps.update(project)
    out = mcp_server.recall("текст", project="p", k=3)
    assert "a.md:1-" in out and "[text]" in out


def test_recall_resolves_by_cwd(project, monkeypatch):
    ps.save_registry({"p": project})
    ps.update(project)
    monkeypatch.chdir(project["root"])
    assert "a.md" in mcp_server.recall("текст", k=3)


def test_recall_unknown_project_lists_ids(project):
    ps.save_registry({"p": project})
    out = mcp_server.recall("текст", project="nope")
    assert "nope" in out and "p" in out


def test_recall_embed_down_returns_message(project, monkeypatch):
    ps.save_registry({"p": project})

    def down(*a, **k):
        raise ps.EmbedDown("эмбеддинги недоступны")

    monkeypatch.setattr(mcp_server, "_search", down)
    assert "эмбеддинги недоступны" in mcp_server.recall("x", project="p")


def test_tool_registered_as_project_recall():
    app = mcp_server.make_app()
    tools = app._tool_manager.list_tools()
    assert [t.name for t in tools] == ["project_recall"]
    assert tools[0].description == mcp_server.DESCRIPTION


def test_recall_unknown_kind(project):
    ps.save_registry({"p": project})
    out = mcp_server.recall("текст", project="p", kind="bogus")
    assert "bogus" in out and "code" in out and "wiki" in out

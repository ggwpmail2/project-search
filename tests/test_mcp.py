import os
import shutil

import pytest

import mcp_server
import project_search as ps


@pytest.fixture(autouse=True)
def no_rerank(monkeypatch):
    # recall не должен трогать живой реранкер
    monkeypatch.setattr(ps, "RERANK_URL", "0")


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
    ps.save_registry({"alpha": project, "beta": {**project, "id": "beta"}})
    out = mcp_server.recall("текст", project="nope")
    assert "nope" in out and "alpha" in out and "beta" in out


def test_recall_dead_cwd_lists_ids(project, monkeypatch):
    ps.save_registry({"alpha": project})
    monkeypatch.chdir(project["root"])
    shutil.rmtree(project["root"])
    out = mcp_server.recall("текст")
    assert "alpha" in out


def test_recall_embed_down_returns_message(project, monkeypatch):
    ps.save_registry({"p": project})

    def down(*a, **k):
        raise ps.EmbedDown("эмбеддинги недоступны")

    monkeypatch.setattr(mcp_server, "_search", down)
    assert "эмбеддинги недоступны" in mcp_server.recall("x", project="p")


def test_recall_unknown_kind(project):
    ps.save_registry({"p": project})
    out = mcp_server.recall("текст", project="p", kind="bogus")
    assert "bogus" in out and "code" in out and "wiki" in out


def test_recall_unindexed_project_is_readonly(project):
    ps.save_registry({"p": project})  # зарегистрирован, но НЕ проиндексирован
    out = mcp_server.recall("текст", project="p")
    assert "Индекс ещё не создан" in out
    assert not ps.db_path(project).exists()  # recall не создал БД/индекс


def test_recall_ambiguous_cwd_lists_all_ids(project, tmp_path, monkeypatch):
    alpha = {**project, "id": "alpha"}
    beta = {**project, "id": "beta"}
    gamma_root = tmp_path / "other"
    gamma_root.mkdir()
    gamma = ps.default_config("gamma", str(gamma_root), ["text"])
    ps.save_registry({"alpha": alpha, "beta": beta, "gamma": gamma})
    monkeypatch.chdir(project["root"])
    out = mcp_server.recall("текст")
    assert (
        "alpha" in out and "beta" in out and "gamma" in out
    )  # совпавшие + полный список


def test_recall_relative_home_dead_cwd(project, tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", "rel-home")  # относительный кеш
    monkeypatch.chdir(tmp_path)
    mcp_server._resolve_home_env()  # нормализация «на импорте», пока cwd жив
    ps.save_registry({"alpha": project})
    monkeypatch.chdir(project["root"])
    shutil.rmtree(project["root"])
    out = mcp_server.recall("текст")
    assert "Не удалось определить проект" in out
    assert "alpha" in out  # зарегистрированные id выживают после удаления cwd


def test_relative_home_unresolvable_at_import_no_crash(project, monkeypatch):
    monkeypatch.chdir(project["root"])
    shutil.rmtree(project["root"])  # импорт с мёртвым cwd
    monkeypatch.setenv("PROJECT_SEARCH_HOME", "rel-home")  # реально не разрешим
    mcp_server._resolve_home_env()  # не должен упасть
    assert os.environ["PROJECT_SEARCH_HOME"] == "rel-home"  # оставлен как есть
    out = mcp_server.recall("текст")
    assert "Не удалось определить проект" in out


def test_recall_ambiguous_id_containing_access_word_lists_all(
    project, tmp_path, monkeypatch
):
    # id со словом «Доступны» не должен подавлять дописку полного списка
    dup1 = {**project, "id": "Доступны"}
    dup2 = {**project, "id": "delta"}
    other_root = tmp_path / "other"
    other_root.mkdir()
    gamma = ps.default_config("gamma", str(other_root), ["text"])
    ps.save_registry({"Доступны": dup1, "delta": dup2, "gamma": gamma})
    monkeypatch.chdir(project["root"])
    out = mcp_server.recall("текст")
    assert "Неоднозначный" in out
    assert "delta" in out and "gamma" in out  # совпавшие + полный список

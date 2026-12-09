"""MCP-сервер (stdio) поверх движка project_search: один инструмент project_recall (только чтение)."""

import os

import project_search as ps


# Резолвим относительный кеш один раз на старте, пока cwd жив: позже os.getcwd()
# падает (cwd удалён), а load_registry должен читаться по абсолютному пути.
def _resolve_home_env():
    home = os.environ.get("PROJECT_SEARCH_HOME")
    if not home:
        return
    try:
        # abspath, а не realpath: не трогает ФС (нет stat/readlink, путь может не существовать)
        os.environ["PROJECT_SEARCH_HOME"] = os.path.abspath(home)
    except (
        OSError
    ):  # cwd уже удалён — импорт не роняем, fallback в _resolve назовёт что сможет
        pass


_resolve_home_env()


def _resolve(project):
    try:
        reg = ps.load_registry()
    except (
        FileNotFoundError
    ):  # относительный PROJECT_SEARCH_HOME + удалён cwd — кеш недоступен
        reg = {}
    if project:
        cfg = reg.get(project)
        if cfg is None:
            return f"Проект «{project}» не найден. Доступны: {', '.join(sorted(reg)) or '—'}."
        return cfg
    try:
        return ps.resolve_project(None, reg=reg)
    except SystemExit as e:
        msg = str(e)
        if not msg:
            return f"Укажи project. Доступны: {', '.join(sorted(reg)) or '—'}."
        # неоднозначный проект: сохраняем объяснение движка (совпавшие id) и всегда
        # дописываем полный список; подстроку «Доступны» не проверяем — id проекта может её содержать
        if msg.startswith("Неоднозначный проект"):
            return f"{msg}. Доступны: {', '.join(sorted(reg)) or '—'}."
        return msg
    except FileNotFoundError:  # cwd удалён после запуска сервера — os.getcwd() падает
        return f"Не удалось определить проект по текущей папке. Доступны: {', '.join(sorted(reg)) or '—'}."


def _search(project, query, kind, path, k):
    if kind != "auto" and kind not in ps.KINDS:
        return f"Неизвестный kind: {kind}. Доступно: auto, {', '.join(ps.KINDS)}."
    cfg = _resolve(project)
    if isinstance(cfg, str):
        return cfg
    idx = ps.Index(cfg, readonly=True)  # recall не создаёт/не обновляет индекс
    try:
        notes, hits = idx.search(query, k=k, kind=kind, path=path, refresh=False)
    finally:
        if idx.db is not None:
            idx.db.close()
    return ps.fmt(notes, hits)


def recall(
    query: str, project: str = "", kind: str = "auto", path: str = "", k: int = 8
) -> str:
    """Смысловой поиск по проекту: код, книги/заметки и LLM wiki.
    Используй, когда не знаешь точных имён/слов: «где обновляется статус заказа»,
    «откуда у Бейна шрам», «что описано про заказы». Для точных имён и строк — grep.
    Возвращает file:lines, вид, главу/раздел и отрывок."""
    try:
        return _search(project, query, kind, path, k)
    except ps.EmbedDown as e:
        return str(e)


def make_app():
    from mcp.server.mcpserver import MCPServer

    app = MCPServer("project-search")
    app.tool(name="project_recall")(recall)
    return app


def serve():
    make_app().run()


if __name__ == "__main__":
    serve()

"""MCP-сервер (stdio) поверх движка project_search: один инструмент project_recall."""

import project_search as ps


def _resolve(project):
    reg = ps.load_registry()
    if project:
        cfg = reg.get(project)
        if cfg is None:
            return f"Проект «{project}» не найден. Доступны: {', '.join(sorted(reg)) or '—'}."
        return cfg
    try:
        return ps.resolve_project(None, reg=reg)
    except SystemExit as e:
        return str(e) or f"Укажи project. Доступны: {', '.join(sorted(reg))}."
    except FileNotFoundError:  # cwd удалён после запуска сервера — os.getcwd() падает
        return f"Не удалось определить проект по текущей папке. Доступны: {', '.join(sorted(reg)) or '—'}."


def _search(project, query, kind, path, k):
    if kind != "auto" and kind not in ps.KINDS:
        return f"Неизвестный kind: {kind}. Доступно: auto, {', '.join(ps.KINDS)}."
    cfg = _resolve(project)
    if isinstance(cfg, str):
        return cfg
    return ps.fmt(*ps.Index(cfg).search(query, k=k, kind=kind, path=path))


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

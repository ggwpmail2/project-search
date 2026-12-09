import project_search as ps


def test_text_sections_and_chapters():
    text = "# Канон\n## Бейн\nшрам на ладони\n\nГлава первая. Лес\n" + "\n".join(
        "абзац " * 40 for _ in range(20)
    )
    parts = ps.chunks_text(text)
    heads = [p[2] for p in parts]
    assert heads[0] == "Канон" and heads[1] == "Канон › Бейн"
    assert len(heads) > 2  # глава дала хотя бы один кусок, а не пустое слияние
    assert all(h == "Глава первая. Лес" for h in heads[2:])
    assert ps.chunks_for("wiki", text) == parts


def test_code_chunks_have_decl_index():
    text = (
        "<?php\nnamespace X;\nclass Foo {\n  public function bar() {}\n}\n"
        + "\n".join(f"line {i}" for i in range(80))
    )
    parts = ps.chunks_code(text)
    assert parts[0][0] == 0 and "class Foo" in parts[0][3]
    assert len(parts) > 1  # окна после шапки


def test_code_window_ranges():
    # окна 40/30: точные границы строк без деклараций
    text = "\n".join(f"line {i}" for i in range(100))
    parts = ps.chunks_code(text)
    assert [(p[0], p[1]) for p in parts] == [(1, 40), (31, 70), (61, 100)]


def test_fts_queries():
    assert ps.fts_query_text("Где шрам у Бейна?") == '"бейн"* OR "шрам"*'
    assert ps.fts_query_code("Смысловой запрос") == ""  # кириллица не для code-FTS
    assert '"profile"' in ps.fts_query_code("Profile")
    assert ps.fts_query_text("и в на") == ""
    assert ps.fts_query_text("меня") == ""  # меня — в STOP_TEXT

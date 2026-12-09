@echo off
uv run -q --project "%~dp0." python "%~dp0project_search.py" %*

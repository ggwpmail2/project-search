# Project Search

Гибридный поиск по исходному коду, книгам, заметкам и Markdown-wiki. Ищет по словам и по смыслу, возвращает отрывки с путями и номерами строк. Один проект может объединять несколько типов файлов. Индексы SQLite хранятся локально; искать можно из терминала, через MCP или в веб-панели.

| Тип    | Что учитывается при поиске                                  |
| ------ | ----------------------------------------------------------- |
| `code` | Строки кода, объявления и части составных идентификаторов   |
| `text` | Главы и разделы `.txt` и `.md`, префиксы русских словоформ  |
| `wiki` | Заголовки страниц `.md`; внутренние ссылки доступны в графе |

## Установка

Понадобится [uv](https://docs.astral.sh/uv/getting-started/installation/). Команды ниже рассчитаны на Bash.

```bash
uv tool install "project-search @ git+https://github.com/ggwpmail2/project-search"
project-search --help
```

Если оболочка не находит `project-search`, выполните `uv tool update-shell` и откройте новый терминал.

**Обновить:**

```bash
uv tool install --force --upgrade "project-search @ git+https://github.com/ggwpmail2/project-search"
```

**Удалить:**

```bash
uv tool uninstall project-search
```

## Модели

### Облачные эмбеддинги

Подготовьте URL OpenAI-совместимого эндпоинта `/embeddings` и идентификатор модели. Введите ключ по запросу терминала: `read -s` скрывает ввод. В примере замените URL и модель на данные своего провайдера.

```bash
read -rs -p 'Ключ провайдера: ' CLOUD_KEY
printf '\n'
export CLOUD_KEY
project-search providers add cloud --type embed \
  --url https://api.example/v1/embeddings --model text-embedding-x --key-env CLOUD_KEY
```

Чтобы создать профиль `cloud` заново, сначала выполните `project-search providers remove cloud`. Профиль нельзя удалить, пока он назначен проектам.

В профиле сохраняется имя переменной `CLOUD_KEY`. Передавайте её через окружение процессов, которые индексируют или ищут: CLI, панели и MCP. Облачный провайдер получает фрагменты файлов для индексации и текст запроса для поиска. Поиск из CLI также обновляет индекс, если файлы изменились.

### Локальные эмбеддинги и реранкер

Чтобы получать эмбеддинги без облачного провайдера, запустите [llama.cpp](https://github.com/ggml-org/llama.cpp) с подходящей GGUF-моделью эмбеддингов вместо `model.gguf`:

```bash
llama-server --embeddings -m model.gguf --port 8086
```

Оставьте сервер запущенным. В командах `project-search model` ниже укажите `--embed local-embed` вместо `--embed cloud`: стандартный локальный профиль использует `http://127.0.0.1:8086/v1/embeddings`.

Реранкер дополнительно упорядочивает результаты и не обязателен. Примеры отключают его флагом `--rerank 0`. Если у вас есть сервер реранжирования на `http://127.0.0.1:8087/v1/rerank`, укажите `--rerank local-rerank`. Смена реранкера не требует переиндексации.

## Сценарии

Выберите сценарий и подставьте путь к своей папке. Используйте свободный `--id`. Назначьте профиль эмбеддингов после `add`, перед первой индексацией. Последняя команда запускает [веб-панель](#веб-панель); её достаточно запустить один раз для всех проектов.

Повторный `add` с тем же `--id` заменяет запись проекта, сбрасывая назначение моделей и указатель на индекс. Перед следующим `index` снова выполните `project-search model` с параметрами из своего сценария.

### Код

```bash
project-search add --id repo --root ~/src/repo --kind code
project-search model repo --embed cloud --rerank 0
project-search index repo
project-search search "где обновляется статус заказа" --project repo
project-search serve
```

### Книга или заметки

Положите главы или заметки в папку в виде файлов `.txt` или `.md`.

```bash
project-search add --id books --root ~/books --kind text
project-search model books --embed cloud --rerank 0
project-search index books
project-search search "как герои познакомились" --project books
project-search serve
```

### Wiki и код в одном проекте

Поиск с `--kind auto` объединяет выдачу кода и wiki. Для папки только с wiki оставьте при регистрации один флаг `--kind wiki`.

```bash
project-search add --id mixed --root ~/src/wiki-repo --kind code --kind wiki
project-search model mixed --embed cloud --rerank 0
project-search index mixed
project-search search "как обрабатывается возврат заказа" --project mixed --kind auto
project-search serve
```

## MCP

Клиент запускает `project-search mcp` по stdio. Для MCP панель запускать не нужно. Инструмент `project_recall` ищет по готовому индексу и не обновляет его: после изменений файлов запустите `project-search index` с идентификатором проекта. Если по рабочей папке процесса MCP проект не определяется однозначно, укажите параметр `project` явно, например `repo`.

Если приложение не видит `project-search` в `PATH`, найдите исполняемый файл командой `which project-search` и подставьте его абсолютный путь вместо имени команды. При облачных эмбеддингах передайте `CLOUD_KEY` через окружение процесса, который запускает MCP-сервер: терминальный `export` не передаёт переменную уже запущенному приложению. Для локальных эмбеддингов настройки `CLOUD_KEY` в примерах не нужны.

### Claude Code

```bash
claude mcp add -e CLOUD_KEY="$CLOUD_KEY" --transport stdio --scope user project-search -- project-search mcp
```

С `-e` Claude Code сохраняет значение ключа в локальной пользовательской конфигурации `~/.claude.json`. Не публикуйте этот файл.

### Claude Desktop

Откройте **Settings → Developer → Edit Config**. Добавьте запись в `mcpServers` файла `claude_desktop_config.json` и перезапустите приложение.

```json
{
  "mcpServers": {
    "project-search": {
      "command": "project-search",
      "args": ["mcp"],
      "env": { "CLOUD_KEY": "${CLOUD_KEY}" }
    }
  }
}
```

Подстановка `${CLOUD_KEY}` в Claude Desktop не документирована. Если приложение передаёт её как строку, уберите `env` и укажите в `command` абсолютный путь к локальному скрипту, который загружает ключ из вашего хранилища, экспортирует `CLOUD_KEY` и запускает `project-search mcp`; в этом случае оставьте `args` пустым.

### Codex

Добавьте в `~/.codex/config.toml`:

```toml
[mcp_servers.project-search]
command = "project-search"
args = ["mcp"]
env_vars = ["CLOUD_KEY"]
```

### OpenCode

Добавьте в `mcp.servers` файла `opencode.json` (OpenCode V2):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "project-search": {
        "type": "local",
        "command": ["project-search", "mcp"],
        "environment": { "CLOUD_KEY": "{env:CLOUD_KEY}" }
      }
    }
  }
}
```

### Запуск из клона

Если запускаете из исходников, укажите в `REPO` папку клона Project Search:

```bash
REPO="$HOME/src/project-search"
uv run --project "$REPO" project-search mcp
```

В конфигурации клиента используйте `uv` как команду и `run`, `--project`, абсолютный путь к клону, `project-search`, `mcp` как аргументы. Подставьте значение `$REPO` вручную.

## Веб-панель

Выполните `project-search serve` и откройте [http://127.0.0.1:8765](http://127.0.0.1:8765). Панель слушает только loopback. Другой порт можно задать, например, командой `project-search serve --port 8766`.

| Вкладка | Возможности                                                                 |
| ------- | --------------------------------------------------------------------------- |
| Проекты | Список проектов, счётчики, размер и состояние индекса                       |
| Модели  | Профили, проверка подключения, назначение моделей, прогресс переиндексации  |
| Поиск   | Запросы, отрывки с путями и строками, статус поиска и ошибки                |
| Записи  | Просмотр фрагментов индекса с фильтрами по типу, пути и тексту              |
| Графы   | Навигация по ссылкам wiki, импортам кода и совместным упоминаниям сущностей |

## Миграция

Зарегистрируйте прежние папки в Project Search и постройте для них новые индексы:

| Раньше                             | Тип в `project-search add` |
| ---------------------------------- | -------------------------- |
| `codesearch` для репозитория       | `--kind code`              |
| `textsearch` для книги или заметок | `--kind text`              |
| Wiki                               | `--kind wiki`              |

Например, для репозитория из `codesearch` после настройки профиля `cloud`:

```bash
project-search add --id old-repo --root ~/src/repo --kind code
project-search model old-repo --embed cloud --rerank 0
project-search index old-repo
project-search search "где проверяются права пользователя" --project old-repo
```

Для книги и wiki повторите команды с их путями, отдельными идентификаторами и типами из таблицы. Затем замените старый поисковый MCP-сервер в настройках клиента на `project-search` по примерам выше. Переход не удаляет `codesearch`, `textsearch` и их кэши.

## Ограничения

- По умолчанию тип `code` индексирует `.php`, `.js`, `.ts`, `.vue`, `.py` и `.go`. Для книг нужны файлы `.txt` или `.md`: PDF и EPUB напрямую не индексируются.
- Для поиска по смыслу должен быть доступен провайдер эмбеддингов. При смене модели используйте `project-search reindex repo --embed cloud` с нужными идентификаторами: переключение произойдёт после успешной сборки нового индекса.
- MCP работает локально по stdio, веб-панель предназначена для работы на той же машине.

## Лицензия

[MIT](LICENSE)

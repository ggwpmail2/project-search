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

### Linux

Если `uv` ещё не установлен:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Дальше — команды `uv tool install` выше. Исполняемый файл обычно лежит в
`~/.local/bin/project-search`; если оболочка его не видит, добавьте каталог в
`PATH` или выполните `uv tool update-shell`.

### Windows

Установите `uv` в PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
uv tool install "project-search @ git+https://github.com/ggwpmail2/project-search"
where.exe project-search
```

`where.exe` покажет полный путь к `project-search.exe` (обычно
`%USERPROFILE%\.local\bin`). Если команда не находится, выполните
`uv tool update-shell` и откройте новый терминал. Для MCP-клиентов на Windows
надёжнее указать этот абсолютный путь в `command` конфигурации.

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

Локальный режим не требует ключей и внешних API. Нужны [llama.cpp](https://github.com/ggml-org/llama.cpp) и две GGUF-модели:

| Роль                  | Файл                            | Размер  | Источник                              |
| --------------------- | ------------------------------- | ------- | ------------------------------------- |
| Эмбеддинги            | `embeddinggemma-2-Q8_0.gguf`    | ~296 МБ | `unsloth/embeddinggemma-2-GGUF`       |
| Реранкер (опционален) | `qwen3-reranker-0.6b-q8_0.gguf` | ~610 МБ | `pyarn/Qwen3-Reranker-0.6B-Q8_0-GGUF` |

Скачайте модели в `~/models` (Linux) или `%USERPROFILE%\models` (Windows).

**Linux/macOS:**

```bash
mkdir -p ~/models
curl -L -o ~/models/embeddinggemma-2-Q8_0.gguf \
  https://huggingface.co/unsloth/embeddinggemma-2-GGUF/resolve/main/embeddinggemma-2-Q8_0.gguf
curl -L -o ~/models/qwen3-reranker-0.6b-q8_0.gguf \
  https://huggingface.co/pyarn/Qwen3-Reranker-0.6B-Q8_0-GGUF/resolve/main/qwen3-reranker-0.6b-q8_0.gguf
```

**Windows (PowerShell):**

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\models" | Out-Null
Invoke-WebRequest -Uri "https://huggingface.co/unsloth/embeddinggemma-2-GGUF/resolve/main/embeddinggemma-2-Q8_0.gguf" `
  -OutFile "$env:USERPROFILE\models\embeddinggemma-2-Q8_0.gguf"
Invoke-WebRequest -Uri "https://huggingface.co/pyarn/Qwen3-Reranker-0.6B-Q8_0-GGUF/resolve/main/qwen3-reranker-0.6b-q8_0.gguf" `
  -OutFile "$env:USERPROFILE\models\qwen3-reranker-0.6b-q8_0.gguf"
```

#### llama.cpp на Linux

Можно скачать готовый архив `llama-*-bin-ubuntu-vulkan-x64.tar.gz` (или
`llama-*-bin-ubuntu-x64.tar.gz` для CPU) со страницы
[Releases](https://github.com/ggml-org/llama.cpp/releases), распаковать и
запускать `llama-server` из папки. Либо собрать с поддержкой своей видеокарты:
`-DGGML_VULKAN=ON` (AMD/Intel), `-DGGML_CUDA=ON` (NVIDIA) или без флага для CPU.

```bash
git clone https://github.com/ggml-org/llama.cpp
cmake -S llama.cpp -B llama.cpp/build -DGGML_VULKAN=ON
cmake --build llama.cpp/build --config Release -j
```

Запустите два сервера в отдельных терминалах. `-ngl 99` переносит все слои на GPU; на CPU уберите этот флаг.

```bash
llama.cpp/build/bin/llama-server --model ~/models/embeddinggemma-2-Q8_0.gguf \
  --embeddings -ngl 99 --ctx-size 2048 --batch-size 2048 --ubatch-size 2048 \
  --host 127.0.0.1 --port 8086 --alias embeddinggemma-2-Q8_0.gguf

llama.cpp/build/bin/llama-server --model ~/models/qwen3-reranker-0.6b-q8_0.gguf \
  --reranking --pooling rank -ngl 99 --ctx-size 4096 --parallel 2 \
  --host 127.0.0.1 --port 8087 --alias qwen3-reranker-0.6b-q8_0.gguf
```

#### llama.cpp на Windows

Скачайте готовый архив из [Releases](https://github.com/ggml-org/llama.cpp/releases): `llama-*-bin-win-vulkan-x64.zip` (AMD/Intel), `...-cuda-x64.zip` (NVIDIA) или `...-cpu-x64.zip`. Распакуйте, например, в `%USERPROFILE%\llama`, и запускайте `llama-server.exe` из этой папки (или добавьте её в `PATH`). В отдельных окнах PowerShell:

```powershell
& "$env:USERPROFILE\llama\llama-server.exe" --model "$env:USERPROFILE\models\embeddinggemma-2-Q8_0.gguf" `
  --embeddings -ngl 99 --ctx-size 2048 --batch-size 2048 --ubatch-size 2048 `
  --host 127.0.0.1 --port 8086 --alias embeddinggemma-2-Q8_0.gguf

& "$env:USERPROFILE\llama\llama-server.exe" --model "$env:USERPROFILE\models\qwen3-reranker-0.6b-q8_0.gguf" `
  --reranking --pooling rank -ngl 99 --ctx-size 4096 --parallel 2 `
  --host 127.0.0.1 --port 8087 --alias qwen3-reranker-0.6b-q8_0.gguf
```

Проверьте, что серверы отвечают:

```bash
curl -s http://127.0.0.1:8086/v1/models
curl -s http://127.0.0.1:8087/v1/models
```

На Windows то же самое: `curl.exe -s ...` (в PowerShell `curl` — это alias `Invoke-WebRequest`). Оставьте серверы запущенными. В командах `project-search model` укажите `--embed local-embed` вместо `--embed cloud`: стандартный локальный профиль использует `http://127.0.0.1:8086/v1/embeddings`.

Реранкер дополнительно упорядочивает результаты и не обязателен. Примеры отключают его флагом `--rerank 0`. Если сервер реранжирования на `http://127.0.0.1:8087/v1/rerank` запущен, укажите `--rerank local-rerank`. Смена реранкера не требует переиндексации.

## Сценарии

Выберите сценарий и подставьте путь к своей папке. Используйте свободный `--id`. Назначьте профиль эмбеддингов после `add`, перед первой индексацией. Последняя команда запускает [веб-панель](#веб-панель); её достаточно запустить один раз для всех проектов.

### Параметры `add`

| Параметр | Что делает                                                                                                                                                                          | По умолчанию          |
| -------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------- |
| `--id`   | Идентификатор проекта в реестре. Используется в `--project`, при поиске, в MCP и в имени файла индекса. Допустимы буквы, цифры, `.`, `_`, `-`, пробелы; нельзя `.`, `..`, `/`, `\`. | Имя папки из `--root` |
| `--root` | Корень проекта: папка, которую индексируем. Хранится как абсолютный путь (`realpath`).                                                                                              | Текущая папка         |
| `--kind` | Какие файлы индексировать: `code`, `text` или `wiki`. Флаг можно повторять. Вид задаёт расширения, исключения и способ нарезки.                                                     | `code`                |

`--kind` можно указать несколько раз, но вид файла определяется **первой подходящей секцией** в порядке `code → text → wiki`. Поэтому `.md` в проекте с `--kind text --kind wiki` попадёт в `text`, а `wiki` останется пустой; для заметок выбирайте один из этих двух видов. Смешивать имеет смысл `code` с `text` или `code` с `wiki`.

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

| Вкладка | Возможности                                                                                             |
| ------- | ------------------------------------------------------------------------------------------------------- |
| Проекты | Добавление локальных папок, индексация и удаление проектов; счётчики, размер и состояние индекса        |
| Модели  | Профили, проверка подключения, назначение моделей, прогресс переиндексации                              |
| Поиск   | Запросы, отрывки с путями и строками, статус поиска и ошибки                                            |
| Записи  | Автоматическая загрузка фрагментов при открытии вкладки и смене проекта; фильтры по виду, пути и тексту |
| Графы   | Навигация по ссылкам wiki, импортам кода и совместным упоминаниям сущностей                             |

Добавление проекта регистрирует папку. Чтобы построить индекс, нажмите **Индексировать**.
Удаление проекта убирает его из списка и удаляет файлы индекса, сохраняя исходные файлы.
При первом открытии **Записей** панель выбирает первый проект и показывает его
фрагменты без поискового запроса.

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

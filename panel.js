// Логика панели project-search: чистый рендер строк + DOM-обвязка (только в браузере).

function projectRowCells(p) {
  return [
    p.id,
    p.root,
    p.files.total + " / " + p.files.indexed,
    Object.entries(p.chunks)
      .map(([k, n]) => k + ": " + n)
      .join("; "),
    String(p.size_mb),
    p.updated ? new Date(p.updated * 1000).toLocaleString() : "—",
    p.error ? "⚠ " + p.error : "",
  ];
}

// buildProjectRow — вне браузерного блока и только по document.createElement на момент
// вызова: так тест на node со стабом document проверяет, что строка реально собирается.
function buildProjectRow(p) {
  return buildTextRow(projectRowCells(p));
}

function recordRowCells(r) {
  return [`${r.path}:${r.l1}-${r.l2}`, r.kind, r.head || "", r.snippet];
}

function buildRecordRow(r) {
  return buildTextRow(recordRowCells(r));
}

function buildTextRow(cells) {
  const tr = document.createElement("tr");
  for (const c of cells) {
    const td = document.createElement("td");
    td.textContent = c;
    tr.appendChild(td);
  }
  return tr;
}

function buildProviderRow(p) {
  return buildTextRow([
    p.id,
    p.type,
    p.url || "—",
    p.model || "по умолчанию",
    p.available ? "Доступен" : p.error || "Недоступен",
  ]);
}

function transferText(transfers) {
  return Object.entries(transfers)
    .map(([kind, { url, model, query, snippets = [] }]) =>
      [
        `${kind === "embed" ? "Эмбеддинги" : "Реранкер"}: ${url} — ${model || "модель по умолчанию"}`,
        `Запрос: ${query}`,
        ...snippets.map((text, i) => `Фрагмент ${i + 1}:\n${text}`),
      ].join("\n"),
    )
    .join("\n\n");
}

if (typeof module !== "undefined")
  module.exports = {
    projectRowCells,
    buildProjectRow,
    recordRowCells,
    buildRecordRow,
    buildProviderRow,
    transferText,
  };

if (typeof document !== "undefined") {
  const $ = (id) => document.getElementById(id);
  const el = (tag, text) =>
    Object.assign(document.createElement(tag), { textContent: text ?? "" });

  async function getJSON(path, params, init) {
    const url = params ? path + "?" + new URLSearchParams(params) : path;
    const r = await fetch(url, init);
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || "HTTP " + r.status);
    return data;
  }

  function sendJSON(path, method, data) {
    return getJSON(path, null, {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
  }

  function fillProjectSelect(projects) {
    for (const [id, label] of [
      ["pp", "авто (по папке сервера)"],
      ["rp", "выберите проект"],
    ]) {
      const sel = $(id);
      const keep = sel.value;
      sel.replaceChildren(new Option(label, ""));
      for (const p of projects) sel.append(new Option(p.id, p.id));
      sel.value = keep;
    }
  }

  async function loadProjects() {
    $("perror").hidden = true;
    try {
      const { projects } = await getJSON("/api/projects");
      $("prows").replaceChildren(...projects.map(buildProjectRow));
      fillProjectSelect(projects);
    } catch (e) {
      $("perror").textContent = String(e);
      $("perror").hidden = false;
    }
  }

  async function loadGraph() {
    $("graph").textContent = "загрузка…";
    try {
      const g = await getJSON("/api/graph");
      $("graph").textContent =
        `узлов: ${g.nodes.length}, связей: ${g.edges.length} — граф строится на Этапе 4.`;
    } catch (e) {
      $("graph").textContent = "Ошибка /api/graph: " + e.message;
    }
  }

  function modelSelect(kind, providers, current) {
    const select = el("select");
    select.setAttribute(
      "aria-label",
      kind === "embed" ? "Эмбеддинги" : "Реранкер",
    );
    const options = providers
      .filter((p) => p.type === kind)
      .map((p) => [p.id, p.id]);
    if (kind === "rerank") options.unshift(["", "Выключен"]);
    if (current && !options.some(([id]) => id === current))
      options.push([current, `${current} (нет в списке)`]);
    for (const [id, label] of options) {
      const option = el("option", label);
      option.value = id;
      select.append(option);
    }
    select.value = current ?? "";
    return select;
  }

  function buildModelRow(project, providers, models) {
    const row = buildTextRow([project, "", "", ""]);
    const embed = modelSelect("embed", providers, models.embed);
    const rerank = modelSelect("rerank", providers, models.rerank);
    const reindex = el("button", "Переиндексировать");
    reindex.type = "button";
    const status = el("span");
    status.setAttribute("role", "status");
    row.cells[1].append(embed);
    row.cells[2].append(rerank);
    row.cells[3].append(reindex, " ", status);

    function disableControls(disabled) {
      embed.disabled = rerank.disabled = reindex.disabled = disabled;
    }

    async function poll(wasRunning = false) {
      if (!row.isConnected) return;
      try {
        const job = await getJSON("/api/reindex", { project });
        if (job.running) {
          status.textContent = `Индексация: ${job.done} / ${job.total}`;
          setTimeout(() => poll(true), 500);
          return;
        }
        status.textContent =
          job.error ||
          (wasRunning || job.total ? `Готово: ${job.done} / ${job.total}` : "");
        if (wasRunning && !job.error) {
          models = await getJSON("/api/model", { project });
          embed.value = models.embed;
          rerank.value = models.rerank ?? "";
        }
      } catch (e) {
        status.textContent = e.message;
      }
      disableControls(false);
    }

    rerank.onchange = async () => {
      disableControls(true);
      try {
        models = await sendJSON("/api/model", "PUT", {
          project,
          rerank: rerank.value,
        });
        status.textContent = "";
      } catch (e) {
        status.textContent = e.message;
      } finally {
        rerank.value = models.rerank ?? "";
        disableControls(false);
      }
    };

    async function startReindex(target) {
      disableControls(true);
      embed.value = models.embed;
      status.textContent = "Запускаем переиндексацию…";
      try {
        await sendJSON("/api/reindex", "POST", { project, embed: target });
        await poll(true);
      } catch (e) {
        status.textContent = e.message;
        disableControls(false);
      }
    }
    embed.onchange = () => startReindex(embed.value);
    reindex.onclick = () => startReindex(models.embed);
    disableControls(true);
    return { row, poll };
  }

  let modelsSeq = 0;
  async function loadModels() {
    const seq = ++modelsSeq;
    $("check-providers").disabled = true;
    $("providers-status").textContent = "Проверяем доступность…";
    $("models-error").textContent = "";
    try {
      const [{ providers }, { projects }] = await Promise.all([
        getJSON("/api/providers"),
        getJSON("/api/projects"),
      ]);
      if (seq !== modelsSeq) return;
      $("provider-rows").replaceChildren(...providers.map(buildProviderRow));
      $("providers-status").textContent = "";
      const rows = await Promise.all(
        projects.map(async ({ id }) => {
          try {
            const models = await getJSON("/api/model", { project: id });
            return buildModelRow(id, providers, models);
          } catch (e) {
            return { row: buildTextRow([id, "", "", e.message]) };
          }
        }),
      );
      if (seq !== modelsSeq) return;
      $("model-rows").replaceChildren(...rows.map(({ row }) => row));
      for (const { poll } of rows) poll?.();
    } catch (e) {
      if (seq !== modelsSeq) return;
      $("providers-status").textContent = "";
      $("models-error").textContent = e.message;
    } finally {
      if (seq === modelsSeq) $("check-providers").disabled = false;
    }
  }

  $("check-providers").onclick = loadModels;

  const records = { offset: 0, limit: 50 };
  let recordsSeq = 0;
  async function loadRecords(reset) {
    const seq = ++recordsSeq;
    if (reset) records.offset = 0;
    const project = $("rp").value;
    const total = $("rtotal");
    total.classList.remove("err");
    $("rprev").disabled = $("rnext").disabled = true;
    $("rrows").replaceChildren();
    if (!project) {
      total.textContent = "Выберите проект.";
      return;
    }
    total.textContent = "загрузка…";
    try {
      const data = await getJSON("/api/records", {
        project,
        kind: $("rk").value,
        path: $("rpath").value,
        q: $("rq").value,
        offset: records.offset,
        limit: records.limit,
      });
      if (seq !== recordsSeq) return;
      $("rrows").replaceChildren(...data.records.map(buildRecordRow));
      total.textContent = `всего: ${data.total}`;
      $("rprev").disabled = records.offset === 0;
      $("rnext").disabled = records.offset + records.limit >= data.total;
    } catch (e) {
      if (seq !== recordsSeq) return;
      total.classList.add("err");
      total.textContent = e.message;
    }
  }

  $("rf").onsubmit = (ev) => {
    ev.preventDefault();
    return loadRecords(true);
  };
  $("rprev").onclick = () => {
    records.offset -= records.limit;
    return loadRecords(false);
  };
  $("rnext").onclick = () => {
    records.offset += records.limit;
    return loadRecords(false);
  };

  let searchSeq = 0; // монотонный id: только последний запрос трогает DOM
  $("sf").onsubmit = async (ev) => {
    ev.preventDefault();
    const q = $("q").value.trim();
    if (!q) return;
    const seq = ++searchSeq;
    const params = { q, preview: "1" };
    if ($("pp").value) params.project = $("pp").value;
    if ($("kk").value) params.kind = $("kk").value;
    $("notes").textContent = "";
    $("hits").textContent = "ищем…";
    $("transfers").textContent = `Запрос: ${q}\nПоиск выполняется…`;
    try {
      const res = await getJSON("/api/search", params);
      if (seq !== searchSeq) return;
      $("notes").textContent = (res.notes || []).join("\n");
      $("transfers").textContent =
        transferText(res.transfers || {}) ||
        `Запрос: ${q}\nДля этого поиска провайдеры не вызывались.`;
      $("hits").replaceChildren(
        ...res.hits.map((h) => {
          const d = el("div");
          d.className = "hit";
          d.append(
            el(
              "div",
              `${h.path}:${h.l1}-${h.l2}  [${h.kind}]` +
                (h.head ? `  ${h.head}` : "") +
                `  score ${h.score.toFixed(3)}`,
            ),
          );
          d.append(el("pre", h.snippet));
          return d;
        }),
      );
      if (!res.hits.length && !$("notes").textContent)
        $("hits").textContent = "Ничего не найдено.";
    } catch (e) {
      if (seq !== searchSeq) return;
      $("hits").textContent = "";
      $("notes").textContent = String(e);
      $("transfers").textContent = `Запрос: ${q}\nПоиск завершился с ошибкой.`;
    }
  };

  document.querySelectorAll("nav button").forEach((b) => {
    b.onclick = () => {
      document
        .querySelectorAll("nav button")
        .forEach((x) => x.classList.toggle("on", x === b));
      for (const t of ["projects", "search", "records", "graph", "models"])
        $("tab-" + t).hidden = t !== b.dataset.tab;
      if (b.dataset.tab === "projects") loadProjects();
      if (b.dataset.tab === "records") loadRecords(true);
      if (b.dataset.tab === "graph") loadGraph();
      if (b.dataset.tab === "models") loadModels();
    };
  });

  loadProjects();
}

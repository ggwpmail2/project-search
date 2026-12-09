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
  const tr = document.createElement("tr");
  for (const c of projectRowCells(p)) {
    const td = document.createElement("td");
    td.textContent = c;
    tr.appendChild(td);
  }
  return tr;
}

if (typeof module !== "undefined")
  module.exports = { projectRowCells, buildProjectRow };

if (typeof document !== "undefined") {
  const $ = (id) => document.getElementById(id);
  const el = (tag, text) =>
    Object.assign(document.createElement(tag), { textContent: text ?? "" });

  async function getJSON(path, params) {
    const url = params ? path + "?" + new URLSearchParams(params) : path;
    const r = await fetch(url);
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || "HTTP " + r.status);
    return data;
  }

  function fillProjectSelect(projects) {
    const sel = $("pp"),
      keep = sel.value;
    sel.replaceChildren(new Option("авто (по папке сервера)", ""));
    for (const p of projects) sel.append(new Option(p.id, p.id));
    sel.value = keep;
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

  let searchSeq = 0; // монотонный id: только последний запрос трогает DOM
  $("sf").onsubmit = async (ev) => {
    ev.preventDefault();
    const q = $("q").value.trim();
    if (!q) return;
    const seq = ++searchSeq;
    const params = { q };
    if ($("pp").value) params.project = $("pp").value;
    if ($("kk").value) params.kind = $("kk").value;
    $("notes").textContent = "";
    $("hits").textContent = "ищем…";
    try {
      const res = await getJSON("/api/search", params);
      if (seq !== searchSeq) return;
      $("notes").textContent = (res.notes || []).join("\n");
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
    }
  };

  document.querySelectorAll("nav button").forEach((b) => {
    b.onclick = () => {
      document
        .querySelectorAll("nav button")
        .forEach((x) => x.classList.toggle("on", x === b));
      for (const t of ["projects", "search", "graph"])
        $("tab-" + t).hidden = t !== b.dataset.tab;
      if (b.dataset.tab === "projects") loadProjects();
      if (b.dataset.tab === "graph") loadGraph();
    };
  });

  loadProjects();
}

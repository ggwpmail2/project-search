// Логика панели project-search: рендер строк, физика графа и браузерная обвязка.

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

function buildProjectRow(p, onIndex, onDelete, activeActions) {
  const row = buildTextRow(projectRowCells(p));
  if (activeActions) {
    row.appendChild(activeActions);
    return row;
  }
  const actions = document.createElement("td");
  actions.className = "project-actions";
  const index = document.createElement("button");
  index.type = "button";
  index.textContent = "Индексировать";
  index.setAttribute("aria-label", `Индексировать проект ${p.id}`);
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "danger";
  remove.textContent = "Удалить";
  remove.setAttribute("aria-label", `Удалить проект ${p.id}`);
  const status = document.createElement("span");
  status.className = "meta";
  status.textContent = p.error
    ? ""
    : p.db
      ? "Индекс готов"
      : "Индекс не создан";
  status.setAttribute("role", "status");
  index.onclick = () => onIndex(p.id, index, remove, status);
  remove.onclick = () => onDelete(p.id);
  actions.appendChild(index);
  actions.appendChild(remove);
  actions.appendChild(status);
  row.appendChild(actions);
  return row;
}

function projectFormValues({ id, root, kinds }) {
  id = (id ?? "").trim();
  root = root.trim();
  return id ? { id, root, kinds } : { root, kinds };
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

function graphLinks(nodes, edges) {
  const positions = new Map(nodes.map((node, i) => [node.id, i]));
  return edges
    .filter((edge) => positions.has(edge.source) && positions.has(edge.target))
    .map((edge) => ({
      a: positions.get(edge.source),
      b: positions.get(edge.target),
      weight: edge.weight || 1,
    }));
}

function graphStep(nodes, links, opts = {}) {
  const {
    alpha = 1,
    repel = 8000,
    spring = 0.02,
    rest = 60,
    center = 0.0005,
    damping = 0.9,
    maxSpeed = 20,
  } = opts;
  if (alpha === 0) {
    for (const node of nodes) node.vx = node.vy = 0;
    return nodes;
  }
  for (let i = 0; i < nodes.length; i++) {
    const a = nodes[i];
    for (let j = i + 1; j < nodes.length; j++) {
      const b = nodes[j];
      if (a.fixed && b.fixed) continue;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const d2 = dx * dx + dy * dy + 1;
      const force = (repel * alpha) / (d2 * Math.sqrt(d2));
      if (!a.fixed) {
        a.vx -= dx * force;
        a.vy -= dy * force;
      }
      if (!b.fixed) {
        b.vx += dx * force;
        b.vy += dy * force;
      }
    }
  }
  for (const link of links) {
    const a = nodes[link.a];
    const b = nodes[link.b];
    if (!a || !b) continue;
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const distance = Math.hypot(dx, dy) || 1;
    const force = ((distance - rest) * spring * alpha) / distance;
    if (!a.fixed) {
      a.vx += dx * force;
      a.vy += dy * force;
    }
    if (!b.fixed) {
      b.vx -= dx * force;
      b.vy -= dy * force;
    }
  }
  for (const node of nodes) {
    if (node.fixed) continue;
    node.vx = (node.vx - node.x * center * alpha) * damping;
    node.vy = (node.vy - node.y * center * alpha) * damping;
    const speed = Math.hypot(node.vx, node.vy);
    if (speed > maxSpeed) {
      node.vx *= maxSpeed / speed;
      node.vy *= maxSpeed / speed;
    }
    node.x += node.vx * alpha;
    node.y += node.vy * alpha;
  }
  return nodes;
}

function graphPick(nodes, x, y, r = 8) {
  return nodes.findIndex((node) => Math.hypot(node.x - x, node.y - y) <= r);
}

function graphNeighbors(links, i) {
  const neighbors = new Set();
  for (const link of links) {
    if (link.a === i) neighbors.add(link.b);
    if (link.b === i) neighbors.add(link.a);
  }
  return [...neighbors];
}

if (typeof module !== "undefined")
  module.exports = {
    projectRowCells,
    buildProjectRow,
    projectFormValues,
    recordRowCells,
    buildRecordRow,
    buildProviderRow,
    transferText,
    graphLinks,
    graphStep,
    graphPick,
    graphNeighbors,
  };

if (typeof document !== "undefined") {
  const $ = (id) => document.getElementById(id);
  const el = (tag, text) =>
    Object.assign(document.createElement(tag), { textContent: text ?? "" });

  async function getJSON(path, params, init) {
    const url = params ? path + "?" + new URLSearchParams(params) : path;
    const r = await fetch(url, init);
    const data = await r.json().catch(() => ({}));
    if (!r.ok)
      throw Object.assign(new Error(data.error || "HTTP " + r.status), {
        status: r.status,
      });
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
      ["gpp", "выберите проект"],
    ]) {
      const sel = $(id);
      const keep = sel.value;
      sel.replaceChildren(new Option(label, ""));
      for (const p of projects) sel.append(new Option(p.id, p.id));
      sel.value = projects.some((p) => p.id === keep) ? keep : "";
      if (id === "rp" && $("tab-records").hidden === false && !sel.value) {
        sel.value = projects[0]?.id ?? "";
        loadRecords(true);
      }
      if (id === "gpp") {
        if (!sel.value) sel.value = projects[0]?.id ?? "";
        if (sel.value !== keep && $("tab-graph").hidden === false)
          loadGraphScene();
      }
    }
  }

  let projectsSeq = 0;
  let projectsLoading = false;
  const activeIndexActions = new Map();
  async function loadProjects() {
    const seq = ++projectsSeq;
    projectsLoading = true;
    $("perror").textContent = "";
    $("pstatus").textContent = "Загружаем проекты…";
    try {
      const { projects } = await getJSON("/api/projects");
      if (seq !== projectsSeq) return;
      $("prows").replaceChildren(
        ...projects.map((p) =>
          buildProjectRow(
            p,
            indexProject,
            openDelete,
            activeIndexActions.get(p.id),
          ),
        ),
      );
      $("ptable").hidden = projects.length === 0;
      $("pstatus").textContent = projects.length
        ? ""
        : "Пока нет проектов. Добавьте папку ниже.";
      projectsLoading = false;
      fillProjectSelect(projects);
    } catch (e) {
      if (seq !== projectsSeq) return;
      projectsLoading = false;
      $("pstatus").textContent = "";
      $("perror").textContent = e.message;
      if ($("tab-records").hidden === false && !$("rp").value)
        loadRecords(true);
    }
  }

  async function indexProject(project, index, remove, status) {
    activeIndexActions.set(project, status.parentElement);
    index.disabled = remove.disabled = true;
    status.className = "meta";
    status.textContent = "Запускаем индексацию…";
    try {
      await sendJSON("/api/reindex", "POST", { project });
      while (true) {
        const job = await getJSON("/api/reindex", { project });
        if (job.error) throw new Error(job.error);
        if (!job.running) break;
        status.textContent = `Индексация: ${job.done} / ${job.total}`;
        await new Promise((resolve) => setTimeout(resolve, 500));
      }
      status.textContent = "Индекс готов";
      await loadProjects();
    } catch (e) {
      status.className = "err";
      status.textContent = e.message;
    } finally {
      activeIndexActions.delete(project);
      index.disabled = remove.disabled = false;
    }
  }

  const addProject = $("add-project");
  addProject.onsubmit = async (ev) => {
    ev.preventDefault();
    if ($("np-submit").disabled) return;
    const error = $("np-error");
    const status = $("np-status");
    error.textContent = status.textContent = "";
    const kinds = $("np-kinds").querySelectorAll('input[type="checkbox"]');
    const data = projectFormValues({
      id: $("np-id").value,
      root: $("np-root").value,
      kinds: [...kinds]
        .filter((input) => input.checked)
        .map((input) => input.value),
    });
    if (!data.kinds.length) {
      error.textContent = "Выберите хотя бы один вид записей.";
      kinds[0].focus();
      return;
    }
    for (const field of addProject.elements) field.disabled = true;
    try {
      status.textContent = "Добавляем проект…";
      const { project } = await sendJSON("/api/projects", "POST", data);
      addProject.reset();
      status.textContent = `Проект «${project.id}» добавлен.`;
      await loadProjects();
    } catch (e) {
      status.textContent = "";
      error.textContent =
        e.status === 409
          ? "Проект уже существует, сначала удалите его."
          : e.message;
    } finally {
      for (const field of addProject.elements) field.disabled = false;
      if (document.activeElement === document.body && !$("tab-projects").hidden)
        $(error.textContent ? "np-id" : "np-root").focus();
    }
  };

  const confirm = $("confirm");
  const confirmDelete = $("confirm-delete");
  const confirmCancel = $("confirm-cancel");
  let projectToDelete;
  function openDelete(project) {
    projectToDelete = project;
    $("confirm-title").textContent = `Удалить проект «${project}»?`;
    $("confirm-error").textContent = "";
    confirm.showModal();
  }

  confirm.oncancel = (ev) => {
    if (confirmDelete.disabled) ev.preventDefault();
  };
  confirmDelete.onclick = async () => {
    if (confirmDelete.disabled) return;
    const project = projectToDelete;
    const error = $("confirm-error");
    error.textContent = "";
    if (project === "." || project === "..") {
      error.textContent =
        "Проект с ID «.» или «..» удалите через API с curl --path-as-is (Content-Type: application/json) или из registry.json.";
      return;
    }
    confirmDelete.disabled = confirmCancel.disabled = true;
    confirmDelete.textContent = "Удаляем…";
    try {
      await sendJSON("/api/projects/" + encodeURIComponent(project), "DELETE");
      confirm.close();
      await loadProjects();
      if (document.activeElement === document.body && !$("tab-projects").hidden)
        $("np-root").focus();
    } catch (e) {
      error.textContent = e.message;
    } finally {
      confirmDelete.disabled = confirmCancel.disabled = false;
      confirmDelete.textContent = "Удалить проект";
      if (confirm.open) confirmCancel.focus();
    }
  };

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
    $("rtable").hidden = $("rpages").hidden = true;
    $("rprev").disabled = $("rnext").disabled = true;
    $("rrows").replaceChildren();
    if (!project) {
      const error = $("perror").textContent;
      total.classList.toggle("err", !!error);
      if (error) total.textContent = error;
      else if (projectsLoading) total.textContent = "Загружаем проекты…";
      else if ($("rp").options.length > 1)
        total.textContent = "Выберите проект.";
      else total.textContent = "Сначала добавьте проект.";
      return;
    }
    total.textContent = "Загружаем записи…";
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
      total.textContent = data.total
        ? `Всего записей: ${data.total}`
        : "Записей нет.";
      $("rtable").hidden = data.records.length === 0;
      $("rpages").hidden = records.offset === 0 && data.total <= records.limit;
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
  $("rp").onchange = () => loadRecords(true);
  $("rprev").onclick = () => {
    records.offset -= records.limit;
    return loadRecords(false);
  };
  $("rnext").onclick = () => {
    records.offset += records.limit;
    return loadRecords(false);
  };

  const graphCanvas = $("gcanvas");
  let graphSeq = 0;
  let graphFrame = null;
  let graphAlpha = 1;
  let graphNodes = [];
  let graphEdges = [];
  let graphSelected = -1;
  let graphPointer = null;
  let graphDrag = null;
  let graphPanX = 0;
  let graphPanY = 0;
  let graphZoom = 1;

  function selectGraphNode(i) {
    graphSelected = i;
    const node = graphNodes[i];
    $("gopen").hidden = !node;
    $("ginfo").textContent = node
      ? [
          node.label,
          `Файл: ${node.file}`,
          `Степень: ${node.degree}`,
          `Соседи: ${[...node.neighbors].map((j) => graphNodes[j].label).join(", ") || "—"}`,
        ].join("\n")
      : "";
    scheduleGraphFrame();
  }

  async function loadGraphScene() {
    const seq = ++graphSeq;
    const project = $("gpp").value;
    const status = $("gstatus");
    graphNodes = [];
    graphEdges = [];
    graphDrag = graphPointer = null;
    graphPanX = graphPanY = 0;
    graphZoom = 1;
    selectGraphNode(-1);
    status.textContent = project ? "загрузка…" : "Выберите проект.";
    if (!project) return;
    try {
      const { nodes, edges } = await getJSON("/api/graph", {
        project,
        type: $("gtype").value,
      });
      if (seq !== graphSeq || $("tab-graph").hidden) return;
      graphNodes = nodes;
      graphEdges = graphLinks(nodes, edges);
      const radius =
        nodes.length > 1 ? Math.max(50, Math.sqrt(nodes.length) * 15) : 0;
      const size = Math.min(graphCanvas.clientWidth, graphCanvas.clientHeight);
      graphZoom = Math.max(0.1, Math.min(1, size / (radius * 2 + 40)));
      nodes.forEach((node, i) => {
        const angle = (2 * Math.PI * i) / nodes.length;
        Object.assign(node, {
          x: Math.cos(angle) * radius,
          y: Math.sin(angle) * radius,
          vx: 0,
          vy: 0,
          degree: 0,
          neighbors: new Set(graphNeighbors(graphEdges, i)),
        });
      });
      for (const { a, b } of graphEdges) {
        nodes[a].degree++;
        nodes[b].degree++;
      }
      for (const node of nodes) node.radius = 5 + Math.min(6, node.degree);
      for (const node of [...nodes]
        .sort((a, b) => b.degree - a.degree)
        .slice(0, 20))
        node.showLabel = true;
      status.textContent = graphEdges.length
        ? `узлов: ${nodes.length}, связей: ${graphEdges.length}`
        : "Связей не найдено";
      reheatGraph();
    } catch (e) {
      if (seq === graphSeq)
        status.textContent = "Ошибка /api/graph: " + e.message;
    }
  }

  function graphPoint(ev) {
    const rect = graphCanvas.getBoundingClientRect();
    const px = ev.clientX - rect.left;
    const py = ev.clientY - rect.top;
    return {
      px,
      py,
      x: (px - rect.width / 2) / graphZoom - graphPanX,
      y: (py - rect.height / 2) / graphZoom - graphPanY,
    };
  }

  function graphNodeAt({ x, y }) {
    for (let i = graphNodes.length - 1; i >= 0; i--) {
      const node = graphNodes[i];
      if (graphPick([node], x, y, node.radius) !== -1) return i;
    }
    return -1;
  }

  function scheduleGraphFrame() {
    if (graphFrame === null) graphFrame = requestAnimationFrame(drawGraph);
  }

  function reheatGraph() {
    graphAlpha = 1;
    scheduleGraphFrame();
  }

  function drawGraph() {
    graphFrame = null;
    if ($("tab-graph").hidden) return;
    const width = graphCanvas.clientWidth;
    const height = graphCanvas.clientHeight;
    const scale = window.devicePixelRatio || 1;
    const pixelWidth = Math.round(width * scale);
    const pixelHeight = Math.round(height * scale);
    if (graphCanvas.width !== pixelWidth) graphCanvas.width = pixelWidth;
    if (graphCanvas.height !== pixelHeight) graphCanvas.height = pixelHeight;
    const ctx = graphCanvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    ctx.clearRect(0, 0, width, height);
    if (!graphNodes.length) return;

    if (graphAlpha > 0) {
      graphStep(graphNodes, graphEdges, { alpha: graphAlpha });
      graphAlpha *= 0.985;
      if (graphAlpha < 0.02) {
        graphAlpha = 0;
        graphStep(graphNodes, graphEdges, { alpha: 0 });
      }
    }
    const hover = graphPointer ? graphNodeAt(graphPoint(graphPointer)) : -1;
    const hovered = graphNodes[hover];
    const selected = graphNodes[graphSelected];
    ctx.translate(width / 2, height / 2);
    ctx.scale(graphZoom, graphZoom);
    ctx.translate(graphPanX, graphPanY);
    ctx.strokeStyle = "#8297ac";
    ctx.lineWidth = 1 / graphZoom;
    for (const { a, b, weight } of graphEdges) {
      const opacity = Math.min(0.8, 0.15 + 0.1 * Math.log2(weight + 1));
      ctx.globalAlpha =
        hovered && a !== hover && b !== hover ? opacity * 0.2 : opacity;
      ctx.beginPath();
      ctx.moveTo(graphNodes[a].x, graphNodes[a].y);
      ctx.lineTo(graphNodes[b].x, graphNodes[b].y);
      ctx.stroke();
    }
    ctx.font = `${12 / graphZoom}px system-ui`;
    ctx.textBaseline = "middle";
    graphNodes.forEach((node, i) => {
      const active = !hovered || i === hover || hovered.neighbors.has(i);
      ctx.globalAlpha = active ? 1 : 0.2;
      ctx.fillStyle = i === graphSelected ? "#ffbd86" : "#7ce2cd";
      ctx.beginPath();
      ctx.arc(node.x, node.y, node.radius, 0, 2 * Math.PI);
      ctx.fill();
      if (
        node.showLabel ||
        i === graphSelected ||
        selected?.neighbors.has(i) ||
        (hovered && active)
      ) {
        ctx.fillStyle = "#edf2f7";
        ctx.fillText(node.label, node.x + node.radius + 3 / graphZoom, node.y);
      }
    });
    ctx.globalAlpha = 1;
    if (graphAlpha > 0) scheduleGraphFrame();
  }

  graphCanvas.onpointerdown = (ev) => {
    if (ev.button !== 0 || graphDrag) return;
    const start = graphPoint(ev);
    const node = graphNodes[graphNodeAt(start)];
    graphCanvas.setPointerCapture(ev.pointerId);
    graphDrag = {
      id: ev.pointerId,
      start,
      node,
      x: node?.x,
      y: node?.y,
      moved: false,
    };
    if (node) {
      node.fixed = true;
      node.vx = node.vy = 0;
    }
  };

  function moveGraphPointer(ev) {
    if (graphDrag && ev.pointerId !== graphDrag.id) return;
    graphPointer = ev;
    scheduleGraphFrame();
    if (!graphDrag) return;
    const at = graphPoint(ev);
    const { start, node } = graphDrag;
    if (Math.hypot(at.px - start.px, at.py - start.py) >= 4)
      graphDrag.moved = true;
    if (!graphDrag.moved) return;
    if (node) {
      node.x = graphDrag.x + at.x - start.x;
      node.y = graphDrag.y + at.y - start.y;
      reheatGraph();
    } else {
      graphPanX += at.x - start.x;
      graphPanY += at.y - start.y;
    }
  }

  function finishGraphDrag(ev) {
    if (ev.pointerId !== graphDrag?.id) return;
    if (ev.type === "pointerup") {
      moveGraphPointer(ev);
      if (!graphDrag.moved) selectGraphNode(graphNodeAt(graphPoint(ev)));
    }
    if (ev.type !== "pointerup" || ev.pointerType === "touch")
      graphPointer = null;
    const { node, moved } = graphDrag;
    if (node) node.fixed = false;
    graphDrag = null;
    if (node && moved) reheatGraph();
    else scheduleGraphFrame();
  }

  graphCanvas.onpointermove = moveGraphPointer;
  graphCanvas.onpointerup =
    graphCanvas.onpointercancel =
    graphCanvas.onlostpointercapture =
      finishGraphDrag;
  graphCanvas.onpointerleave = () => {
    graphPointer = null;
    scheduleGraphFrame();
  };
  graphCanvas.onwheel = (ev) => {
    if (!graphNodes.length || graphDrag) return;
    ev.preventDefault();
    const at = graphPoint(ev);
    const mode = ev.deltaMode;
    const delta =
      ev.deltaY * (mode === 1 ? 16 : mode === 2 ? graphCanvas.clientHeight : 1);
    graphZoom = Math.max(
      0.1,
      Math.min(4, graphZoom * Math.exp(-delta * 0.001)),
    );
    const after = graphPoint(ev);
    graphPanX += after.x - at.x;
    graphPanY += after.y - at.y;
    graphPointer = ev;
    scheduleGraphFrame();
  };
  graphCanvas.onkeydown = (ev) => {
    if (!graphNodes.length) return;
    if (ev.key === "Escape") selectGraphNode(-1);
    else if (ev.key === "ArrowRight" || ev.key === "ArrowLeft") {
      ev.preventDefault();
      const count = graphNodes.length;
      const start =
        graphSelected < 0 && ev.key === "ArrowLeft" ? 0 : graphSelected;
      selectGraphNode(
        (start + (ev.key === "ArrowRight" ? 1 : -1) + count) % count,
      );
    }
  };

  if (typeof window !== "undefined")
    window.addEventListener("resize", scheduleGraphFrame);
  $("gpp").onchange = $("gtype").onchange = loadGraphScene;
  $("gopen").onclick = () => {
    const node = graphNodes[graphSelected];
    if (!node) return;
    const isEntityGraph = $("gtype").value === "text";
    $("rp").value = $("gpp").value;
    $("rk").value = "";
    $("rpath").value = isEntityGraph ? "" : node.file;
    $("rq").value = isEntityGraph ? node.label : "";
    document.querySelector('nav button[data-tab="records"]').click();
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
      document.querySelectorAll("nav button").forEach((x) => {
        if (x === b) x.setAttribute("aria-current", "page");
        else x.removeAttribute("aria-current");
      });
      for (const t of ["projects", "search", "records", "graph", "models"])
        $("tab-" + t).hidden = t !== b.dataset.tab;
      if (b.dataset.tab === "projects") loadProjects();
      if (b.dataset.tab === "records") {
        const select = $("rp");
        if (!select.value) select.value = select.options[1]?.value ?? "";
        loadRecords(true);
      }
      if (b.dataset.tab === "graph") loadGraphScene();
      if (b.dataset.tab === "models") loadModels();
    };
  });

  loadProjects();
}

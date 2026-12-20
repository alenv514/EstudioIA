const PROVIDER_META = {
  gemini: {
    name: "Gemini",
    defaultModel: "gemini-2.5-flash",
    keyLabel: "Clave API de Gemini",
    modelLabel: "Modelo Gemini",
    placeholder: "AIza...",
    help: "Obtén tu clave gratuita en Google AI Studio (aistudio.google.com/apikey). Ideal también para estudiar desde fotos o capturas.",
  },
  nvidia: {
    name: "NVIDIA",
    defaultModel: "nvidia/nemotron-3.5-super-vl-120b-a12b",
    keyLabel: "Clave API de NVIDIA (NIM)",
    modelLabel: "Modelo NVIDIA",
    placeholder: "nvapi-...",
    help: "Obtén tu clave gratuita en NVIDIA Build (build.nvidia.com). Ideal para estudiar varios PDFs largos y generar quizzes o sites.",
  },
};

const state = {
  settings: {
    configured: false,
    provider: "gemini",
    api_key_masked: "",
    model_name: "",
    library_dir: "",
    default_library_dir: "",
    update_repo: "",
    app_version: "1.0.0",
    can_self_update: false,
  },
  availableUpdate: null,
  topics: [],
  currentTopic: null,
  selectedSourceIds: new Set(),
  activeTab: "material",
  cardFilter: "all",
  cardIndex: 0,
  cardFlipped: false,
  collapsedBranches: new Set(),
  selectedMindMapNode: null,
  mindMapFullscreen: false,
  mindMapShowDetails: false,
  siteFullscreen: false,
  quizView: "lobby",
  quizSession: null,
};

const $ = (id) => document.getElementById(id);

async function api(url, options = {}) {
  const res = await fetch(url, options);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(body.error || "Ocurrió un error inesperado.");
  }
  return body;
}

function renderMath(rootEl) {
  if (!rootEl || typeof window.renderMathInElement !== "function") return;
  try {
    window.renderMathInElement(rootEl, {
      delimiters: [
        { left: "$$", right: "$$", display: true },
        { left: "$", right: "$", display: false },
        { left: "\\(", right: "\\)", display: false },
        { left: "\\[", right: "\\]", display: true },
      ],
      throwOnError: false,
      strict: false,
      trust: false,
    });
  } catch (err) {
    console.warn("KaTeX render error:", err);
  }
}

function showToast(message, type = "ok") {
  const el = $("toast-banner");
  el.textContent = message;
  el.className = `toast ${type === "error" ? "toast-error" : "toast-ok"}`;
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => {
    el.classList.add("hidden");
  }, 5000);
}

function toastWithFallback(baseMessage, responseData) {
  if (responseData?.fallback_model) {
    showToast(`${baseMessage} (respaldo automático: ${responseData.fallback_model})`);
  } else {
    showToast(baseMessage);
  }
}

function providerLabel(provider = state.settings.provider) {
  return (PROVIDER_META[provider] || PROVIDER_META.gemini).name;
}

function setLoading(active, label = `Procesando con ${providerLabel()}...`) {
  const bar = $("loading-bar");
  $("loading-text").textContent = label;
  bar.classList.toggle("hidden", !active);
  document
    .querySelectorAll(".gen-box button, .studio-panel button[data-gen], #btn-regen-summary, #btn-regen-mindmap, #btn-regen-site")
    .forEach((btn) => {
      btn.disabled = active;
    });
}

function getSavedProviderInfo(provider) {
  const entry = state.settings.providers?.[provider];
  if (entry) return entry;
  if (state.settings.configured && (state.settings.provider || "gemini") === provider) {
    return {
      configured: true,
      api_key_masked: state.settings.api_key_masked,
      model_name: state.settings.model_name,
    };
  }
  return { configured: false, api_key_masked: "", model_name: "" };
}

function applyProviderFormMeta(provider, preferredModel = "") {
  const key = PROVIDER_META[provider] ? provider : "gemini";
  const meta = PROVIDER_META[key];
  const savedInfo = getSavedProviderInfo(key);
  const otherKey = key === "gemini" ? "nvidia" : "gemini";
  const otherInfo = getSavedProviderInfo(otherKey);
  const otherMeta = PROVIDER_META[otherKey];

  $("settings-provider").value = key;
  $("settings-provider-help").textContent = meta.help;
  $("settings-key-label").textContent = meta.keyLabel;
  $("settings-model-label").textContent = meta.modelLabel;
  $("settings-api-key").placeholder = meta.placeholder;

  const sel = $("settings-model-select");
  const modelToUse = (preferredModel || savedInfo.model_name || meta.defaultModel).trim();
  const matchesCurrentList = Array.from(sel.options).some((o) => o.value === modelToUse);
  if (!matchesCurrentList) {
    sel.replaceChildren();
    const values = modelToUse === meta.defaultModel ? [meta.defaultModel] : [modelToUse, meta.defaultModel];
    values.forEach((m) => {
      const opt = document.createElement("option");
      opt.value = m;
      opt.textContent = m === meta.defaultModel ? `${m} (por defecto)` : m;
      sel.appendChild(opt);
    });
  }
  sel.value = modelToUse;

  const maskEl = $("settings-current-mask");
  if (savedInfo.configured) {
    const backupText = otherInfo.configured
      ? ` Respaldo automático activo con ${otherMeta.name} (${otherInfo.api_key_masked}) si se agota la cuota.`
      : "";
    maskEl.textContent = `Clave guardada (${meta.name}): ${savedInfo.api_key_masked} (deja vacío para mantenerla).${backupText}`;
  } else if (otherInfo.configured) {
    maskEl.textContent = `Aún no hay clave guardada de ${meta.name}. Pega una aquí para usarla (tu clave de ${otherMeta.name} ${otherInfo.api_key_masked} se mantendrá guardada como respaldo).`;
  } else {
    maskEl.textContent = "Aún no hay una clave guardada.";
  }
}

function renderSettingsUI() {
  const pill = $("api-status-pill");
  const banner = $("onboarding-banner");
  if (state.settings.configured) {
    const pName = providerLabel();
    const fallbackModel = (PROVIDER_META[state.settings.provider] || PROVIDER_META.gemini).defaultModel;
    const otherKey = (state.settings.provider || "gemini") === "gemini" ? "nvidia" : "gemini";
    const hasBackup = getSavedProviderInfo(otherKey).configured;
    const backupTag = hasBackup ? ` + respaldo ${providerLabel(otherKey)}` : "";
    pill.textContent = `${pName} listo (${state.settings.model_name || fallbackModel})${backupTag}`;
    pill.className = "status-pill status-ok";
    banner.classList.add("hidden");
  } else {
    pill.textContent = "Sin clave de IA";
    pill.className = "status-pill status-warn";
    banner.classList.remove("hidden");
  }
  renderUpdateButton();
}

function renderUpdateButton() {
  const btn = $("btn-check-update");
  if (!btn) return;
  const ver = state.settings.app_version || "1.0.0";
  if (state.availableUpdate?.update_available) {
    btn.textContent = `Actualizar a v${state.availableUpdate.latest_version}`;
    btn.className = "btn btn-green btn-full btn-sm";
  } else {
    btn.textContent = `Buscar actualización (v${ver})`;
    btn.className = "btn btn-outline btn-full btn-sm";
  }
}

function renderTopicsList() {
  const list = $("topics-list");
  list.replaceChildren();
  if (!state.topics.length) {
    const empty = document.createElement("p");
    empty.className = "muted";
    empty.textContent = "Todavía no hay temas creados.";
    list.appendChild(empty);
    return;
  }

  state.topics.forEach((t) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `topic-nav-item ${state.currentTopic?.id === t.id ? "active" : ""}`;

    const title = document.createElement("span");
    title.className = "topic-nav-title";
    title.textContent = t.title;

    const meta = document.createElement("span");
    meta.className = "topic-nav-meta";
    const masteredText = `${t.flashcard_mastered}/${t.flashcard_total} tarjetas`;
    const missText = t.mistakes_count > 0 ? `${t.mistakes_count} fallos` : "Al día";

    const left = document.createElement("span");
    left.textContent = masteredText;
    const right = document.createElement("span");
    right.textContent = missText;

    meta.append(left, right);
    btn.append(title, meta);
    btn.addEventListener("click", () => selectTopic(t.id));
    list.appendChild(btn);
  });
}

function switchTab(tabName) {
  state.activeTab = tabName;
  if (tabName !== "mindmap" && state.mindMapFullscreen) {
    state.mindMapFullscreen = false;
    $("mindmap-card")?.classList.remove("panel-fullscreen");
  }
  if (tabName !== "site" && state.siteFullscreen) {
    state.siteFullscreen = false;
    $("site-card")?.classList.remove("panel-fullscreen");
  }
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabName}`);
  });
  if (tabName === "mindmap") {
    requestAnimationFrame(drawMindMapLinks);
  }
  if (tabName === "site") {
    renderInteractiveSite();
  }
}

function syncSelectedSourceIds(sources, selectNewByDefault = true) {
  const validIds = new Set(sources.map((s) => s.id));
  for (const id of Array.from(state.selectedSourceIds)) {
    if (!validIds.has(id)) state.selectedSourceIds.delete(id);
  }
  if (selectNewByDefault) {
    sources.forEach((s) => state.selectedSourceIds.add(s.id));
  }
}

function renderSources() {
  const sources = state.currentTopic?.sources || [];
  $("sources-count").textContent = `${sources.length} ${sources.length === 1 ? "fuente" : "fuentes"}`;
  const box = $("sources-list");
  box.replaceChildren();

  if (!sources.length) {
    const empty = document.createElement("div");
    empty.className = "empty-inline";
    empty.textContent = "Sube un PDF, imagen de temario, pega texto o sincroniza tu carpeta de materias.";
    box.appendChild(empty);
    return;
  }

  sources.forEach((src) => {
    const row = document.createElement("div");
    row.className = "source-item";

    const info = document.createElement("div");
    info.className = "source-item-info";

    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.className = "source-check";
    checkbox.checked = state.selectedSourceIds.has(src.id);
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) state.selectedSourceIds.add(src.id);
      else state.selectedSourceIds.delete(src.id);
      updateChatSourcesPill();
    });
    info.appendChild(checkbox);

    if (src.kind === "image") {
      const img = document.createElement("img");
      img.className = "source-thumb";
      img.src = `/api/sources/${src.id}/file`;
      img.alt = src.filename;
      info.appendChild(img);
    } else {
      const badge = document.createElement("span");
      badge.className = `pill ${src.kind === "pdf" ? "pill-pink" : "pill-green"}`;
      badge.textContent = src.kind === "pdf" ? `PDF · ${src.page_count}p` : "TEXTO";
      info.appendChild(badge);
    }

    const textWrap = document.createElement("div");
    const name = document.createElement("div");
    name.className = "source-name";
    name.textContent = src.filename;
    textWrap.appendChild(name);
    if (src.external_path) {
      const originTag = document.createElement("span");
      originTag.className = "muted";
      originTag.textContent = "Desde carpeta";
      textWrap.appendChild(originTag);
    }
    info.appendChild(textWrap);

    const del = document.createElement("button");
    del.type = "button";
    del.className = "btn btn-sm btn-outline";
    del.textContent = "Quitar";
    del.addEventListener("click", async () => {
      try {
        await api(`/api/sources/${src.id}`, { method: "DELETE" });
        state.selectedSourceIds.delete(src.id);
        await refreshCurrentTopic();
        showToast("Material quitado del tema.");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    row.append(info, del);
    box.appendChild(row);
  });
}

function appendFormattedInline(parentEl, rawText) {
  const text = String(rawText || "");
  const tokenRe =
    /(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$(?:\\.|[^$\n])+?\$|\*\*([^*\n]+?)\*\*|__([^_\n]+?)__|\*([^*\n]+?)\*|`([^`\n]+?)`)/g;
  let lastIndex = 0;
  let match;
  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parentEl.appendChild(document.createTextNode(text.slice(lastIndex, match.index)));
    }
    if (match[2] !== undefined || match[3] !== undefined) {
      const strong = document.createElement("strong");
      appendFormattedInline(strong, match[2] ?? match[3]);
      parentEl.appendChild(strong);
    } else if (match[4] !== undefined) {
      const em = document.createElement("em");
      appendFormattedInline(em, match[4]);
      parentEl.appendChild(em);
    } else if (match[5] !== undefined) {
      const code = document.createElement("code");
      code.className = "rt-code";
      code.textContent = match[5];
      parentEl.appendChild(code);
    } else {
      parentEl.appendChild(document.createTextNode(match[0]));
    }
    lastIndex = tokenRe.lastIndex;
  }
  if (lastIndex < text.length) {
    parentEl.appendChild(document.createTextNode(text.slice(lastIndex)));
  }
}

function setRichInlineText(el, rawText) {
  if (!el) return;
  el.replaceChildren();
  appendFormattedInline(el, rawText);
}

function renderRichText(container, rawText) {
  const normalized = String(rawText || "").replace(/\n+\s*([.,;:])(?=\s|$)/g, "$1");
  const lines = normalized.split(/\r?\n/);
  let listEl = null;
  let listTag = "";

  const flushList = () => {
    if (listEl) {
      container.appendChild(listEl);
      listEl = null;
      listTag = "";
    }
  };

  for (let i = 0; i < lines.length; i += 1) {
    const trimmed = lines[i].trim();
    if (!trimmed) {
      flushList();
      continue;
    }

    if (trimmed.startsWith("$$") && (trimmed === "$$" || !trimmed.slice(2).includes("$$"))) {
      flushList();
      const mathLines = [trimmed];
      while (i + 1 < lines.length) {
        i += 1;
        const nextLine = lines[i].trim();
        mathLines.push(nextLine);
        if (nextLine.includes("$$")) break;
      }
      const p = document.createElement("p");
      p.className = "rt-math-block";
      p.textContent = mathLines.join("\n");
      container.appendChild(p);
      continue;
    }

    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      flushList();
      const hr = document.createElement("hr");
      hr.className = "rt-hr";
      container.appendChild(hr);
      continue;
    }

    const headingMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (headingMatch) {
      flushList();
      const h = document.createElement("h5");
      h.className = `rt-heading rt-h${headingMatch[1].length}`;
      appendFormattedInline(h, headingMatch[2]);
      container.appendChild(h);
      continue;
    }

    const ulMatch = trimmed.match(/^[-*•]\s+(.+)$/);
    if (ulMatch) {
      if (listTag !== "ul") {
        flushList();
        listTag = "ul";
        listEl = document.createElement("ul");
        listEl.className = "rt-list";
      }
      const li = document.createElement("li");
      appendFormattedInline(li, ulMatch[1]);
      listEl.appendChild(li);
      continue;
    }

    const olMatch = trimmed.match(/^(\d+)[.)]\s+(.+)$/);
    if (olMatch) {
      const startNum = Number(olMatch[1]);
      if (listTag !== "ol") {
        flushList();
        listTag = "ol";
        listEl = document.createElement("ol");
        listEl.className = "rt-list";
        if (Number.isFinite(startNum) && startNum > 1) {
          listEl.start = startNum;
        }
      }
      const li = document.createElement("li");
      appendFormattedInline(li, olMatch[2]);
      listEl.appendChild(li);
      continue;
    }

    flushList();
    const p = document.createElement("p");
    appendFormattedInline(p, trimmed);
    container.appendChild(p);
  }
  flushList();
}

function updateChatSourcesPill() {
  const pill = $("chat-sources-pill");
  if (!pill) return;
  const count = state.selectedSourceIds.size;
  pill.textContent = `${count} ${count === 1 ? "fuente marcada" : "fuentes marcadas"}`;
  pill.className = count > 0 ? "pill pill-green" : "pill pill-pink";
}

function renderChat() {
  const box = $("chat-messages");
  const sugBox = $("chat-suggestions");
  const clearBtn = $("btn-clear-chat");
  if (!box || !state.currentTopic) return;

  updateChatSourcesPill();
  const messages = state.currentTopic.chat_messages || [];
  if (clearBtn) clearBtn.disabled = messages.length === 0;
  if (sugBox) sugBox.classList.toggle("hidden", messages.length > 0);

  box.replaceChildren();
  if (!messages.length) {
    const empty = document.createElement("div");
    empty.className = "empty-inline";
    empty.textContent =
      "Aún no hay mensajes. Escribe cualquier duda sobre los archivos o fórmulas de este tema, o usa una pregunta rápida abajo.";
    box.appendChild(empty);
    return;
  }

  messages.forEach((msg) => {
    const row = document.createElement("div");
    row.className = `chat-msg ${msg.role === "user" ? "chat-msg-user" : "chat-msg-assistant"}`;

    const meta = document.createElement("div");
    meta.className = "chat-msg-role";
    meta.textContent = msg.role === "user" ? "Tú" : "Tutor IA";
    row.appendChild(meta);

    const body = document.createElement("div");
    body.className = "chat-msg-body";
    renderRichText(body, msg.content);
    row.appendChild(body);

    if (msg.role === "assistant" && msg.source_hint) {
      const hint = document.createElement("div");
      hint.className = "chat-msg-source";
      hint.textContent = `Fuente: ${msg.source_hint}`;
      row.appendChild(hint);
    }

    box.appendChild(row);
    if (msg.role === "assistant") {
      renderMath(body);
    }
  });
  box.scrollTop = box.scrollHeight;
}

function renderSummary() {
  const box = $("summary-content");
  box.replaceChildren();
  const summary = state.currentTopic?.summary;

  if (!summary) {
    const empty = document.createElement("div");
    empty.className = "empty-inline";
    empty.textContent = "Todavía no hay resumen generado. Ve a '1. Material' y pulsa 'Generar Resumen clave'.";
    box.appendChild(empty);
    return;
  }

  const p = document.createElement("p");
  setRichInlineText(p, summary.overview);
  box.appendChild(p);

  if (summary.key_points?.length) {
    const h4 = document.createElement("h4");
    h4.textContent = "Puntos clave del tema";
    const ul = document.createElement("ul");
    summary.key_points.forEach((pt) => {
      const li = document.createElement("li");
      setRichInlineText(li, pt);
      ul.appendChild(li);
    });
    box.append(h4, ul);
  }

  if (summary.formulas?.length) {
    const h4 = document.createElement("h4");
    h4.textContent = "Fórmulas clave y cómo usarlas";
    const list = document.createElement("div");
    list.className = "formula-list";
    summary.formulas.forEach((item) => {
      const card = document.createElement("div");
      card.className = "formula-card";

      const title = document.createElement("div");
      title.className = "formula-card-title";
      title.textContent = item.name || "Fórmula";
      card.appendChild(title);

      if (item.formula_latex) {
        const mathBox = document.createElement("div");
        mathBox.className = "formula-math-box";
        mathBox.textContent = item.formula_latex;
        card.appendChild(mathBox);
      }

      if (item.variables?.length) {
        const varLabel = document.createElement("div");
        varLabel.className = "formula-subtitle";
        varLabel.textContent = "Qué significa cada símbolo";
        const varList = document.createElement("ul");
        varList.className = "formula-var-list";
        item.variables.forEach((v) => {
          const li = document.createElement("li");
          setRichInlineText(li, v);
          varList.appendChild(li);
        });
        card.append(varLabel, varList);
      }

      if (item.how_to_use) {
        const useLabel = document.createElement("div");
        useLabel.className = "formula-subtitle";
        useLabel.textContent = "Cómo se utiliza";
        const useText = document.createElement("p");
        useText.className = "formula-use";
        setRichInlineText(useText, item.how_to_use);
        card.append(useLabel, useText);
      }

      if (item.example) {
        const exLabel = document.createElement("div");
        exLabel.className = "formula-subtitle";
        exLabel.textContent = "Ejemplo resuelto";
        const exText = document.createElement("p");
        exText.className = "formula-example";
        setRichInlineText(exText, item.example);
        card.append(exLabel, exText);
      }

      list.appendChild(card);
    });
    box.append(h4, list);
  }

  if (summary.study_tips?.length) {
    const h4 = document.createElement("h4");
    h4.textContent = "Consejos para la prueba";
    const ul = document.createElement("ul");
    summary.study_tips.forEach((tip) => {
      const li = document.createElement("li");
      setRichInlineText(li, tip);
      ul.appendChild(li);
    });
    box.append(h4, ul);
  }

  renderMath(box);
}

function showMindMapDetail(node, kindLabel) {
  state.selectedMindMapNode = { node, kindLabel };
  $("mm-detail-title").textContent = node.title || node.center_topic || "Tema";
  $("mm-detail-kind").textContent = kindLabel;
  setRichInlineText($("mm-detail-body"), node.detail || node.summary || node.center_summary || "");
  const kwBox = $("mm-detail-keywords");
  kwBox.replaceChildren();
  (node.keywords || []).forEach((kw) => {
    const span = document.createElement("span");
    span.className = "pill pill-green";
    span.textContent = kw;
    kwBox.appendChild(span);
  });
  renderMath($("mm-detail-title"));
  renderMath($("mm-detail-body"));
  renderMath(kwBox);
}

function setMindMapNodeContent(btn, titleText, descText = "", keywords = [], badgeText = "") {
  btn.replaceChildren();
  const topRow = document.createElement("span");
  topRow.className = "mm-inline-head";
  if (badgeText) {
    const numEl = document.createElement("span");
    numEl.className = "mm-branch-num";
    numEl.textContent = badgeText;
    topRow.appendChild(numEl);
  }
  const titleEl = document.createElement("span");
  titleEl.className = "mm-inline-title";
  titleEl.textContent = titleText || "";
  topRow.appendChild(titleEl);
  btn.appendChild(topRow);
  if (state.mindMapShowDetails && descText) {
    const descEl = document.createElement("span");
    descEl.className = "mm-inline-desc";
    descEl.textContent = descText;
    btn.appendChild(descEl);
  }
  if (state.mindMapShowDetails && keywords?.length) {
    const kwRow = document.createElement("span");
    kwRow.className = "mm-inline-kw-row";
    keywords.slice(0, 3).forEach((kw) => {
      const chip = document.createElement("span");
      chip.className = "mm-inline-kw";
      chip.textContent = kw;
      kwRow.appendChild(chip);
    });
    btn.appendChild(kwRow);
  }
}

function drawMindMapLinks() {
  const tree = $("mindmap-tree");
  const canvas = tree?.querySelector(".mm-canvas-inner");
  const svg = canvas?.querySelector(".mm-links-svg");
  const rootEl = canvas?.querySelector(".mm-root-node");
  if (!tree || !canvas || !svg || !rootEl) return;

  const canvasRect = canvas.getBoundingClientRect();
  if (canvasRect.width === 0 || canvasRect.height === 0) return;

  const w = Math.ceil(canvas.scrollWidth);
  const h = Math.ceil(canvas.scrollHeight);
  svg.setAttribute("width", String(w));
  svg.setAttribute("height", String(h));
  svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
  svg.replaceChildren();

  const svgNs = "http://www.w3.org/2000/svg";
  const appendCurve = (x1, y1, x2, y2, kind, isActive) => {
    const dx = Math.max(24, (x2 - x1) * 0.52);
    const d = `M ${x1.toFixed(1)} ${y1.toFixed(1)} C ${(x1 + dx).toFixed(1)} ${y1.toFixed(1)}, ${(x2 - dx).toFixed(1)} ${y2.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`;
    const path = document.createElementNS(svgNs, "path");
    path.setAttribute("d", d);
    path.setAttribute("fill", "none");
    path.setAttribute("class", `mm-link mm-link-${kind}${isActive ? " active" : ""}`);
    svg.appendChild(path);

    const dot = document.createElementNS(svgNs, "circle");
    dot.setAttribute("cx", x2.toFixed(1));
    dot.setAttribute("cy", y2.toFixed(1));
    dot.setAttribute("r", isActive ? "4" : "3");
    dot.setAttribute("class", `mm-link-dot mm-link-dot-${kind}${isActive ? " active" : ""}`);
    svg.appendChild(dot);
  };

  const rootRect = rootEl.getBoundingClientRect();
  const rootX = rootRect.right - canvasRect.left;
  const rootY = rootRect.top + rootRect.height / 2 - canvasRect.top;

  canvas.querySelectorAll(".mm-branch-row").forEach((row) => {
    const card = row.querySelector(".mm-branch-card");
    if (!card) return;
    const cardRect = card.getBoundingClientRect();
    const bx1 = cardRect.left - canvasRect.left;
    const by1 = cardRect.top + cardRect.height / 2 - canvasRect.top;
    const branchBtn = card.querySelector(".mm-branch-btn");
    const branchActive =
      Boolean(branchBtn?.classList.contains("active")) ||
      Boolean(row.querySelector(".mm-leaf-btn.active"));
    appendCurve(rootX, rootY, bx1, by1, "branch", branchActive);

    const bx2 = cardRect.right - canvasRect.left;
    row.querySelectorAll(".mm-leaf-btn").forEach((leafBtn) => {
      const lRect = leafBtn.getBoundingClientRect();
      const lx = lRect.left - canvasRect.left;
      const ly = lRect.top + lRect.height / 2 - canvasRect.top;
      const leafActive = leafBtn.classList.contains("active");
      appendCurve(bx2, by1, lx, ly, "leaf", leafActive);
    });
  });
}

function updateMindMapControls(mm) {
  const card = $("mindmap-card");
  const fsBtn = $("btn-mm-fullscreen");
  const expBtn = $("btn-mm-expand");
  const colBtn = $("btn-mm-collapse");
  if (!mm) {
    state.mindMapFullscreen = false;
    card?.classList.remove("panel-fullscreen");
    if (fsBtn) {
      fsBtn.textContent = "Ampliar mapa";
      fsBtn.disabled = true;
    }
    if (expBtn) {
      expBtn.textContent = "Expandir todo";
      expBtn.disabled = true;
    }
    if (colBtn) colBtn.disabled = true;
    return;
  }

  const branches = mm.branches || [];
  card?.classList.toggle("panel-fullscreen", state.mindMapFullscreen);
  if (fsBtn) {
    fsBtn.textContent = state.mindMapFullscreen ? "Vista normal" : "Ampliar mapa";
    fsBtn.disabled = false;
  }
  const hasCollapsed = state.collapsedBranches.size > 0;
  if (expBtn) {
    if (hasCollapsed) {
      expBtn.textContent = "Expandir todo";
      expBtn.disabled = false;
    } else if (!state.mindMapShowDetails) {
      expBtn.textContent = "Expandir detalles";
      expBtn.disabled = false;
    } else {
      expBtn.textContent = "Todo expandido";
      expBtn.disabled = true;
    }
  }
  if (colBtn) {
    colBtn.disabled =
      branches.length === 0 || (state.collapsedBranches.size >= branches.length && !state.mindMapShowDetails);
  }
}

function renderMindMap() {
  const mm = state.currentTopic?.mind_map;
  updateMindMapControls(mm);
  if (!mm) {
    $("mindmap-empty").classList.remove("hidden");
    $("mindmap-stage").classList.add("hidden");
    return;
  }

  $("mindmap-empty").classList.add("hidden");
  $("mindmap-stage").classList.remove("hidden");

  const tree = $("mindmap-tree");
  tree.replaceChildren();

  const canvas = document.createElement("div");
  canvas.className = "mm-canvas-inner";
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "mm-links-svg");
  svg.setAttribute("aria-hidden", "true");
  canvas.appendChild(svg);

  const rootBtn = document.createElement("button");
  rootBtn.type = "button";
  const isRootActive =
    !state.selectedMindMapNode || state.selectedMindMapNode.kindLabel === "Tema central";
  rootBtn.className = `mm-root-node ${isRootActive ? "active" : ""}`;
  const rootEyebrow = document.createElement("span");
  rootEyebrow.className = "mm-root-eyebrow";
  rootEyebrow.textContent = `Mapa del tema · ${(mm.branches || []).length} ramas`;
  const rootTitle = document.createElement("span");
  rootTitle.className = "mm-root-title";
  rootTitle.textContent = mm.center_topic || "";
  rootBtn.append(rootEyebrow, rootTitle);
  rootBtn.addEventListener("click", () => {
    showMindMapDetail(mm, "Tema central");
    renderMindMap();
  });
  canvas.appendChild(rootBtn);

  const branchesWrap = document.createElement("div");
  branchesWrap.className = "mm-branches";

  (mm.branches || []).forEach((branch, idx) => {
    const row = document.createElement("div");
    row.className = "mm-branch-row";

    const card = document.createElement("div");
    const isBranchActive =
      state.selectedMindMapNode?.kindLabel === "Rama principal" &&
      state.selectedMindMapNode?.node === branch;
    const isLeafInBranchActive =
      state.selectedMindMapNode?.kindLabel === "Subtema" &&
      (branch.nodes || []).includes(state.selectedMindMapNode?.node);
    card.className = `mm-branch-card${isBranchActive || isLeafInBranchActive ? " has-active" : ""}`;

    const bBtn = document.createElement("button");
    bBtn.type = "button";
    bBtn.className = `mm-branch-btn ${isBranchActive ? "active" : ""}`;
    setMindMapNodeContent(bBtn, branch.title, branch.summary, [], String(idx + 1));
    bBtn.addEventListener("click", () => {
      showMindMapDetail(branch, "Rama principal");
      renderMindMap();
    });

    const collapsed = state.collapsedBranches.has(idx);
    const leafCount = (branch.nodes || []).length;
    const toggleBtn = document.createElement("button");
    toggleBtn.type = "button";
    toggleBtn.className = `mm-toggle-btn${collapsed ? " is-collapsed" : ""}`;
    toggleBtn.title = collapsed ? "Expandir subtemas" : "Ocultar subtemas";
    toggleBtn.textContent = collapsed ? `+${leafCount}` : "−";
    toggleBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (state.collapsedBranches.has(idx)) state.collapsedBranches.delete(idx);
      else state.collapsedBranches.add(idx);
      renderMindMap();
    });

    card.append(bBtn, toggleBtn);
    row.appendChild(card);

    if (!collapsed && leafCount) {
      const leavesWrap = document.createElement("div");
      leavesWrap.className = "mm-leaves";
      branch.nodes.forEach((leaf) => {
        const lBtn = document.createElement("button");
        lBtn.type = "button";
        const isLeafActive =
          state.selectedMindMapNode?.kindLabel === "Subtema" &&
          state.selectedMindMapNode?.node === leaf;
        lBtn.className = `mm-leaf-btn ${isLeafActive ? "active" : ""}`;
        setMindMapNodeContent(lBtn, leaf.title, leaf.detail, leaf.keywords || []);
        lBtn.addEventListener("click", () => {
          showMindMapDetail(leaf, "Subtema");
          renderMindMap();
        });
        leavesWrap.appendChild(lBtn);
      });
      row.appendChild(leavesWrap);
    }

    branchesWrap.appendChild(row);
  });

  canvas.appendChild(branchesWrap);
  tree.appendChild(canvas);
  renderMath(tree);
  requestAnimationFrame(drawMindMapLinks);
  if (!state.selectedMindMapNode) {
    showMindMapDetail(mm, "Tema central");
  }
}

function renderInteractiveSite(forceReload = false) {
  const site = state.currentTopic?.interactive_site;
  const card = $("site-card");
  const frame = $("site-preview-frame");
  const empty = $("site-empty");
  const dlBtn = $("btn-download-site");
  const fsBtn = $("btn-site-fullscreen");
  const reloadBtn = $("btn-site-reload");

  if (!site) {
    state.siteFullscreen = false;
    card?.classList.remove("panel-fullscreen");
    $("site-title-heading").textContent = "Sitio interactivo de estudio";
    empty.classList.remove("hidden");
    frame.classList.add("hidden");
    frame.removeAttribute("src");
    frame.dataset.loadedKey = "";
    dlBtn.disabled = true;
    fsBtn.disabled = true;
    fsBtn.textContent = "Ampliar site";
    reloadBtn.disabled = true;
    return;
  }

  $("site-title-heading").textContent = site.title || "Sitio interactivo de estudio";
  empty.classList.add("hidden");
  frame.classList.remove("hidden");
  card?.classList.toggle("panel-fullscreen", state.siteFullscreen);
  fsBtn.disabled = false;
  fsBtn.textContent = state.siteFullscreen ? "Vista normal" : "Ampliar site";
  reloadBtn.disabled = false;
  dlBtn.disabled = false;

  if (state.activeTab !== "site" && !forceReload) {
    return;
  }

  const loadKey = `${state.currentTopic.id}:${site.updated_at || ""}`;
  if (forceReload || frame.dataset.loadedKey !== loadKey) {
    const bust = forceReload ? Date.now() : encodeURIComponent(site.updated_at || Date.now());
    frame.src = `/api/topics/${state.currentTopic.id}/site/preview?v=${bust}`;
    frame.dataset.loadedKey = loadKey;
  }
}

function renderStudioBadges() {
  const topic = state.currentTopic;
  if (!topic) return;

  const mmBadge = $("studio-badge-mindmap");
  mmBadge.textContent = topic.mind_map ? "Listo" : "Nuevo";
  mmBadge.className = `pill ${topic.mind_map ? "pill-green" : ""}`;

  const cards = topic.flashcards || [];
  const mastered = cards.filter((c) => c.status === "mastered").length;
  $("studio-badge-cards").textContent = `${mastered}/${cards.length}`;

  const questions = topic.quiz_questions || [];
  $("studio-badge-quiz").textContent = `${questions.length} preg.`;

  const sumBadge = $("studio-badge-summary");
  sumBadge.textContent = topic.summary ? "Listo" : "Nuevo";
  sumBadge.className = `pill ${topic.summary ? "pill-green" : ""}`;

  const siteBadge = $("studio-badge-site");
  siteBadge.textContent = topic.interactive_site ? "Listo" : "Nuevo";
  siteBadge.className = `pill ${topic.interactive_site ? "pill-green" : ""}`;
}

function getFilteredCards() {
  const cards = state.currentTopic?.flashcards || [];
  if (state.cardFilter === "review") {
    return cards.filter((c) => c.status === "needs_review");
  }
  return cards;
}

function renderFlashcards() {
  const allCards = state.currentTopic?.flashcards || [];
  const mastered = allCards.filter((c) => c.status === "mastered").length;
  $("cards-progress-label").textContent = `${mastered}/${allCards.length} dominadas`;
  $("cards-progress-fill").style.width = allCards.length ? `${Math.round((mastered / allCards.length) * 100)}%` : "0%";

  $("btn-cards-all").className = `btn btn-sm ${state.cardFilter === "all" ? "btn-pink" : "btn-outline"}`;
  $("btn-cards-review").className = `btn btn-sm ${state.cardFilter === "review" ? "btn-pink" : "btn-outline"}`;

  const visible = getFilteredCards();
  $("btn-clear-cards").disabled = allCards.length === 0;
  if (!visible.length) {
    $("flashcard-empty").textContent =
      allCards.length > 0 && state.cardFilter === "review"
        ? "¡Genial! No te quedan tarjetas pendientes por repasar."
        : "Aún no hay tarjetas en este filtro. Genera tarjetas desde la pestaña Material.";
    $("flashcard-empty").classList.remove("hidden");
    $("flashcard-stage").classList.add("hidden");
    return;
  }

  if (state.cardIndex >= visible.length) {
    state.cardIndex = 0;
  }
  const card = visible[state.cardIndex];

  $("flashcard-empty").classList.add("hidden");
  $("flashcard-stage").classList.remove("hidden");
  $("card-index-label").textContent = `Tarjeta ${state.cardIndex + 1} de ${visible.length}`;

  const statusPill = $("card-status-pill");
  if (card.status === "mastered") {
    statusPill.textContent = "Me la sé";
    statusPill.className = "pill pill-green";
  } else if (card.status === "needs_review") {
    statusPill.textContent = "Por repasar";
    statusPill.className = "pill pill-pink";
  } else {
    statusPill.textContent = "Nueva";
    statusPill.className = "pill";
  }

  const box = $("flashcard-box");
  box.classList.toggle("flipped", state.cardFlipped);
  $("flashcard-side-label").textContent = state.cardFlipped ? "RESPUESTA" : "PREGUNTA";
  setRichInlineText($("flashcard-text"), state.cardFlipped ? card.back : card.front);
  $("flashcard-hint").textContent = card.source_hint ? `Fuente: ${card.source_hint}` : "";
  renderMath(box);
}

function renderQuizLobby() {
  const topic = state.currentTopic;
  if (!topic) return;
  const allQuestions = topic.quiz_questions || [];
  const wrongQuestions = allQuestions.filter((q) => q.last_correct === 0);
  const reviewCards = (topic.flashcards || []).filter((c) => c.status === "needs_review");

  $("btn-start-quiz").disabled = allQuestions.length === 0;
  $("btn-start-quiz").textContent = `Iniciar Quiz completo (${allQuestions.length})`;
  $("btn-start-mistakes").disabled = wrongQuestions.length === 0;
  $("btn-start-mistakes").textContent = `Repasar preguntas falladas (${wrongQuestions.length})`;
  $("btn-clear-quiz").disabled = allQuestions.length === 0;

  const jumpBtn = $("btn-jump-review-cards");
  if (reviewCards.length > 0) {
    jumpBtn.classList.remove("hidden");
    jumpBtn.textContent = `Ir a tarjetas por repasar (${reviewCards.length})`;
  } else {
    jumpBtn.classList.add("hidden");
  }

  const historyBox = $("attempts-history");
  historyBox.replaceChildren();
  if (topic.recent_attempts?.length) {
    const h4 = document.createElement("h4");
    h4.textContent = "Últimos intentos";
    historyBox.appendChild(h4);
    topic.recent_attempts.forEach((a) => {
      const row = document.createElement("div");
      row.className = "attempt-row";
      const left = document.createElement("span");
      left.textContent = a.mode === "mistakes" ? "Repaso de fallos" : "Quiz completo";
      const right = document.createElement("strong");
      right.textContent = `${a.correct_count}/${a.total_questions} correctas`;
      row.append(left, right);
      historyBox.appendChild(row);
    });
  }
}

function renderCurrentTopic() {
  const topic = state.currentTopic;
  $("empty-workspace").classList.toggle("hidden", Boolean(topic));
  $("topic-workspace").classList.toggle("hidden", !topic);
  if (!topic) return;

  $("topic-title-heading").textContent = topic.title;
  $("topic-desc-heading").textContent = topic.description || "Tema listo para estudiar";
  $("topic-mistakes-badge").textContent = `${topic.mistakes_count} ${topic.mistakes_count === 1 ? "fallo pendiente" : "fallos pendientes"}`;

  renderSources();
  renderSummary();
  renderMindMap();
  renderFlashcards();
  renderInteractiveSite();
  renderChat();
  renderStudioBadges();
  if (state.quizView === "lobby") {
    $("quiz-lobby").classList.remove("hidden");
    $("quiz-runner").classList.add("hidden");
    $("quiz-summary").classList.add("hidden");
    renderQuizLobby();
  }
}

async function refreshTopicsList() {
  const data = await api("/api/topics");
  state.topics = data.topics;
  renderTopicsList();
}

async function selectTopic(topicId) {
  state.quizSession = null;
  state.quizView = "lobby";
  state.cardIndex = 0;
  state.cardFlipped = false;
  state.collapsedBranches.clear();
  state.selectedMindMapNode = null;
  state.mindMapFullscreen = false;
  state.mindMapShowDetails = false;
  state.siteFullscreen = false;
  $("site-preview-frame").dataset.loadedKey = "";
  state.selectedSourceIds.clear();
  const data = await api(`/api/topics/${topicId}`);
  state.currentTopic = data.topic;
  syncSelectedSourceIds(state.currentTopic.sources || [], true);
  renderTopicsList();
  renderCurrentTopic();
}

async function refreshCurrentTopic() {
  await refreshTopicsList();
  if (state.currentTopic) {
    const prevIds = new Set((state.currentTopic.sources || []).map((s) => s.id));
    const data = await api(`/api/topics/${state.currentTopic.id}`);
    state.currentTopic = data.topic;
    const sources = state.currentTopic.sources || [];
    syncSelectedSourceIds(sources, false);
    sources.forEach((s) => {
      if (!prevIds.has(s.id)) state.selectedSourceIds.add(s.id);
    });
    renderCurrentTopic();
  }
}

function startQuiz(mode) {
  const all = state.currentTopic?.quiz_questions || [];
  const items = mode === "mistakes" ? all.filter((q) => q.last_correct === 0) : [...all];
  if (!items.length) return;

  state.quizSession = { mode, items, index: 0, correct: 0 };
  state.quizView = "running";
  $("quiz-lobby").classList.add("hidden");
  $("quiz-summary").classList.add("hidden");
  $("quiz-runner").classList.remove("hidden");
  renderQuizQuestion();
}

function renderQuizQuestion() {
  const session = state.quizSession;
  if (!session) return;
  const q = session.items[session.index];

  $("quiz-progress-label").textContent = `Pregunta ${session.index + 1} de ${session.items.length}`;
  setRichInlineText($("quiz-question-text"), q.question);
  $("quiz-feedback-box").classList.add("hidden");
  $("quiz-short-input").value = "";
  $("quiz-short-input").disabled = false;
  $("btn-submit-short").disabled = false;

  const optBox = $("quiz-options-box");
  optBox.replaceChildren();

  if (q.q_type === "mcq") {
    $("quiz-short-box").classList.add("hidden");
    q.options.forEach((optionText) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "quiz-option-btn";
      btn.dataset.optionValue = optionText;
      setRichInlineText(btn, optionText);
      btn.addEventListener("click", () => submitQuizAnswer(optionText, btn));
      optBox.appendChild(btn);
    });
  } else {
    $("quiz-short-box").classList.remove("hidden");
  }
  renderMath($("quiz-question-text"));
  renderMath(optBox);
}

async function submitQuizAnswer(answerText, clickedBtn = null) {
  const session = state.quizSession;
  if (!session) return;
  const q = session.items[session.index];

  document.querySelectorAll(".quiz-option-btn").forEach((b) => (b.disabled = true));
  $("quiz-short-input").disabled = true;
  $("btn-submit-short").disabled = true;

  try {
    const res = await api(`/api/quiz/${q.id}/answer`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ answer: answerText }),
    });

    if (res.is_correct) {
      session.correct += 1;
      if (clickedBtn) clickedBtn.classList.add("correct");
    } else if (clickedBtn) {
      clickedBtn.classList.add("wrong");
      document.querySelectorAll(".quiz-option-btn").forEach((b) => {
        if ((b.dataset.optionValue ?? b.textContent).trim().toLowerCase() === res.correct_answer.trim().toLowerCase()) {
          b.classList.add("correct");
        }
      });
    }

    const fb = $("quiz-feedback-box");
    fb.className = `quiz-feedback ${res.is_correct ? "ok" : "bad"}`;
    $("quiz-feedback-title").textContent = res.is_correct ? "¡Respuesta correcta!" : "Para repasar";
    setRichInlineText($("quiz-feedback-body"), `${res.feedback} ${res.explanation || ""}`.trim());
    $("quiz-feedback-source").textContent = res.source_hint ? `Referencia: ${res.source_hint}` : "";
    $("btn-next-question").textContent =
      session.index + 1 >= session.items.length ? "Ver resultado" : "Siguiente pregunta";
    renderMath(fb);
  } catch (err) {
    showToast(err.message, "error");
    document.querySelectorAll(".quiz-option-btn").forEach((b) => (b.disabled = false));
    $("quiz-short-input").disabled = false;
    $("btn-submit-short").disabled = false;
  }
}

async function advanceQuiz() {
  const session = state.quizSession;
  if (!session) return;
  if (session.index + 1 < session.items.length) {
    session.index += 1;
    renderQuizQuestion();
    return;
  }

  try {
    await api(`/api/topics/${state.currentTopic.id}/attempts`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        mode: session.mode,
        total_questions: session.items.length,
        correct_count: session.correct,
      }),
    });
  } catch (err) {
    showToast(err.message, "error");
  }

  $("quiz-runner").classList.add("hidden");
  $("quiz-summary").classList.remove("hidden");
  $("quiz-score-title").textContent = `Obtuviste ${session.correct} de ${session.items.length} aciertos`;
  $("quiz-score-subtitle").textContent =
    session.correct === session.items.length
      ? "¡Excelente dominio de este bloque!"
      : "Las preguntas que fallaste quedaron guardadas para repasarlas luego.";

  state.quizSession = null;
  state.quizView = "summary";
  await refreshCurrentTopic();
}

async function uploadSelectedFiles(fileList) {
  if (!state.currentTopic || !fileList.length) return;
  const form = new FormData();
  Array.from(fileList).forEach((f) => form.append("file", f));
  try {
    setLoading(true, "Subiendo y leyendo archivos...");
    await api(`/api/topics/${state.currentTopic.id}/sources/file`, {
      method: "POST",
      body: form,
    });
    await refreshCurrentTopic();
    showToast("Material cargado correctamente.");
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    setLoading(false);
    $("file-input").value = "";
  }
}

async function gradeCurrentCard(status) {
  const visible = getFilteredCards();
  if (!visible.length) return;
  const card = visible[state.cardIndex];
  try {
    await api(`/api/flashcards/${card.id}/status`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status }),
    });
    state.cardFlipped = false;
    const staysInFilter = state.cardFilter === "all" || status === "needs_review";
    if (staysInFilter && state.cardIndex + 1 < visible.length) {
      state.cardIndex += 1;
    } else if (!staysInFilter && state.cardIndex >= visible.length - 1) {
      state.cardIndex = 0;
    }
    await refreshCurrentTopic();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function openSettingsModal() {
  $("settings-api-key").value = "";
  $("settings-test-status").textContent = "";
  const activeProvider = state.settings.provider || "gemini";
  applyProviderFormMeta(activeProvider, state.settings.model_name || "");
  $("settings-library-dir").value = state.settings.library_dir || "";
  $("settings-library-hint").textContent = `Ruta por defecto: ${state.settings.default_library_dir || "Materiales"}`;
  $("settings-update-repo").value = state.settings.update_repo || "";
  $("btn-pick-library").classList.toggle("hidden", !window.pywebview?.api?.pick_folder);
  $("modal-settings").classList.remove("hidden");
}

async function promptInstallUpdate(info) {
  const notes = info.release_notes ? `\n\nCambios en esta versión:\n${info.release_notes}` : "";
  if (
    !window.confirm(
      `Nueva versión disponible: v${info.latest_version} (tienes v${info.current_version}).${notes}\n\n¿Descargar e instalar ahora? Tus materiales, tarjetas y progreso se conservarán.`
    )
  ) {
    return;
  }
  const btn = $("btn-check-update");
  btn.disabled = true;
  btn.textContent = "Descargando actualización...";
  showToast(`Descargando v${info.latest_version}... EstudioIA se reiniciará al terminar.`);
  try {
    const res = await api("/api/update/apply", { method: "POST" });
    if (res.restarting) {
      btn.textContent = "Reiniciando aplicación...";
      showToast("Actualización lista. Reiniciando EstudioIA...");
    } else {
      btn.disabled = false;
      renderUpdateButton();
    }
  } catch (err) {
    btn.disabled = false;
    renderUpdateButton();
    showToast(err.message, "error");
  }
}

async function checkForUpdate(quiet = false) {
  if (!state.settings.update_repo) {
    if (!quiet) {
      showToast("Configura el repositorio de GitHub en Ajustes para recibir actualizaciones.");
      openSettingsModal();
      $("settings-update-repo").focus();
    }
    return;
  }
  const btn = $("btn-check-update");
  if (!quiet) {
    btn.disabled = true;
    btn.textContent = "Buscando...";
  }
  try {
    const info = await api("/api/update/check");
    state.availableUpdate = info;
    renderUpdateButton();
    if (info.update_available && !quiet) {
      await promptInstallUpdate(info);
    } else if (!info.update_available && !quiet) {
      showToast(`Ya tienes la última versión (v${info.current_version}).`);
    }
  } catch (err) {
    if (!quiet) showToast(err.message, "error");
  } finally {
    btn.disabled = false;
    renderUpdateButton();
  }
}

async function runLibrarySync(quietIfNoChanges = false) {
  try {
    const res = await api("/api/library/sync", { method: "POST" });
    await refreshTopicsList();
    if (state.currentTopic) {
      await refreshCurrentTopic();
    } else if (state.topics.length) {
      await selectTopic(state.topics[0].id);
    }
    const changes = res.added + res.updated + res.removed;
    if (res.skipped_errors?.length) {
      showToast(`Sincronización con avisos: ${res.skipped_errors[0]}`, "error");
    } else if (changes > 0 || !quietIfNoChanges) {
      if (!res.exists) {
        showToast(`No existe la carpeta ${res.library_dir}. Créala o elige otra en Ajustes.`, "error");
      } else {
        showToast(`Carpeta sincronizada (+${res.added} nuevos, ${res.updated} actualizados, ${res.removed} quitados).`);
      }
    }
  } catch (err) {
    if (!quietIfNoChanges) showToast(err.message, "error");
  }
}

function getSelectedSourceIdsPayload() {
  return Array.from(state.selectedSourceIds);
}

function wireEvents() {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  const openNewTopic = () => {
    $("new-topic-title").value = "";
    $("new-topic-desc").value = "";
    $("modal-topic").classList.remove("hidden");
    $("new-topic-title").focus();
  };
  $("btn-new-topic").addEventListener("click", openNewTopic);
  $("btn-sync-library").addEventListener("click", () => runLibrarySync(false));
  $("btn-empty-new-topic").addEventListener("click", openNewTopic);
  $("btn-cancel-topic").addEventListener("click", () => $("modal-topic").classList.add("hidden"));

  $("new-topic-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const data = await api("/api/topics", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: $("new-topic-title").value,
          description: $("new-topic-desc").value,
        }),
      });
      $("modal-topic").classList.add("hidden");
      await refreshTopicsList();
      await selectTopic(data.id);
      switchTab("material");
      showToast("Tema creado.");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("btn-delete-topic").addEventListener("click", async () => {
    if (!state.currentTopic) return;
    if (!window.confirm(`¿Eliminar el tema "${state.currentTopic.title}" y todo su material?`)) return;
    try {
      await api(`/api/topics/${state.currentTopic.id}`, { method: "DELETE" });
      state.currentTopic = null;
      await refreshTopicsList();
      renderCurrentTopic();
      showToast("Tema eliminado.");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("btn-open-settings").addEventListener("click", openSettingsModal);
  $("btn-banner-settings").addEventListener("click", openSettingsModal);
  $("btn-cancel-settings").addEventListener("click", () => $("modal-settings").classList.add("hidden"));
  $("btn-check-update").addEventListener("click", async () => {
    if (state.availableUpdate?.update_available) {
      await promptInstallUpdate(state.availableUpdate);
      return;
    }
    await checkForUpdate(false);
  });

  $("settings-provider").addEventListener("change", () => {
    const chosen = $("settings-provider").value;
    $("settings-test-status").textContent = "";
    const keepModel = getSavedProviderInfo(chosen).model_name || "";
    $("settings-model-select").replaceChildren();
    applyProviderFormMeta(chosen, keepModel);
  });

  $("settings-api-key").addEventListener("input", () => {
    const raw = $("settings-api-key").value.trim();
    const detected = raw.startsWith("nvapi-") ? "nvidia" : raw.startsWith("AIza") ? "gemini" : "";
    if (detected && $("settings-provider").value !== detected) {
      $("settings-test-status").textContent = "";
      $("settings-model-select").replaceChildren();
      applyProviderFormMeta(detected, getSavedProviderInfo(detected).model_name || "");
    }
  });

  $("btn-test-key").addEventListener("click", async () => {
    const chosenProvider = $("settings-provider").value;
    const rawKey = $("settings-api-key").value.trim();
    if (!getSavedProviderInfo(chosenProvider).configured && !rawKey) {
      $("settings-test-status").textContent = `Pega tu clave de ${providerLabel(chosenProvider)} para probarla.`;
      return;
    }
    $("settings-test-status").textContent = "Probando...";
    try {
      const data = await api("/api/settings/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider: chosenProvider,
          api_key: $("settings-api-key").value,
        }),
      });
      if (data.provider && PROVIDER_META[data.provider]) {
        applyProviderFormMeta(data.provider, "");
      }
      const sel = $("settings-model-select");
      const previous = state.settings.provider === data.provider ? state.settings.model_name || sel.value : sel.value;
      sel.replaceChildren();
      data.models.forEach((m) => {
        const opt = document.createElement("option");
        opt.value = m;
        opt.textContent = m === data.recommended_model ? `${m} (recomendado)` : m;
        sel.appendChild(opt);
      });
      sel.value = data.models.includes(previous) ? previous : data.recommended_model;
      $("settings-test-status").textContent = `Conexión exitosa (${providerLabel(data.provider)}).`;
    } catch (err) {
      $("settings-test-status").textContent = err.message;
    }
  });

  $("btn-pick-library").addEventListener("click", async () => {
    const picked = await window.pywebview?.api?.pick_folder?.();
    if (picked) $("settings-library-dir").value = picked;
  });

  $("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const chosenProvider = $("settings-provider").value;
    const rawKey = $("settings-api-key").value.trim();
    if (state.settings.configured && !getSavedProviderInfo(chosenProvider).configured && !rawKey) {
      showToast(`Pega una clave de ${providerLabel(chosenProvider)} para cambiar de proveedor.`, "error");
      return;
    }
    try {
      state.settings = await api("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider: chosenProvider,
          api_key: $("settings-api-key").value,
          model_name: $("settings-model-select").value,
          library_dir: $("settings-library-dir").value,
          update_repo: $("settings-update-repo").value,
        }),
      });
      state.availableUpdate = null;
      renderSettingsUI();
      $("modal-settings").classList.add("hidden");
      await runLibrarySync(true);
      if (state.settings.update_repo) {
        checkForUpdate(true);
      }
      showToast("Ajustes guardados.");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("btn-select-all-sources").addEventListener("click", () => {
    (state.currentTopic?.sources || []).forEach((s) => state.selectedSourceIds.add(s.id));
    renderSources();
    updateChatSourcesPill();
  });
  $("btn-select-none-sources").addEventListener("click", () => {
    state.selectedSourceIds.clear();
    renderSources();
    updateChatSourcesPill();
  });

  $("file-input").addEventListener("change", (e) => uploadSelectedFiles(e.target.files));
  const dropzone = $("dropzone");
  dropzone.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropzone.classList.add("dragover");
  });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
    uploadSelectedFiles(e.dataTransfer.files);
  });

  $("text-source-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.currentTopic) return;
    try {
      await api(`/api/topics/${state.currentTopic.id}/sources/text`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: $("text-source-title").value,
          content: $("text-source-content").value,
        }),
      });
      $("text-source-title").value = "";
      $("text-source-content").value = "";
      await refreshCurrentTopic();
      showToast("Texto agregado al tema.");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  const runSummary = async () => {
    if (!state.currentTopic) return;
    try {
      setLoading(true, `Generando resumen clave con ${providerLabel()}...`);
      const res = await api(`/api/topics/${state.currentTopic.id}/generate/summary`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source_ids: getSelectedSourceIdsPayload() }),
      });
      await refreshCurrentTopic();
      switchTab("summary");
      toastWithFallback("Resumen generado.", res);
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      setLoading(false);
    }
  };
  $("btn-gen-summary").addEventListener("click", runSummary);
  $("btn-regen-summary").addEventListener("click", runSummary);
  $("btn-studio-gen-summary").addEventListener("click", runSummary);
  $("btn-studio-open-summary").addEventListener("click", () => switchTab("summary"));

  const runMindMap = async () => {
    if (!state.currentTopic) return;
    try {
      setLoading(true, `Construyendo mapa mental con ${providerLabel()}...`);
      const res = await api(`/api/topics/${state.currentTopic.id}/generate/mindmap`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source_ids: getSelectedSourceIdsPayload() }),
      });
      state.collapsedBranches.clear();
      state.selectedMindMapNode = null;
      state.mindMapShowDetails = false;
      await refreshCurrentTopic();
      switchTab("mindmap");
      toastWithFallback("Mapa mental listo.", res);
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      setLoading(false);
    }
  };
  $("btn-regen-mindmap").addEventListener("click", runMindMap);
  $("btn-studio-gen-mindmap").addEventListener("click", runMindMap);
  $("btn-studio-open-mindmap").addEventListener("click", () => switchTab("mindmap"));
  $("btn-mm-fullscreen").addEventListener("click", () => {
    if (!state.currentTopic?.mind_map) return;
    state.mindMapFullscreen = !state.mindMapFullscreen;
    renderMindMap();
  });
  $("btn-mm-expand").addEventListener("click", () => {
    if (state.collapsedBranches.size > 0) {
      state.collapsedBranches.clear();
    } else {
      state.mindMapShowDetails = true;
    }
    renderMindMap();
  });
  $("btn-mm-collapse").addEventListener("click", () => {
    const branches = state.currentTopic?.mind_map?.branches || [];
    state.mindMapShowDetails = false;
    branches.forEach((_b, idx) => state.collapsedBranches.add(idx));
    renderMindMap();
  });

  const runCards = async () => {
    if (!state.currentTopic) return;
    try {
      setLoading(true, `Creando tarjetas de estudio con ${providerLabel()}...`);
      const res = await api(`/api/topics/${state.currentTopic.id}/generate/flashcards`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          count: Number($("cards-count").value),
          source_ids: getSelectedSourceIdsPayload(),
        }),
      });
      state.cardFilter = "all";
      state.cardIndex = 0;
      state.cardFlipped = false;
      await refreshCurrentTopic();
      switchTab("flashcards");
      toastWithFallback("Tarjetas creadas.", res);
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      setLoading(false);
    }
  };
  $("btn-gen-cards").addEventListener("click", runCards);
  $("btn-studio-gen-cards").addEventListener("click", runCards);
  $("btn-studio-open-cards").addEventListener("click", () => switchTab("flashcards"));

  const runQuiz = async () => {
    if (!state.currentTopic) return;
    try {
      setLoading(true, `Preparando quiz tipo prueba con ${providerLabel()}...`);
      const res = await api(`/api/topics/${state.currentTopic.id}/generate/quiz`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          count: Number($("quiz-count").value),
          include_short: $("quiz-include-short").checked,
          source_ids: getSelectedSourceIdsPayload(),
        }),
      });
      state.quizSession = null;
      state.quizView = "lobby";
      await refreshCurrentTopic();
      switchTab("quiz");
      toastWithFallback("Quiz listo para practicar.", res);
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      setLoading(false);
    }
  };
  $("btn-gen-quiz").addEventListener("click", runQuiz);
  $("btn-studio-gen-quiz").addEventListener("click", runQuiz);
  $("btn-studio-open-quiz").addEventListener("click", () => switchTab("quiz"));

  const runSite = async () => {
    if (!state.currentTopic) return;
    try {
      setLoading(true, `Diseñando sitio interactivo con ${providerLabel()}...`);
      const res = await api(`/api/topics/${state.currentTopic.id}/generate/site`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source_ids: getSelectedSourceIdsPayload() }),
      });
      $("site-preview-frame").dataset.loadedKey = "";
      switchTab("site");
      await refreshCurrentTopic();
      toastWithFallback("Sitio interactivo generado.", res);
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      setLoading(false);
    }
  };
  $("btn-regen-site").addEventListener("click", runSite);
  $("btn-studio-gen-site").addEventListener("click", runSite);
  $("btn-studio-open-site").addEventListener("click", () => switchTab("site"));
  $("btn-site-fullscreen").addEventListener("click", () => {
    if (!state.currentTopic?.interactive_site) return;
    state.siteFullscreen = !state.siteFullscreen;
    renderInteractiveSite();
  });
  $("btn-site-reload").addEventListener("click", () => {
    if (!state.currentTopic?.interactive_site) return;
    renderInteractiveSite(true);
  });
  $("btn-download-site").addEventListener("click", async () => {
    if (!state.currentTopic?.interactive_site) return;
    const site = state.currentTopic.interactive_site;
    if (window.pywebview?.api?.save_html_file) {
      const safeName = `${(state.currentTopic.title || "estudio").replace(/[^a-zA-Z0-9_-]+/g, "_")}.html`;
      try {
        const savedPath = await window.pywebview.api.save_html_file(safeName, site.html_content);
        if (savedPath) showToast("Sitio interactivo guardado.");
      } catch (err) {
        showToast("No se pudo guardar el archivo HTML.", "error");
      }
      return;
    }
    window.location.href = `/api/topics/${state.currentTopic.id}/site/download`;
  });

  $("flashcard-box").addEventListener("click", () => {
    state.cardFlipped = !state.cardFlipped;
    renderFlashcards();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && state.mindMapFullscreen) {
      state.mindMapFullscreen = false;
      renderMindMap();
      return;
    }
    if (e.key === "Escape" && state.siteFullscreen) {
      state.siteFullscreen = false;
      renderInteractiveSite();
      return;
    }
    if (
      state.activeTab === "flashcards" &&
      e.code === "Space" &&
      !["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(document.activeElement?.tagName)
    ) {
      e.preventDefault();
      state.cardFlipped = !state.cardFlipped;
      renderFlashcards();
    }
  });

  $("btn-cards-all").addEventListener("click", () => {
    state.cardFilter = "all";
    state.cardIndex = 0;
    state.cardFlipped = false;
    renderFlashcards();
  });
  $("btn-cards-review").addEventListener("click", () => {
    state.cardFilter = "review";
    state.cardIndex = 0;
    state.cardFlipped = false;
    renderFlashcards();
  });
  $("btn-card-prev").addEventListener("click", () => {
    const visible = getFilteredCards();
    if (!visible.length) return;
    state.cardIndex = (state.cardIndex - 1 + visible.length) % visible.length;
    state.cardFlipped = false;
    renderFlashcards();
  });
  $("btn-card-next").addEventListener("click", () => {
    const visible = getFilteredCards();
    if (!visible.length) return;
    state.cardIndex = (state.cardIndex + 1) % visible.length;
    state.cardFlipped = false;
    renderFlashcards();
  });
  $("btn-card-mastered").addEventListener("click", () => gradeCurrentCard("mastered"));
  $("btn-card-review").addEventListener("click", () => gradeCurrentCard("needs_review"));

  $("btn-start-quiz").addEventListener("click", () => startQuiz("quiz"));
  $("btn-start-mistakes").addEventListener("click", () => startQuiz("mistakes"));
  $("btn-jump-review-cards").addEventListener("click", () => {
    state.cardFilter = "review";
    state.cardIndex = 0;
    state.cardFlipped = false;
    switchTab("flashcards");
    renderFlashcards();
  });
  $("btn-exit-quiz").addEventListener("click", () => {
    state.quizSession = null;
    state.quizView = "lobby";
    renderCurrentTopic();
  });
  $("btn-submit-short").addEventListener("click", () => {
    submitQuizAnswer($("quiz-short-input").value);
  });
  $("btn-next-question").addEventListener("click", advanceQuiz);
  $("btn-back-to-lobby").addEventListener("click", () => {
    state.quizSession = null;
    state.quizView = "lobby";
    renderCurrentTopic();
  });
  $("btn-clear-cards").addEventListener("click", async () => {
    if (!state.currentTopic || !window.confirm("¿Borrar todas las tarjetas de este tema?")) return;
    try {
      await api(`/api/topics/${state.currentTopic.id}/flashcards`, { method: "DELETE" });
      state.cardIndex = 0;
      state.cardFlipped = false;
      await refreshCurrentTopic();
      showToast("Tarjetas borradas.");
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  $("btn-clear-quiz").addEventListener("click", async () => {
    if (!state.currentTopic || !window.confirm("¿Borrar todas las preguntas del quiz de este tema?")) return;
    try {
      await api(`/api/topics/${state.currentTopic.id}/quiz`, { method: "DELETE" });
      state.quizSession = null;
      state.quizView = "lobby";
      await refreshCurrentTopic();
      showToast("Preguntas borradas.");
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  const sendChatQuestion = async (rawText) => {
    if (!state.currentTopic) return;
    const message = String(rawText || "").trim();
    if (!message) return;
    const input = $("chat-input");
    const sendBtn = $("btn-send-chat");
    input.disabled = true;
    sendBtn.disabled = true;
    sendBtn.textContent = "Pensando...";
    try {
      setLoading(true, `Consultando a ${providerLabel()}...`);
      const res = await api(`/api/topics/${state.currentTopic.id}/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message,
          source_ids: getSelectedSourceIdsPayload(),
        }),
      });
      input.value = "";
      state.currentTopic.chat_messages = res.chat_messages || [];
      renderChat();
      if (res.fallback_model) {
        showToast(`Respuesta lista (respaldo automático: ${res.fallback_model})`);
      }
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      setLoading(false);
      input.disabled = false;
      sendBtn.disabled = false;
      sendBtn.textContent = "Enviar";
      input.focus();
    }
  };

  $("chat-form").addEventListener("submit", (e) => {
    e.preventDefault();
    sendChatQuestion($("chat-input").value);
  });

  $("chat-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendChatQuestion($("chat-input").value);
    }
  });

  $("chat-suggestions").addEventListener("click", (e) => {
    const chip = e.target.closest(".chat-chip");
    if (!chip || $("btn-send-chat").disabled) return;
    sendChatQuestion(chip.dataset.prompt || chip.textContent);
  });

  $("btn-clear-chat").addEventListener("click", async () => {
    if (!state.currentTopic || !window.confirm("¿Borrar la conversación de este tema?")) return;
    try {
      await api(`/api/topics/${state.currentTopic.id}/chat`, { method: "DELETE" });
      state.currentTopic.chat_messages = [];
      renderChat();
      showToast("Conversación borrada.");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  window.addEventListener("resize", () => {
    if (state.activeTab === "mindmap") {
      requestAnimationFrame(drawMindMapLinks);
    }
  });
}

async function init() {
  wireEvents();
  document.fonts?.ready?.then(() => {
    if (state.activeTab === "mindmap") {
      drawMindMapLinks();
    }
  });
  state.settings = await api("/api/settings");
  applyProviderFormMeta(state.settings.provider || "gemini", state.settings.model_name || "");
  renderSettingsUI();
  if (state.settings.update_repo) {
    checkForUpdate(true);
  }
  await runLibrarySync(true);
  if (!state.currentTopic) {
    await refreshTopicsList();
    if (state.topics.length) {
      await selectTopic(state.topics[0].id);
    }
  }
}

init().catch((err) => showToast(err.message, "error"));

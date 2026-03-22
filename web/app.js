const state = {
  localThreads: [],
  importedThreads: [],
  currentKind: null,
  currentId: null,
  currentDetail: null,
};

const els = {
  searchInput: document.getElementById("searchInput"),
  refreshButton: document.getElementById("refreshButton"),
  localThreadList: document.getElementById("localThreadList"),
  importedThreadList: document.getElementById("importedThreadList"),
  detailSourceLabel: document.getElementById("detailSourceLabel"),
  detailTitle: document.getElementById("detailTitle"),
  metaGrid: document.getElementById("metaGrid"),
  referenceList: document.getElementById("referenceList"),
  referenceCount: document.getElementById("referenceCount"),
  transcriptList: document.getElementById("transcriptList"),
  messageCount: document.getElementById("messageCount"),
  downloadLink: document.getElementById("downloadLink"),
  copyPromptButton: document.getElementById("copyPromptButton"),
  statusGrid: document.getElementById("statusGrid"),
  fileInput: document.getElementById("fileInput"),
  pasteInput: document.getElementById("pasteInput"),
  filenameInput: document.getElementById("filenameInput"),
  importButton: document.getElementById("importButton"),
  importNotice: document.getElementById("importNotice"),
  template: document.getElementById("threadItemTemplate"),
};

async function fetchJson(url, options = {}) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.error || `Request failed: ${response.status}`);
  }
  return data;
}

function formatTime(value) {
  if (!value) {
    return "unknown time";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return date.toLocaleString();
}

function truncate(text, length = 96) {
  if (!text) {
    return "";
  }
  return text.length > length ? `${text.slice(0, length - 1)}…` : text;
}

function handoffPrompt(detail) {
  return `Use the transcript below as prior context. Continue from the latest user request, and preserve any decisions already made unless newer evidence contradicts them.\n\n${detail.markdown}`;
}

function renderStatus(status) {
  const entries = [
    ["Codex Home", status.codex_home],
    ["Sessions", status.sessions_dir],
    ["Imports", status.imports_dir],
    ["Exports", status.exports_dir],
  ];
  els.statusGrid.innerHTML = entries
    .map(
      ([label, value]) =>
        `<div class="status-chip"><strong>${label}</strong>&nbsp;${truncate(value, 48)}</div>`,
    )
    .join("");
}

function buildThreadButton(item, kind) {
  const button = els.template.content.firstElementChild.cloneNode(true);
  button.dataset.id = item.id;
  button.dataset.kind = kind;
  if (state.currentKind === kind && state.currentId === item.id) {
    button.classList.add("active");
  }
  button.querySelector(".thread-title").textContent = item.title;
  const metaBits = [];
  if (item.imported_at) {
    metaBits.push(`导入于 ${formatTime(item.imported_at)}`);
  } else if (item.modified_at) {
    metaBits.push(`更新于 ${formatTime(item.modified_at)}`);
  } else if (item.started_at) {
    metaBits.push(`开始于 ${formatTime(item.started_at)}`);
  }
  if (item.message_count) {
    metaBits.push(`${item.message_count} msgs`);
  }
  if (item.cwd) {
    metaBits.push(truncate(item.cwd, 42));
  } else if (item.original_filename) {
    metaBits.push(item.original_filename);
  }
  button.querySelector(".thread-meta").textContent = metaBits.join(" · ");
  button.addEventListener("click", () => selectThread(kind, item.id));
  return button;
}

function renderThreadLists() {
  const keyword = els.searchInput.value.trim().toLowerCase();
  const filterItem = (item) => {
    if (!keyword) {
      return true;
    }
    return [item.title, item.session_path, item.cwd, item.original_filename]
      .filter(Boolean)
      .join(" ")
      .toLowerCase()
      .includes(keyword);
  };

  const localItems = state.localThreads.filter(filterItem);
  const importItems = state.importedThreads.filter(filterItem);

  els.localThreadList.innerHTML = "";
  els.importedThreadList.innerHTML = "";

  if (!localItems.length) {
    els.localThreadList.innerHTML = '<div class="empty-state">没有匹配到本地线程。</div>';
  } else {
    localItems.forEach((item) => els.localThreadList.appendChild(buildThreadButton(item, "local")));
  }

  if (!importItems.length) {
    els.importedThreadList.innerHTML = '<div class="empty-state">还没有导入内容。</div>';
  } else {
    importItems.forEach((item) => els.importedThreadList.appendChild(buildThreadButton(item, "import")));
  }
}

function renderMeta(detail) {
  const metaEntries = [];
  if (detail.source === "local") {
    metaEntries.push(["Thread ID", detail.id]);
    metaEntries.push(["Started", formatTime(detail.meta.timestamp)]);
    metaEntries.push(["Path", detail.session_path]);
    if (detail.meta.cwd) {
      metaEntries.push(["Cwd", detail.meta.cwd]);
    }
  } else {
    metaEntries.push(["Import ID", detail.id]);
    metaEntries.push(["Format", detail.format]);
    if (detail.sidecar?.imported_at) {
      metaEntries.push(["Imported", formatTime(detail.sidecar.imported_at)]);
    }
    if (detail.sidecar?.original_filename) {
      metaEntries.push(["Original", detail.sidecar.original_filename]);
    }
    if (detail.raw_path) {
      metaEntries.push(["Stored At", detail.raw_path]);
    }
  }

  els.metaGrid.innerHTML = metaEntries
    .map(
      ([label, value]) =>
        `<div class="meta-item"><span>${label}</span><span>${value || "n/a"}</span></div>`,
    )
    .join("");
}

function renderReferences(detail) {
  els.referenceCount.textContent = String(detail.references?.length || 0);
  if (!detail.references?.length) {
    els.referenceList.innerHTML = '<div class="empty-state">这个线程没有提取到外部链接。</div>';
    return;
  }
  els.referenceList.innerHTML = detail.references
    .map((url) => `<a href="${url}" target="_blank" rel="noreferrer">${url}</a>`)
    .join("");
}

function renderTranscript(detail) {
  const messages = detail.transcript || [];
  els.messageCount.textContent = String(messages.length);
  if (!messages.length) {
    els.transcriptList.classList.add("empty-state");
    els.transcriptList.textContent = "这个条目没有可解析的 transcript。";
    return;
  }
  els.transcriptList.classList.remove("empty-state");
  els.transcriptList.innerHTML = messages
    .map(
      (message, index) => `
        <article class="message-card ${message.role || "unknown"}">
          <div class="message-head">
            <span class="message-role">${index + 1}. ${message.role || "unknown"}</span>
            <span class="message-phase">${message.phase || "transcript"}</span>
          </div>
          <pre>${escapeHtml(message.text || "")}</pre>
        </article>
      `,
    )
    .join("");
}

function escapeHtml(text) {
  return text
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function renderDetail(detail) {
  state.currentDetail = detail;
  els.detailSourceLabel.textContent = detail.source === "local" ? "Local Session" : "Imported Handoff";
  els.detailTitle.textContent = detail.title;
  renderMeta(detail);
  renderReferences(detail);
  renderTranscript(detail);

  if (detail.source === "local") {
    els.downloadLink.href = `/api/threads/${encodeURIComponent(detail.id)}/export`;
    els.downloadLink.classList.remove("disabled");
  } else if (detail.raw_path) {
    els.downloadLink.href = `/api/imports/${encodeURIComponent(detail.id)}/raw`;
    els.downloadLink.classList.remove("disabled");
  } else {
    els.downloadLink.href = "#";
    els.downloadLink.classList.add("disabled");
  }

  els.copyPromptButton.disabled = false;
}

async function selectThread(kind, id) {
  state.currentKind = kind;
  state.currentId = id;
  renderThreadLists();

  const detail =
    kind === "local"
      ? await fetchJson(`/api/threads/${encodeURIComponent(id)}`)
      : await fetchJson(`/api/imports/${encodeURIComponent(id)}`);
  renderDetail(detail);
}

async function loadLists() {
  const [status, threads, imports] = await Promise.all([
    fetchJson("/api/status"),
    fetchJson("/api/threads"),
    fetchJson("/api/imports"),
  ]);

  state.localThreads = threads.items;
  state.importedThreads = imports.items;
  renderStatus(status);
  renderThreadLists();

  if (!state.currentId && state.localThreads.length) {
    await selectThread("local", state.localThreads[0].id);
  }
}

async function importCurrentContent() {
  const pasted = els.pasteInput.value.trim();
  const file = els.fileInput.files?.[0];
  let filename = els.filenameInput.value.trim() || "imported-thread.md";
  let content = pasted;

  if (file) {
    filename = file.name;
    content = await file.text();
  }

  if (!content) {
    els.importNotice.textContent = "没有可导入的内容。";
    return;
  }

  const record = await fetchJson("/api/import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ filename, content }),
  });

  els.importNotice.textContent = `已导入：${record.title}`;
  els.fileInput.value = "";
  els.pasteInput.value = "";
  els.filenameInput.value = "imported-thread.md";
  await loadLists();
  await selectThread("import", record.id);
}

async function copyCurrentPrompt() {
  if (!state.currentDetail) {
    return;
  }
  await navigator.clipboard.writeText(handoffPrompt(state.currentDetail));
  els.copyPromptButton.textContent = "已复制";
  window.setTimeout(() => {
    els.copyPromptButton.textContent = "复制 Handoff Prompt";
  }, 1600);
}

els.searchInput.addEventListener("input", renderThreadLists);
els.refreshButton.addEventListener("click", () => loadLists().catch(showError));
els.importButton.addEventListener("click", () => importCurrentContent().catch(showError));
els.copyPromptButton.addEventListener("click", () => copyCurrentPrompt().catch(showError));
els.fileInput.addEventListener("change", () => {
  const file = els.fileInput.files?.[0];
  if (file) {
    els.filenameInput.value = file.name;
    els.importNotice.textContent = `已选择文件：${file.name}`;
  }
});

function showError(error) {
  console.error(error);
  els.importNotice.textContent = error.message || String(error);
}

loadLists().catch(showError);

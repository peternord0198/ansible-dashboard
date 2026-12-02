const $ = (selector) => document.querySelector(selector);

const INTERVAL_LABELS = {
  manual: "Manuel",
  hourly: "Hver time",
  "2h": "Hver 2. time",
  "4h": "Hver 4. time",
  "6h": "Hver 6. time",
  daily: "Dagligt",
  weekly: "Ugentligt",
};

const STATUS_META = {
  success: {
    label: "SUCCESS",
    className: "border-emerald-500/20 bg-emerald-500/10 text-emerald-400",
  },
  failed: {
    label: "FAILED",
    className: "border-red-500/20 bg-red-500/10 text-red-400",
  },
  running: {
    label: "KØRER",
    className: "border-sky-500/20 bg-sky-500/10 text-sky-400",
  },
  stopped: {
    label: "STOPPET",
    className: "border-amber-500/20 bg-amber-500/10 text-amber-400",
  },
};

const TRIGGER_LABELS = {
  manual: "Manuel",
  schedule: "Skemalagt",
};

function readExpanded() {
  try {
    const value = JSON.parse(localStorage.getItem("ansible.expanded") || "[]");
    return new Set(Array.isArray(value) ? value : []);
  } catch {
    return new Set();
  }
}

const DEFAULT_PLAYBOOK_CONTENT = `---
- name: Ny playbook
  hosts: all
  become: true
  tasks: []
`;

const state = {
  tree: [],
  rootExists: true,
  ansibleRoot: "/root/ansible",
  selectedPath: localStorage.getItem("ansible.selected") || null,
  selectedFolderPath: localStorage.getItem("ansible.folder") || "",
  selectedDetail: null,
  schedulesByPath: new Map(),
  expanded: readExpanded(),
  currentRunId: null,
  eventSource: null,
  streamDone: false,
  activeTab: "terminal",
  scheduleDirty: false,
  pollTimer: null,
  elapsedTimer: null,
  contextNode: null,
  editorMode: null,
  editorPath: null,
  editorParent: "",
  editorMtime: null,
  editorDirty: false,
  renameNode: null,
  moveNode: null,
  deleteNode: null,
  shellTerm: null,
  shellFit: null,
  shellSocket: null,
  pingSocket: null,
  pingSubnets: [],
  pingLines: [],
  pingConfig: null,
  pingStopping: false,
  inventoryHosts: [],
  sshKeyInfo: null,
  view: "playbooks",
  vaultGroups: [],
  vaultRoot: "/etc/ansible/group_vars",
  vaultSavedPasswordAvailable: false,
  vaultGroup: null,
  vaultGroupTab: "vars",
  vaultVarsMtime: null,
  vaultVarsExists: false,
  vaultVaultMtime: null,
  vaultVaultExists: false,
  vaultVaultEncrypted: false,
  vaultAuth: null,
  vaultNewGroupUseSaved: false,
  vaultDeleteGroup: null,
};

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => {
    const entities = {
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    };
    return entities[character];
  });
}

function refreshIcons() {
  if (window.lucide) {
    window.lucide.createIcons();
  }
}

async function api(url, options = {}) {
  const opts = { credentials: "same-origin", ...options };
  if (opts.body && typeof opts.body !== "string") {
    opts.body = JSON.stringify(opts.body);
  }
  opts.headers = { Accept: "application/json", ...(opts.headers || {}) };
  if (opts.body && !opts.headers["Content-Type"]) {
    opts.headers["Content-Type"] = "application/json";
  }
  const method = (opts.method || "GET").toUpperCase();
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    const token = document.querySelector('meta[name="csrf-token"]')?.content || "";
    opts.headers["X-CSRF-Token"] = token;
  }

  const response = await fetch(url, opts);
  const text = await response.text();
  let data = text;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    // Behold rå tekst hvis svaret ikke er JSON.
  }
  if (response.status === 401) {
    window.location.href = "/login";
    throw new Error("Sessionen er udløbet. Log ind igen.");
  }
  if (!response.ok) {
    const message =
      (data && (data.error || data.message)) || `HTTP ${response.status}`;
    const error = new Error(message);
    error.data = data;
    error.status = response.status;
    throw error;
  }
  return data;
}

function formatDate(value, timeZone = "Europe/Copenhagen") {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("da-DK", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone,
  }).format(date);
}

function formatDuration(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(Number(seconds))) {
    return "—";
  }
  const total = Math.max(0, Math.round(Number(seconds)));
  if (total < 60) return `${total}s`;
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  if (minutes < 60) return `${minutes}m ${rest}s`;
  const hours = Math.floor(minutes / 60);
  return `${hours}t ${minutes % 60}m`;
}

function formatMtimeNs(value) {
  const milliseconds = Number(value) / 1e6;
  if (!Number.isFinite(milliseconds)) return "—";
  return new Intl.DateTimeFormat("da-DK", {
    dateStyle: "short",
    timeStyle: "medium",
  }).format(new Date(milliseconds));
}

function intervalLabel(type) {
  return INTERVAL_LABELS[type] || "Manuel";
}

function statusMeta(status) {
  return (
    STATUS_META[status] || {
      label: "INGEN KØRSLER",
      className: "border-zinc-500/20 bg-zinc-500/10 text-zinc-400",
    }
  );
}

function badgeHtml(status) {
  const meta = statusMeta(status);
  return `<span class="badge ${meta.className}">${meta.label}</span>`;
}

function setBadgeElement(element, status) {
  const meta = statusMeta(status);
  element.className = `badge ${meta.className}`;
  element.textContent = meta.label;
}

function setTerminalBadge(status) {
  const element = $("#runStatusBadge");
  if (!status) {
    element.className = "badge border-zinc-500/20 bg-zinc-500/10 text-zinc-400";
    element.textContent = "INGEN KØRSEL";
    return;
  }
  setBadgeElement(element, status);
}

function countPlaybooks(nodes) {
  let count = 0;
  for (const node of nodes) {
    if (node.type === "playbook") count += 1;
    if (node.type === "dir") count += countPlaybooks(node.children || []);
  }
  return count;
}

function pathExists(nodes, path) {
  for (const node of nodes) {
    if (node.path === path && node.type === "playbook") return true;
    if (node.type === "dir" && pathExists(node.children || [], path)) return true;
  }
  return false;
}

function countFolders(nodes) {
  let count = 0;
  for (const node of nodes) {
    if (node.type === "dir") {
      count += 1;
      count += countFolders(node.children || []);
    }
  }
  return count;
}

function findNode(nodes, path) {
  for (const node of nodes) {
    if (node.path === path) return node;
    if (node.type === "dir") {
      const found = findNode(node.children || [], path);
      if (found) return found;
    }
  }
  return null;
}

function nodeExists(nodes, path) {
  return Boolean(findNode(nodes, path));
}

function parentPath(path) {
  if (!path || !path.includes("/")) return "";
  return path.slice(0, path.lastIndexOf("/"));
}

function absoluteDisplay(path) {
  return path ? `${state.ansibleRoot}/${path}` : state.ansibleRoot;
}

function updateCreateTarget() {
  $("#createTarget").textContent = state.ansibleRoot;
}

function remapPath(path, oldPath, newPath) {
  if (!path) return path;
  if (path === oldPath) return newPath;
  const prefix = `${oldPath.replace(/\/$/, "")}/`;
  if (path.startsWith(prefix)) {
    return `${newPath.replace(/\/$/, "")}/${path.slice(prefix.length)}`;
  }
  return path;
}

function openModal(selector) {
  const modal = $(selector);
  modal.classList.remove("hidden");
  modal.classList.add("flex");
  refreshIcons();
}

function closeModal(selector) {
  const modal = $(selector);
  modal.classList.add("hidden");
  modal.classList.remove("flex");
}

function showModalError(selector, message) {
  const element = $(selector);
  element.textContent = message;
  element.classList.remove("hidden");
}

function hideModalError(selector) {
  const element = $(selector);
  element.textContent = "";
  element.classList.add("hidden");
}

function saveExpanded() {
  localStorage.setItem("ansible.expanded", JSON.stringify([...state.expanded]));
}

function ensureInitialExpansion(nodes) {
  if (localStorage.getItem("ansible.expanded") !== null) return;
  for (const node of nodes) {
    if (node.type === "dir") state.expanded.add(node.path);
  }
  saveExpanded();
}

function expandAncestors(path) {
  const parts = path.split("/");
  for (let index = 1; index < parts.length; index += 1) {
    state.expanded.add(parts.slice(0, index).join("/"));
  }
  saveExpanded();
}

function renderTree() {
  const treeElement = $("#tree");
  treeElement.innerHTML = "";

  if (!state.rootExists) {
    treeElement.innerHTML = `
      <div class="rounded-xl border border-red-500/20 bg-red-500/[0.04] px-3 py-4 text-xs leading-5 text-red-300">
        Mappen <span class="font-mono">/root/ansible</span> findes ikke.
      </div>`;
    $("#treeMeta").textContent = "Ansible-roden mangler";
    return;
  }

  if (!state.tree.length) {
    treeElement.innerHTML = `
      <div class="rounded-xl border border-white/5 bg-white/[0.02] px-3 py-4 text-xs leading-5 text-zinc-500">
        Der er ingen filer eller mapper endnu. Brug <span class="font-semibold text-zinc-400">Ny mappe</span>
        eller <span class="font-semibold text-zinc-400">Ny playbook</span> ovenfor.
      </div>`;
    $("#treeMeta").textContent = "0 playbooks · 0 mapper";
    updateCreateTarget();
    return;
  }

  const fragment = document.createDocumentFragment();
  renderTreeNodes(state.tree, fragment, 0);
  treeElement.appendChild(fragment);
  refreshIcons();

  const playbooks = countPlaybooks(state.tree);
  const folders = countFolders(state.tree);
  const activeSchedules = [...state.schedulesByPath.values()].filter(
    (schedule) => schedule.enabled && schedule.interval_type !== "manual"
  ).length;
  $("#treeMeta").textContent = `${playbooks} playbook${playbooks === 1 ? "" : "s"} · ${folders} mappe${folders === 1 ? "" : "r"} · ${activeSchedules} aktiv${activeSchedules === 1 ? "" : "e"} skemalægning${activeSchedules === 1 ? "" : "er"}`;
  updateCreateTarget();
}

function renderTreeNodes(nodes, container, depth) {
  for (const node of nodes) {
    const wrapper = document.createElement("div");

    if (node.type === "dir") {
      const expanded = state.expanded.has(node.path);
      const selected = state.selectedFolderPath === node.path;
      const row = document.createElement("button");
      row.type = "button";
      row.className = `tree-row${selected ? " tree-selected" : ""}`;
      row.style.paddingLeft = `${8 + depth * 13}px`;
      row.setAttribute("aria-expanded", String(expanded));
      row.title = `Højreklik for filhandlinger: ${absoluteDisplay(node.path)}`;
      row.innerHTML = `
        <i data-lucide="${expanded ? "chevron-down" : "chevron-right"}" class="tree-chevron h-3.5 w-3.5"></i>
        <i data-lucide="${expanded ? "folder-open" : "folder"}" class="tree-icon h-4 w-4"></i>
        <span class="tree-label">${escapeHtml(node.name)}</span>`;
      row.addEventListener("click", () => {
        state.selectedFolderPath = node.path;
        localStorage.setItem("ansible.folder", node.path);
        if (expanded) {
          state.expanded.delete(node.path);
        } else {
          state.expanded.add(node.path);
        }
        saveExpanded();
        renderTree();
      });
      row.addEventListener("contextmenu", (event) => {
        event.preventDefault();
        state.selectedFolderPath = node.path;
        localStorage.setItem("ansible.folder", node.path);
        renderTree();
        showTreeContextMenu(event, node);
      });
      wrapper.appendChild(row);

      if (expanded) {
        const children = document.createElement("div");
        children.className = "tree-children";
        renderTreeNodes(node.children || [], children, depth + 1);
        wrapper.appendChild(children);
      }
    } else {
      const selected = state.selectedPath === node.path;
      const schedule = state.schedulesByPath.get(node.path);
      const scheduled =
        schedule && schedule.enabled && schedule.interval_type !== "manual";

      const row = document.createElement("button");
      row.type = "button";
      row.className = `tree-row${selected ? " tree-selected" : ""}`;
      row.style.paddingLeft = `${8 + depth * 13 + 17}px`;
      row.title = `Højreklik for filhandlinger: ${absoluteDisplay(node.path)}`;
      row.innerHTML = `
        <i data-lucide="file-code-2" class="tree-icon h-4 w-4"></i>
        <span class="tree-label">${escapeHtml(node.name)}</span>
        ${scheduled ? '<i data-lucide="clock" class="tree-clock h-3.5 w-3.5"></i>' : ""}`;
      row.addEventListener("click", () => selectPlaybook(node.path));
      row.addEventListener("contextmenu", (event) => {
        event.preventDefault();
        showTreeContextMenu(event, node);
      });
      wrapper.appendChild(row);
    }

    container.appendChild(wrapper);
  }
}

function hideTreeContextMenu() {
  const menu = $("#treeContextMenu");
  menu.classList.add("hidden");
  menu.innerHTML = "";
  state.contextNode = null;
}

function showTreeContextMenu(event, node) {
  const menu = $("#treeContextMenu");
  state.contextNode = node;
  const items =
    node.type === "dir"
      ? [
          ["new-folder", "folder-plus", "Ny mappe"],
          ["new-playbook", "file-plus-2", "Ny playbook"],
          ["separator"],
          ["rename", "pencil", "Omdøb"],
          ["move", "folder-input", "Flyt"],
          ["delete", "trash-2", "Slet mappe"],
        ]
      : [
          ["edit", "pencil-line", "Rediger playbook"],
          ["separator"],
          ["rename", "pencil", "Omdøb"],
          ["move", "folder-input", "Flyt"],
          ["delete", "trash-2", "Slet playbook"],
        ];

  menu.innerHTML = items
    .map(([action, icon, label]) => {
      if (action === "separator") return '<div class="context-sep"></div>';
      const danger = action === "delete" ? " context-danger" : "";
      return `<button type="button" class="${danger}" data-action="${action}"><i data-lucide="${icon}" class="h-3.5 w-3.5"></i><span>${label}</span></button>`;
    })
    .join("");
  menu.classList.remove("hidden");
  refreshIcons();

  const rect = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(8, Math.min(event.clientX, window.innerWidth - rect.width - 8))}px`;
  menu.style.top = `${Math.max(8, Math.min(event.clientY, window.innerHeight - rect.height - 8))}px`;

  menu.querySelectorAll("button[data-action]").forEach((button) => {
    button.addEventListener("click", () => {
      const action = button.dataset.action;
      const target = state.contextNode;
      hideTreeContextMenu();
      handleTreeAction(action, target);
    });
  });
}

async function handleTreeAction(action, node) {
  if (!node) return;
  if (action === "new-folder") {
    openFolderModal(node.path);
  } else if (action === "new-playbook") {
    openEditorCreate(node.path);
  } else if (action === "edit") {
    await selectPlaybook(node.path);
    await openEditorForSelected();
  } else if (action === "rename") {
    openRenameModal(node);
  } else if (action === "move") {
    openMoveModal(node);
  } else if (action === "delete") {
    openDeleteModal(node);
  }
}

function showEmptyState() {
  $("#emptyState").classList.remove("hidden");
  $("#playbookPanel").classList.add("hidden");
}

function clearSelection() {
  state.selectedPath = null;
  state.selectedDetail = null;
  localStorage.removeItem("ansible.selected");
  closeStream();
  state.currentRunId = null;
  state.streamDone = true;
  state.scheduleDirty = false;
  clearTerminal();
  resetRunMeta();
  setTerminalBadge(null);
  setRunControls(false);
  showEmptyState();
}

async function loadTree({ refreshDetail = true } = {}) {
  try {
    const [treeData, schedules] = await Promise.all([
      api("/api/tree"),
      api("/api/schedules"),
    ]);
    state.tree = treeData.children || [];
    state.rootExists = Boolean(treeData.root_exists);
    state.ansibleRoot = treeData.root || state.ansibleRoot;
    ensureInitialExpansion(state.tree);
    state.schedulesByPath = new Map(
      (schedules || []).map((schedule) => [schedule.playbook_path, schedule])
    );

    if (state.selectedPath && !pathExists(state.tree, state.selectedPath)) {
      clearSelection();
    }
    if (state.selectedFolderPath) {
      const folder = findNode(state.tree, state.selectedFolderPath);
      if (!folder || folder.type !== "dir") {
        state.selectedFolderPath = "";
        localStorage.removeItem("ansible.folder");
      }
    }

    renderTree();

    if (
      refreshDetail &&
      state.selectedPath &&
      pathExists(state.tree, state.selectedPath)
    ) {
      await selectPlaybook(state.selectedPath, { preserveTerminal: true });
    }
  } catch (error) {
    toast(error.message, "error");
  }
}

async function refreshSchedules() {
  try {
    const schedules = await api("/api/schedules");
    state.schedulesByPath = new Map(
      (schedules || []).map((schedule) => [schedule.playbook_path, schedule])
    );
    renderTree();
  } catch (error) {
    toast(error.message, "error");
  }
}

async function refreshHealth() {
  try {
    const health = await api("/api/health");
    const statusElement = $("#serverStatus");
    if (!health.ansible_root_exists) {
      statusElement.textContent = "ansible-mappe mangler";
    } else if (!health.ansible_playbook) {
      statusElement.textContent = "Ansible mangler";
    } else {
      statusElement.textContent = "localhost";
    }
  } catch {
    $("#serverStatus").textContent = "offline";
  }
}

async function selectPlaybook(path, { preserveTerminal = false } = {}) {
  if (state.view !== "playbooks") showPlaybooksView();
  const changed = state.selectedPath !== path;
  state.selectedPath = path;
  state.selectedFolderPath = parentPath(path);
  localStorage.setItem("ansible.selected", path);
  localStorage.setItem("ansible.folder", state.selectedFolderPath);
  expandAncestors(path);
  renderTree();

  $("#emptyState").classList.add("hidden");
  $("#playbookPanel").classList.remove("hidden");

  if (changed && !preserveTerminal) {
    closeStream();
    state.currentRunId = null;
    state.streamDone = true;
    state.scheduleDirty = false;
    clearTerminal();
    resetRunMeta();
    setTerminalBadge(null);
    setRunControls(false);
  }

  $("#pbName").textContent = path.split("/").pop();
  $("#pbFolder").textContent = path.includes("/")
    ? path.slice(0, path.lastIndexOf("/"))
    : "/";
  $("#pbPath").textContent = "Indlæser...";

  if (window.matchMedia("(max-width: 767px)").matches) {
    setSidebar(false);
  }

  try {
    const detail = await api(`/api/playbook?path=${encodeURIComponent(path)}`);
    state.selectedDetail = detail;
    renderDetail(detail, { updateSchedule: true });

    if (
      detail.running_run_id &&
      state.currentRunId !== detail.running_run_id
    ) {
      attachStream(detail.running_run_id, { reset: true });
    }
  } catch (error) {
    toast(error.message, "error");
  }
}

function renderDetail(detail, { updateSchedule = true } = {}) {
  const playbook = detail.playbook;
  const latest = detail.latest_run;
  const schedule = detail.schedule;

  $("#pbName").textContent = playbook.name;
  $("#pbFolder").textContent = playbook.folder || "/";
  $("#pbPath").textContent = playbook.absolute_path;

  if (latest) {
    setBadgeElement($("#pbStatus"), latest.status);
    $("#pbLastStatus").innerHTML = badgeHtml(latest.status);
    $("#pbLastRun").textContent = `${formatDate(latest.started_at)} · ${formatDuration(latest.duration_seconds)}`;
  } else {
    setBadgeElement($("#pbStatus"), null);
    $("#pbLastStatus").innerHTML =
      '<span class="text-zinc-500">Ingen kørsler endnu</span>';
    $("#pbLastRun").textContent = "—";
  }

  $("#pbSchedule").textContent = schedule
    ? `${intervalLabel(schedule.interval_type)}${schedule.enabled ? "" : " · deaktiveret"}`
    : "Manuel";
  $("#pbNextRun").textContent =
    schedule && schedule.enabled && schedule.next_run
      ? `${formatDate(schedule.next_run, schedule.timezone)} (${schedule.timezone})`
      : "—";

  if (updateSchedule && !state.scheduleDirty) {
    $("#scheduleInterval").value = schedule?.interval_type || "manual";
    $("#scheduleTime").value = schedule?.time_of_day || "02:00";
    $("#scheduleDay").value = schedule?.day_of_week || "mon";
    updateScheduleFields();
  }

  if (schedule && schedule.enabled) {
    $("#scheduleHint").textContent = schedule.next_run
      ? `Aktiv · næste kørsel ${formatDate(schedule.next_run, schedule.timezone)} · ${schedule.timezone}`
      : `Aktiv · næste kørsel beregnes af APScheduler · ${schedule.timezone}`;
  } else if (schedule && schedule.interval_type !== "manual") {
    $("#scheduleHint").textContent = "Skemalægningen er deaktiveret.";
  } else {
    $("#scheduleHint").textContent = "Ingen aktiv skemalægning.";
  }

  const disableButton = $("#disableScheduleBtn");
  disableButton.disabled = !schedule || !schedule.enabled;
  disableButton.classList.toggle("opacity-50", disableButton.disabled);
  disableButton.classList.toggle("cursor-not-allowed", disableButton.disabled);

  setRunControls(Boolean(detail.running_run_id));
}

function setRunControls(running) {
  const runButton = $("#runBtn");
  runButton.disabled = running;
  $("#runBtnLabel").textContent = running ? "KØRER..." : "KØR PLAYBOOK NU";
  $("#stopBtn").classList.toggle("hidden", !running);
  $("#terminalStop").classList.toggle("hidden", !running);
}

function updateScheduleFields() {
  const interval = $("#scheduleInterval").value;
  $("#scheduleTimeRow").classList.toggle(
    "hidden",
    interval !== "daily" && interval !== "weekly"
  );
  $("#scheduleDayRow").classList.toggle("hidden", interval !== "weekly");
}

async function runSelectedPlaybook() {
  if (!state.selectedPath) return;
  const runButton = $("#runBtn");
  runButton.disabled = true;
  $("#runBtnLabel").textContent = "STARTER...";

  try {
    const response = await api("/api/run", {
      method: "POST",
      body: { path: state.selectedPath },
    });
    switchTab("terminal");
    attachStream(response.run_id, { reset: true });
    toast("Playbook startet.", "success");
    await refreshSelectedDetail();
  } catch (error) {
    toast(error.message, "error");
    runButton.disabled = false;
    $("#runBtnLabel").textContent = "KØR PLAYBOOK NU";
  }
}

async function stopCurrentRun() {
  if (!state.currentRunId) return;
  try {
    await api(`/api/runs/${state.currentRunId}/stop`, { method: "POST" });
    toast("Stopper kørsel...", "info");
  } catch (error) {
    toast(error.message, "error");
  }
}

function closeStream() {
  if (state.eventSource) {
    state.eventSource.close();
    state.eventSource = null;
  }
}

function attachStream(runId, { reset = true } = {}) {
  if (!runId) return;
  closeStream();
  state.currentRunId = runId;
  state.streamDone = false;

  if (reset) {
    clearTerminal();
    appendTerminalLine(`Kørsel #${runId} starter...`, "system", "line-system");
    resetRunMeta();
  }

  setRunControls(true);
  setTerminalBadge("running");

  const eventSource = new EventSource(
    `/api/runs/${runId}/stream?offset=0`
  );
  state.eventSource = eventSource;

  eventSource.onmessage = (event) => {
    let data;
    try {
      data = JSON.parse(event.data);
    } catch {
      return;
    }
    handleStreamEvent(data);
  };

  eventSource.onerror = () => {
    // EventSource genopretter selv forbindelsen. En afsluttet kørsel lukkes
    // eksplicit via done-eventet.
  };
}

function handleStreamEvent(data) {
  if (data.type === "meta") {
    renderRunMeta(data);
    setTerminalBadge(data.status);
    if (data.status === "running") {
      startElapsedTimer(data.started_at);
    } else {
      stopElapsedTimer();
    }
    return;
  }

  if (data.type === "line") {
    appendTerminalLine(data.line, data.stream);
    return;
  }

  if (data.type === "done") {
    state.streamDone = true;
    closeStream();
    stopElapsedTimer();
    renderRunMeta(data);
    setTerminalBadge(data.status);
    setRunControls(false);

    const meta = statusMeta(data.status);
    appendTerminalLine("", "separator", "line-separator");
    appendTerminalLine(
      `=== ${meta.label} · exit code ${data.exit_code ?? "—"} · ${formatDuration(data.duration_seconds)} ===`,
      "stdout",
      data.status === "success"
        ? "line-success"
        : data.status === "failed"
          ? "line-error"
          : "line-warn"
    );

    toast(
      data.status === "success"
        ? "Playbook fuldført med SUCCESS."
        : data.status === "stopped"
          ? "Kørslen blev stoppet."
          : "Playbook fejlede med FAILED.",
      data.status === "success" ? "success" : "error"
    );

    loadHistory();
    refreshSelectedDetail();
    return;
  }

  if (data.type === "error") {
    closeStream();
    setRunControls(false);
    toast(data.message || "Der opstod en fejl i live-streamen.", "error");
  }
}

function setCopyOutputState(hasOutput) {
  const button = $("#copyOutputBtn");
  button.disabled = !hasOutput;
  button.classList.toggle("opacity-50", !hasOutput);
  button.classList.toggle("cursor-not-allowed", !hasOutput);
}

function clearTerminal() {
  $("#terminalOutput").innerHTML = `
    <div id="terminalEmpty" class="flex h-full min-h-[180px] flex-col items-center justify-center gap-2 text-center text-zinc-600">
      <i data-lucide="terminal" class="h-7 w-7"></i>
      <p>Vælg en playbook og kør den for at se live-output.</p>
    </div>`;
  setCopyOutputState(false);
  refreshIcons();
}

function appendTerminalLine(line, stream, forcedClass = "") {
  const output = $("#terminalOutput");
  const empty = $("#terminalEmpty");
  if (empty) empty.remove();

  const lineElement = document.createElement("div");
  lineElement.className = `terminal-line ${forcedClass || lineClass(line, stream)}`.trim();
  lineElement.dataset.rawLine = line;
  lineElement.textContent = line.length ? line : " ";
  output.appendChild(lineElement);
  output.scrollTop = output.scrollHeight;
  setCopyOutputState(true);
}

async function copyTerminalOutput() {
  const lines = [...document.querySelectorAll("#terminalOutput .terminal-line")].map(
    (element) => element.dataset.rawLine ?? element.textContent
  );
  const text = lines.join("\n");
  if (!text.trim()) {
    toast("Der er intet output at kopiere.", "info");
    return;
  }

  let copied = false;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      copied = true;
    }
  } catch {
    copied = false;
  }

  if (!copied) {
    const textarea = document.createElement("textarea");
    textarea.value = text;
    textarea.setAttribute("readonly", "");
    textarea.style.position = "fixed";
    textarea.style.top = "-1000px";
    textarea.style.opacity = "0";
    document.body.appendChild(textarea);
    try {
      textarea.select();
      copied = document.execCommand("copy");
    } catch {
      copied = false;
    } finally {
      textarea.remove();
    }
  }

  if (copied) {
    toast("Output kopieret til udklipsholderen.", "success");
  } else {
    toast("Kunne ikke kopiere outputtet. Prøv igen.", "error");
  }
}

function lineClass(line, stream) {
  if (stream === "stderr") return "line-error";
  if (stream === "system") return "line-system";

  const lower = line.toLowerCase();
  if (/^\s*$/.test(line)) return "line-dim";
  if (/^(fatal|failed):/.test(lower)) return "line-error";
  if (
    (/\b(unreachable|fatal|error)\b/.test(lower) || /\bfailed=[1-9]\d*\b/.test(lower)) &&
    !/\bfailed=0\b/.test(lower)
  ) {
    return "line-error";
  }
  if (/^play recap/.test(lower)) return "line-heading";
  if (/^(play|task|running handler)\b/.test(lower)) return "line-heading";
  if (/^ok:/.test(lower)) return "line-success";
  if (/^changed:/.test(lower)) return "line-changed";
  if (/^(skipping|ignoring):/.test(lower)) return "line-warn";
  if (/^\s*(ok|changed|failed|skipping)=/.test(lower)) return "line-dim";
  return "";
}

function renderRunMeta(run) {
  $("#runStarted").textContent = formatDate(run.started_at);
  $("#runFinished").textContent = run.finished_at ? formatDate(run.finished_at) : "—";
  $("#runDuration").textContent =
    run.duration_seconds !== null && run.duration_seconds !== undefined
      ? formatDuration(run.duration_seconds)
      : run.status === "running"
        ? "kører..."
        : "—";
  $("#runExitCode").textContent =
    run.exit_code !== null && run.exit_code !== undefined ? run.exit_code : "—";
}

function resetRunMeta() {
  $("#runStarted").textContent = "—";
  $("#runFinished").textContent = "—";
  $("#runDuration").textContent = "—";
  $("#runExitCode").textContent = "—";
}

function startElapsedTimer(startedAt) {
  stopElapsedTimer();
  const started = new Date(startedAt).getTime();
  if (Number.isNaN(started)) return;
  const tick = () => {
    if (!state.currentRunId) return;
    $("#runDuration").textContent = formatDuration((Date.now() - started) / 1000);
  };
  tick();
  state.elapsedTimer = setInterval(tick, 1000);
}

function stopElapsedTimer() {
  if (state.elapsedTimer) {
    clearInterval(state.elapsedTimer);
    state.elapsedTimer = null;
  }
}

async function refreshSelectedDetail(updateSchedule = false) {
  if (!state.selectedPath) return;
  try {
    const detail = await api(
      `/api/playbook?path=${encodeURIComponent(state.selectedPath)}`
    );
    state.selectedDetail = detail;
    renderDetail(detail, { updateSchedule });
  } catch {
    // Undgå støjende fejl ved midlertidige netværksproblemer.
  }
}

function startPolling() {
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.pollTimer = setInterval(async () => {
    if (state.view !== "playbooks" || !state.selectedPath) return;
    try {
      const detail = await api(
        `/api/playbook?path=${encodeURIComponent(state.selectedPath)}`
      );
      state.selectedDetail = detail;
      renderDetail(detail, { updateSchedule: false });

      if (
        detail.running_run_id &&
        state.currentRunId !== detail.running_run_id
      ) {
        attachStream(detail.running_run_id, { reset: true });
      }
    } catch {
      // Ignoreres; næste poll prøver igen.
    }
  }, 6000);
}

function switchTab(tab) {
  state.activeTab = tab;
  $("#terminalTab").classList.toggle("hidden", tab !== "terminal");
  $("#historyTab").classList.toggle("hidden", tab !== "history");
  $("#tabTerminal").classList.toggle("tab-active", tab === "terminal");
  $("#tabHistory").classList.toggle("tab-active", tab === "history");

  if (tab === "history") {
    loadHistory();
  }
}

async function loadHistory() {
  try {
    const runs = await api("/api/history?limit=100");
    renderHistory(runs || []);
  } catch (error) {
    toast(error.message, "error");
  }
}

function renderHistory(runs) {
  const body = $("#historyBody");
  body.innerHTML = "";

  if (!runs.length) {
    $("#historyEmpty").classList.remove("hidden");
    $("#historyTableWrap").classList.add("hidden");
    return;
  }

  $("#historyEmpty").classList.add("hidden");
  $("#historyTableWrap").classList.remove("hidden");

  for (const run of runs) {
    const row = document.createElement("tr");
    row.className = "history-row";
    row.innerHTML = `
      <td class="px-4 py-3 align-top">${badgeHtml(run.status)}</td>
      <td class="px-4 py-3 align-top">
        <p class="font-medium text-zinc-200">${escapeHtml(run.playbook_name)}</p>
        <p class="mt-0.5 font-mono text-[10px] text-zinc-500">${escapeHtml(run.playbook_path)}</p>
      </td>
      <td class="px-4 py-3 align-top text-zinc-400">${formatDate(run.started_at)}</td>
      <td class="px-4 py-3 align-top text-zinc-400">${formatDuration(run.duration_seconds)}</td>
      <td class="px-4 py-3 align-top text-zinc-500">${TRIGGER_LABELS[run.trigger_type] || run.trigger_type}</td>`;
    row.addEventListener("click", () => showHistoricalRun(run.id));
    body.appendChild(row);
  }
}

async function showHistoricalRun(runId) {
  try {
    const run = await api(`/api/runs/${runId}`);
    if (run.status === "running") {
      switchTab("terminal");
      attachStream(run.id, { reset: true });
      return;
    }

    closeStream();
    state.currentRunId = null;
    state.streamDone = true;
    switchTab("terminal");
    clearTerminal();
    appendTerminalLine(
      `Historisk kørsel #${run.id} · ${run.playbook_path}`,
      "system",
      "line-system"
    );
    appendTerminalLine("", "separator", "line-separator");

    const output = run.output || "";
    if (output.length) {
      for (const line of output.split("\n")) {
        appendTerminalLine(line, "stdout");
      }
    } else {
      appendTerminalLine("Intet output gemt for denne kørsel.", "system");
    }

    renderRunMeta(run);
    setTerminalBadge(run.status);
    setRunControls(false);
    stopElapsedTimer();
  } catch (error) {
    toast(error.message, "error");
  }
}

async function saveSchedule() {
  if (!state.selectedPath) return;
  const interval = $("#scheduleInterval").value;
  const body = {
    path: state.selectedPath,
    interval_type: interval,
    enabled: interval !== "manual",
    time_of_day:
      interval === "daily" || interval === "weekly"
        ? $("#scheduleTime").value
        : null,
    day_of_week: interval === "weekly" ? $("#scheduleDay").value : null,
  };

  try {
    await api("/api/schedules", { method: "POST", body });
    state.scheduleDirty = false;
    toast(
      interval === "manual"
        ? "Skemalægning sat til manuel."
        : "Skemalægning gemt.",
      "success"
    );
    await refreshSchedules();
    await refreshSelectedDetail(true);
  } catch (error) {
    toast(error.message, "error");
  }
}

async function disableSchedule() {
  if (!state.selectedPath || !state.selectedDetail?.schedule) return;
  const schedule = state.selectedDetail.schedule;
  try {
    await api("/api/schedules", {
      method: "POST",
      body: {
        path: state.selectedPath,
        interval_type: schedule.interval_type,
        time_of_day: schedule.time_of_day,
        day_of_week: schedule.day_of_week,
        enabled: false,
      },
    });
    state.scheduleDirty = false;
    toast("Skemalægningen er deaktiveret.", "success");
    await refreshSchedules();
    await refreshSelectedDetail(true);
  } catch (error) {
    toast(error.message, "error");
  }
}

function openFolderModal(parent) {
  state.selectedFolderPath = parent || "";
  localStorage.setItem("ansible.folder", state.selectedFolderPath);
  renderTree();
  updateCreateTarget();
  $("#folderParent").textContent = absoluteDisplay(state.selectedFolderPath);
  $("#folderName").value = "";
  hideModalError("#folderError");
  openModal("#folderModal");
  setTimeout(() => $("#folderName").focus(), 0);
}

async function createFolder() {
  const name = $("#folderName").value.trim();
  if (!name) {
    showModalError("#folderError", "Skriv et mappenavn.");
    return;
  }
  try {
    const data = await api("/api/fs/folder", {
      method: "POST",
      body: { parent: state.selectedFolderPath, name },
    });
    closeModal("#folderModal");
    state.selectedFolderPath = data.path;
    localStorage.setItem("ansible.folder", data.path);
    expandAncestors(data.path);
    state.expanded.add(data.path);
    saveExpanded();
    await loadTree({ refreshDetail: false });
    toast(`Mappen ${data.path} er oprettet.`, "success");
  } catch (error) {
    showModalError("#folderError", error.message);
  }
}

function openEditorCreate(parent) {
  state.editorMode = "create";
  state.editorPath = null;
  state.editorParent = parent || "";
  state.editorMtime = null;
  state.editorDirty = false;
  $("#editorKicker").textContent = "Ny playbook";
  $("#editorTitle").textContent = "Ny playbook";
  $("#editorLocation").textContent = absoluteDisplay(state.editorParent);
  $("#editorNameRow").classList.remove("hidden");
  $("#editorName").value = "";
  $("#editorContent").value = DEFAULT_PLAYBOOK_CONTENT;
  $("#editorHint").textContent = "Ctrl+S gemmer · Tab indrykker";
  hideModalError("#editorError");
  openModal("#editorModal");
  setTimeout(() => $("#editorName").focus(), 0);
}

async function openEditorForSelected() {
  if (!state.selectedPath) return;
  try {
    const data = await api(
      `/api/playbook/yaml?path=${encodeURIComponent(state.selectedPath)}`
    );
    state.editorMode = "edit";
    state.editorPath = data.path;
    state.editorParent = parentPath(data.path);
    state.editorMtime = data.mtime_ns;
    state.editorDirty = false;
    $("#editorKicker").textContent = "Rediger playbook";
    $("#editorTitle").textContent = data.path.split("/").pop();
    $("#editorLocation").textContent = absoluteDisplay(data.path);
    $("#editorNameRow").classList.add("hidden");
    $("#editorName").value = data.path.split("/").pop();
    $("#editorContent").value = data.content;
    $("#editorHint").textContent = "Ctrl+S gemmer · Tab indrykker";
    hideModalError("#editorError");
    openModal("#editorModal");
    setTimeout(() => $("#editorContent").focus(), 0);
  } catch (error) {
    toast(error.message, "error");
  }
}

async function openInventoryEditor() {
  try {
    const data = await api("/api/inventory");
    state.editorMode = "inventory";
    state.editorPath = data.path;
    state.editorParent = "";
    state.editorMtime = data.mtime_ns;
    state.editorDirty = false;
    $("#editorKicker").textContent = "Hosts-fil";
    $("#editorTitle").textContent = data.path;
    $("#editorLocation").textContent = "Inventory · valideres med ansible-inventory";
    $("#editorNameRow").classList.add("hidden");
    $("#editorName").value = "";
    $("#editorContent").value = data.content;
    $("#editorHint").textContent = "Ctrl+S gemmer · valideres med ansible-inventory";
    hideModalError("#editorError");
    openModal("#editorModal");
    setTimeout(() => $("#editorContent").focus(), 0);
  } catch (error) {
    toast(error.message, "error");
  }
}

function closeEditor(force = false) {
  if (!force && state.editorDirty) {
    if (!window.confirm("Der er ugemte ændringer. Luk alligevel?")) return;
  }
  state.editorDirty = false;
  closeModal("#editorModal");
}

async function saveEditor() {
  const content = $("#editorContent").value;
  try {
    if (state.editorMode === "inventory") {
      const data = await api("/api/inventory", {
        method: "PUT",
        body: {
          content,
          expected_mtime_ns: state.editorMtime,
        },
      });
      state.editorMtime = data.mtime_ns;
      state.editorDirty = false;
      closeEditor(true);
      toast("Hosts-filen er gemt og valideret.", "success");
      return;
    }
    if (state.editorMode === "create") {
      const name = $("#editorName").value.trim();
      if (!name) {
        showModalError("#editorError", "Skriv et filnavn.");
        return;
      }
      const data = await api("/api/fs/playbook", {
        method: "POST",
        body: { parent: state.editorParent, name, content },
      });
      closeEditor(true);
      state.selectedFolderPath = parentPath(data.path);
      localStorage.setItem("ansible.folder", state.selectedFolderPath);
      await loadTree({ refreshDetail: false });
      await selectPlaybook(data.path);
      toast(`Playbooken ${data.path} er oprettet.`, "success");
    } else {
      const data = await api("/api/playbook/content", {
        method: "PUT",
        body: {
          path: state.editorPath,
          content,
          expected_mtime_ns: state.editorMtime,
        },
      });
      state.editorMtime = data.mtime_ns;
      state.editorDirty = false;
      closeEditor(true);
      await loadTree({ refreshDetail: false });
      await selectPlaybook(data.path, { preserveTerminal: true });
      toast("Playbooken er gemt.", "success");
    }
  } catch (error) {
    showModalError("#editorError", error.message);
  }
}

function closeSshKeyModal() {
  $("#sshKeyPassword").value = "";
  hideModalError("#sshKeyError");
  $("#sshKeyHostWarning").classList.add("hidden");
  closeModal("#sshKeyModal");
}

async function openSshKeyModal() {
  state.sshKeyInfo = null;
  $("#sshKeyMeta").textContent = "Indlæser nøgle...";
  $("#sshKeyFingerprint").textContent = "—";
  $("#sshKeyHostFingerprint").textContent = "—";
  $("#sshKeyPassword").value = "";
  hideModalError("#sshKeyError");
  $("#sshKeyHostWarning").classList.add("hidden");
  openModal("#sshKeyModal");

  const results = await Promise.allSettled([
    api("/api/ssh/key"),
    api("/api/inventory/hosts"),
  ]);
  const keyResult = results[0];
  if (keyResult.status === "rejected") {
    showModalError("#sshKeyError", keyResult.reason.message);
    return;
  }
  const data = keyResult.value;
  state.sshKeyInfo = data;
  $("#sshKeyMeta").textContent = `${data.path} · ${data.key_type}`;
  $("#sshKeyFingerprint").textContent = data.fingerprint;

  const hostResult = results[1];
  if (
    hostResult.status === "fulfilled" &&
    !$("#sshKeyHost").value.trim() &&
    Array.isArray(hostResult.value.hosts) &&
    hostResult.value.hosts.length
  ) {
    const first = hostResult.value.hosts[0];
    $("#sshKeyHost").value = first.address || first.name;
    $("#sshKeyUsername").value = first.user || "root";
    $("#sshKeyPort").value = first.port || 22;
  }
}

async function submitSshKey(trustHost = false) {
  hideModalError("#sshKeyError");
  const host = $("#sshKeyHost").value.trim();
  const port = Number($("#sshKeyPort").value);
  const username = $("#sshKeyUsername").value.trim();
  const password = $("#sshKeyPassword").value;
  if (!host) {
    showModalError("#sshKeyError", "Skriv en host eller IP-adresse.");
    return;
  }
  if (!username) {
    showModalError("#sshKeyError", "Skriv et brugernavn.");
    return;
  }
  if (!password) {
    showModalError("#sshKeyError", "Skriv serverens adgangskode.");
    return;
  }
  const sendButton = $("#sshKeySend");
  const trustButton = $("#sshKeyTrustBtn");
  const originalSend = sendButton.innerHTML;
  sendButton.disabled = true;
  trustButton.disabled = true;
  sendButton.textContent = "Sender...";
  try {
    const data = await api("/api/ssh/install-key", {
      method: "POST",
      body: {
        host,
        port,
        username,
        password,
        trust_host: trustHost,
      },
    });
    closeSshKeyModal();
    const detail = data.added
      ? `${data.added} nøgle(r) tilføjet`
      : "nøglen fandtes allerede";
    toast(`SSH til ${username}@${host}: ${detail}.`, "success");
  } catch (error) {
    const errorData = error.data || {};
    if (errorData.code === "unknown_host_key") {
      $("#sshKeyHostFingerprint").textContent =
        errorData.fingerprint || "ukendt";
      $("#sshKeyHostWarning").classList.remove("hidden");
    } else {
      $("#sshKeyHostWarning").classList.add("hidden");
    }
    showModalError("#sshKeyError", error.message);
  } finally {
    sendButton.disabled = false;
    trustButton.disabled = false;
    sendButton.innerHTML = originalSend;
    refreshIcons();
  }
}

function setShellStatus(text, tone = "neutral") {
  const element = $("#shellStatus");
  const tones = {
    neutral: "border-white/5 bg-white/[0.03] text-zinc-400",
    busy: "border-amber-500/20 bg-amber-500/10 text-amber-300",
    ready: "border-emerald-500/20 bg-emerald-500/10 text-emerald-300",
    error: "border-red-500/20 bg-red-500/10 text-red-300",
  };
  element.textContent = text;
  element.className = `rounded-full border px-2.5 py-1 text-[10px] ${tones[tone] || tones.neutral}`;
}

function resetShellControls() {
  $("#shellDisconnect").disabled = true;
}

function ensureShellTerminal() {
  if (state.shellTerm) {
    state.shellTerm.reset();
    return state.shellTerm;
  }
  if (!window.Terminal || !window.FitAddon) {
    throw new Error("xterm.js blev ikke indlæst.");
  }
  const term = new window.Terminal({
    cursorBlink: true,
    convertEol: false,
    fontFamily: '"JetBrains Mono", "SFMono-Regular", Consolas, monospace',
    fontSize: 13,
    scrollback: 5000,
    theme: {
      background: "#050807",
      foreground: "#d4d4d8",
      cursor: "#34d399",
      selectionBackground: "#065f46",
      black: "#18181b",
      red: "#f87171",
      green: "#34d399",
      yellow: "#fbbf24",
      blue: "#60a5fa",
      magenta: "#c084fc",
      cyan: "#22d3ee",
      white: "#e4e4e7",
    },
  });
  const fit = new window.FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open($("#shellTerminal"));
  state.shellTerm = term;
  state.shellFit = fit;
  term.onData((data) => {
    const socket = state.shellSocket;
    if (socket && socket.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ type: "input", data }));
    }
  });
  term.onResize(({ cols, rows }) => {
    const socket = state.shellSocket;
    if (socket && socket.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ type: "resize", cols, rows }));
    }
  });
  return term;
}

async function openShellModal() {
  hideModalError("#shellError");
  setShellStatus("Indlæser...", "busy");
  $("#shellDisconnect").disabled = true;
  $("#shellInfo").classList.add("hidden");
  $("#shellInfoUser").textContent = "—";
  $("#shellInfoShell").textContent = "—";
  $("#shellInfoCwd").textContent = "—";
  openModal("#shellModal");
  try {
    const data = await api("/api/shell/info");
    if ($("#shellModal").classList.contains("hidden")) return;
    if (!data.enabled) {
      showModalError("#shellError", "Shell er deaktiveret i .env.");
      setShellStatus("Deaktiveret", "error");
      return;
    }
    if (data.error) {
      showModalError("#shellError", data.error);
      setShellStatus("Fejl", "error");
      return;
    }
    $("#shellInfoUser").textContent = data.user || "—";
    $("#shellInfoShell").textContent = data.shell || "—";
    $("#shellInfoCwd").textContent = data.cwd || "—";
    $("#shellInfo").classList.remove("hidden");
    connectShell();
  } catch (error) {
    showModalError("#shellError", error.message);
    setShellStatus("Fejl", "error");
  }
}

function connectShell() {
  let term;
  try {
    term = ensureShellTerminal();
  } catch (error) {
    showModalError("#shellError", error.message);
    return;
  }
  hideModalError("#shellError");
  setShellStatus("Forbinder...", "busy");
  $("#shellDisconnect").disabled = false;
  setTimeout(() => {
    if ($("#shellModal").classList.contains("hidden")) return;
    if (state.shellFit) state.shellFit.fit();
    const csrf =
      document.querySelector('meta[name="csrf-token"]')?.content || "";
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const query = new URLSearchParams({
      csrf_token: csrf,
      cols: String(term.cols || 120),
      rows: String(term.rows || 30),
    });
    const socket = new WebSocket(
      `${protocol}//${window.location.host}/ws/shell?${query.toString()}`
    );
    state.shellSocket = socket;
    socket.onopen = () => {
      if (state.shellSocket !== socket) return;
      setShellStatus("Forbundet", "ready");
      term.focus();
    };
    socket.onmessage = (event) => {
      if (state.shellTerm === term) term.write(event.data);
    };
    socket.onerror = () => {
      if (state.shellSocket !== socket) return;
      showModalError(
        "#shellError",
        "WebSocket-forbindelsen til den lokale shell fejlede."
      );
      setShellStatus("Fejl", "error");
    };
    socket.onclose = () => {
      if (state.shellSocket === socket) state.shellSocket = null;
      if (state.shellTerm === term) {
        term.write("\r\n[forbindelse lukket]\r\n");
      }
      setShellStatus("Lukket");
      resetShellControls();
    };
  }, 30);
}

function disconnectShell() {
  const socket = state.shellSocket;
  if (!socket) return;
  state.shellSocket = null;
  setShellStatus("Afbryder...", "busy");
  if (socket.readyState === WebSocket.OPEN) {
    try {
      socket.send(JSON.stringify({ type: "close" }));
    } catch {
      socket.close();
    }
  } else {
    socket.close();
  }
  setTimeout(() => {
    if (socket.readyState !== WebSocket.CLOSED) socket.close();
  }, 1000);
}

function disposeShellTerminal(term) {
  if (!term) return;
  try {
    term.dispose();
  } catch {}
}

function closeShellModal() {
  const socket = state.shellSocket;
  const term = state.shellTerm;
  state.shellSocket = null;
  state.shellTerm = null;
  state.shellFit = null;
  $("#shellTerminal").innerHTML = "";
  hideModalError("#shellError");
  resetShellControls();
  setShellStatus("Klar");
  closeModal("#shellModal");

  if (socket) {
    socket.onopen = null;
    socket.onmessage = null;
    socket.onerror = null;
    if (socket.readyState === WebSocket.OPEN) {
      socket.onclose = () => {
        disposeShellTerminal(term);
        if (!state.shellTerm) $("#shellTerminal").innerHTML = "";
      };
      try {
        socket.send(JSON.stringify({ type: "close" }));
      } catch {
        socket.close();
      }
      setTimeout(() => {
        if (socket.readyState !== WebSocket.CLOSED) socket.close();
      }, 1000);
    } else {
      socket.onclose = null;
      try {
        socket.close();
      } catch {}
      disposeShellTerminal(term);
    }
  } else {
    disposeShellTerminal(term);
  }
}

function setPingStatus(text, tone = "neutral") {
  const element = $("#pingStatus");
  const tones = {
    neutral: "border-white/5 bg-white/[0.03] text-zinc-400",
    busy: "border-amber-500/20 bg-amber-500/10 text-amber-300",
    ready: "border-emerald-500/20 bg-emerald-500/10 text-emerald-300",
    error: "border-red-500/20 bg-red-500/10 text-red-300",
  };
  element.textContent = text;
  element.className = `rounded-full border px-2.5 py-1 text-[10px] ${tones[tone] || tones.neutral}`;
}

function selectedPingSubnet() {
  const id = $("#pingSubnet").value;
  return state.pingSubnets.find((item) => String(item.id) === id) || null;
}

function updatePingTargetPreview() {
  const subnet = selectedPingSubnet();
  const host = $("#pingHost").value.trim();
  let target = "—";
  if (host) {
    if (host.includes(".")) {
      target = host;
    } else if (subnet && /^\d+$/.test(host)) {
      const octets = subnet.cidr.split("/")[0].split(".");
      target = `${octets[0]}.${octets[1]}.${octets[2]}.${host}`;
    } else if (!subnet) {
      target = "Vælg et subnet eller skriv en fuld IP";
    }
  }
  $("#pingTargetPreview").textContent = target;
}

function appendPingLine(line) {
  state.pingLines.push(line);
  if (state.pingLines.length > 500) state.pingLines.shift();
  const output = $("#pingOutput");
  output.textContent = state.pingLines.join("\n");
  output.scrollTop = output.scrollHeight;
}

function resetPingOutput() {
  state.pingLines = [];
  $("#pingOutput").textContent = "";
  $("#pingTarget").textContent = "—";
  $("#pingReceived").textContent = "0";
  $("#pingLast").textContent = "—";
  $("#pingAvg").textContent = "—";
  updatePingTargetPreview();
}

function renderPingSubnets() {
  const select = $("#pingSubnet");
  const previous = select.value;
  select.innerHTML = "";
  const none = document.createElement("option");
  none.value = "";
  none.textContent = "Ingen — fuld IP";
  select.appendChild(none);
  for (const subnet of state.pingSubnets) {
    const option = document.createElement("option");
    option.value = String(subnet.id);
    option.textContent = `${subnet.name} · ${subnet.label}`;
    select.appendChild(option);
  }
  const exists = [...select.options].some((option) => option.value === previous);
  if (exists) {
    select.value = previous;
  } else if (state.pingSubnets.length) {
    select.value = String(state.pingSubnets[0].id);
  } else {
    select.value = "";
  }
  $("#pingDeleteSubnetBtn").disabled = !select.value;
  updatePingTargetPreview();
}

function updatePingControls(active) {
  $("#pingStartBtn").disabled = active;
  $("#pingStopBtn").disabled = !active;
}

async function loadPingData() {
  const [subnetData, config] = await Promise.all([
    api("/api/ping/subnets"),
    api("/api/ping/config"),
  ]);
  if ($("#pingModal").classList.contains("hidden")) return false;
  state.pingSubnets = Array.isArray(subnetData.subnets) ? subnetData.subnets : [];
  state.pingConfig = config;
  renderPingSubnets();
  if (!config.enabled || config.error) {
    showModalError("#pingError", config.error || "Ping er ikke tilgængelig.");
    $("#pingStartBtn").disabled = true;
    return false;
  }
  hideModalError("#pingError");
  $("#pingStartBtn").disabled = Boolean(state.pingSocket);
  return true;
}

function openPingModal() {
  resetPingOutput();
  $("#pingHost").value = "";
  hideModalError("#pingError");
  $("#pingSubnetForm").classList.add("hidden");
  $("#pingSubnetName").value = "";
  $("#pingSubnetValue").value = "";
  $("#pingSubnetError").classList.add("hidden");
  setPingStatus("Indlæser...", "busy");
  updatePingControls(false);
  openModal("#pingModal");
  loadPingData()
    .then((ready) => {
      if ($("#pingModal").classList.contains("hidden")) return;
      setPingStatus(ready ? "Klar" : "Ikke tilgængelig", ready ? "neutral" : "error");
      if (ready) setTimeout(() => $("#pingHost").focus(), 0);
    })
    .catch((error) => {
      showModalError("#pingError", error.message);
      setPingStatus("Fejl", "error");
    });
}

function closePingModal() {
  const socket = state.pingSocket;
  if (socket) {
    state.pingStopping = true;
    socket.onopen = null;
    socket.onmessage = null;
    socket.onerror = null;
    socket.onclose = null;
    if (socket.readyState === WebSocket.OPEN) {
      try {
        socket.send(JSON.stringify({ type: "stop" }));
      } catch {
        socket.close();
      }
    } else {
      socket.close();
    }
  }
  state.pingSocket = null;
  closeModal("#pingModal");
}

function showPingSubnetForm(show) {
  $("#pingSubnetForm").classList.toggle("hidden", !show);
  $("#pingSubnetError").classList.add("hidden");
  if (show) setTimeout(() => $("#pingSubnetName").focus(), 0);
}

async function savePingSubnet() {
  const name = $("#pingSubnetName").value.trim();
  const subnet = $("#pingSubnetValue").value.trim();
  $("#pingSubnetError").classList.add("hidden");
  try {
    const created = await api("/api/ping/subnets", {
      method: "POST",
      body: { name, subnet },
    });
    toast("Subnet gemt.", "success");
    $("#pingSubnetName").value = "";
    $("#pingSubnetValue").value = "";
    showPingSubnetForm(false);
    await loadPingData();
    $("#pingSubnet").value = String(created.id);
    $("#pingDeleteSubnetBtn").disabled = false;
    updatePingTargetPreview();
  } catch (error) {
    $("#pingSubnetError").textContent = error.message;
    $("#pingSubnetError").classList.remove("hidden");
  }
}

async function deletePingSubnet() {
  const subnet = selectedPingSubnet();
  if (!subnet) return;
  try {
    await api(`/api/ping/subnets/${subnet.id}`, { method: "DELETE" });
    toast("Subnet slettet.", "success");
    await loadPingData();
  } catch (error) {
    toast(error.message, "error");
  }
}

function startPing() {
  if (state.pingConfig && (!state.pingConfig.enabled || state.pingConfig.error)) {
    showModalError("#pingError", state.pingConfig.error || "Ping er ikke tilgængelig.");
    return;
  }
  const host = $("#pingHost").value.trim();
  if (!host) {
    showModalError("#pingError", "Skriv et hostnummer eller en fuld IP-adresse.");
    return;
  }
  resetPingOutput();
  hideModalError("#pingError");
  const subnet = selectedPingSubnet();
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  const query = new URLSearchParams({ csrf_token: csrf, host });
  if (subnet) query.set("subnet_id", String(subnet.id));
  const socket = new WebSocket(
    `${protocol}//${window.location.host}/ws/ping?${query.toString()}`
  );
  state.pingSocket = socket;
  state.pingStopping = false;
  setPingStatus("Forbinder...", "busy");
  updatePingControls(true);

  socket.onopen = () => {
    if (state.pingSocket === socket) setPingStatus("Pinger", "ready");
  };
  socket.onmessage = (event) => {
    if (state.pingSocket !== socket) return;
    let message;
    try {
      message = JSON.parse(event.data);
    } catch {
      return;
    }
    if (!message || typeof message.type !== "string") return;
    if (message.type === "started") {
      $("#pingTarget").textContent = message.target || "—";
      appendPingLine(`Pinger ${message.target} ...`);
    } else if (message.type === "output") {
      appendPingLine(String(message.line || ""));
    } else if (message.type === "stats") {
      $("#pingReceived").textContent = String(message.received || 0);
      $("#pingLast").textContent =
        message.last_ms == null ? "—" : `${Number(message.last_ms).toFixed(2)} ms`;
      $("#pingAvg").textContent =
        message.avg_ms == null ? "—" : `${Number(message.avg_ms).toFixed(2)} ms`;
    } else if (message.type === "error") {
      showModalError("#pingError", message.message || "Ping fejlede.");
      setPingStatus("Fejl", "error");
    } else if (message.type === "stopped") {
      state.pingStopping = message.reason === "user";
      setPingStatus(message.reason === "user" ? "Stoppet" : "Afsluttet");
      appendPingLine(
        message.reason === "user" ? "[ping stoppet]" : "[ping afsluttet]"
      );
      updatePingControls(false);
    }
  };
  socket.onerror = () => {
    if (state.pingSocket !== socket || state.pingStopping) return;
    showModalError("#pingError", "WebSocket-forbindelsen til ping fejlede.");
    setPingStatus("Fejl", "error");
    updatePingControls(false);
  };
  socket.onclose = () => {
    if (state.pingSocket === socket) state.pingSocket = null;
    updatePingControls(false);
    if (state.pingStopping) {
      setPingStatus("Stoppet");
    } else if (!$("#pingStatus").textContent.includes("Stoppet")) {
      setPingStatus("Lukket");
    }
    state.pingStopping = false;
  };
}

function stopPing() {
  const socket = state.pingSocket;
  if (!socket) return;
  state.pingStopping = true;
  setPingStatus("Stopper...", "busy");
  if (socket.readyState === WebSocket.OPEN) {
    try {
      socket.send(JSON.stringify({ type: "stop" }));
    } catch {
      socket.close();
    }
  } else {
    socket.close();
  }
  setTimeout(() => {
    if ([WebSocket.OPEN, WebSocket.CONNECTING].includes(socket.readyState)) {
      socket.close();
    }
  }, 1000);
}

function openRenameModal(node) {
  state.renameNode = node;
  $("#renamePath").textContent = absoluteDisplay(node.path);
  $("#renameName").value = node.name;
  hideModalError("#renameError");
  openModal("#renameModal");
  setTimeout(() => {
    $("#renameName").focus();
    $("#renameName").select();
  }, 0);
}

async function saveRename() {
  if (!state.renameNode) return;
  const newName = $("#renameName").value.trim();
  if (!newName) {
    showModalError("#renameError", "Skriv et nyt navn.");
    return;
  }
  try {
    const data = await api("/api/fs/rename", {
      method: "POST",
      body: { path: state.renameNode.path, new_name: newName },
    });
    closeModal("#renameModal");
    await applyPathChange(data.old_path, data.path);
    toast(`Omdøbt til ${data.path}.`, "success");
  } catch (error) {
    showModalError("#renameError", error.message);
  }
}

function buildMoveOptions(excludePath) {
  const options = [{ value: "", label: "/ (ansible-roden)" }];
  const walk = (nodes, depth) => {
    for (const node of nodes) {
      if (node.type !== "dir") continue;
      if (
        excludePath &&
        (node.path === excludePath || node.path.startsWith(`${excludePath}/`))
      ) {
        continue;
      }
      options.push({
        value: node.path,
        label: `${"  ".repeat(depth)}${node.name}`,
      });
      walk(node.children || [], depth + 1);
    }
  };
  walk(state.tree, 0);
  return options;
}

function openMoveModal(node) {
  state.moveNode = node;
  $("#movePath").textContent = absoluteDisplay(node.path);
  const select = $("#moveTarget");
  select.innerHTML = "";
  for (const option of buildMoveOptions(node.type === "dir" ? node.path : null)) {
    const element = document.createElement("option");
    element.value = option.value;
    element.textContent = option.label;
    select.appendChild(element);
  }
  select.value = parentPath(node.path);
  hideModalError("#moveError");
  openModal("#moveModal");
}

async function saveMove() {
  if (!state.moveNode) return;
  try {
    const data = await api("/api/fs/move", {
      method: "POST",
      body: { path: state.moveNode.path, parent: $("#moveTarget").value },
    });
    closeModal("#moveModal");
    await applyPathChange(data.old_path, data.path);
    toast(`Flyttet til ${data.path}.`, "success");
  } catch (error) {
    showModalError("#moveError", error.message);
  }
}

function countNodeContents(node) {
  let files = 0;
  let folders = 0;
  const walk = (item) => {
    if (item.type === "dir") {
      folders += 1;
      for (const child of item.children || []) walk(child);
    } else {
      files += 1;
    }
  };
  for (const child of node.children || []) walk(child);
  return { files, folders };
}

function openDeleteModal(node) {
  state.deleteNode = node;
  $("#deletePath").textContent = absoluteDisplay(node.path);
  $("#deleteConfirmName").value = "";
  hideModalError("#deleteError");
  if (node.type === "dir") {
    const { files, folders } = countNodeContents(node);
    $("#deleteWarning").textContent = `Mappen og alt indhold slettes permanent (${files} filer, ${folders} undermapper). Skriv mappenavnet for at bekræfte.`;
    $("#deleteConfirmRow").classList.remove("hidden");
  } else {
    $("#deleteWarning").textContent =
      "Filen slettes permanent. Historik og gamle kørsler bevares.";
    $("#deleteConfirmRow").classList.add("hidden");
  }
  openModal("#deleteModal");
  setTimeout(() => {
    if (node.type === "dir") $("#deleteConfirmName").focus();
  }, 0);
}

async function confirmDelete() {
  if (!state.deleteNode) return;
  const node = state.deleteNode;
  const confirmName = $("#deleteConfirmName").value;
  if (node.type === "dir" && confirmName !== node.name) {
    showModalError("#deleteError", "Mappenavnet stemmer ikke.");
    return;
  }
  try {
    await api("/api/fs/delete", {
      method: "POST",
      body: {
        path: node.path,
        recursive: node.type === "dir",
        confirm_name: confirmName,
      },
    });
    closeModal("#deleteModal");
    await applyDeleteChange(node.path);
    toast(`${node.path} er slettet.`, "success");
  } catch (error) {
    showModalError("#deleteError", error.message);
  }
}

function openDeleteSelected() {
  if (!state.selectedPath) return;
  const node = findNode(state.tree, state.selectedPath);
  if (node) openDeleteModal(node);
}

async function applyPathChange(oldPath, newPath) {
  state.expanded = new Set(
    [...state.expanded].map((path) => remapPath(path, oldPath, newPath))
  );
  saveExpanded();
  if (state.selectedPath) {
    state.selectedPath = remapPath(state.selectedPath, oldPath, newPath);
    localStorage.setItem("ansible.selected", state.selectedPath);
  }
  if (state.selectedFolderPath) {
    state.selectedFolderPath = remapPath(
      state.selectedFolderPath,
      oldPath,
      newPath
    );
    localStorage.setItem("ansible.folder", state.selectedFolderPath);
  }
  await loadTree({ refreshDetail: false });
  if (state.selectedPath && pathExists(state.tree, state.selectedPath)) {
    await selectPlaybook(state.selectedPath, { preserveTerminal: true });
  } else if (!state.selectedPath) {
    showEmptyState();
  }
}

async function applyDeleteChange(deletedPath) {
  const deletedPrefix = `${deletedPath}/`;
  if (
    state.selectedPath &&
    (state.selectedPath === deletedPath ||
      state.selectedPath.startsWith(deletedPrefix))
  ) {
    clearSelection();
  }
  if (
    state.selectedFolderPath &&
    (state.selectedFolderPath === deletedPath ||
      state.selectedFolderPath.startsWith(deletedPrefix))
  ) {
    state.selectedFolderPath = "";
    localStorage.removeItem("ansible.folder");
  }
  state.expanded = new Set(
    [...state.expanded].filter(
      (path) => path !== deletedPath && !path.startsWith(deletedPrefix)
    )
  );
  saveExpanded();
  await loadTree({ refreshDetail: false });
  if (state.selectedPath && pathExists(state.tree, state.selectedPath)) {
    await selectPlaybook(state.selectedPath, { preserveTerminal: true });
  } else {
    showEmptyState();
  }
}

function setSidebar(open) {
  $("#sidebar").classList.toggle("-translate-x-full", !open);
  $("#sidebarOverlay").classList.toggle("hidden", !open);
}

function toast(message, type = "info") {
  const container = $("#toasts");
  const element = document.createElement("div");
  element.className = `toast${type === "success" ? " toast-success" : ""}${type === "error" ? " toast-error" : ""}`;
  element.textContent = message;
  container.appendChild(element);
  setTimeout(() => element.remove(), 4500);
}

function setVaultNotice(message) {
  const notice = $("#vaultNotice");
  if (!message) {
    notice.textContent = "";
    notice.classList.add("hidden");
    return;
  }
  notice.textContent = message;
  notice.classList.remove("hidden");
}

function setVaultFileBadge(element, exists, label, encrypted = null) {
  if (!exists) {
    element.className =
      "badge border-zinc-500/20 bg-zinc-500/10 text-zinc-400";
    element.textContent = `${label} mangler`;
    return;
  }
  if (encrypted === false) {
    element.className =
      "badge border-amber-500/20 bg-amber-500/10 text-amber-300";
    element.textContent = `${label} ukrypteret`;
    return;
  }
  element.className =
    "badge border-emerald-500/20 bg-emerald-500/10 text-emerald-300";
  element.textContent = label;
}

function updateVaultSavedKeyUi() {
  const path = state.vault?.vault_password_file || "/root/.vault_pass";
  const available = state.vaultSavedPasswordAvailable;
  $("#vaultSavedKeyStatus").textContent = `${path} · ${available ? "klar" : "mangler"}`;
  $("#vaultNewGroupSavedLabel").textContent = `Brug gemt nøglefil (${path})`;
  const badge = $("#vaultSavedKeyBadge");
  badge.className = available
    ? "badge border-emerald-500/20 bg-emerald-500/10 text-emerald-300"
    : "badge border-amber-500/20 bg-amber-500/10 text-amber-300";
  badge.textContent = available ? "Klar" : "Mangler";

  for (const selector of ["#vaultUseSavedBtn", "#vaultNewGroupUseSaved"]) {
    const button = $(selector);
    if (!button) continue;
    button.disabled = !available;
    button.classList.toggle("opacity-50", !available);
    button.classList.toggle("cursor-not-allowed", !available);
  }
}

function updateVaultMeta(data) {
  state.vault = data;
  state.vaultRoot = data.root || state.vaultRoot;
  state.vaultSavedPasswordAvailable = Boolean(data.saved_password_available);
  $("#vaultRootPath").textContent = state.vaultRoot;
  updateVaultSavedKeyUi();

  if (!data.root_exists) {
    setVaultNotice(
      `Mappen ${state.vaultRoot} findes ikke endnu. Opret en gruppe for at oprette den.`
    );
  } else if (!data.ansible_vault) {
    setVaultNotice(
      "ansible-vault blev ikke fundet. Vault-funktionen kan ikke bruges."
    );
  } else {
    setVaultNotice("");
  }
}

function renderVaultGroups() {
  const grid = $("#vaultGroupGrid");
  grid.innerHTML = "";
  const groups = state.vaultGroups || [];
  $("#vaultEmpty").classList.toggle("hidden", groups.length > 0);
  if (!groups.length) {
    refreshIcons();
    return;
  }

  for (const group of groups) {
    const card = document.createElement("div");
    card.className =
      "group relative rounded-2xl border border-white/5 bg-[#111614] p-4 transition-colors hover:border-emerald-500/25 hover:bg-[#141b18]";
    const openButton = document.createElement("button");
    openButton.type = "button";
    openButton.dataset.group = group.name;
    openButton.className =
      "flex w-full flex-col items-start gap-3 pr-9 text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500/20";
    const varsExists = Boolean(group.vars?.exists);
    const vaultExists = Boolean(group.vault?.exists);
    const vaultEncrypted = group.vault?.encrypted;
    openButton.innerHTML = `
      <div class="flex w-full items-start justify-between gap-3">
        <div class="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-emerald-500/15 bg-emerald-500/[0.06] text-emerald-400">
          <i data-lucide="lock-keyhole" class="h-5 w-5"></i>
        </div>
        <i data-lucide="chevron-right" class="h-4 w-4 text-zinc-600"></i>
      </div>
      <div class="min-w-0 w-full">
        <p class="truncate text-sm font-semibold text-zinc-100">${escapeHtml(group.name)}</p>
        <p class="mt-0.5 truncate font-mono text-[10px] text-zinc-500">${escapeHtml(group.path)}</p>
      </div>
      <div class="flex flex-wrap gap-1.5">
        <span class="badge ${varsExists ? "border-emerald-500/20 bg-emerald-500/10 text-emerald-300" : "border-zinc-500/20 bg-zinc-500/10 text-zinc-400"}">
          <i data-lucide="${varsExists ? "file-check-2" : "file-x"}" class="h-3 w-3"></i>
          ${varsExists ? "vars.yml" : "vars.yml mangler"}
        </span>
        <span class="badge ${!vaultExists ? "border-zinc-500/20 bg-zinc-500/10 text-zinc-400" : vaultEncrypted === false ? "border-amber-500/20 bg-amber-500/10 text-amber-300" : "border-emerald-500/20 bg-emerald-500/10 text-emerald-300"}">
          <i data-lucide="${!vaultExists ? "file-x" : vaultEncrypted === false ? "lock-open" : "lock-keyhole"}" class="h-3 w-3"></i>
          ${!vaultExists ? "vault.yml mangler" : vaultEncrypted === false ? "vault.yml ukrypteret" : "vault.yml"}
        </span>
      </div>`;
    const deleteButton = document.createElement("button");
    deleteButton.type = "button";
    deleteButton.dataset.deleteGroup = group.name;
    deleteButton.title = `Slet ${group.name}`;
    deleteButton.setAttribute("aria-label", `Slet gruppen ${group.name}`);
    deleteButton.className =
      "icon-button absolute right-3 top-3 h-8 w-8 border-red-500/15 bg-red-500/[0.06] text-red-300 hover:border-red-500/30 hover:bg-red-500/10 hover:text-red-200";
    deleteButton.innerHTML = '<i data-lucide="trash-2" class="h-4 w-4"></i>';
    openButton.addEventListener("click", () => openVaultGroup(group.name));
    deleteButton.addEventListener("click", (event) => {
      event.stopPropagation();
      openVaultDeleteGroupModal(group.name);
    });
    card.append(openButton, deleteButton);
    grid.appendChild(card);
  }
  refreshIcons();
}

async function loadVaultGroups() {
  $("#vaultLoading").classList.remove("hidden");
  $("#vaultEmpty").classList.add("hidden");
  $("#vaultGroupGrid").innerHTML = "";
  try {
    const data = await api("/api/group-vars");
    state.vaultGroups = data.groups || [];
    updateVaultMeta(data);
    renderVaultGroups();
  } catch (error) {
    state.vaultGroups = [];
    renderVaultGroups();
    setVaultNotice(error.message);
    toast(error.message, "error");
  } finally {
    $("#vaultLoading").classList.add("hidden");
    refreshIcons();
  }
}

async function showVaultView() {
  state.view = "vault";
  document.body.classList.add("vault-mode");
  $("#playbookSummarySection").classList.add("hidden");
  $("#runSection").classList.add("hidden");
  $("#vaultView").classList.remove("hidden");
  const button = $("#vaultBtn");
  button.classList.add(
    "border-emerald-500/20",
    "bg-emerald-500/10",
    "text-emerald-300"
  );
  button.setAttribute("aria-pressed", "true");
  setSidebar(false);
  await loadVaultGroups();
}

function showPlaybooksView() {
  state.view = "playbooks";
  document.body.classList.remove("vault-mode");
  $("#vaultView").classList.add("hidden");
  $("#playbookSummarySection").classList.remove("hidden");
  $("#runSection").classList.remove("hidden");
  const button = $("#vaultBtn");
  button.classList.remove(
    "border-emerald-500/20",
    "bg-emerald-500/10",
    "text-emerald-300"
  );
  button.setAttribute("aria-pressed", "false");

  if (state.selectedPath && pathExists(state.tree, state.selectedPath)) {
    $("#emptyState").classList.add("hidden");
    $("#playbookPanel").classList.remove("hidden");
  } else {
    showEmptyState();
  }
}

function switchVaultTab(tab) {
  state.vaultGroupTab = tab;
  $("#vaultVarsPane").classList.toggle("hidden", tab !== "vars");
  $("#vaultVaultPane").classList.toggle("hidden", tab !== "vault");
  $("#vaultVarsTab").classList.toggle("tab-active", tab === "vars");
  $("#vaultVaultTab").classList.toggle("tab-active", tab === "vault");
}

function resetVaultAuthUi() {
  state.vaultAuth = null;
  $("#vaultPassword").value = "";
  $("#vaultAuthFields").classList.remove("hidden");
  $("#vaultAuthUnlocked").classList.add("hidden");
  $("#vaultAuthUnlocked").classList.remove("flex");
  const badge = $("#vaultAuthBadge");
  badge.className =
    "badge border-amber-500/20 bg-amber-500/10 text-amber-300";
  badge.textContent = state.vaultVaultExists ? "Låst" : "Mangler";
  $("#vaultAuthTitle").textContent = state.vaultVaultExists
    ? "Lås vault.yml op"
    : "Opret vault.yml";
  $("#vaultAuthDescription").textContent = state.vaultVaultExists
    ? "Brug den samme adgangskode til unlock og gem. Den genbruges automatisk i denne session."
    : "Vælg en adgangskode eller brug den gemte nøglefil. Gem og krypter opretter vault.yml.";
  $("#vaultUnlockBtn").classList.toggle("hidden", !state.vaultVaultExists);
  hideModalError("#vaultAuthError");
  hideModalError("#vaultVaultError");

  if (state.vaultVaultExists) {
    $("#vaultEditorWrap").classList.add("hidden");
    $("#vaultVaultContent").value = "";
  } else {
    $("#vaultEditorWrap").classList.remove("hidden");
    $("#vaultVaultContent").value = "---\n";
    $("#vaultVaultStatus").textContent =
      "vault.yml findes ikke endnu. Gem for at oprette den.";
    const vaultBadge = $("#vaultVaultBadge");
    vaultBadge.className =
      "badge border-amber-500/20 bg-amber-500/10 text-amber-300";
    vaultBadge.textContent = "Mangler";
  }
}

function setVaultUnlocked(auth, source) {
  state.vaultAuth = auth;
  $("#vaultAuthFields").classList.add("hidden");
  $("#vaultAuthUnlocked").classList.remove("hidden");
  $("#vaultAuthUnlocked").classList.add("flex");
  const badge = $("#vaultAuthBadge");
  badge.className =
    "badge border-emerald-500/20 bg-emerald-500/10 text-emerald-300";
  badge.textContent = "Låst op";
  $("#vaultAuthSource").textContent =
    source === "saved"
      ? "Låst op med gemt nøglefil. Samme nøgle genbruges ved Gem og krypter."
      : "Låst op med indtastet adgangskode. Samme adgangskode genbruges ved Gem og krypter.";
  $("#vaultPassword").value = "";
  $("#vaultEditorWrap").classList.remove("hidden");
  hideModalError("#vaultAuthError");
}

function forgetVaultAuth() {
  state.vaultAuth = null;
  $("#vaultAuthFields").classList.remove("hidden");
  $("#vaultAuthUnlocked").classList.add("hidden");
  $("#vaultAuthUnlocked").classList.remove("flex");
  const badge = $("#vaultAuthBadge");
  badge.className =
    "badge border-amber-500/20 bg-amber-500/10 text-amber-300";
  badge.textContent = "Låst";
  $("#vaultPassword").value = "";
  $("#vaultVaultContent").value = "";
  $("#vaultEditorWrap").classList.add("hidden");
  hideModalError("#vaultAuthError");
}

async function openVaultGroup(name) {
  const group = state.vaultGroups.find((item) => item.name === name);
  if (!group) {
    toast("Gruppen blev ikke fundet. Genindlæser listen.", "error");
    await loadVaultGroups();
    return;
  }

  state.vaultGroup = group;
  state.vaultGroupTab = "vars";
  state.vaultAuth = null;
  state.vaultVarsMtime = group.vars?.mtime_ns || null;
  state.vaultVarsExists = Boolean(group.vars?.exists);
  state.vaultVaultMtime = group.vault?.mtime_ns || null;
  state.vaultVaultExists = Boolean(group.vault?.exists);
  state.vaultVaultEncrypted = Boolean(group.vault?.encrypted);
  $("#vaultGroupTitle").textContent = group.name;
  $("#vaultGroupPath").textContent = group.path;
  $("#vaultVarsContent").value = "";
  $("#vaultVaultContent").value = "";
  hideModalError("#vaultVarsError");
  hideModalError("#vaultVaultError");
  switchVaultTab("vars");
  resetVaultAuthUi();
  openModal("#vaultGroupModal");
  await loadVaultVars();
  refreshIcons();
}

function closeVaultGroupModal() {
  state.vaultAuth = null;
  state.vaultGroup = null;
  $("#vaultPassword").value = "";
  $("#vaultVarsContent").value = "";
  $("#vaultVaultContent").value = "";
  closeModal("#vaultGroupModal");
}

async function loadVaultVars() {
  if (!state.vaultGroup) return;
  hideModalError("#vaultVarsError");
  $("#vaultVarsStatus").textContent = "Indlæser...";
  try {
    const data = await api(
      `/api/group-vars/${encodeURIComponent(state.vaultGroup.name)}/vars`
    );
    state.vaultVarsMtime = data.mtime_ns;
    state.vaultVarsExists = Boolean(data.exists);
    $("#vaultVarsContent").value = data.content || "";
    $("#vaultVarsStatus").textContent = data.exists
      ? `Opdateret ${formatMtimeNs(data.mtime_ns)}`
      : "Filen findes ikke endnu. Gem for at oprette den.";
    setVaultFileBadge(
      $("#vaultVarsBadge"),
      Boolean(data.exists),
      "vars.yml"
    );
  } catch (error) {
    showModalError("#vaultVarsError", error.message);
    $("#vaultVarsStatus").textContent = "Kunne ikke indlæse filen.";
  }
}

async function saveVaultVars() {
  if (!state.vaultGroup) return;
  hideModalError("#vaultVarsError");
  const button = $("#vaultVarsSave");
  button.disabled = true;
  try {
    const data = await api(
      `/api/group-vars/${encodeURIComponent(state.vaultGroup.name)}/vars`,
      {
        method: "PUT",
        body: {
          content: $("#vaultVarsContent").value,
          expected_mtime_ns: state.vaultVarsMtime,
        },
      }
    );
    state.vaultVarsMtime = data.mtime_ns;
    state.vaultVarsExists = true;
    $("#vaultVarsStatus").textContent = `Gemt ${formatMtimeNs(data.mtime_ns)}`;
    setVaultFileBadge($("#vaultVarsBadge"), true, "vars.yml");
    toast("vars.yml gemt.", "success");
    await loadVaultGroups();
  } catch (error) {
    showModalError("#vaultVarsError", error.message);
  } finally {
    button.disabled = false;
  }
}

async function requestVaultUnlock(auth) {
  if (!state.vaultGroup) return;
  hideModalError("#vaultAuthError");
  hideModalError("#vaultVaultError");
  const button = $("#vaultUnlockBtn");
  button.disabled = true;
  try {
    const data = await api(
      `/api/group-vars/${encodeURIComponent(state.vaultGroup.name)}/vault/unlock`,
      { method: "POST", body: auth }
    );
    state.vaultVaultMtime = data.mtime_ns;
    state.vaultVaultExists = true;
    state.vaultVaultEncrypted = true;
    $("#vaultVaultContent").value = data.content || "";
    $("#vaultVaultStatus").textContent = `Dekrypteret ${formatMtimeNs(data.mtime_ns)} · plaintext vises kun her`;
    const badge = $("#vaultVaultBadge");
    badge.className =
      "badge border-emerald-500/20 bg-emerald-500/10 text-emerald-300";
    badge.textContent = "Krypteret";
    setVaultUnlocked(
      auth,
      data.password_source || (auth.use_saved_password ? "saved" : "manual")
    );
    toast("vault.yml låst op.", "success");
  } catch (error) {
    showModalError("#vaultAuthError", error.message);
    if (error.data?.code === "invalid_vault_password") {
      const badge = $("#vaultAuthBadge");
      badge.className =
        "badge border-red-500/20 bg-red-500/10 text-red-300";
      badge.textContent = "Afvist";
    }
  } finally {
    button.disabled = false;
  }
}

async function unlockVault(useSaved = false) {
  if (!state.vaultGroup) return;
  if (useSaved) {
    if (!state.vaultSavedPasswordAvailable) {
      showModalError("#vaultAuthError", "Den gemte nøglefil findes ikke.");
      return;
    }
    await requestVaultUnlock({ use_saved_password: true });
    return;
  }
  const password = $("#vaultPassword").value;
  if (!password) {
    showModalError("#vaultAuthError", "Indtast en vault-adgangskode.");
    return;
  }
  await requestVaultUnlock({ password });
}

function useSavedVaultAuth() {
  if (!state.vaultSavedPasswordAvailable) {
    showModalError("#vaultAuthError", "Den gemte nøglefil findes ikke.");
    return;
  }
  if (state.vaultVaultExists) {
    unlockVault(true);
    return;
  }
  state.vaultAuth = { use_saved_password: true };
  $("#vaultAuthFields").classList.add("hidden");
  $("#vaultAuthUnlocked").classList.remove("hidden");
  $("#vaultAuthUnlocked").classList.add("flex");
  const badge = $("#vaultAuthBadge");
  badge.className =
    "badge border-emerald-500/20 bg-emerald-500/10 text-emerald-300";
  badge.textContent = "Valgt";
  $("#vaultAuthSource").textContent =
    "Gemt nøglefil valgt. Gem og krypter opretter vault.yml.";
  $("#vaultEditorWrap").classList.remove("hidden");
  hideModalError("#vaultAuthError");
}

async function reloadVaultContent() {
  if (!state.vaultVaultExists) {
    await loadVaultVars();
    return;
  }
  if (!state.vaultAuth) {
    showModalError("#vaultVaultError", "Lås vault.yml op først.");
    return;
  }
  await requestVaultUnlock(state.vaultAuth);
}

async function saveVaultContent() {
  if (!state.vaultGroup) return;
  hideModalError("#vaultVaultError");
  let auth = state.vaultAuth;
  if (!auth) {
    const password = $("#vaultPassword").value;
    if (password) auth = { password };
  }
  if (!auth) {
    showModalError(
      "#vaultVaultError",
      state.vaultVaultExists
        ? "Lås vault.yml op først."
        : "Indtast en adgangskode eller brug den gemte nøglefil."
    );
    return;
  }

  const button = $("#vaultVaultSave");
  button.disabled = true;
  try {
    const data = await api(
      `/api/group-vars/${encodeURIComponent(state.vaultGroup.name)}/vault`,
      {
        method: "PUT",
        body: {
          content: $("#vaultVaultContent").value,
          expected_mtime_ns: state.vaultVaultMtime,
          ...auth,
        },
      }
    );
    state.vaultVaultMtime = data.mtime_ns;
    state.vaultVaultExists = true;
    state.vaultVaultEncrypted = true;
    setVaultUnlocked(
      auth,
      data.password_source || (auth.use_saved_password ? "saved" : "manual")
    );
    $("#vaultVaultStatus").textContent = `Gemt og krypteret ${formatMtimeNs(data.mtime_ns)}`;
    const badge = $("#vaultVaultBadge");
    badge.className =
      "badge border-emerald-500/20 bg-emerald-500/10 text-emerald-300";
    badge.textContent = "Krypteret";
    toast("vault.yml gemt og krypteret.", "success");
    await loadVaultGroups();
  } catch (error) {
    showModalError("#vaultVaultError", error.message);
  } finally {
    button.disabled = false;
  }
}

function openVaultNewGroupModal() {
  state.vaultNewGroupUseSaved = false;
  $("#vaultNewGroupName").value = "";
  $("#vaultNewGroupPassword").value = "";
  $("#vaultNewGroupPassword").disabled = false;
  $("#vaultNewGroupAuthHint").classList.add("hidden");
  const savedButton = $("#vaultNewGroupUseSaved");
  savedButton.classList.remove(
    "border-emerald-500/20",
    "bg-emerald-500/10",
    "text-emerald-300"
  );
  hideModalError("#vaultNewGroupError");
  updateVaultSavedKeyUi();
  openModal("#vaultNewGroupModal");
  setTimeout(() => $("#vaultNewGroupName").focus(), 50);
}

function closeVaultNewGroupModal() {
  state.vaultNewGroupUseSaved = false;
  $("#vaultNewGroupPassword").value = "";
  closeModal("#vaultNewGroupModal");
}

function toggleVaultNewGroupSaved() {
  if (!state.vaultSavedPasswordAvailable) return;
  state.vaultNewGroupUseSaved = !state.vaultNewGroupUseSaved;
  $("#vaultNewGroupAuthHint").classList.toggle(
    "hidden",
    !state.vaultNewGroupUseSaved
  );
  const button = $("#vaultNewGroupUseSaved");
  button.classList.toggle(
    "border-emerald-500/20",
    state.vaultNewGroupUseSaved
  );
  button.classList.toggle(
    "bg-emerald-500/10",
    state.vaultNewGroupUseSaved
  );
  button.classList.toggle("text-emerald-300", state.vaultNewGroupUseSaved);
  $("#vaultNewGroupPassword").disabled = state.vaultNewGroupUseSaved;
  if (state.vaultNewGroupUseSaved) $("#vaultNewGroupPassword").value = "";
}

async function createVaultGroup() {
  const name = $("#vaultNewGroupName").value.trim();
  const password = $("#vaultNewGroupPassword").value;
  hideModalError("#vaultNewGroupError");
  if (!name) {
    showModalError("#vaultNewGroupError", "Indtast et gruppenavn.");
    return;
  }
  const payload = { name };
  if (state.vaultNewGroupUseSaved) {
    payload.use_saved_password = true;
  } else {
    if (!password) {
      showModalError(
        "#vaultNewGroupError",
        "Indtast en adgangskode eller vælg den gemte nøglefil."
      );
      return;
    }
    payload.password = password;
  }

  const button = $("#vaultNewGroupCreate");
  button.disabled = true;
  try {
    const data = await api("/api/group-vars", {
      method: "POST",
      body: payload,
    });
    closeVaultNewGroupModal();
    await loadVaultGroups();
    toast(`Gruppen ${data.group} blev oprettet.`, "success");
    await openVaultGroup(data.group);
  } catch (error) {
    showModalError("#vaultNewGroupError", error.message);
  } finally {
    button.disabled = false;
  }
}

function openVaultDeleteGroupModal(name) {
  const group = state.vaultGroups.find((item) => item.name === name);
  if (!group) {
    toast("Gruppen blev ikke fundet. Genindlæser listen.", "error");
    loadVaultGroups();
    return;
  }
  state.vaultDeleteGroup = group;
  $("#vaultDeleteGroupName").textContent = group.name;
  $("#vaultDeleteGroupPath").textContent = group.path;
  $("#vaultDeleteGroupConfirm").value = "";
  $("#vaultDeleteGroupConfirmBtn").disabled = true;
  hideModalError("#vaultDeleteGroupError");
  openModal("#vaultDeleteGroupModal");
  setTimeout(() => $("#vaultDeleteGroupConfirm").focus(), 50);
}

function closeVaultDeleteGroupModal() {
  state.vaultDeleteGroup = null;
  $("#vaultDeleteGroupConfirm").value = "";
  $("#vaultDeleteGroupConfirmBtn").disabled = true;
  hideModalError("#vaultDeleteGroupError");
  closeModal("#vaultDeleteGroupModal");
}

function updateVaultDeleteGroupConfirm() {
  if (!state.vaultDeleteGroup) return;
  $("#vaultDeleteGroupConfirmBtn").disabled =
    $("#vaultDeleteGroupConfirm").value !== state.vaultDeleteGroup.name;
}

async function deleteVaultGroup() {
  if (!state.vaultDeleteGroup) return;
  const name = state.vaultDeleteGroup.name;
  if ($("#vaultDeleteGroupConfirm").value !== name) return;
  const button = $("#vaultDeleteGroupConfirmBtn");
  button.disabled = true;
  hideModalError("#vaultDeleteGroupError");
  try {
    await api(`/api/group-vars/${encodeURIComponent(name)}`, {
      method: "DELETE",
      body: { confirm_name: name },
    });
    closeVaultDeleteGroupModal();
    if (state.vaultGroup?.name === name) closeVaultGroupModal();
    await loadVaultGroups();
    toast(`Gruppen ${name} blev slettet.`, "success");
  } catch (error) {
    showModalError("#vaultDeleteGroupError", error.message);
  } finally {
    button.disabled = false;
  }
}

async function refreshAll() {
  if (state.view === "vault") {
    await loadVaultGroups();
    await refreshHealth();
    return;
  }
  try {
    await loadTree({ refreshDetail: false });
    if (
      state.selectedPath &&
      pathExists(state.tree, state.selectedPath)
    ) {
      await selectPlaybook(state.selectedPath, { preserveTerminal: true });
    } else if (!state.selectedPath) {
      showEmptyState();
    }
    if (state.activeTab === "history") {
      await loadHistory();
    }
    await refreshHealth();
  } catch (error) {
    toast(error.message, "error");
  }
}

function bindEvents() {
  $("#sidebarToggle").addEventListener("click", () => setSidebar(true));
  $("#sidebarOverlay").addEventListener("click", () => setSidebar(false));
  $("#headerRefresh").addEventListener("click", refreshAll);
  $("#treeRefresh").addEventListener("click", refreshAll);
  $("#inventoryBtn").addEventListener("click", openInventoryEditor);
  $("#sshKeyBtn").addEventListener("click", openSshKeyModal);
  $("#shellBtn").addEventListener("click", openShellModal);
  $("#brandHomeBtn").addEventListener("click", showPlaybooksView);
  $("#vaultBtn").addEventListener("click", showVaultView);
  $("#vaultBackBtn").addEventListener("click", showPlaybooksView);
  $("#vaultNewGroupBtn").addEventListener("click", openVaultNewGroupModal);

  $("#runBtn").addEventListener("click", runSelectedPlaybook);
  $("#stopBtn").addEventListener("click", stopCurrentRun);
  $("#terminalStop").addEventListener("click", stopCurrentRun);
  $("#copyOutputBtn").addEventListener("click", copyTerminalOutput);
  $("#yamlBtn").addEventListener("click", openEditorForSelected);
  $("#deletePlaybookBtn").addEventListener("click", openDeleteSelected);

  $("#newFolderBtn").addEventListener("click", () => openFolderModal(""));
  $("#newPlaybookBtn").addEventListener("click", () => openEditorCreate(""));

  $("#tabTerminal").addEventListener("click", () => switchTab("terminal"));
  $("#tabHistory").addEventListener("click", () => switchTab("history"));

  $("#scheduleInterval").addEventListener("change", () => {
    state.scheduleDirty = true;
    updateScheduleFields();
  });
  $("#scheduleTime").addEventListener("input", () => {
    state.scheduleDirty = true;
  });
  $("#scheduleDay").addEventListener("change", () => {
    state.scheduleDirty = true;
  });
  $("#saveScheduleBtn").addEventListener("click", saveSchedule);
  $("#disableScheduleBtn").addEventListener("click", disableSchedule);

  $("#folderCreate").addEventListener("click", createFolder);
  $("#folderCancel").addEventListener("click", () => closeModal("#folderModal"));
  $("#folderClose").addEventListener("click", () => closeModal("#folderModal"));
  $("#folderName").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      createFolder();
    }
  });

  $("#editorSave").addEventListener("click", saveEditor);
  $("#editorCancel").addEventListener("click", () => closeEditor());
  $("#editorClose").addEventListener("click", () => closeEditor());
  $("#editorName").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      saveEditor();
    }
  });
  $("#editorContent").addEventListener("input", () => {
    state.editorDirty = true;
  });
  $("#editorContent").addEventListener("keydown", (event) => {
    if (event.key === "Tab") {
      event.preventDefault();
      const element = event.target;
      const start = element.selectionStart;
      const end = element.selectionEnd;
      element.setRangeText("  ", start, end, "end");
      state.editorDirty = true;
    }
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
      event.preventDefault();
      saveEditor();
    }
  });

  $("#sshKeySend").addEventListener("click", () => submitSshKey(false));
  $("#sshKeyTrustBtn").addEventListener("click", () => submitSshKey(true));
  $("#sshKeyCancel").addEventListener("click", closeSshKeyModal);
  $("#sshKeyClose").addEventListener("click", closeSshKeyModal);
  $("#sshKeyPassword").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      submitSshKey(false);
    }
  });

  $("#shellDisconnect").addEventListener("click", disconnectShell);
  $("#shellClose").addEventListener("click", closeShellModal);

  $("#pingBtn").addEventListener("click", openPingModal);
  $("#pingClose").addEventListener("click", closePingModal);
  $("#pingStartBtn").addEventListener("click", startPing);
  $("#pingStopBtn").addEventListener("click", stopPing);
  $("#pingHost").addEventListener("input", updatePingTargetPreview);
  $("#pingHost").addEventListener("keydown", (event) => {
    if (event.key === "Enter") startPing();
  });
  $("#pingSubnet").addEventListener("change", updatePingTargetPreview);
  $("#pingAddSubnetBtn").addEventListener("click", () => showPingSubnetForm(true));
  $("#pingSubnetCancel").addEventListener("click", () => showPingSubnetForm(false));
  $("#pingSubnetSave").addEventListener("click", savePingSubnet);
  $("#pingSubnetValue").addEventListener("keydown", (event) => {
    if (event.key === "Enter") savePingSubnet();
  });
  $("#pingDeleteSubnetBtn").addEventListener("click", deletePingSubnet);

  $("#vaultGroupClose").addEventListener("click", closeVaultGroupModal);
  $("#vaultVarsTab").addEventListener("click", () => switchVaultTab("vars"));
  $("#vaultVaultTab").addEventListener("click", () => switchVaultTab("vault"));
  $("#vaultVarsReload").addEventListener("click", loadVaultVars);
  $("#vaultVarsSave").addEventListener("click", saveVaultVars);
  $("#vaultVaultReload").addEventListener("click", reloadVaultContent);
  $("#vaultVaultSave").addEventListener("click", saveVaultContent);
  $("#vaultUseSavedBtn").addEventListener("click", useSavedVaultAuth);
  $("#vaultUnlockBtn").addEventListener("click", () => unlockVault(false));
  $("#vaultForgetAuthBtn").addEventListener("click", forgetVaultAuth);
  $("#vaultPassword").addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    if (state.vaultVaultExists) {
      unlockVault(false);
    } else {
      saveVaultContent();
    }
  });

  $("#vaultNewGroupClose").addEventListener("click", closeVaultNewGroupModal);
  $("#vaultNewGroupCancel").addEventListener("click", closeVaultNewGroupModal);
  $("#vaultNewGroupUseSaved").addEventListener(
    "click",
    toggleVaultNewGroupSaved
  );
  $("#vaultNewGroupCreate").addEventListener("click", createVaultGroup);
  $("#vaultNewGroupName").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      $("#vaultNewGroupPassword").focus();
    }
  });
  $("#vaultNewGroupPassword").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      createVaultGroup();
    }
  });

  $("#vaultDeleteGroupClose").addEventListener(
    "click",
    closeVaultDeleteGroupModal
  );
  $("#vaultDeleteGroupCancel").addEventListener(
    "click",
    closeVaultDeleteGroupModal
  );
  $("#vaultDeleteGroupConfirmBtn").addEventListener("click", deleteVaultGroup);
  $("#vaultDeleteGroupConfirm").addEventListener(
    "input",
    updateVaultDeleteGroupConfirm
  );
  $("#vaultDeleteGroupConfirm").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      deleteVaultGroup();
    }
  });

  $("#renameSave").addEventListener("click", saveRename);
  $("#renameCancel").addEventListener("click", () => closeModal("#renameModal"));
  $("#renameClose").addEventListener("click", () => closeModal("#renameModal"));
  $("#renameName").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      saveRename();
    }
  });

  $("#moveSave").addEventListener("click", saveMove);
  $("#moveCancel").addEventListener("click", () => closeModal("#moveModal"));
  $("#moveClose").addEventListener("click", () => closeModal("#moveModal"));

  $("#deleteConfirm").addEventListener("click", confirmDelete);
  $("#deleteCancel").addEventListener("click", () => closeModal("#deleteModal"));
  $("#deleteClose").addEventListener("click", () => closeModal("#deleteModal"));
  $("#deleteConfirmName").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      confirmDelete();
    }
  });

  for (const selector of [
    "#folderModal",
    "#editorModal",
    "#renameModal",
    "#moveModal",
    "#deleteModal",
  ]) {
    $(selector).addEventListener("click", (event) => {
      if (event.target !== $(selector)) return;
      if (selector === "#editorModal") {
        closeEditor();
      } else {
        closeModal(selector);
      }
    });
  }

  $("#sshKeyModal").addEventListener("click", (event) => {
    if (event.target === $("#sshKeyModal")) closeSshKeyModal();
  });
  $("#shellModal").addEventListener("click", (event) => {
    if (event.target === $("#shellModal")) closeShellModal();
  });
  $("#pingModal").addEventListener("click", (event) => {
    if (event.target === $("#pingModal")) closePingModal();
  });
  $("#vaultGroupModal").addEventListener("click", (event) => {
    if (event.target === $("#vaultGroupModal")) closeVaultGroupModal();
  });
  $("#vaultNewGroupModal").addEventListener("click", (event) => {
    if (event.target === $("#vaultNewGroupModal")) closeVaultNewGroupModal();
  });
  $("#vaultDeleteGroupModal").addEventListener("click", (event) => {
    if (event.target === $("#vaultDeleteGroupModal")) {
      closeVaultDeleteGroupModal();
    }
  });

  document.addEventListener("click", (event) => {
    if (!event.target.closest("#treeContextMenu")) hideTreeContextMenu();
  });
  window.addEventListener("scroll", hideTreeContextMenu, true);
  window.addEventListener("resize", hideTreeContextMenu);

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    hideTreeContextMenu();
    if (!$("#vaultGroupModal").classList.contains("hidden")) {
      closeVaultGroupModal();
      return;
    }
    if (!$("#vaultNewGroupModal").classList.contains("hidden")) {
      closeVaultNewGroupModal();
      return;
    }
    if (!$("#vaultDeleteGroupModal").classList.contains("hidden")) {
      closeVaultDeleteGroupModal();
      return;
    }
    if (!$("#pingModal").classList.contains("hidden")) {
      closePingModal();
      return;
    }
    if (!$("#shellModal").classList.contains("hidden")) {
      closeShellModal();
      return;
    }
    if (!$("#sshKeyModal").classList.contains("hidden")) {
      closeSshKeyModal();
      return;
    }
    if (!$("#editorModal").classList.contains("hidden")) {
      closeEditor();
      return;
    }
    for (const selector of [
      "#folderModal",
      "#renameModal",
      "#moveModal",
      "#deleteModal",
    ]) {
      closeModal(selector);
    }
    setSidebar(false);
  });

  window.addEventListener("resize", () => {
    if (
      state.shellFit &&
      !$("#shellModal").classList.contains("hidden")
    ) {
      state.shellFit.fit();
    }
  });

  window.addEventListener("beforeunload", (event) => {
    state.vaultAuth = null;
    state.vaultDeleteGroup = null;
    closeStream();
    if (state.shellSocket) {
      state.shellSocket.onclose = null;
      state.shellSocket.close();
    }
    if (state.editorDirty) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
}

async function init() {
  bindEvents();
  setCopyOutputState(false);
  await loadTree({ refreshDetail: false });
  if (state.selectedFolderPath) expandAncestors(state.selectedFolderPath);
  if (state.selectedPath && pathExists(state.tree, state.selectedPath)) {
    await selectPlaybook(state.selectedPath, { preserveTerminal: true });
  } else {
    showEmptyState();
  }
  await refreshHealth();
  startPolling();
}

init();

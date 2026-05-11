const state = {
  tasks: [],
  metrics: null,
  health: null,
  github: null,
  repoSettings: null,
  repoHints: [],
  // Live Devin v3 schedule list, refreshed every refreshAll() so trigger
  // rows render real enabled/frequency/last-run state instead of guessing
  // from local-only data. Each trigger.scheduled_session_id is matched
  // against this list to derive the row state.
  schedules: [],
  schedulesError: null,
  scheduleSyncStatus: null,
  activeView: "trigger",
  triggerFilter: "all",
  triggers: [],
  triggerEditMode: "edit",
  repoTabs: [],
  activeRepoTab: null,
  repoTabData: {},
  playbooks: [],
  playbooksError: null,
  playbookEditMode: "create",
  lastReconcile: null,
  observabilityRefreshInFlight: false,
};

const REPO_TABS_STORAGE_KEY = "cp.repoTabs";

const VIEWS = ["trigger", "playbooks", "repositories", "outputs", "observability"];

const SYNC_SKIP_REASON_LABELS = {
  missing_trigger_label: (item) =>
    `missing label '${item.trigger_label || "devin-fix"}'`,
  already_tracked: (item) => {
    const parts = [`already tracked as task #${item.task_id}`];
    if (item.task_status) parts.push(`status=${item.task_status}`);
    if (item.devin_status) parts.push(`devin=${item.devin_status}`);
    if (item.pr_url) parts.push(`PR=${item.pr_url}`);
    return parts.join(", ");
  },
};

function describeSkipItem(item) {
  if (!item || typeof item !== "object") return "skipped";
  const labelFn = SYNC_SKIP_REASON_LABELS[item.reason];
  const reason = labelFn ? labelFn(item) : item.reason || "skipped";
  return `#${item.issue_number} (${reason})`;
}

function summarizeSyncResult(result) {
  if (!result || typeof result !== "object") return null;
  const imported = Number(result.imported || 0);
  const retried = Number(result.retried || 0);
  const failed = Number(result.failed || 0);
  const skipped = Number(result.skipped || 0);
  if (!imported && !retried && !failed && !skipped) return null;
  const parts = [];
  if (imported) parts.push(`${imported} imported`);
  if (retried) parts.push(`${retried} retried`);
  if (skipped) parts.push(`${skipped} skipped`);
  if (failed) parts.push(`${failed} failed`);
  let message = `Sync: ${parts.join(", ")}.`;
  if (skipped && Array.isArray(result.skipped_items) && result.skipped_items.length) {
    const skipDetails = result.skipped_items.slice(0, 3).map(describeSkipItem).join("; ");
    const overflow = result.skipped_items.length > 3 ? `; +${result.skipped_items.length - 3} more` : "";
    message += ` Skipped: ${skipDetails}${overflow}.`;
  }
  if (failed && Array.isArray(result.failed_items)) {
    const first = result.failed_items[0];
    if (first) {
      const detail = formatErrorDetail(first.detail, "Devin API error");
      message += ` First failure on issue #${first.issue_number}: ${detail}`;
    }
  }
  return message;
}

async function runGithubSync() {
  try {
    const result = await api("/api/github/sync", { method: "POST" });
    const note = summarizeSyncResult(result);
    if (note) {
      const failed = Number(result.failed || 0);
      const imported = Number(result.imported || 0);
      const retried = Number(result.retried || 0);
      if (failed) {
        console.warn(note, result.failed_items);
        alert(note);
      } else if (imported === 0 && retried === 0) {
        console.warn(note, result.skipped_items);
        alert(note);
      } else {
        console.info(note);
      }
    }
    await refreshAll();
    return result;
  } catch (error) {
    console.error("GitHub sync failed", error);
    alert(`GitHub sync failed: ${error.message || error}`);
    throw error;
  }
}

window.runGithubSync = runGithubSync;

function formatErrorDetail(detail, fallback) {
  if (detail == null) return fallback;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail.map((item) => formatErrorDetail(item, "")).filter(Boolean).join("; ") || fallback;
  }
  if (typeof detail === "object") {
    if (detail.error === "devin_api_error") {
      const parts = [`Devin ${detail.devin_status || "?"}: ${detail.message || "error"}`];
      if (detail.error_code) parts.push(`code=${detail.error_code}`);
      if (detail.hint) parts.push(detail.hint);
      return parts.join(" — ");
    }
    if (detail.message) return detail.message;
    if (detail.detail) return formatErrorDetail(detail.detail, fallback);
    try {
      return JSON.stringify(detail);
    } catch {
      return fallback;
    }
  }
  return String(detail);
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!response.ok) {
    const text = await response.text();
    const fallback = text || `Request failed: ${response.status}`;
    let message = fallback;
    try {
      const parsed = JSON.parse(text);
      message = formatErrorDetail(parsed.detail ?? parsed, fallback);
    } catch {
      // Keep raw text when not JSON.
    }
    throw new Error(message);
  }
  return response.json();
}

/* ------------------------------------------------------------------ */
/* View navigation                                                     */
/* ------------------------------------------------------------------ */

function setActiveView(view) {
  if (!VIEWS.includes(view)) return;
  state.activeView = view;
  document.querySelectorAll(".cp-nav-item").forEach((el) => {
    el.classList.toggle("active", el.dataset.view === view);
  });
  document.querySelectorAll(".cp-view").forEach((el) => {
    el.classList.toggle("active", el.dataset.view === view);
  });
  if (view === "repositories") updateMakeRepoActiveButton();
  if (view === "observability") {
    // Fire and forget; refreshObservability guards against re-entrancy.
    refreshObservability().catch((error) => console.warn("Observability refresh failed", error));
  }
}

function setTriggerFilter(filter) {
  state.triggerFilter = filter;
  document.querySelectorAll(".cp-pill").forEach((el) => {
    el.classList.toggle("active", el.dataset.filter === filter);
  });
  renderTriggerRegistry();
}

/* ------------------------------------------------------------------ */
/* Repository helpers (preserved from prior version)                   */
/* ------------------------------------------------------------------ */

function normalizeRepoPath(p) {
  if (!p || typeof p !== "string") return null;
  const trimmed = p.trim();
  const m = trimmed.match(/github\.com[:/]([\w.-]+)\/([\w.-]+?)(?:\.git)?$/i);
  if (m) return `${m[1]}/${m[2]}`;
  if (/^[\w.-]+\/[\w.-]+$/.test(trimmed)) return trimmed;
  return null;
}

function setDropdownVisible(show) {
  const dd = document.querySelector("#repo-search-results");
  if (!dd) return;
  if (show) {
    dd.classList.remove("hidden");
    dd.removeAttribute("hidden");
  } else {
    dd.classList.add("hidden");
    dd.setAttribute("hidden", "hidden");
    dd.innerHTML = "";
  }
}

function fillRepoInputs(fullName) {
  const i = fullName.indexOf("/");
  if (i <= 0) return;
  const owner = fullName.slice(0, i);
  const name = fullName.slice(i + 1);
  document.querySelector("#repo-owner").value = owner;
  document.querySelector("#repo-name").value = name;
}

async function fetchRepoHints() {
  try {
    const data = await api("/api/devin/git-permissions?first=50");
    if (!data.items?.length) return [];
    const out = [];
    for (const item of data.items) {
      const fn = normalizeRepoPath(item.repo_path || "") || normalizeRepoPath(item.prefix_path || "");
      if (fn && !out.includes(fn)) out.push(fn);
    }
    return out;
  } catch {
    return [];
  }
}

function renderRepoChips() {
  const wrap = document.querySelector("#repo-fallback-chips");
  if (!wrap) return;
  const allowed = state.repoSettings?.demo_allowed_repos || [];
  const hints = state.repoHints || [];
  const merged = [...new Set([...allowed, ...hints])];
  wrap.replaceChildren();
  merged.forEach((fn) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "repo-chip";
    btn.textContent = fn;
    btn.addEventListener("click", () => {
      fillRepoInputs(fn);
      setDropdownVisible(false);
      const status = document.querySelector("#repo-settings-status");
      if (status) status.textContent = `Selected ${fn}`;
    });
    wrap.appendChild(btn);
  });
}

function applyRepoSettingsToForm() {
  const rs = state.repoSettings;
  if (!rs) return;
  const ownerEl = document.querySelector("#repo-owner");
  const nameEl = document.querySelector("#repo-name");
  const overrideEl = document.querySelector("#devin-repo-url");
  if (ownerEl) ownerEl.value = rs.github_owner || "";
  if (nameEl) nameEl.value = rs.github_repo || "";
  if (overrideEl) overrideEl.value = rs.devin_repo_url ?? "";
}

async function saveRepoSettings() {
  const owner = document.querySelector("#repo-owner")?.value.trim();
  const repo = document.querySelector("#repo-name")?.value.trim();
  const statusEl = document.querySelector("#repo-settings-status");
  if (!owner || !repo) {
    if (statusEl) statusEl.textContent = "Owner and repository name are required.";
    return;
  }
  const devRaw = document.querySelector("#devin-repo-url")?.value.trim();
  try {
    state.repoSettings = await api("/api/settings/repo", {
      method: "PUT",
      body: JSON.stringify({
        github_owner: owner,
        github_repo: repo,
        devin_repo_url: devRaw ? devRaw : null,
      }),
    });
    if (statusEl) {
      statusEl.textContent = `Saved · resolved clone for Devin: ${state.repoSettings.resolved_devin_repo_url}`;
    }
    renderRepoChips();
    const newActive = `${state.repoSettings.github_owner}/${state.repoSettings.github_repo}`;
    state.activeRepoTab = newActive;
    await refreshAll();
    setTimeout(closeRepoModal, 600);
  } catch (error) {
    if (statusEl) statusEl.textContent = error.message || "Save failed.";
  }
}

function openRepoModal() {
  const modal = document.querySelector("#repo-modal");
  if (!modal) return;
  modal.classList.remove("hidden");
  modal.removeAttribute("hidden");
  applyRepoSettingsToForm();
  renderRepoChips();
  const statusEl = document.querySelector("#repo-settings-status");
  if (statusEl) statusEl.textContent = "";
  const ownerInput = document.querySelector("#repo-owner");
  setTimeout(() => ownerInput?.focus(), 60);
}

function closeRepoModal() {
  const modal = document.querySelector("#repo-modal");
  if (!modal) return;
  modal.classList.add("hidden");
  modal.setAttribute("hidden", "hidden");
  setDropdownVisible(false);
  const statusEl = document.querySelector("#repo-settings-status");
  if (statusEl) statusEl.textContent = "";
}

function renderRepoDropdown(items, message) {
  const dd = document.querySelector("#repo-search-results");
  if (!dd) return;
  if (message) {
    dd.innerHTML = `<div class="helper" style="padding:10px">${message}</div>`;
    setDropdownVisible(true);
    return;
  }
  if (!items.length) {
    dd.innerHTML = `<div class="helper" style="padding:10px">No matches.</div>`;
    setDropdownVisible(true);
    return;
  }
  dd.innerHTML = items
    .map((item) => {
      const priv = item.private ? "private" : "public";
      return `<button type="button" data-full-name="${item.full_name.replace(/"/g, "&quot;")}">
        <span>${item.full_name}</span><span class="helper">${priv}</span>
      </button>`;
    })
    .join("");
  dd.querySelectorAll("button[data-full-name]").forEach((btn) => {
    btn.addEventListener("click", () => {
      fillRepoInputs(btn.dataset.fullName);
      setDropdownVisible(false);
      const status = document.querySelector("#repo-settings-status");
      if (status) status.textContent = `Selected ${btn.dataset.fullName}`;
    });
  });
  setDropdownVisible(true);
}

let repoSearchTimer;
async function runRepoSearch(q) {
  try {
    const enc = encodeURIComponent(q);
    const data = await api(`/api/github/repo-picker?mode=search&q=${enc}&per_page=15`);
    if (data.error) {
      renderRepoDropdown([], data.error);
      return;
    }
    renderRepoDropdown(data.items || []);
  } catch (error) {
    renderRepoDropdown([], error.message || "Search failed.");
  }
}

async function loadMyReposPicker() {
  try {
    const data = await api("/api/github/repo-picker?mode=mine&per_page=25");
    if (data.error) {
      renderRepoDropdown([], data.error);
      return;
    }
    renderRepoDropdown(data.items || []);
  } catch (error) {
    renderRepoDropdown([], error.message || "Could not load repositories.");
  }
}

/* ------------------------------------------------------------------ */
/* Renderers                                                          */
/* ------------------------------------------------------------------ */

function renderHealth() {
  const pill = document.querySelector("#health-pill");
  if (!pill) return;
  if (!state.health) {
    pill.textContent = "Unavailable";
    return;
  }
  const triggerMode = state.health.require_trigger_label
    ? `Trigger ${state.health.trigger_label}`
    : "Trigger issue-created";
  const picker = state.health.github_repo_picker_ok ? "picker OK" : "picker token issue";
  pill.textContent = `API ${state.health.status} · Devin ${state.health.devin_mode} · GitHub ${state.health.github_mode} · ${picker} · ${triggerMode}`;
}

function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function playbookSuffixForTrigger(trigger) {
  const parts = [];
  if (trigger?.playbook_id) {
    const linked = (state.playbooks || []).find((p) => p.playbook_id === trigger.playbook_id);
    const label = linked?.title ? `"${linked.title}"` : `${trigger.playbook_id.slice(0, 8)}…`;
    parts.push(`playbook ${label}`);
  }
  if (trigger?.prompt && String(trigger.prompt).trim()) {
    parts.push("prompt override set");
  }
  return parts.length ? ` · ${parts.join(" · ")}` : "";
}

function findScheduleForTrigger(trigger) {
  if (!trigger || trigger.type !== "schedule") return null;
  const list = state.schedules || [];
  if (trigger.scheduled_session_id) {
    const exact = list.find(
      (s) => s.scheduled_session_id === trigger.scheduled_session_id,
    );
    if (exact) return exact;
  }
  // Fallback: match by playbook so we still show real state when sync hasn't
  // run yet but the playbook ↔ schedule binding is unambiguous.
  if (trigger.playbook_id) {
    const byPlaybook = list.find(
      (s) => s.playbook?.playbook_id === trigger.playbook_id,
    );
    if (byPlaybook) return byPlaybook;
  }
  // Last-resort: name match for the built-in superset schedule.
  if (trigger.kind === "superset_schedule") {
    const byName = list.find(
      (s) => (s.name || "").trim() === "Superset nightly remediation sweep",
    );
    if (byName) return byName;
  }
  return null;
}

function dynamicSpecForTrigger(trigger) {
  const repo = state.repoSettings
    ? `${state.repoSettings.github_owner}/${state.repoSettings.github_repo}`
    : "active repository";
  const triggerLabel = state.health?.trigger_label || "devin-fix";
  const requireTriggerLabel = state.health?.require_trigger_label;
  const stored = trigger.spec || "";
  const playbookSuffix = playbookSuffixForTrigger(trigger);
  const live = findScheduleForTrigger(trigger);
  const cron = live?.frequency || "0 9 * * 1-5 (default)";
  switch (trigger.kind) {
    case "superset_schedule": {
      let base;
      if (live) {
        const enabledLabel = live.enabled ? "enabled" : "disabled";
        base = `cron ${cron} · ${enabledLabel}`;
        if (live.last_executed_at) {
          base += ` · last run ${live.last_executed_at}`;
        }
      } else if (state.schedulesError) {
        base = `${stored || `cron ${cron}`} · sync unavailable`;
      } else {
        base = `${stored || `cron ${cron}`} · not yet created`;
      }
      return `${base}${playbookSuffix}`;
    }
    case "github_webhook":
      return requireTriggerLabel
        ? `${stored || "issues.opened, issues.reopened, issues.labeled"} · requires "${triggerLabel}" label`
        : stored || "issues.opened, issues.reopened, issues.labeled";
    case "github_sync":
      return stored ? `${stored.replace("active repository", repo)}` : `manual import for ${repo}`;
    default:
      return `${stored}${playbookSuffix}`;
  }
}

function actionsHtmlForTrigger(trigger) {
  const slugAttr = escapeHtml(trigger.slug);
  const editDelete = `
    <button type="button" class="ghost small" data-action="edit-trigger" data-slug="${slugAttr}">Edit</button>
    <button type="button" class="ghost small danger" data-action="delete-trigger" data-slug="${slugAttr}">Delete</button>
  `;
  let kindActions = "";
  switch (trigger.kind) {
    case "superset_schedule": {
      const live = findScheduleForTrigger(trigger);
      if (live) {
        const stateChip = live.enabled
          ? `<span class="cp-status-chip completed">enabled</span>`
          : `<span class="cp-status-chip">disabled</span>`;
        kindActions = `
          <button type="button" class="ghost small" data-action="run-now" data-schedule="superset-maintenance">Run now</button>
          ${stateChip}
        `;
      } else {
        kindActions = `
          <button type="button" class="ghost small" data-action="create-schedule">Create</button>
          <button type="button" class="ghost small" data-action="run-now" data-schedule="superset-maintenance">Run now</button>
        `;
      }
      break;
    }
    case "github_webhook":
      kindActions = `<span class="helper">POST /api/webhooks/github</span>`;
      break;
    case "github_sync":
      kindActions = `<button type="button" class="ghost small" data-action="run-sync">Run sync</button>`;
      break;
    default:
      kindActions = "";
  }
  return `${kindActions}${editDelete}`;
}

function renderTriggerRegistry() {
  const tbody = document.querySelector("#trigger-rows");
  if (!tbody) return;

  const filter = state.triggerFilter || "all";
  const filtered = (state.triggers || []).filter((trigger) => {
    if (filter === "all") return true;
    if (filter === "other") return trigger.type !== "schedule" && trigger.type !== "webhook";
    return trigger.type === filter;
  });

  tbody.innerHTML = filtered.length
    ? filtered
        .map((trigger) => {
          const spec = dynamicSpecForTrigger(trigger);
          return `
        <tr>
          <td><span class="cp-row-id">${escapeHtml(trigger.slug)}</span></td>
          <td><span class="cp-row-name">${escapeHtml(trigger.name)}</span></td>
          <td><span class="cp-row-spec">${escapeHtml(spec)}</span></td>
          <td><span class="cp-tag ${escapeHtml(trigger.type)}">${escapeHtml(trigger.type)}</span></td>
          <td><div class="cp-row-actions">${actionsHtmlForTrigger(trigger)}</div></td>
        </tr>
      `;
        })
        .join("")
    : `<tr><td colspan="5" class="cp-empty">No triggers match this filter.</td></tr>`;

  tbody.querySelectorAll('button[data-action="create-schedule"]').forEach((btn) => {
    btn.addEventListener("click", createDevinSchedule);
  });
  tbody.querySelectorAll('button[data-action="run-sync"]').forEach((btn) => {
    btn.addEventListener("click", () => {
      runGithubSync().catch(() => {});
    });
  });
  tbody.querySelectorAll('button[data-action="run-now"]').forEach((btn) => {
    btn.addEventListener("click", () => runScheduleNow(btn.dataset.schedule, btn));
  });
  tbody.querySelectorAll('button[data-action="edit-trigger"]').forEach((btn) => {
    btn.addEventListener("click", () => openEditTriggerModal(btn.dataset.slug));
  });
  tbody.querySelectorAll('button[data-action="delete-trigger"]').forEach((btn) => {
    btn.addEventListener("click", () => deleteTriggerSlug(btn.dataset.slug));
  });
}

function formatRelativeTimestamp(epochSeconds) {
  if (!epochSeconds || typeof epochSeconds !== "number") return "—";
  try {
    return new Date(epochSeconds * 1000).toLocaleString();
  } catch {
    return String(epochSeconds);
  }
}

function renderPlaybooks() {
  const tbody = document.querySelector("#playbook-rows");
  const status = document.querySelector("#playbooks-status");
  if (status) {
    status.classList.remove("ok", "error");
    if (state.playbooksError) {
      status.textContent = state.playbooksError;
      status.classList.add("error");
    } else if (state.playbooks?.length) {
      status.textContent = `${state.playbooks.length} playbook(s)`;
    } else {
      status.textContent = "";
    }
  }
  if (!tbody) return;
  if (state.playbooksError) {
    tbody.innerHTML = `<tr><td colspan="5" class="cp-empty">Playbooks unavailable: ${escapeHtml(
      state.playbooksError,
    )}</td></tr>`;
    return;
  }
  if (!state.playbooks?.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="cp-empty">No playbooks yet. Click + Playbook to author one, or trigger the Superset schedule once to auto-create the default.</td></tr>`;
    return;
  }
  tbody.innerHTML = state.playbooks
    .map((pb) => {
      const usage = Array.isArray(pb.used_by_trigger_slugs) ? pb.used_by_trigger_slugs : [];
      const usedBy = usage.length
        ? usage.map((slug) => `<span class="cp-tag schedule">${escapeHtml(slug)}</span>`).join(" ")
        : `<span class="helper">unbound</span>`;
      const macro = pb.macro ? `<code>${escapeHtml(pb.macro)}</code>` : `<span class="helper">—</span>`;
      const updated = formatRelativeTimestamp(Number(pb.updated_at));
      return `
        <tr>
          <td><span class="cp-row-name">${escapeHtml(pb.title || pb.playbook_id)}</span><br /><span class="helper">${escapeHtml(pb.playbook_id)}</span></td>
          <td>${macro}</td>
          <td>${usedBy}</td>
          <td><span class="helper">${escapeHtml(updated)}</span></td>
          <td>
            <div class="cp-row-actions">
              <button type="button" class="ghost small" data-action="edit-playbook" data-id="${escapeHtml(pb.playbook_id)}">Edit</button>
              <button type="button" class="ghost small danger" data-action="delete-playbook" data-id="${escapeHtml(pb.playbook_id)}">Delete</button>
            </div>
          </td>
        </tr>
      `;
    })
    .join("");
  tbody.querySelectorAll('button[data-action="edit-playbook"]').forEach((btn) => {
    btn.addEventListener("click", () => openEditPlaybookModal(btn.dataset.id));
  });
  tbody.querySelectorAll('button[data-action="delete-playbook"]').forEach((btn) => {
    btn.addEventListener("click", () => deletePlaybook(btn.dataset.id));
  });
}

function setPlaybookEditStatus(message, ok = true) {
  const status = document.querySelector("#playbook-edit-status");
  if (!status) return;
  status.textContent = message || "";
  status.classList.remove("ok", "error");
  if (message) status.classList.add(ok ? "ok" : "error");
}

function openCreatePlaybookModal() {
  const modal = document.querySelector("#playbook-edit-modal");
  if (!modal) return;
  state.playbookEditMode = "create";
  document.querySelector("#playbook-edit-modal-title").textContent = "New playbook";
  document.querySelector("#playbook-edit-helper").textContent =
    "Author a Devin org-level playbook. Schedules and run-now sessions linked to this playbook will use its body verbatim.";
  document.querySelector("#playbook-edit-id").value = "";
  document.querySelector("#playbook-edit-title").value = "";
  document.querySelector("#playbook-edit-macro").value = "";
  document.querySelector("#playbook-edit-body").value = "";
  document.querySelector("#playbook-edit-save").textContent = "Create playbook";
  setPlaybookEditStatus("");
  modal.classList.remove("hidden");
  modal.removeAttribute("hidden");
  setTimeout(() => document.querySelector("#playbook-edit-title")?.focus(), 60);
}

function openEditPlaybookModal(playbookId) {
  if (!playbookId) return;
  const playbook = (state.playbooks || []).find((p) => p.playbook_id === playbookId);
  if (!playbook) return;
  const modal = document.querySelector("#playbook-edit-modal");
  if (!modal) return;
  state.playbookEditMode = "edit";
  document.querySelector("#playbook-edit-modal-title").textContent = `Edit playbook · ${playbook.title || playbookId}`;
  document.querySelector("#playbook-edit-helper").textContent =
    "Devin v3 PUT requires the full title + body; the backend overlays unset fields onto the existing playbook automatically.";
  document.querySelector("#playbook-edit-id").value = playbookId;
  document.querySelector("#playbook-edit-title").value = playbook.title || "";
  document.querySelector("#playbook-edit-macro").value = playbook.macro || "";
  document.querySelector("#playbook-edit-body").value = playbook.body || "";
  document.querySelector("#playbook-edit-save").textContent = "Save playbook";
  setPlaybookEditStatus("");
  modal.classList.remove("hidden");
  modal.removeAttribute("hidden");
  setTimeout(() => document.querySelector("#playbook-edit-title")?.focus(), 60);
}

function closePlaybookEditModal() {
  const modal = document.querySelector("#playbook-edit-modal");
  if (!modal) return;
  modal.classList.add("hidden");
  modal.setAttribute("hidden", "hidden");
  setPlaybookEditStatus("");
}

async function savePlaybookEdit() {
  const id = document.querySelector("#playbook-edit-id").value;
  const title = document.querySelector("#playbook-edit-title").value.trim();
  const macroRaw = document.querySelector("#playbook-edit-macro").value.trim();
  const body = document.querySelector("#playbook-edit-body").value;
  if (!title || !body.trim()) {
    setPlaybookEditStatus("Title and body are required.", false);
    return;
  }
  if (macroRaw && !/^![\w-]+$/.test(macroRaw)) {
    setPlaybookEditStatus("Macro must start with ! and contain only letters, digits, _ or -.", false);
    return;
  }
  const saveBtn = document.querySelector("#playbook-edit-save");
  if (saveBtn) saveBtn.disabled = true;
  try {
    if (state.playbookEditMode === "create") {
      const payload = { title, body };
      if (macroRaw) payload.macro = macroRaw;
      await api("/api/devin/playbooks", { method: "POST", body: JSON.stringify(payload) });
      setPlaybookEditStatus("Created.", true);
    } else {
      const payload = { title, body };
      // Send macro as null to explicitly clear, or as the new value.
      payload.macro = macroRaw || null;
      await api(`/api/devin/playbooks/${encodeURIComponent(id)}`, {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      setPlaybookEditStatus("Saved.", true);
    }
    await refreshAll();
    setTimeout(closePlaybookEditModal, 400);
  } catch (error) {
    setPlaybookEditStatus(error.message || "Save failed.", false);
  } finally {
    if (saveBtn) saveBtn.disabled = false;
  }
}

async function deletePlaybook(playbookId) {
  if (!playbookId) return;
  const playbook = (state.playbooks || []).find((p) => p.playbook_id === playbookId);
  const label = playbook?.title ? `"${playbook.title}" (${playbookId})` : playbookId;
  if (!window.confirm(`Delete playbook ${label}? This removes it from your Devin org.`)) return;
  try {
    await api(`/api/devin/playbooks/${encodeURIComponent(playbookId)}`, { method: "DELETE" });
    await refreshAll();
  } catch (error) {
    const message = error.message || String(error);
    const referenced = /referenced by/i.test(message) || /trigger_slugs/i.test(message);
    if (referenced) {
      const force = window.confirm(
        `${message}\n\nForce delete and unbind referenced triggers?`,
      );
      if (!force) return;
      try {
        await api(`/api/devin/playbooks/${encodeURIComponent(playbookId)}?force=true`, { method: "DELETE" });
        await refreshAll();
      } catch (forceError) {
        alert(`Force delete failed: ${forceError.message || forceError}`);
      }
    } else {
      alert(`Delete failed: ${message}`);
    }
  }
}

function summarizeOutput(task) {
  if (task.pr_url) {
    let headline = "Pull request opened";
    let detail = task.summary || "PR ready for review";
    if (task.pr_state === "merged") {
      headline = "Pull request merged";
      detail = task.pr_merged_at
        ? `Merged at ${new Date(task.pr_merged_at).toLocaleString()}${task.pr_merged_by ? ` by ${task.pr_merged_by}` : ""}`
        : detail;
    } else if (task.pr_state === "closed") {
      headline = "Pull request closed without merge";
      detail = task.pr_closed_at
        ? `Closed at ${new Date(task.pr_closed_at).toLocaleString()}`
        : detail;
    }
    return `<strong>${escapeHtml(headline)}</strong><span class="cp-output-detail">${escapeHtml(detail)}</span>`;
  }
  if (task.blockers?.length) {
    return `<strong>Blocked</strong><span class="cp-output-detail">${escapeHtml(task.blockers.join("; "))}</span>`;
  }
  if (task.summary) {
    return `<strong>${escapeHtml(task.summary)}</strong>`;
  }
  if (task.devin_status) {
    const detail = task.devin_status_detail ? `/${escapeHtml(task.devin_status_detail)}` : "";
    return `<strong>Devin session ${escapeHtml(task.devin_status)}${detail}</strong>`;
  }
  return `<span class="cp-output-detail">No output yet</span>`;
}

function statusChip(task) {
  const status = task.status || "queued";
  return `<span class="cp-status-chip ${escapeHtml(status)}">${escapeHtml(status)}</span>`;
}

function normalizeLinkUrl(url) {
  return typeof url === "string" ? url.trim().replace(/\/+$/, "").toLowerCase() : "";
}

function pullNumberFromUrl(url) {
  const match = normalizeLinkUrl(url).match(/github\.com\/[^/]+\/[^/]+\/pull\/(\d+)$/);
  return match ? match[1] : null;
}

function issueReferencesFromPull(pull) {
  const text = `${pull.body || ""}\n${pull.title || ""}`;
  const refs = new Set();
  const referencePattern =
    /\b(?:fix(?:e[sd])?|close[sd]?|resolve[sd]?|addresses?|tracked\s+in|related\s+to|for)\s+#(\d+)\b/gi;
  let match;
  while ((match = referencePattern.exec(text))) {
    refs.add(Number(match[1]));
  }
  return [...refs].filter((number) => Number.isInteger(number) && number > 0);
}

function buildDevinLinkageForRepo(fullName) {
  const byIssue = new Map();
  const byPullUrl = new Map();
  const byPullNumber = new Map();

  for (const task of state.tasks || []) {
    if (!task || task.repo_full_name !== fullName || !task.pr_url) continue;
    if (task.trigger_type === "demo_seed") continue;

    const issueNumber = Number(task.issue_number);
    const pullNumber = pullNumberFromUrl(task.pr_url);
    const link = { task, issueNumber, pullNumber };
    const hasRealIssue = Number.isInteger(issueNumber) && issueNumber > 0;

    if (hasRealIssue) {
      const issueLinks = byIssue.get(issueNumber) || [];
      issueLinks.push(link);
      byIssue.set(issueNumber, issueLinks);
    }
    if (hasRealIssue || task.devin_session_id || task.devin_session_url) {
      byPullUrl.set(normalizeLinkUrl(task.pr_url), link);
      if (pullNumber) byPullNumber.set(pullNumber, link);
    }
  }

  return { byIssue, byPullUrl, byPullNumber };
}

function renderDevinSessionLink(task) {
  if (task.devin_session_url) {
    return `<a href="${escapeHtml(task.devin_session_url)}" target="_blank" rel="noreferrer">Devin session</a>`;
  }
  if (task.devin_session_id) {
    return `<span>Devin session ${escapeHtml(task.devin_session_id)}</span>`;
  }
  return `<span>Devin session</span>`;
}

function renderIssueDevinPrLinks(issue, linkage) {
  const taskLinks = linkage.byIssue.get(Number(issue.number)) || [];
  const bodyLinks = (state.repoTabData[state.activeRepoTab]?.pulls || [])
    .filter((pull) => issueReferencesFromPull(pull).includes(Number(issue.number)))
    .map((pull) => ({
      pull,
      taskLink:
        linkage.byPullUrl.get(normalizeLinkUrl(pull.html_url)) ||
        linkage.byPullNumber.get(String(pull.number)),
    }));
  const linkedPullNumbers = new Set(taskLinks.map(({ pullNumber }) => String(pullNumber)));
  const bodyOnlyLinks = bodyLinks.filter(({ pull }) => !linkedPullNumbers.has(String(pull.number)));
  const links = [...taskLinks, ...bodyOnlyLinks];
  if (!links.length) return "";

  const rows = links
    .map(({ task, pullNumber, pull, taskLink }) => {
      const resolvedTask = task || taskLink?.task;
      const resolvedPullNumber = pullNumber || pull?.number;
      const prUrl = resolvedTask?.pr_url || pull?.html_url;
      const prLabel = resolvedPullNumber ? `PR #${resolvedPullNumber}` : "PR";
      const prState = resolvedTask?.pr_state || pull?.state;
      return `
        <div class="devin-linkage-row">
          <span>Made by Devin:</span>
          <a href="${escapeHtml(prUrl)}" target="_blank" rel="noreferrer">${escapeHtml(prLabel)}</a>
          ${prState ? `<span> · ${escapeHtml(prState)}</span>` : ""}
          ${resolvedTask ? renderDevinSessionLink(resolvedTask) : `<span class="helper">linked in PR body</span>`}
        </div>
      `;
    })
    .join("");

  return `<div class="devin-linkage">${rows}</div>`;
}

function renderPullDevinIssueLink(pull, linkage) {
  const link =
    linkage.byPullUrl.get(normalizeLinkUrl(pull.html_url)) ||
    linkage.byPullNumber.get(String(pull.number));
  const issueRefs = issueReferencesFromPull(pull);
  if (!link && !issueRefs.length) return "";

  const task = link?.task;
  const issueNumber = issueRefs[0] || (Number(task?.issue_number) > 0 ? Number(task.issue_number) : null);
  const issueUrl = issueNumber
    ? task?.issue_url || `https://github.com/${state.activeRepoTab}/issues/${issueNumber}`
    : null;

  if (!issueNumber) {
    return `
      <div class="devin-linkage">
        <div class="devin-linkage-row">
          <span>Made by Devin from scheduled sweep</span>
          ${task ? renderDevinSessionLink(task) : ""}
        </div>
      </div>
    `;
  }

  return `
    <div class="devin-linkage">
      <div class="devin-linkage-row">
        <span>Made by Devin for</span>
        <a href="${escapeHtml(issueUrl)}" target="_blank" rel="noreferrer">issue #${escapeHtml(issueNumber)}</a>
        ${task ? renderDevinSessionLink(task) : `<span class="helper">linked in PR body</span>`}
      </div>
    </div>
  `;
}

function renderOutputs() {
  const tbody = document.querySelector("#output-rows");
  if (!tbody) return;
  if (!state.tasks?.length) {
    tbody.innerHTML = `<tr><td colspan="4" class="cp-empty">No outputs yet. Trigger a Devin run from the Trigger view.</td></tr>`;
    return;
  }
  tbody.innerHTML = state.tasks
    .map((task) => {
      const links = [];
      if (task.issue_url) links.push(`<a href="${escapeHtml(task.issue_url)}" target="_blank" rel="noreferrer">Issue #${task.issue_number}</a>`);
      if (task.pr_url) links.push(`<a href="${escapeHtml(task.pr_url)}" target="_blank" rel="noreferrer">Pull request</a>`);
      if (task.devin_session_url) links.push(`<a href="${escapeHtml(task.devin_session_url)}" target="_blank" rel="noreferrer">Devin session</a>`);
      const linksHtml = links.length
        ? `<div class="cp-link-stack">${links.join("")}</div>`
        : `<span class="helper">—</span>`;
      const lane = task.lane ? `<span class="cp-row-spec">${escapeHtml(task.lane)}</span>` : "";
      const acus = task.acus_consumed ? ` · ${task.acus_consumed} ACU` : "";
      return `
        <tr>
          <td><span class="cp-row-id">task-${escapeHtml(task.id)}</span><div>${lane}</div></td>
          <td>
            <span class="cp-row-name">#${escapeHtml(task.issue_number)} · ${escapeHtml(task.issue_title || "")}</span>
            <div class="helper">${escapeHtml(task.repo_full_name || "")}${acus}</div>
          </td>
          <td>
            <div class="cp-output-summary">
              <div>${statusChip(task)}${task.pr_state ? `<span class="cp-status-chip ${escapeHtml(task.pr_state)}">${escapeHtml(task.pr_state)}</span>` : ""}</div>
              ${summarizeOutput(task)}
            </div>
          </td>
          <td>${linksHtml}</td>
        </tr>
      `;
    })
    .join("");
}

function laneStats(metrics, lane) {
  const stats = metrics?.by_lane?.[lane] || {
    total: 0,
    completed: 0,
    blocked: 0,
    active: 0,
    prs_opened: 0,
    merged: 0,
    closed_unmerged: 0,
  };
  const failed = Math.max(0, (stats.total || 0) - (stats.completed || 0) - (stats.blocked || 0) - (stats.active || 0));
  return { prs_opened: 0, merged: 0, closed_unmerged: 0, ...stats, failed };
}

function pct(numerator, denominator) {
  if (!denominator) return 0;
  return Math.round((numerator / denominator) * 100);
}

function renderLeaderSummary(metrics) {
  const dep = laneStats(metrics, "dependency");
  const code = laneStats(metrics, "code_health");
  const ci = laneStats(metrics, "ci_remediation");
  const mergedPrs = metrics.operations?.merged_prs ?? 0;
  const closedUnmerged = metrics.operations?.closed_unmerged_prs ?? 0;
  const openPrs = metrics.operations?.open_prs ?? 0;
  const cfrGlobal = metrics.throughput?.change_failure_rate ?? 0;
  const medianMinutesToPr = metrics.throughput?.median_minutes_to_pr ?? 0;
  const medianMinutesPrToMerge = metrics.throughput?.median_minutes_pr_to_merge ?? 0;
  const totalMaintenanceMerged = dep.merged + code.merged + ci.merged;
  const pollFailures = metrics.operations?.poll_failures ?? 0;

  const blockedReasonsList = Object.entries(metrics.blocked_reasons || {});
  const topBlockedReason = blockedReasonsList.sort((a, b) => b[1] - a[1])[0];
  const topBlockedText = topBlockedReason
    ? `${topBlockedReason[0]} (${topBlockedReason[1]})`
    : "no blockers reported";

  const depTerminalPrs = dep.merged + dep.closed_unmerged;
  const cfrDep = pct(dep.closed_unmerged, depTerminalPrs);
  const codeShare = pct(code.merged, totalMaintenanceMerged || mergedPrs);
  const leadTimeText = medianMinutesPrToMerge
    ? `${medianMinutesPrToMerge} min PR → merge`
    : `${medianMinutesToPr} min issue → PR (no merges yet)`;

  const themes = [
    {
      title: "Security & Dependency Drift",
      lane: "dependency",
      bullets: [
        {
          label: "Change Failure Rate (CFR)",
          value: `${cfrDep}%`,
          detail: `${dep.closed_unmerged} of ${depTerminalPrs} closed dependency PRs were not merged (global ${cfrGlobal}%)`,
        },
        {
          label: "Mean Time to Restore (MTTR)",
          value: `${medianMinutesPrToMerge || metrics.throughput?.avg_minutes_to_terminal || 0} min`,
          detail: medianMinutesPrToMerge
            ? "median minutes from PR opened to merged"
            : "no merges yet · falling back to time-to-terminal",
        },
        {
          label: "Compliance Drift Rate",
          value: `${dep.active + dep.blocked}`,
          detail: "open dependency or security tasks not yet remediated",
        },
      ],
    },
    {
      title: "Code Health Backlog (Technical Debt)",
      lane: "code_health",
      bullets: [
        {
          label: "Lead Time for Changes (MLT)",
          value: leadTimeText,
          detail: "median time from issue creation to merged PR",
        },
        {
          label: "Cycle Time",
          value: `${code.merged}/${code.prs_opened || 0}`,
          detail: "code-health PRs merged vs. opened",
        },
        {
          label: "Investment Distribution",
          value: `${codeShare}%`,
          detail: "share of merged Devin work that was code-health vs. other lanes",
        },
      ],
    },
    {
      title: "CI Instability (Flaky Tests & Slow Pipelines)",
      lane: "ci_remediation",
      bullets: [
        {
          label: "Deployment Frequency",
          value: `${mergedPrs} merged`,
          detail: `${ci.merged} from CI lane · ${openPrs} PRs awaiting review · ${closedUnmerged} closed unmerged`,
        },
        {
          label: "Developer Experience (DevEx)",
          value: `${ci.blocked + pollFailures}`,
          detail: `top blocker: ${topBlockedText}`,
        },
        {
          label: "Lead Time for Changes",
          value: `${ci.active}`,
          detail: "CI-remediation tasks waiting on validation",
        },
      ],
    },
  ];

  return themes
    .map(
      (theme) => `
        <article>
          <strong>${escapeHtml(theme.title)}</strong>
          <ul class="leader-bullets">
            ${theme.bullets
              .map(
                (b) => `
              <li>
                <span class="leader-bullet-label">${escapeHtml(b.label)}</span>
                <span class="leader-bullet-value">${escapeHtml(b.value)}</span>
                <span class="leader-bullet-detail">${escapeHtml(b.detail)}</span>
              </li>
            `,
              )
              .join("")}
          </ul>
        </article>
      `,
    )
    .join("");
}

function renderMetrics() {
  const container = document.querySelector("#metric-cards");
  const leaderSummary = document.querySelector("#leader-summary");
  const laneTable = document.querySelector("#lane-table");
  const eventFeed = document.querySelector("#event-feed");
  const metrics = state.metrics;
  if (!metrics || !container) return;

  const cards = [
    ["Active tasks", metrics.totals.active],
    ["Completed tasks", metrics.totals.completed],
    ["Useful PRs opened", metrics.operations?.completed_with_pr ?? 0],
    ["Blocked tasks", metrics.totals.blocked],
    ["Failed tasks", metrics.totals.failed],
    ["Success rate", `${metrics.throughput.success_rate}%`],
    ["Blocked rate", `${metrics.throughput.blocked_rate}%`],
    ["Avg. minutes to terminal", metrics.throughput.avg_minutes_to_terminal],
    ["Median minutes to PR", metrics.throughput.median_minutes_to_pr ?? 0],
    ["ACUs consumed", metrics.operations?.total_acus_consumed ?? 0],
    ["Poll failures", metrics.operations?.poll_failures ?? 0],
  ];
  container.innerHTML = cards
    .map(
      ([label, value]) => `
        <article class="metric-card">
          <small>${escapeHtml(label)}</small>
          <span class="value">${escapeHtml(value)}</span>
        </article>
      `,
    )
    .join("");

  if (leaderSummary) {
    leaderSummary.innerHTML = renderLeaderSummary(metrics);
  }

  if (laneTable) {
    const rows = Object.entries(metrics.by_lane)
      .map(
        ([lane, values]) => `
        <tr>
          <td>${escapeHtml(lane)}</td>
          <td>${values.total}</td>
          <td>${values.completed}</td>
          <td>${values.blocked}</td>
          <td>${values.active}</td>
        </tr>
      `,
      )
      .join("");
    laneTable.innerHTML = `
      <table>
        <thead>
          <tr>
            <th>Lane</th>
            <th>Total</th>
            <th>Completed</th>
            <th>Blocked</th>
            <th>Active</th>
          </tr>
        </thead>
        <tbody>${rows || '<tr><td colspan="5">No tasks yet.</td></tr>'}</tbody>
      </table>
    `;
  }

  if (eventFeed) {
    eventFeed.innerHTML = metrics.recent_events?.length
      ? metrics.recent_events
          .map(
            (event) => `
            <article class="event-item">
              <strong>${escapeHtml(event.event_type)}</strong>
              <span>Task #${escapeHtml(event.task_id)}</span>
              <div class="helper">${new Date(event.created_at).toLocaleString()}</div>
            </article>
          `,
          )
          .join("")
      : `<div class="event-item">No events yet.</div>`;
  }
}

function renderObservabilityScope() {
  const pill = document.querySelector("#observability-scope");
  if (!pill) return;
  const repoNames = new Set();
  for (const task of state.tasks || []) {
    if (task?.repo_full_name) repoNames.add(task.repo_full_name);
  }
  const count = repoNames.size;
  if (count === 0) {
    pill.textContent = "Cross-repo";
  } else if (count === 1) {
    pill.textContent = `Cross-repo · 1 repo tracked`;
  } else {
    pill.textContent = `Cross-repo · ${count} repos tracked`;
  }
  pill.title = `Metrics aggregate across: ${
    [...repoNames].sort().join(", ") || "(no repos yet)"
  }`;
}

async function refreshObservability({ force = false } = {}) {
  if (state.observabilityRefreshInFlight) return;
  state.observabilityRefreshInFlight = true;
  const statusEl = document.querySelector("#observability-status");
  const button = document.querySelector("#refresh-observability");
  if (statusEl) statusEl.textContent = "Reconciling with GitHub...";
  if (button) button.disabled = true;
  try {
    // Reconcile is intentionally scoped to the active repo: it's the only repo
    // whose github_client config is currently pointed-at, and it's the one the
    // user is most likely interacting with right now. Other repos pick up
    // changes when promoted to active or via the live Devin poller.
    let reconcile = null;
    try {
      reconcile = await api("/api/github/reconcile", { method: "POST" });
    } catch (error) {
      console.warn("GitHub reconcile failed", error);
    }
    if (reconcile) {
      state.lastReconcile = reconcile;
      if (Array.isArray(reconcile.errors) && reconcile.errors.length) {
        console.warn("Reconcile finished with errors", reconcile.errors);
      }
    }

    await refreshAll();
    if (statusEl) {
      const ts = new Date().toLocaleTimeString();
      const tail = reconcile
        ? ` · reconciled ${reconcile.repo_full_name || "active repo"} (${reconcile.closed_tasks} closed, ${reconcile.refreshed_prs} PRs refreshed)`
        : "";
      statusEl.textContent = `Last refreshed ${ts}${tail}`;
    }
  } finally {
    state.observabilityRefreshInFlight = false;
    if (button) button.disabled = false;
  }
  void force; // currently unused: backend repo-state cache is no longer queried from this path
}

window.refreshObservability = refreshObservability;

function loadRepoTabsFromStorage() {
  try {
    const raw = window.localStorage?.getItem(REPO_TABS_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((entry) => typeof entry === "string" && entry.includes("/"));
  } catch {
    return [];
  }
}

function persistRepoTabs() {
  try {
    window.localStorage?.setItem(REPO_TABS_STORAGE_KEY, JSON.stringify(state.repoTabs));
  } catch {
    /* ignore quota or privacy errors */
  }
}

function activeRepoFullName() {
  const rs = state.repoSettings;
  if (!rs?.github_owner || !rs?.github_repo) return null;
  return `${rs.github_owner}/${rs.github_repo}`;
}

function ensureRepoTabsForActive() {
  if (!state.repoTabs.length) {
    state.repoTabs = loadRepoTabsFromStorage();
  }
  const active = activeRepoFullName();
  if (active && !state.repoTabs.includes(active)) {
    state.repoTabs = [active, ...state.repoTabs];
  }
  if (!state.repoTabs.length && active) {
    state.repoTabs = [active];
  }
  if (!state.activeRepoTab || !state.repoTabs.includes(state.activeRepoTab)) {
    state.activeRepoTab = active || state.repoTabs[0] || null;
  }
  persistRepoTabs();
}

async function fetchRepoTabData(fullName) {
  if (!fullName) return null;
  const [owner, repo] = fullName.split("/");
  if (!owner || !repo) return null;
  try {
    const data = await api(`/api/github?owner=${encodeURIComponent(owner)}&repo=${encodeURIComponent(repo)}`);
    state.repoTabData[fullName] = { ...data, error: null };
    return state.repoTabData[fullName];
  } catch (error) {
    state.repoTabData[fullName] = { error: error.message || "Failed to load repo." };
    return state.repoTabData[fullName];
  }
}

async function setActiveRepoTab(fullName) {
  if (!fullName) return;
  state.activeRepoTab = fullName;
  if (!state.repoTabData[fullName]) {
    renderRepoTabContent({ loading: true });
    await fetchRepoTabData(fullName);
  }
  renderRepoTabs();
  renderRepoTabContent();
}

async function removeRepoTab(fullName) {
  if (!fullName || !state.repoTabs.includes(fullName)) return;

  const previousActive = activeRepoFullName();
  const others = state.repoTabs.filter((entry) => entry !== fullName);

  if (fullName === previousActive) {
    if (others.length > 0) {
      const [nextOwner, nextRepo] = others[0].split("/");
      if (!nextOwner || !nextRepo) return;
      try {
        state.repoSettings = await api("/api/settings/repo", {
          method: "PUT",
          body: JSON.stringify({
            github_owner: nextOwner,
            github_repo: nextRepo,
            devin_repo_url: null,
          }),
        });
      } catch (error) {
        console.error(error);
        alert(error.message || "Could not switch active repository.");
        return;
      }
    } else {
      const ok = window.confirm(
        "Remove the only watched repository? The active repo in settings will reset to GITHUB_REPO_URL, as on first boot.",
      );
      if (!ok) return;
      try {
        await api("/api/settings/repo", { method: "DELETE" });
        state.repoSettings = await api("/api/settings/repo");
      } catch (error) {
        console.error(error);
        alert(error.message || "Could not reset repository settings.");
        return;
      }
    }
  }

  state.repoTabs = others;
  delete state.repoTabData[fullName];
  persistRepoTabs();

  ensureRepoTabsForActive();
  renderRepoTabs();

  if (state.activeRepoTab) {
    await fetchRepoTabData(state.activeRepoTab);
  }
  renderRepoTabContent();
  await refreshAll();
}

function addRepoTab() {
  openRepoModal();
}

function updateMakeRepoActiveButton() {
  const btn = document.querySelector("#make-repo-active");
  if (!btn) return;
  const tab = state.activeRepoTab;
  const active = activeRepoFullName();
  if (!tab || tab === active) {
    btn.hidden = true;
    btn.textContent = "Make active";
    return;
  }
  btn.hidden = false;
  btn.textContent = `Make ${tab} active`;
  btn.title = `Use ${tab} for Devin, issue sync, imports, and strict webhooks`;
}

async function makeCurrentRepoTabActive() {
  const fullName = state.activeRepoTab;
  if (!fullName || fullName === activeRepoFullName()) return;
  const [owner, repo] = fullName.split("/");
  if (!owner || !repo) return;
  const btn = document.querySelector("#make-repo-active");
  if (btn) btn.disabled = true;
  try {
    state.repoSettings = await api("/api/settings/repo", {
      method: "PUT",
      body: JSON.stringify({
        github_owner: owner,
        github_repo: repo,
        devin_repo_url: null,
      }),
    });
    await refreshAll();
  } catch (error) {
    console.error(error);
    alert(error.message || "Could not set active repository.");
  } finally {
    if (btn) btn.disabled = false;
    updateMakeRepoActiveButton();
  }
}

function renderRepoTabs() {
  const strip = document.querySelector("#repo-tabstrip");
  if (!strip) return;
  ensureRepoTabsForActive();
  const active = activeRepoFullName();
  const selected = state.activeRepoTab;
  if (!state.repoTabs.length) {
    strip.innerHTML = `<span class="helper" style="padding: 8px 4px">Save a repo above to start a tab.</span>`;
    updateMakeRepoActiveButton();
    return;
  }
  strip.innerHTML = state.repoTabs
    .map((fullName) => {
      const isActive = fullName === selected;
      const isPrimary = fullName === active;
      const primaryChip = isPrimary ? `<span class="cp-repo-tab-active-chip">Active</span>` : "";
      const removeTitle = isPrimary
        ? "Remove active repository (promote another tab, or reset to env defaults if this was the only tab)"
        : "Remove repository tab";
      return `
        <div class="cp-repo-tab-item">
          <button type="button" class="cp-repo-tab${isActive ? " active" : ""}" data-tab="${escapeHtml(fullName)}">
            <span class="cp-repo-tab-name">${escapeHtml(fullName)}</span>
            ${primaryChip}
          </button>
          <button type="button" class="cp-repo-tab-close" data-close="${escapeHtml(
            fullName,
          )}" title="${removeTitle}" aria-label="Remove ${escapeHtml(fullName)}">×</button>
        </div>
      `;
    })
    .join("");
  strip.querySelectorAll(".cp-repo-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const fullName = btn.dataset.tab;
      if (fullName && fullName !== state.activeRepoTab) {
        void setActiveRepoTab(fullName);
      }
    });
  });
  strip.querySelectorAll(".cp-repo-tab-close").forEach((btn) => {
    btn.addEventListener("click", (event) => {
      event.stopPropagation();
      const target = btn.dataset.close;
      if (target) void removeRepoTab(target);
    });
  });
  updateMakeRepoActiveButton();
}

function renderRepoTabContent(options = {}) {
  const repoLabel = document.querySelector("#github-repo");
  const issuesContainer = document.querySelector("#github-issues");
  const pullsContainer = document.querySelector("#github-pulls");
  if (!issuesContainer || !pullsContainer) return;

  const fullName = state.activeRepoTab;
  const data = fullName ? state.repoTabData[fullName] : null;

  if (!fullName) {
    if (repoLabel) repoLabel.textContent = "No repository selected";
    issuesContainer.innerHTML = `<article class="task-card">Save a GitHub repository above to populate this view.</article>`;
    pullsContainer.innerHTML = `<article class="task-card">Save a GitHub repository above to populate this view.</article>`;
    return;
  }

  if (options.loading || !data) {
    if (repoLabel) repoLabel.textContent = `${fullName} · loading...`;
    issuesContainer.innerHTML = `<article class="task-card">Loading ${escapeHtml(fullName)}...</article>`;
    pullsContainer.innerHTML = `<article class="task-card">Loading ${escapeHtml(fullName)}...</article>`;
    return;
  }

  if (data.error) {
    if (repoLabel) repoLabel.textContent = `${fullName} · error`;
    const message = `<article class="task-card">${escapeHtml(data.error)}</article>`;
    issuesContainer.innerHTML = message;
    pullsContainer.innerHTML = message;
    return;
  }

  if (repoLabel) repoLabel.textContent = `${data.repo_full_name} · ${data.mode}`;
  const triggerLabel = state.health?.trigger_label || "devin-fix";
  const requireTriggerLabel = state.health?.require_trigger_label || false;
  const isActiveRepo = fullName === activeRepoFullName();
  const devinLinkage = buildDevinLinkageForRepo(fullName);

  issuesContainer.innerHTML = data.issues?.length
    ? data.issues
        .map(
          (issue) => `
          <article class="task-card">
            <div class="task-head">
              <h3>#${issue.number} · ${escapeHtml(issue.title)}</h3>
              <span class="status-chip">${escapeHtml(issue.state)}</span>
            </div>
            <div class="task-meta">
              <span>${escapeHtml(issue.user || "unknown")}</span>
              <span>Updated: ${issue.updated_at ? new Date(issue.updated_at).toLocaleString() : "n/a"}</span>
            </div>
            <div class="tags">
              ${issue.labels.map((label) => `<span class="tag">${escapeHtml(label)}</span>`).join("")}
            </div>
            ${renderIssueDevinPrLinks(issue, devinLinkage)}
            <div class="task-actions">
              <a href="${escapeHtml(issue.html_url)}" target="_blank" rel="noreferrer">Open on GitHub</a>
              ${renderImportIssueAction(issue, isActiveRepo, triggerLabel, requireTriggerLabel)}
            </div>
          </article>
        `,
        )
        .join("")
    : `<article class="task-card">No open issues returned.</article>`;

  pullsContainer.innerHTML = data.pulls?.length
    ? data.pulls
        .map(
          (pull) => `
          <article class="task-card">
            <div class="task-head">
              <h3>#${pull.number} · ${escapeHtml(pull.title)}</h3>
              <span class="status-chip">${pull.draft ? "draft" : escapeHtml(pull.state)}</span>
            </div>
            <div class="task-meta">
              <span>${escapeHtml(pull.user || "unknown")}</span>
              <span>${escapeHtml(pull.head_ref || "head")} → ${escapeHtml(pull.base_ref || "base")}</span>
            </div>
            ${renderPullDevinIssueLink(pull, devinLinkage)}
            <div class="task-actions">
              <a href="${escapeHtml(pull.html_url)}" target="_blank" rel="noreferrer">Open PR</a>
            </div>
          </article>
        `,
        )
        .join("")
    : `<article class="task-card">No open PRs returned.</article>`;

  issuesContainer.querySelectorAll("button[data-import-issue]").forEach((button) => {
    button.addEventListener("click", async () => {
      try {
        await api(`/api/github/issues/${button.dataset.importIssue}/import`, { method: "POST" });
        await refreshAll();
      } catch (error) {
        console.error(error);
      }
    });
  });
}

function renderImportIssueAction(issue, isActiveRepo, triggerLabel, requireTriggerLabel) {
  if (!isActiveRepo) {
    return `<span class="helper">Switch this repo to active to import</span>`;
  }
  if (requireTriggerLabel && !issue.labels.includes(triggerLabel)) {
    return `<span class="helper">Add \`${triggerLabel}\` to trigger</span>`;
  }
  return `<button class="ghost small" type="button" data-import-issue="${issue.number}">Import</button>`;
}

async function refreshActiveRepoTab() {
  if (!state.activeRepoTab) return;
  await fetchRepoTabData(state.activeRepoTab);
  renderRepoTabContent();
}

/* ------------------------------------------------------------------ */
/* Refresh                                                            */
/* ------------------------------------------------------------------ */

async function fetchPlaybooks() {
  // Returns { items, error } so callers can render a friendly empty state when
  // Devin runs in mock mode (the API returns 400 with a clear message).
  try {
    const items = await api("/api/devin/playbooks");
    return { items: Array.isArray(items) ? items : [], error: null };
  } catch (error) {
    return { items: [], error: error.message || String(error) };
  }
}

async function fetchSchedules() {
  // Same shape as fetchPlaybooks() so the trigger row can degrade gracefully
  // in mock mode (the API returns 400 with a clear message).
  try {
    const items = await api("/api/devin/schedules");
    return { items: Array.isArray(items) ? items : [], error: null };
  } catch (error) {
    return { items: [], error: error.message || String(error) };
  }
}

async function refreshAll() {
  // Observability is cross-repo: ask the backend for the global view rather
  // than the active-repo default. Per-repo numbers still live on the
  // Repositories tab.
  const [
    health,
    tasks,
    metrics,
    repoSettings,
    hints,
    triggers,
    playbooks,
    schedules,
  ] = await Promise.all([
    api("/api/health").catch(() => null),
    api("/api/tasks").catch(() => []),
    api("/api/metrics?repo=all").catch(() => null),
    api("/api/settings/repo").catch(() => null),
    fetchRepoHints(),
    api("/api/triggers").catch(() => []),
    fetchPlaybooks(),
    fetchSchedules(),
  ]);
  state.health = health;
  state.tasks = tasks || [];
  state.metrics = metrics;
  state.repoSettings = repoSettings;
  state.repoHints = hints;
  state.triggers = Array.isArray(triggers) ? triggers : [];
  state.playbooks = playbooks.items;
  state.playbooksError = playbooks.error;
  state.schedules = schedules.items;
  state.schedulesError = schedules.error;
  if (repoSettings) applyRepoSettingsToForm();
  renderRepoChips();
  renderHealth();
  renderTriggerRegistry();
  renderPlaybooks();
  renderOutputs();
  renderMetrics();
  renderObservabilityScope();

  ensureRepoTabsForActive();
  if (state.activeRepoTab) {
    await fetchRepoTabData(state.activeRepoTab);
  }
  renderRepoTabs();
  renderRepoTabContent();
}

/* ------------------------------------------------------------------ */
/* Devin schedule                                                     */
/* ------------------------------------------------------------------ */

let scheduleRequestInFlight = false;

async function createDevinSchedule() {
  if (scheduleRequestInFlight) return;
  scheduleRequestInFlight = true;
  console.log("Create Devin schedule clicked");
  const statusEl = document.querySelector("#schedule-status");
  if (statusEl) {
    statusEl.className = "schedule-status";
    statusEl.textContent = "Creating schedule...";
  }
  try {
    const schedule = await api("/api/devin/schedules/superset-maintenance", { method: "POST" });
    if (statusEl) {
      statusEl.classList.add("ok");
      statusEl.textContent = `Schedule ${schedule.enabled ? "enabled" : "created"} · ${schedule.frequency}`;
    }
    // Reflect the new schedule + persisted scheduled_session_id everywhere.
    await refreshAll();
  } catch (error) {
    console.error("Schedule creation failed", error);
    if (statusEl) {
      statusEl.classList.add("error");
      statusEl.textContent = error.message || "Schedule creation failed.";
    }
  } finally {
    scheduleRequestInFlight = false;
  }
}

window.createDevinSchedule = createDevinSchedule;

let scheduleSyncInFlight = false;

async function syncDevinSchedules() {
  if (scheduleSyncInFlight) return;
  scheduleSyncInFlight = true;
  const statusEl = document.querySelector("#schedule-status");
  if (statusEl) {
    statusEl.className = "schedule-status";
    statusEl.textContent = "Syncing with Devin schedules...";
  }
  try {
    const summary = await api("/api/devin/schedules/sync", { method: "POST" });
    state.scheduleSyncStatus = summary;
    if (statusEl) {
      statusEl.classList.add("ok");
      const parts = [`${summary.devin_schedules} on Devin`];
      if (summary.bound?.length) parts.push(`${summary.bound.length} bound`);
      if (summary.cleared?.length) parts.push(`${summary.cleared.length} cleared`);
      if (summary.unchanged?.length) parts.push(`${summary.unchanged.length} unchanged`);
      statusEl.textContent = `Sync · ${parts.join(", ")}.`;
    }
    await refreshAll();
  } catch (error) {
    console.error("Schedule sync failed", error);
    if (statusEl) {
      statusEl.classList.add("error");
      statusEl.textContent = error.message || "Schedule sync failed.";
    }
  } finally {
    scheduleSyncInFlight = false;
  }
}

window.syncDevinSchedules = syncDevinSchedules;

const runNowInFlight = new Set();

async function runScheduleNow(scheduleHandle, button) {
  if (!scheduleHandle) return;
  if (runNowInFlight.has(scheduleHandle)) return;
  runNowInFlight.add(scheduleHandle);
  const statusEl = document.querySelector("#schedule-status");
  if (statusEl) {
    statusEl.className = "schedule-status";
    statusEl.textContent = "Triggering run-now session...";
  }
  if (button) button.disabled = true;
  try {
    const task = await api(`/api/devin/schedules/${scheduleHandle}/run-now`, { method: "POST" });
    if (statusEl) {
      statusEl.classList.add("ok");
      const sessionLabel = task.devin_session_id ? `session ${task.devin_session_id}` : "session created";
      statusEl.textContent = `Run-now triggered · ${sessionLabel}`;
    }
    setActiveView("outputs");
    await refreshAll();
  } catch (error) {
    console.error("Run now failed", error);
    if (statusEl) {
      statusEl.classList.add("error");
      statusEl.textContent = error.message || "Run now failed.";
    }
  } finally {
    if (button) button.disabled = false;
    runNowInFlight.delete(scheduleHandle);
  }
}

window.runScheduleNow = runScheduleNow;

/* ------------------------------------------------------------------ */
/* Trigger registry CRUD                                              */
/* ------------------------------------------------------------------ */

function setTriggerEditStatus(message, ok) {
  const status = document.querySelector("#trigger-edit-status");
  if (!status) return;
  status.textContent = message || "";
  status.classList.remove("ok", "error");
  if (message) status.classList.add(ok ? "ok" : "error");
}

function refreshTriggerPlaybookPicker(currentType, selectedId) {
  const wrap = document.querySelector("#trigger-edit-playbook-wrap");
  const select = document.querySelector("#trigger-edit-playbook");
  const helper = document.querySelector("#trigger-edit-playbook-helper");
  if (!wrap || !select) return;
  wrap.removeAttribute("hidden");
  if (helper) {
    helper.textContent =
      currentType === "schedule"
        ? "Schedule triggers push the playbook id to Devin alongside a slim per-repo prompt. The Custom prompt override is appended after."
        : "Binding is recorded on the trigger. Schedule paths consume it automatically; other trigger types expose it for the control plane to read when they fire.";
  }
  const options = ['<option value="">(none)</option>'];
  for (const pb of state.playbooks || []) {
    const id = String(pb.playbook_id || "");
    const title = String(pb.title || id);
    const selected = selectedId && id === selectedId ? " selected" : "";
    options.push(`<option value="${escapeHtml(id)}"${selected}>${escapeHtml(title)}</option>`);
  }
  select.innerHTML = options.join("");
  select.value = selectedId || "";
}

function openCreateTriggerModal() {
  const modal = document.querySelector("#trigger-edit-modal");
  if (!modal) return;
  state.triggerEditMode = "create";
  document.querySelector("#trigger-edit-modal-title").textContent = "Add custom trigger";
  document.querySelector("#trigger-edit-helper").textContent =
    "Register a new trigger row in the registry. Custom triggers don't wire to live actions yet.";
  document.querySelector("#trigger-edit-original-slug").value = "";
  document.querySelector("#trigger-edit-slug").value = "";
  document.querySelector("#trigger-edit-name").value = "";
  document.querySelector("#trigger-edit-type").value = "manual";
  document.querySelector("#trigger-edit-spec").value = "";
  const newPromptEl = document.querySelector("#trigger-edit-prompt");
  if (newPromptEl) newPromptEl.value = "";
  document.querySelector("#trigger-edit-save").textContent = "Create trigger";
  refreshTriggerPlaybookPicker("manual", "");
  setTriggerEditStatus("");
  modal.classList.remove("hidden");
  modal.removeAttribute("hidden");
  setTimeout(() => document.querySelector("#trigger-edit-slug")?.focus(), 60);
}

function openEditTriggerModal(slug) {
  if (!slug) return;
  const trigger = (state.triggers || []).find((t) => t.slug === slug);
  if (!trigger) return;
  const modal = document.querySelector("#trigger-edit-modal");
  if (!modal) return;
  state.triggerEditMode = "edit";
  document.querySelector("#trigger-edit-modal-title").textContent = `Edit trigger · ${trigger.slug}`;
  document.querySelector("#trigger-edit-helper").textContent = trigger.builtin
    ? "Built-in trigger. Renaming the slug here is allowed but may affect bookmarks."
    : "Update the trigger registry entry. Changes persist server-side.";
  document.querySelector("#trigger-edit-original-slug").value = trigger.slug;
  document.querySelector("#trigger-edit-slug").value = trigger.slug;
  document.querySelector("#trigger-edit-name").value = trigger.name || "";
  document.querySelector("#trigger-edit-type").value = trigger.type || "manual";
  document.querySelector("#trigger-edit-spec").value = trigger.spec || "";
  const editPromptEl = document.querySelector("#trigger-edit-prompt");
  if (editPromptEl) editPromptEl.value = trigger.prompt || "";
  document.querySelector("#trigger-edit-save").textContent = "Save trigger";
  refreshTriggerPlaybookPicker(trigger.type || "manual", trigger.playbook_id || "");
  setTriggerEditStatus("");
  modal.classList.remove("hidden");
  modal.removeAttribute("hidden");
  setTimeout(() => document.querySelector("#trigger-edit-name")?.focus(), 60);
}

function closeEditTriggerModal() {
  const modal = document.querySelector("#trigger-edit-modal");
  if (!modal) return;
  modal.classList.add("hidden");
  modal.setAttribute("hidden", "hidden");
  setTriggerEditStatus("");
}

async function saveTriggerEdit() {
  const original = document.querySelector("#trigger-edit-original-slug").value;
  const slug = document.querySelector("#trigger-edit-slug").value.trim();
  const name = document.querySelector("#trigger-edit-name").value.trim();
  const type = document.querySelector("#trigger-edit-type").value;
  const spec = document.querySelector("#trigger-edit-spec").value;
  const playbookSelect = document.querySelector("#trigger-edit-playbook");
  const playbookValue = playbookSelect?.value || "";
  const promptEl = document.querySelector("#trigger-edit-prompt");
  const promptValue = promptEl ? promptEl.value : "";
  if (!slug || !name) {
    setTriggerEditStatus("Slug and name are required.", false);
    return;
  }
  const saveBtn = document.querySelector("#trigger-edit-save");
  if (saveBtn) saveBtn.disabled = true;
  try {
    if (state.triggerEditMode === "create") {
      const payload = { slug, name, type, spec, kind: "custom" };
      if (playbookValue) payload.playbook_id = playbookValue;
      if (promptValue) payload.prompt = promptValue;
      await api("/api/triggers", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setTriggerEditStatus("Created.", true);
    } else {
      const payload = {
        slug,
        name,
        type,
        spec,
        // Explicit null on the picker clears the binding; empty prompt clears
        // the override. Always sending both keeps Save deterministic.
        playbook_id: playbookValue || null,
        prompt: promptValue,
      };
      await api(`/api/triggers/${encodeURIComponent(original)}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      });
      setTriggerEditStatus("Saved.", true);
    }
    await refreshAll();
    setTimeout(closeEditTriggerModal, 400);
  } catch (error) {
    setTriggerEditStatus(error.message || "Save failed.", false);
  } finally {
    if (saveBtn) saveBtn.disabled = false;
  }
}

async function deleteTriggerSlug(slug) {
  if (!slug) return;
  const trigger = (state.triggers || []).find((t) => t.slug === slug);
  const label = trigger?.name ? `"${trigger.name}" (${slug})` : slug;
  if (!window.confirm(`Delete trigger ${label}? This cannot be undone.`)) return;
  try {
    await api(`/api/triggers/${encodeURIComponent(slug)}`, { method: "DELETE" });
    await refreshAll();
  } catch (error) {
    alert(`Delete failed: ${error.message || error}`);
  }
}

/* ------------------------------------------------------------------ */
/* Modal handling                                                     */
/* ------------------------------------------------------------------ */

function openTriggerModal() {
  const modal = document.querySelector("#trigger-modal");
  if (!modal) return;
  modal.classList.remove("hidden");
  modal.removeAttribute("hidden");
}

function closeTriggerModal() {
  const modal = document.querySelector("#trigger-modal");
  if (!modal) return;
  modal.classList.add("hidden");
  modal.setAttribute("hidden", "hidden");
}

/* ------------------------------------------------------------------ */
/* Event wiring                                                       */
/* ------------------------------------------------------------------ */

document.querySelectorAll(".cp-nav-item").forEach((el) => {
  el.addEventListener("click", () => setActiveView(el.dataset.view));
});

document.querySelectorAll(".cp-pill").forEach((el) => {
  el.addEventListener("click", () => setTriggerFilter(el.dataset.filter));
});

document.querySelector("#add-trigger")?.addEventListener("click", openTriggerModal);
document.querySelector("#sync-schedules")?.addEventListener("click", () => {
  void syncDevinSchedules();
});
document.querySelector("#trigger-modal-close")?.addEventListener("click", closeTriggerModal);
document.querySelector("#trigger-modal")?.addEventListener("click", (event) => {
  if (event.target === event.currentTarget) closeTriggerModal();
});

document.querySelectorAll("#trigger-modal .cp-option").forEach((el) => {
  el.addEventListener("click", async () => {
    const action = el.dataset.action;
    closeTriggerModal();
    if (action === "schedule") {
      await createDevinSchedule();
    } else if (action === "sync") {
      await runGithubSync().catch(() => {});
    } else if (action === "webhook") {
      setActiveView("repositories");
    } else if (action === "custom") {
      openCreateTriggerModal();
    }
  });
});

document.querySelector("#trigger-edit-modal-close")?.addEventListener("click", closeEditTriggerModal);
document.querySelector("#trigger-edit-modal")?.addEventListener("click", (event) => {
  if (event.target === event.currentTarget) closeEditTriggerModal();
});
document.querySelector("#trigger-edit-save")?.addEventListener("click", saveTriggerEdit);
document.querySelector("#trigger-edit-type")?.addEventListener("change", (event) => {
  const select = document.querySelector("#trigger-edit-playbook");
  refreshTriggerPlaybookPicker(event.target.value, select?.value || "");
});

document.querySelector("#sync-github")?.addEventListener("click", () => {
  runGithubSync().catch(() => {});
});

document.querySelector("#reset-demo")?.addEventListener("click", async () => {
  try {
    await api("/api/actions/reset", { method: "POST" });
    await refreshAll();
  } catch (error) {
    console.error(error);
  }
});

document.querySelector("#add-playbook")?.addEventListener("click", openCreatePlaybookModal);
document.querySelector("#refresh-playbooks")?.addEventListener("click", refreshAll);
document.querySelector("#playbook-edit-modal-close")?.addEventListener("click", closePlaybookEditModal);
document.querySelector("#playbook-edit-modal")?.addEventListener("click", (event) => {
  if (event.target === event.currentTarget) closePlaybookEditModal();
});
document.querySelector("#playbook-edit-save")?.addEventListener("click", savePlaybookEdit);

document.querySelector("#refresh-tasks")?.addEventListener("click", refreshAll);
document.querySelector("#refresh-github")?.addEventListener("click", refreshActiveRepoTab);
document.querySelector("#refresh-observability")?.addEventListener("click", () => {
  void refreshObservability({ force: true });
});
document.querySelector("#make-repo-active")?.addEventListener("click", () => {
  void makeCurrentRepoTabActive();
});
document.querySelector("#add-repo-tab")?.addEventListener("click", addRepoTab);

document.querySelector("#save-repo-settings")?.addEventListener("click", saveRepoSettings);
document.querySelector("#load-my-repos")?.addEventListener("click", loadMyReposPicker);
document.querySelector("#repo-modal-close")?.addEventListener("click", closeRepoModal);
document.querySelector("#repo-modal")?.addEventListener("click", (event) => {
  if (event.target === event.currentTarget) closeRepoModal();
});

const repoSearchInput = document.querySelector("#repo-search");
if (repoSearchInput) {
  repoSearchInput.addEventListener("input", () => {
    clearTimeout(repoSearchTimer);
    const q = repoSearchInput.value.trim();
    if (q.length < 2) {
      setDropdownVisible(false);
      return;
    }
    repoSearchTimer = setTimeout(() => runRepoSearch(q), 380);
  });
}

document.addEventListener("click", (event) => {
  const wrap = document.querySelector(".repo-search-wrap");
  if (wrap && !wrap.contains(event.target)) setDropdownVisible(false);
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    closeTriggerModal();
    closeEditTriggerModal();
    closeRepoModal();
    closePlaybookEditModal();
  }
});

setActiveView("trigger");
setTriggerFilter("all");

refreshAll().catch((error) => {
  console.error(error);
  const pill = document.querySelector("#health-pill");
  if (pill) pill.textContent = "API error";
});

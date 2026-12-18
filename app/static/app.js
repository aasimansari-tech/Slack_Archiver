const state = {
  offset: 0,
  limit: 20,
  total: 0,
};

const el = (id) => document.getElementById(id);

function showToast(message) {
  const toast = el("toast");
  toast.textContent = message;
  toast.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => toast.classList.add("hidden"), 3200);
}

function getOwnerHeaders() {
  const token = el("ownerTokenInput").value.trim();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

function formatEpoch(epoch) {
  if (!epoch) return "";
  return new Date(epoch * 1000).toLocaleString();
}

async function fetchHealth() {
  const res = await fetch("/health");
  const data = await res.json();
  el("statWorkspaces").textContent = data.workspaces;
  el("statChannels").textContent = data.channels;
  el("statMessages").textContent = data.archived_messages;

  const badge = el("workerBadge");
  badge.textContent = data.worker_running ? "Worker: Running" : "Worker: Idle";
  badge.className = `status-pill ${data.worker_running ? "online" : "offline"}`;
}

async function fetchChannels() {
  const res = await fetch("/api/v1/channels");
  const channels = await res.json();

  el("channelCountLabel").textContent = `${channels.length} channel${channels.length === 1 ? "" : "s"}`;

  const select = el("filterChannel");
  const currentValue = select.value;
  select.innerHTML = '<option value="">All channels</option>';
  channels.forEach((ch) => {
    const opt = document.createElement("option");
    opt.value = ch.id;
    opt.textContent = `#${ch.name}`;
    select.appendChild(opt);
  });
  select.value = currentValue;

  const container = el("channelsList");
  if (!channels.length) {
    container.innerHTML = '<p class="empty-state">No channels discovered yet. Load demo data or connect Slack.</p>';
    return;
  }

  container.innerHTML = "";
  channels.forEach((ch) => {
    const item = document.createElement("div");
    item.className = "channel-item";

    const meta = document.createElement("div");
    meta.className = "channel-meta";

    const title = document.createElement("div");
    title.className = "channel-name";
    title.textContent = `${ch.is_private ? "🔒" : "#"} ${ch.name}`;

    const sub = document.createElement("div");
    sub.className = "channel-sub";
    const status = ch.checkpoint?.status || "idle";
    const lastTs = ch.checkpoint?.last_saved_ts ? `ts ${ch.checkpoint.last_saved_ts}` : "not synced yet";
    sub.innerHTML = `<span class="badge ${status === "error" ? "error" : ""}">${status}</span> · ${lastTs}`;

    meta.appendChild(title);
    meta.appendChild(sub);

    const toggleBtn = document.createElement("button");
    toggleBtn.type = "button";
    toggleBtn.className = `btn ${ch.sync_enabled ? "btn-secondary" : "btn-ghost"}`;
    toggleBtn.textContent = ch.sync_enabled ? "Sync On" : "Sync Off";
    toggleBtn.addEventListener("click", () => toggleChannelSync(ch.id, !ch.sync_enabled));

    item.appendChild(meta);
    item.appendChild(toggleBtn);
    container.appendChild(item);
  });
}

async function toggleChannelSync(channelId, syncEnabled) {
  const res = await fetch(`/api/v1/channels/${encodeURIComponent(channelId)}/sync`, {
    method: "PATCH",
    headers: {
      "Content-Type": "application/json",
      ...getOwnerHeaders(),
    },
    body: JSON.stringify({ sync_enabled: syncEnabled }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    showToast(err.detail || `Failed (${res.status}): Workspace Owner token required`);
    return;
  }
  showToast(`Channel sync ${syncEnabled ? "enabled" : "disabled"}`);
  await fetchChannels();
}

async function fetchMessages() {
  const params = new URLSearchParams({
    limit: String(state.limit),
    offset: String(state.offset),
  });

  const query = el("filterQuery").value.trim();
  const channelId = el("filterChannel").value;
  const startTs = el("filterStart").value.trim();
  const endTs = el("filterEnd").value.trim();

  if (query) params.set("query", query);
  if (channelId) params.set("channel_id", channelId);
  if (startTs) params.set("start_ts", startTs);
  if (endTs) params.set("end_ts", endTs);

  const res = await fetch(`/api/v1/messages?${params.toString()}`);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    showToast(err.detail || "Invalid search filter");
    return;
  }

  const data = await res.json();
  state.total = data.total;
  el("messageCountLabel").textContent = `${data.total} result${data.total === 1 ? "" : "s"}`;

  const list = el("messagesList");
  if (!data.items.length) {
    list.innerHTML = '<p class="empty-state">No archived messages match your filter.</p>';
  } else {
    list.innerHTML = "";
    data.items.forEach((msg) => {
      const card = document.createElement("article");
      card.className = "message-card";

      const header = document.createElement("div");
      header.className = "message-header";

      const author = document.createElement("span");
      author.className = "message-author";
      author.textContent = `${msg.user_id || "system"} · ${msg.channel_id}`;

      const time = document.createElement("span");
      time.className = "message-time";
      time.textContent = formatEpoch(msg.ts_epoch);

      header.appendChild(author);
      header.appendChild(time);

      const body = document.createElement("p");
      body.className = "message-text";
      body.textContent = msg.text;

      card.appendChild(header);
      card.appendChild(body);
      list.appendChild(card);
    });
  }

  const currentPage = Math.floor(state.offset / state.limit) + 1;
  const totalPages = Math.max(1, Math.ceil(state.total / state.limit));
  el("pageIndicator").textContent = `Page ${currentPage} of ${totalPages}`;
  el("btnPrevPage").disabled = state.offset === 0;
  el("btnNextPage").disabled = state.offset + state.limit >= state.total;
}

async function verifyOwner() {
  const res = await fetch("/api/v1/auth/me", { headers: getOwnerHeaders() });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    el("ownerStatus").textContent = err.detail || "Verification failed";
    showToast(err.detail || "Owner verification failed");
    return;
  }
  const user = await res.json();
  el("ownerStatus").textContent = `Verified Owner: ${user.user_id} (${user.team_id})`;
  showToast("Workspace Owner verified");
}

async function triggerSyncNow() {
  const res = await fetch("/api/v1/channels/sync-now", {
    method: "POST",
    headers: getOwnerHeaders(),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    showToast(err.detail || "Sync trigger requires Workspace Owner token");
    return;
  }
  const stats = await res.json();
  showToast(`Synced ${stats.channels_synced} channels, saved ${stats.messages_saved} messages`);
  await refreshAll();
}

async function exportData(format) {
  const params = new URLSearchParams({ format });
  const channelId = el("filterChannel").value;
  if (channelId) params.set("channel_id", channelId);

  const res = await fetch(`/api/v1/export?${params.toString()}`, {
    headers: getOwnerHeaders(),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    showToast(err.detail || "Export requires Workspace Owner token");
    return;
  }

  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `slack_archive.${format}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

async function seedDemoData() {
  const res = await fetch("/api/v1/demo/seed", { method: "POST" });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    showToast(err.detail || "Demo seed unavailable");
    return;
  }
  const data = await res.json();
  showToast(`Loaded demo workspace (${data.messages_added} new messages)`);
  await refreshAll();
}

async function refreshAll() {
  await Promise.all([fetchHealth(), fetchChannels(), fetchMessages()]);
}

el("searchForm").addEventListener("submit", (e) => {
  e.preventDefault();
  state.offset = 0;
  fetchMessages();
});

el("btnPrevPage").addEventListener("click", () => {
  state.offset = Math.max(0, state.offset - state.limit);
  fetchMessages();
});

el("btnNextPage").addEventListener("click", () => {
  state.offset += state.limit;
  fetchMessages();
});

el("btnRefresh").addEventListener("click", refreshAll);
el("btnSeedDemo").addEventListener("click", seedDemoData);
el("btnVerifyOwner").addEventListener("click", verifyOwner);
el("btnSyncNow").addEventListener("click", triggerSyncNow);
el("btnExportJson").addEventListener("click", () => exportData("json"));
el("btnExportCsv").addEventListener("click", () => exportData("csv"));

refreshAll();

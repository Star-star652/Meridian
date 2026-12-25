"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const storage = {
    get(key, fallback = "") { try { return sessionStorage.getItem(key) ?? fallback; } catch { return fallback; } },
    set(key, value) { try { sessionStorage.setItem(key, value); } catch {} },
    remove(key) { try { sessionStorage.removeItem(key); } catch {} },
  };
  let token = storage.get("ambient-calendar-token");
  let state = null;
  let filter = "active";
  let timezone = "Asia/Shanghai";
  let polling = false;
  let pollTimer;
  let authPaused = false;
  let soundEnabled = false;
  let audioContext = null;
  let firstState = true;
  let editingItem = null;
  let initialReminderValue = "";
  let reminderEdited = false;
  let pttIntent = false;
  let pttStarting = false;
  let pttStarted = false;
  let pttStopping = false;
  let browserAudio = null;
  let displayedAudio = {};
  const pendingActions = new Set();
  const signatures = {};
  let seenNotifications;
  try { seenNotifications = new Set(JSON.parse(storage.get("ambient-calendar-seen", "[]"))); } catch { seenNotifications = new Set(); }

  const examples = {
    schedule: { text: "五分钟后{user}要讨论项目，持续十分钟。", mode: "passive" },
    reschedule: { text: "刚才的讨论推迟两分钟。", mode: "passive" },
    chatter: { text: "小王周五有考试。", mode: "passive" },
    reminder: { text: "刚才的讨论提前一分钟提醒我。", mode: "ptt" },
    task: { text: "明晚八点前我要提交小组报告。", mode: "ptt" },
  };
  const labels = {
    sync: { local_only: "仅保存在本地", pending: "待同步", synced: "已同步", error: "同步失败" },
    transcript: { queued: "等待处理", pending: "等待处理", received: "已接收", processing: "处理中", dispatched: "已派发 · 等待回传", completed: "已处理", done: "已处理", processed: "已处理", ignored: "未形成事项", needs_clarification: "待明确", error: "处理失败", failed: "处理失败" },
    action: { create: "新增", created: "新增", update: "更新", updated: "更新", cancel: "取消", cancelled: "取消", complete: "完成", completed: "完成", undo: "撤销", reminder: "提醒", sync: "同步" },
  };

  function node(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined && text !== null) el.textContent = String(text);
    return el;
  }
  function badge(text, type = "neutral") { return node("span", `badge badge-${type}`, text); }
  function empty(title, detail, extra = "") {
    const el = node("div", `empty-state ${extra}`);
    el.append(node("p", "", title));
    if (detail) el.append(node("small", "", detail));
    return el;
  }
  function button(text, className, handler) {
    const el = node("button", className, text); el.type = "button"; el.addEventListener("click", handler); return el;
  }
  function showToast(message, error = false) {
    const el = node("div", `toast${error ? " error" : ""}`, message);
    $("toast-region").append(el);
    setTimeout(() => el.remove(), error ? 7000 : 4200);
  }
  function setError(id, text) { $(id).textContent = text || ""; $(id).hidden = !text; }
  function connection(online, message) {
    const el = $("connection-status"); el.className = `connection ${online ? "online" : "offline"}`;
    el.replaceChildren(node("span"), document.createTextNode(message));
  }
  function asArray(value) { return Array.isArray(value) ? value : []; }
  function sorted(rows, key) { return [...rows].sort((a, b) => (Date.parse(b[key]) || 0) - (Date.parse(a[key]) || 0)); }
  function date(value, short = false) {
    if (!value) return "未设置";
    const d = new Date(value);
    if (Number.isNaN(d.getTime())) return String(value);
    try { return new Intl.DateTimeFormat("zh-CN", { timeZone: timezone, ...(short ? {} : { month: "numeric", day: "numeric" }), hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(d); }
    catch { return d.toLocaleString("zh-CN"); }
  }
  function timeElement(value) {
    const el = node("time", "", date(value, true)); if (value) { el.dateTime = value; el.title = date(value); } return el;
  }
  function localParts(value) {
    const d = new Date(value);
    if (Number.isNaN(d.getTime())) return null;
    const parts = new Intl.DateTimeFormat("en-CA", { timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }).formatToParts(d);
    return Object.fromEntries(parts.map((p) => [p.type, p.value]));
  }
  function toInput(value) {
    if (!value) return "";
    try { const p = localParts(value); return p ? `${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}:${p.second}` : ""; } catch { return ""; }
  }
  function fromInput(value) {
    if (!value) return null;
    const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(value);
    if (!m) throw new Error("请输入完整的日期和时间。");
    const desired = Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +(m[6] || 0));
    let guess = desired;
    for (let i = 0; i < 4; i++) {
      const p = localParts(guess);
      const actual = Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second);
      const difference = desired - actual; guess += difference;
      if (!difference) return new Date(guess).toISOString();
    }
    throw new Error(`该时间在 ${timezone} 中不存在，请重新选择。`);
  }
  function openToken(required = false) {
    $("access-token").value = token;
    $("token-description").textContent = required ? "服务要求访问令牌。请输入开发板服务配置的令牌；它只会保存在当前标签页的会话中。" : "如果服务启用了访问保护，请输入访问令牌。仅保存在当前标签页的会话中。";
    if (!$("token-dialog").open) $("token-dialog").showModal();
  }
  async function api(path, method = "GET", body, options = {}) {
    const headers = { Accept: "application/json" };
    if (token) headers.Authorization = `Bearer ${token}`;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    let response;
    try { response = await fetch(path, { method, headers, ...(body === undefined ? {} : { body: JSON.stringify(body) }), cache: "no-store", ...options }); }
    catch { throw new Error("暂时无法连接开发板，请检查网络和服务状态。"); }
    let data;
    try { data = await response.json(); } catch { data = {}; }
    if (response.status === 401) {
      authPaused = true; connection(false, "需要验证");
      browserAudio?.stop("访问验证失效，录音已停止。请重新连接后手动开启。");
      if (token) setError("token-error", "令牌无效或已失效，请重新输入。");
      openToken(true);
    }
    if (!response.ok) {
      const detail = typeof data.detail === "string" ? data.detail : response.status === 409 ? "事项已有新版本，请刷新后重新操作。" : `操作未完成（${response.status}）。`;
      const error = new Error(detail); error.status = response.status; throw error;
    }
    return data;
  }
  async function action(key, path, method = "POST", body = {}, successMessage) {
    if (pendingActions.has(key)) return;
    pendingActions.add(key);
    try { const result = await api(path, method, body); if (successMessage) showToast(successMessage); await refresh(); return result; }
    catch (error) { if (error.status !== 401) showToast(error.message, true); }
    finally { pendingActions.delete(key); }
  }

  function renderIntegration(s) {
    const integration = s.integration || {};
    const engine = integration.engine || s.settings?.engine || "unknown";
    const calendar = integration.calendar_mode || s.settings?.calendar_mode || "unknown";
    const isDemo = engine === "demo";
    $("engine-status").textContent = isDemo ? "演示 · 非 AI" : integration.openclaw_configured ? "OpenClaw 已配置" : "AI 未连接";
    $("engine-status").className = `badge badge-${isDemo ? "demo" : integration.openclaw_configured ? "success" : "warning"}`;
    const google = calendar === "google" && integration.google_configured;
    $("calendar-status").textContent = google ? "Google 已配置" : "本地日程";
    $("calendar-status").className = `badge badge-${google ? "success" : "neutral"}`;
    $("integration-note").textContent = isDemo ? "规则解析，仅支持部分句型，不调用 AI。" : "转写交给 OpenClaw 配置的 AI；同步结果见事项。";
    if (engine === "deepseek") {
      $("engine-status").textContent = "DeepSeek Flash · API";
      $("engine-status").className = "badge badge-success";
      $("integration-note").textContent = integration.warning;
    }
    $("demo-reminder-button").hidden = !isDemo;
    $("sync-button").disabled = !google || pendingActions.has("sync");
    setError("page-alert", [integration.last_error, integration.led_error].filter(Boolean).join(" · "));
  }
  function renderAudio(audio = {}) {
    displayedAudio = audio;
    const browserMode = audio.input === "browser";
    $("audio-input-note").textContent = browserMode ? "本机采音，经 SSH 隧道交给开发板；切到后台即停止。" : "使用开发板 USB 麦克风。";
    $("ptt-button").setAttribute("aria-label", browserMode ? "按住说话，使用本机麦克风并发送到开发板" : "按住说话，使用开发板麦克风");
    $("audio-transfer").textContent = "";
    $("audio-transfer").hidden = true;
    if (browserMode) {
      const local = browserAudio?.snapshot() || {};
      if (!audio.enabled && (local.ambient || local.ptt || local.recording)) { browserAudio.stop("板端语音已关闭，录音已停止。"); return; }
      const unsupported = window.AmbientBrowserAudio ? window.AmbientBrowserAudio.availability() : "网页采音模块尚未加载，请刷新页面。";
      const ready = !!audio.enabled && audio.available !== false && !unsupported;
      $("ambient-toggle").checked = !!local.ambient;
      $("ambient-toggle").disabled = !ready && !local.ambient;
      $("audio-status").textContent = !audio.enabled ? "语音未连接" : local.starting ? "等待授权" : local.ptt ? "录音中" : local.ambient && local.recording ? "环境监听中" : !ready ? "语音未就绪" : "语音就绪";
      $("audio-dot").className = `status-dot${local.error || audio.error ? " error" : local.recording ? " online" : ""}`;
      $("ptt-button").classList.toggle("is-recording", !!local.ptt);
      $("ptt-button").disabled = !ready && !local.ptt;
      $("ptt-label").textContent = local.ptt ? local.starting ? "授权中，松开可取消" : "正在听，请松开" : "按住说话";
      const recent = asArray(state?.audio_uploads)[0];
      const uploadLabels = { queued: "等待转写", processing: "转写中", empty: "未识别到语音", failed: "转写失败", interrupted: "转写中断，请重新录制" };
      const transfer = local.queued ? `上传中 · ${local.queued} 段` : recent ? uploadLabels[recent.status] || "" : "";
      $("audio-transfer").textContent = transfer;
      $("audio-transfer").hidden = !transfer;
      setError("audio-error", [...new Set([local.error, audio.error, audio.enabled ? audio.availability_error : "", audio.enabled ? unsupported : "", local.warning, recent?.error].filter(Boolean))].join(" · "));
      return;
    }
    if (browserAudio?.snapshot().recording || browserAudio?.snapshot().starting) browserAudio.stop("输入方式已改变，已停止本机录音。");
    $("ambient-toggle").checked = !!audio.ambient;
    $("ambient-toggle").disabled = !audio.available || pendingActions.has("ambient");
    $("audio-status").textContent = audio.error ? "语音异常" : !audio.available ? "语音未连接" : audio.ptt || pttIntent ? "录音中" : audio.ambient ? "环境监听中" : "语音就绪";
    $("audio-dot").className = `status-dot${audio.error ? " error" : audio.available ? " online" : ""}`;
    const recording = pttIntent || pttStarting || pttStarted || !!audio.ptt;
    $("ptt-button").classList.toggle("is-recording", recording);
    $("ptt-button").disabled = !audio.available && !recording;
    $("ptt-label").textContent = pttStopping ? "正在提交" : recording ? "正在听，请松开" : "按住说话";
    setError("audio-error", [...new Set([audio.error, audio.availability_error, audio.warning].filter(Boolean))].join(" · "));
  }
  function listChanged(key, data) {
    const signature = JSON.stringify(data);
    if (signatures[key] === signature) return false;
    signatures[key] = signature; return true;
  }
  function renderItems(items, force = false) {
    if (!force && !listChanged("items", [items, filter, timezone])) return;
    signatures.items = JSON.stringify([items, filter, timezone]);
    const openSources = new Set([...$("items-list").querySelectorAll("details[open]")].map((el) => el.dataset.id));
    const visible = items.filter((item) => filter === "all" || (filter === "pending" ? item.status === "needs_clarification" : ["active", "needs_clarification"].includes(item.status)));
    visible.sort((a, b) => (Date.parse(a.start_at || a.due_at) || Infinity) - (Date.parse(b.start_at || b.due_at) || Infinity));
    const fragment = document.createDocumentFragment();
    for (const item of visible) {
      const active = ["active", "needs_clarification"].includes(item.status);
      const card = node("article", `item-card${active ? "" : " item-inactive"}${item.status === "needs_clarification" ? " needs-clarification" : ""}`);
      const badges = node("div", "item-badges");
      badges.append(badge(item.kind === "task" ? "任务" : "活动", item.kind === "task" ? "purple" : "blue"));
      if (item.status !== "active") badges.append(badge(({ needs_clarification: "待明确", completed: "已完成", cancelled: "已取消" })[item.status] || item.status, item.status === "needs_clarification" ? "warning" : "neutral"));
      if (item.sync_status !== "local_only") {
        const sync = badge(labels.sync[item.sync_status] || "同步状态未知", ({ synced: "success", error: "error", pending: "warning" })[item.sync_status] || "neutral"); sync.classList.add("sync-badge"); badges.append(sync);
      }
      card.append(badges, node("h3", "", item.title || "未命名事项"));
      let when = item.kind === "task" ? item.due_at ? `截止 ${date(item.due_at)}` : "截止时间待明确" : item.start_at ? `${date(item.start_at)}${item.end_at ? ` — ${date(item.end_at)}` : " · 结束时间待明确"}` : "活动时间待明确";
      card.append(node("p", "item-time", `◷  ${when}`));
      if (item.remind_at) card.append(node("p", "item-reminder", `提醒 ${date(item.remind_at)}`));
      if (item.sync_error) card.append(node("p", "inline-error", item.sync_error));
      if (item.source_text) {
        const details = node("details", "item-source"); details.dataset.id = String(item.id); details.open = openSources.has(String(item.id));
        details.append(node("summary", "", "来源"), node("p", "", item.source_text)); card.append(details);
      }
      if (active) {
        const actions = node("div", "item-actions");
        actions.append(button("编辑", "text-button", () => openItem(item)));
        actions.append(button("完成", "text-button success", () => action(`complete-${item.id}`, `/api/items/${encodeURIComponent(item.id)}/complete`, "POST", { expected_version: item.version }, "已完成")));
        actions.append(button("取消", "text-button danger", () => action(`cancel-${item.id}`, `/api/items/${encodeURIComponent(item.id)}/cancel`, "POST", { expected_version: item.version }, "已取消")));
        card.append(actions);
      }
      fragment.append(card);
    }
    if (!visible.length) fragment.append(empty("暂无事项"));
    $("items-list").replaceChildren(fragment);
  }
  function renderTranscripts(rows) {
    $("transcript-count").textContent = rows.length;
    if (!listChanged("transcripts", [rows, timezone])) return;
    const fragment = document.createDocumentFragment();
    for (const row of sorted(rows, "recorded_at").slice(0, 30)) {
      const card = node("article", "transcript"); const meta = node("div", "transcript-meta");
      meta.append(badge(row.mode === "ptt" ? "主动" : "被动", row.mode === "ptt" ? "purple" : "neutral"), node("span", "subtle", labels.transcript[row.status] || row.status || "已接收"), timeElement(row.recorded_at));
      card.append(meta, node("p", "transcript-text", row.text));
      const result = typeof row.result === "string" ? row.result : row.result?.message || row.result?.summary;
      if (result && typeof result === "string") card.append(node("p", "transcript-result", result));
      if (row.error) card.append(node("p", "inline-error", row.error));
      if (["error", "dispatched"].includes(row.status)) {
        const retry = button("重试", "text-button", () => action(`retry-${row.id}`, `/api/transcripts/${encodeURIComponent(row.id)}/retry`, "POST", {}, "已重新提交"));
        retry.title = "沿用同一条语句记录，由服务端防止重复创建事项。";
        card.append(retry);
      }
      fragment.append(card);
    }
    if (!rows.length) fragment.append(empty("暂无记录"));
    const scroll = $("transcript-list").scrollTop; $("transcript-list").replaceChildren(fragment); $("transcript-list").scrollTop = scroll;
  }
  function renderHistory(rows) {
    $("history-count").textContent = `${rows.length} 条`;
    if (!listChanged("history", [rows, timezone])) return;
    const fragment = document.createDocumentFragment();
    for (const row of sorted(rows, "created_at").slice(0, 50)) {
      const entry = node("article", "history-entry"); const top = node("div", "history-top");
      top.append(node("span", "history-action", labels.action[row.action] || "变更"), timeElement(row.created_at));
      entry.append(top, node("p", "", row.summary || "事项状态已更新"));
      if (row.can_undo) entry.append(button("撤销", "text-button", () => action(`undo-${row.id}`, `/api/history/${encodeURIComponent(row.id)}/undo`, "POST", {}, "已撤销")));
      fragment.append(entry);
    }
    if (!rows.length) fragment.append(empty("暂无变更"));
    const scroll = $("history-list").scrollTop; $("history-list").replaceChildren(fragment); $("history-list").scrollTop = scroll;
  }
  function isAcknowledged(notification) { return !!(notification.acknowledged ?? notification.ack); }
  function playChime() {
    if (!soundEnabled || !audioContext || audioContext.state !== "running") return;
    try {
      [660, 880].forEach((frequency, i) => {
        const oscillator = audioContext.createOscillator(); const gain = audioContext.createGain();
        const t = audioContext.currentTime + i * 0.23; oscillator.type = "sine"; oscillator.frequency.value = frequency;
        gain.gain.setValueAtTime(0, t); gain.gain.linearRampToValueAtTime(0.045, t + 0.025); gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.35);
        oscillator.connect(gain); gain.connect(audioContext.destination); oscillator.start(t); oscillator.stop(t + 0.36);
        oscillator.onended = () => { oscillator.disconnect(); gain.disconnect(); };
      });
    } catch {}
  }
  function renderNotifications(rows) {
    const notificationSection = document.getElementById("notifications-section");
    if (notificationSection) notificationSection.hidden = !rows.some((row) => !isAcknowledged(row));
    let shouldChime = false;
    for (const row of rows) {
      if (!seenNotifications.has(String(row.id))) {
        if (!firstState && !isAcknowledged(row)) shouldChime = true;
        seenNotifications.add(String(row.id));
      }
    }
    storage.set("ambient-calendar-seen", JSON.stringify([...seenNotifications].slice(-300)));
    if (shouldChime) playChime();
    if (!listChanged("notifications", [rows, timezone])) return;
    const fragment = document.createDocumentFragment();
    const ordered = sorted(rows.filter((row) => !isAcknowledged(row)), "created_at");
    for (const row of ordered.slice(0, 30)) {
      const acknowledged = isAcknowledged(row); const card = node("article", `notification-card${acknowledged ? " acknowledged" : ""}`);
      card.append(node("h4", "", row.title || "日程提醒"), node("p", "", row.message || "有一项安排需要你留意。"));
      const footer = node("div", "notification-footer"); footer.append(timeElement(row.due_at || row.created_at));
      if (acknowledged) footer.append(node("span", "subtle", "已确认"));
      else {
        const ack = button("我知道了", "text-button", () => action(`ack-${row.id}`, `/api/notifications/${encodeURIComponent(row.id)}/ack`, "POST", {}));
        ack.title = "确认提醒，不会将任务标记完成"; footer.append(ack);
      }
      card.append(footer); fragment.append(card);
    }
    if (!ordered.length) fragment.append(empty("暂无提醒"));
    $("notifications-list").replaceChildren(fragment);
  }
  function render(s) {
    state = s;
    const requestedTimezone = s.settings?.timezone || "Asia/Shanghai";
    try { new Intl.DateTimeFormat("zh-CN", { timeZone: requestedTimezone }); timezone = requestedTimezone; } catch { timezone = "Asia/Shanghai"; }
    const items = asArray(s.items); const notifications = asArray(s.notifications);
    $("context-label").textContent = s.settings?.user_name || "我的日程";
    $("transcript-text").placeholder = `例如：五分钟后${s.settings?.user_name || "小陈"}讨论项目。`;
    $("count-active").textContent = items.filter((i) => i.status === "active").length;
    $("count-pending").textContent = items.filter((i) => i.status === "needs_clarification").length;
    $("count-sync").textContent = items.filter((i) => i.sync_status === "pending" || i.sync_status === "error").length;
    $("count-notifications").textContent = notifications.filter((n) => !isAcknowledged(n)).length;
    renderIntegration(s); renderAudio(s.audio); renderItems(items); renderTranscripts(asArray(s.transcripts)); renderHistory(asArray(s.history)); renderNotifications(notifications);
    firstState = false;
    $("updated-at").textContent = `最近更新 ${date(new Date().toISOString(), true)}`;
    connection(true, "已连接");
  }
  async function refresh() {
    if (polling || authPaused) return;
    polling = true;
    try { render(await api("/api/state")); }
    catch (error) {
      if (error.status !== 401) { connection(false, "连接中断"); setError("page-alert", error.message); }
    }
    finally { polling = false; }
  }
  async function poll() { await refresh(); pollTimer = setTimeout(poll, 1500); }

  async function startPtt(event) {
    if (event) event.preventDefault();
    if (state?.audio?.input === "browser") {
      if (!state.audio.enabled) return;
      try { await getBrowserAudio().startPtt(); } catch (error) { showToast(error.message, true); }
      return;
    }
    if (pttIntent || pttStarting || pttStopping || !state?.audio?.available) return;
    pttIntent = true; pttStarting = true; renderAudio(state.audio);
    try { await api("/api/audio/ptt/start", "POST", {}); pttStarted = true; }
    catch (error) { pttIntent = false; if (error.status !== 401) showToast(error.message, true); }
    finally { pttStarting = false; if (!pttIntent || document.hidden) await stopPtt(); renderAudio(state?.audio); }
  }
  async function stopPtt() {
    if (state?.audio?.input === "browser") { browserAudio?.stopPtt(); return; }
    pttIntent = false;
    if (pttStarting || pttStopping || !pttStarted) { renderAudio(state?.audio); return; }
    pttStopping = true; renderAudio(state?.audio);
    try { await api("/api/audio/ptt/stop", "POST", {}, { keepalive: true }); pttStarted = false; await refresh(); }
    catch (error) { if (error.status !== 401) showToast(error.message, true); }
    finally { pttStopping = false; renderAudio(state?.audio); }
  }

  function getBrowserAudio() {
    if (!window.AmbientBrowserAudio) throw new Error("网页采音模块尚未加载，请刷新页面。");
    if (!browserAudio) browserAudio = new window.AmbientBrowserAudio.Controller({ upload: uploadBrowserAudio, onState: () => renderAudio(displayedAudio) });
    return browserAudio;
  }
  async function uploadBrowserAudio({ wav, mode, recordedAt, requestId, signal }) {
    const headers = { Accept: "application/json", "Content-Type": "audio/wav" };
    if (token) headers.Authorization = `Bearer ${token}`;
    const abort = new AbortController();
    const cancel = () => abort.abort();
    signal.addEventListener("abort", cancel, { once: true });
    if (signal.aborted) abort.abort();
    const timeout = setTimeout(cancel, 15000);
    try {
      const query = new URLSearchParams({ mode, recorded_at: recordedAt, request_id: requestId });
      const response = await fetch(`/api/audio/upload?${query}`, { method: "POST", headers, body: wav, signal: abort.signal, cache: "no-store" });
      let data; try { data = await response.json(); } catch { data = {}; }
      if (response.status === 401) { authPaused = true; connection(false, "需要验证"); openToken(true); }
      if (response.status !== 202 || data.accepted !== true || data.request_id !== requestId) {
        const error = new Error(typeof data.detail === "string" ? data.detail : `语音未入队（${response.status}），请检查开发板服务。`);
        error.status = response.status; throw error;
      }
      // Admission is not transcription or successful calendar execution.
      await refresh();
    } catch (error) {
      if (error.status) throw error;
      throw new Error(signal.aborted ? "上传已停止。" : "语音上传中断或超时，请检查 SSH 隧道与网络。尚未确认的片段不会报告成功。");
    } finally { clearTimeout(timeout); signal.removeEventListener("abort", cancel); }
  }

  function updateKindFields() {
    const task = $("item-kind").value === "task";
    $("event-time-fields").hidden = task; $("task-time-field").hidden = !task;
  }
  function openItem(item = null) {
    editingItem = item ? { ...item } : null;
    $("item-form").reset(); setError("item-form-error", "");
    $("item-dialog-title").textContent = item ? "编辑事项" : "新增事项";
    $("item-timezone-note").textContent = timezone;
    $("item-kind").value = item?.kind || "event";
    $("item-kind").disabled = !!item;
    $("item-status").value = item?.status === "needs_clarification" ? "needs_clarification" : "active";
    $("item-title").value = item?.title || "";
    $("item-start").value = toInput(item?.start_at); $("item-end").value = toInput(item?.end_at);
    $("item-due").value = toInput(item?.due_at); $("item-remind").value = toInput(item?.remind_at);
    initialReminderValue = $("item-remind").value; reminderEdited = false;
    updateKindFields(); $("item-dialog").showModal(); $("item-title").focus();
  }

  $("transcript-form").addEventListener("submit", async (event) => {
    event.preventDefault(); const text = $("transcript-text").value.trim(); if (!text) return;
    const mode = document.querySelector('input[name="mode"]:checked').value;
    const submit = $("submit-transcript"); submit.disabled = true;
    try {
      const idempotencyKey = typeof crypto.randomUUID === "function" ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
      await api("/api/transcripts", "POST", { text, mode, idempotency_key: idempotencyKey });
      if ($("transcript-text").value.trim() === text) $("transcript-text").value = "";
      showToast("已提交"); await refresh();
    } catch (error) { if (error.status !== 401) showToast(error.message, true); }
    finally { submit.disabled = false; }
  });
  document.querySelectorAll("[data-example]").forEach((el) => el.addEventListener("click", () => {
    const example = examples[el.dataset.example]; $("transcript-text").value = example.text.replace("{user}", state?.settings?.user_name || "小陈");
    document.querySelector(`input[name="mode"][value="${example.mode}"]`).checked = true; $("transcript-text").focus();
  }));
  document.querySelectorAll("[data-filter]").forEach((el) => el.addEventListener("click", () => {
    filter = el.dataset.filter;
    document.querySelectorAll("[data-filter]").forEach((button) => { const selected = button.dataset.filter === filter; button.classList.toggle("selected", selected); button.setAttribute("aria-pressed", String(selected)); });
    renderItems(asArray(state?.items), true);
  }));
  $("ambient-toggle").addEventListener("change", async (event) => {
    if (state?.audio?.input === "browser") {
      try { await getBrowserAudio().setAmbient(event.target.checked); } catch (error) { showToast(error.message, true); }
      return;
    }
    const enabled = event.target.checked; event.target.disabled = true;
    await action("ambient", "/api/audio/ambient", "POST", { enabled }); renderAudio(state?.audio);
  });
  $("ptt-button").addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    try { event.currentTarget.setPointerCapture(event.pointerId); } catch {}
    startPtt(event);
  });
  $("ptt-button").addEventListener("pointerup", stopPtt);
  $("ptt-button").addEventListener("pointercancel", stopPtt);
  $("ptt-button").addEventListener("lostpointercapture", stopPtt);
  $("ptt-button").addEventListener("contextmenu", (event) => event.preventDefault());
  $("ptt-button").addEventListener("keydown", (event) => { if ([" ", "Enter"].includes(event.key) && !event.repeat) startPtt(event); });
  $("ptt-button").addEventListener("keyup", (event) => { if ([" ", "Enter"].includes(event.key)) { event.preventDefault(); stopPtt(); } });
  window.addEventListener("pointerup", stopPtt);
  window.addEventListener("blur", stopPtt);
  window.addEventListener("pagehide", () => { browserAudio?.stop(); stopPtt(); });
  document.addEventListener("visibilitychange", () => { if (document.hidden) { browserAudio?.stop(); stopPtt(); } else refresh(); });

  $("sound-button").addEventListener("click", async () => {
    if (soundEnabled) { soundEnabled = false; $("sound-button").textContent = "启用声音"; $("sound-hint").textContent = "声音已关闭"; return; }
    try {
      const Context = window.AudioContext || window.webkitAudioContext;
      if (!Context) throw new Error("当前浏览器不支持提示音，请查看网页提醒。");
      if (!audioContext) audioContext = new Context();
      await audioContext.resume(); soundEnabled = true; $("sound-button").textContent = "声音已启用";
      $("sound-hint").textContent = "新提醒响铃一次"; playChime();
    } catch (error) { showToast(error.message || "无法开启声音。", true); }
  });
  $("sync-button").addEventListener("click", async () => {
    $("sync-button").disabled = true;
    await action("sync", "/api/sync", "POST", {}, "同步请求已提交");
    if (state) renderIntegration(state);
  });
  $("demo-reminder-button").addEventListener("click", async () => {
    $("demo-reminder-button").disabled = true;
    await action("demo-reminder", "/api/demo/reminder", "POST", {}, "20 秒后提醒");
    $("demo-reminder-button").disabled = false;
  });
  $("new-item-button").addEventListener("click", () => openItem());
  $("item-kind").addEventListener("change", updateKindFields);
  ["input", "change"].forEach((name) => $("item-remind").addEventListener(name, () => { reminderEdited = true; }));
  ["close-item-dialog", "cancel-item-dialog"].forEach((id) => $(id).addEventListener("click", () => $("item-dialog").close()));
  $("item-form").addEventListener("submit", async (event) => {
    event.preventDefault(); setError("item-form-error", ""); $("save-item-button").disabled = true;
    try {
      const kind = $("item-kind").value;
      const fields = { kind, title: $("item-title").value.trim(), status: $("item-status").value, start_at: kind === "event" ? fromInput($("item-start").value) : null, end_at: kind === "event" ? fromInput($("item-end").value) : null, due_at: kind === "task" ? fromInput($("item-due").value) : null, remind_at: fromInput($("item-remind").value) };
      if (!fields.title) throw new Error("请填写事项名称。");
      if (fields.start_at && fields.end_at && new Date(fields.end_at) <= new Date(fields.start_at)) throw new Error("结束时间需要晚于开始时间。");
      if ((kind === "event" && (!fields.start_at || !fields.end_at)) || (kind === "task" && !fields.due_at)) fields.status = "needs_clarification";
      if (editingItem) {
        const { kind: unchangedKind, ...patchFields } = fields;
        // Omission lets the service preserve the reminder's offset when rescheduling.
        // A deliberately cleared reminder is still sent as null.
        if (!reminderEdited && $("item-remind").value === initialReminderValue) delete patchFields.remind_at;
        await api(`/api/items/${encodeURIComponent(editingItem.id)}`, "PATCH", { ...patchFields, expected_version: editingItem.version });
      }
      else await api("/api/items", "POST", fields);
      $("item-dialog").close(); showToast("已保存"); await refresh();
    } catch (error) { if (error.status !== 401) setError("item-form-error", error.message); }
    finally { $("save-item-button").disabled = false; }
  });
  $("token-button").addEventListener("click", () => { setError("token-error", ""); openToken(); });
  $("close-token-dialog").addEventListener("click", () => $("token-dialog").close());
  $("clear-token-button").addEventListener("click", () => { browserAudio?.stop("访问令牌已清除，录音已停止。"); token = ""; storage.remove("ambient-calendar-token"); $("access-token").value = ""; setError("token-error", ""); authPaused = false; $("token-dialog").close(); refresh(); });
  $("token-form").addEventListener("submit", async (event) => {
    event.preventDefault(); token = $("access-token").value.trim(); storage.set("ambient-calendar-token", token); authPaused = false; setError("token-error", "");
    try { render(await api("/api/state")); $("token-dialog").close(); }
    catch (error) { setError("token-error", error.message); }
  });
  for (const id of ["item-dialog", "token-dialog"]) $(id).addEventListener("click", (event) => {
    const rect = event.currentTarget.getBoundingClientRect();
    if (event.target === event.currentTarget && (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom)) event.currentTarget.close();
  });
  poll();
})();

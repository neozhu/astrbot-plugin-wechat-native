import {createProfileView} from "./profile.js";
import {createToast, hideToast} from "./toast.js";

const bridge = window.AstrBotPluginView;
const status = document.getElementById("connection-status");
const online = document.getElementById("wechat-status");
const notice = document.getElementById("connection-reason");
const reason = document.getElementById("failure-reason");
const button = document.getElementById("test-connection");
const select = document.getElementById("robot-select");
const profileView = createProfileView(bridge, select, onLogout, onAccountSwitch, toggleLogin);
const chart = document.getElementById("daily-chart");
const detail = document.getElementById("chart-detail");
const number = new Intl.NumberFormat("zh-CN");
const chartHint = "将指针移到柱形上或用 Tab 查看每日数量";

const loginPanel = document.getElementById("login-panel");
const loginStatus = document.getElementById("login-status");
const loginQr = document.getElementById("login-qr");
const loginRetry = document.getElementById("login-retry");
const loginSteps = [
  document.getElementById("login-step-1"),
  document.getElementById("login-step-2"),
  document.getElementById("login-step-3"),
];

const rangeButtons = Array.from(document.querySelectorAll("#range-picker button"));
const filterButtons = Array.from(document.querySelectorAll("#thread-filters button"));
const sortButtons = Array.from(document.querySelectorAll("#thread-sorts button"));
const breakdownButtons = Array.from(document.querySelectorAll("#breakdown-tabs button"));
const privacyButton = document.getElementById("toggle-privacy");
const expandThreadsButton = document.getElementById("threads-expand");

const loginEntries = new Map();
let loginViewActive = true;
let checking = false;
let botsLoaded = false;
let chartDays = [];
let viewRevision = 0;

let selectedPeriod = "month";
let panelRequest = 0;
let threadFilter = "all";
let threadSort = "received";
let breakdownMode = "plugin";
let privacyMasked = false;
let showAllThreads = false;
const expandedSessionThreads = new Set();
let lastPanelResult = null;
let lastPanelMessage = "";

function currentView(botId, revision) {
  return select.value === botId && revision === viewRevision;
}

function formatTokens(value) {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(2).replace(/\.?0+$/, "")}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1).replace(/\.0$/, "")}k`;
  return number.format(value);
}

function formatTokenTotal(value) {
  if (value >= 999_950) return `${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}K`;
  return number.format(value);
}

function formatRelativeTime(epochSeconds, fallbackDay) {
  if (typeof epochSeconds === "number" && Number.isFinite(epochSeconds) && epochSeconds > 0) {
    const diff = Math.max(0, Math.floor(Date.now() / 1000 - epochSeconds));
    if (diff < 60) return "刚刚";
    if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
    if (typeof fallbackDay === "string" && fallbackDay.length >= 10) {
      return fallbackDay.slice(5).replace("-", "/");
    }
    return `${Math.floor(diff / 86400)} 天前`;
  }
  if (typeof fallbackDay === "string" && fallbackDay.length >= 10) {
    return fallbackDay.slice(5).replace("-", "/");
  }
  return "—";
}

function setLoginStep(step) {
  for (const [index, el] of loginSteps.entries()) {
    const n = index + 1;
    el.classList.toggle("is-done", n < step);
    if (n === step) el.setAttribute("aria-current", "step");
    else el.removeAttribute("aria-current");
  }
}

function clearQr() {
  loginQr.hidden = true;
  loginQr.removeAttribute("src");
  delete loginQr.dataset.generation;
}

function syncLoginButton() {
  const open = !loginPanel.hidden;
  for (const btn of document.querySelectorAll('#account-view [aria-controls="login-panel"]')) {
    btn.textContent = open ? "收起扫码" : (btn.dataset.loginLabel || "重新登录");
    btn.setAttribute("aria-expanded", String(open));
  }
}

async function renderLogin(entry, result, botId, revision) {
  if (!currentView(botId, revision) || document.hidden || !entry.allowed) return;
  entry.result = result;
  entry.error = false;
  entry.terminal = ["expired", "failed", "rejected", "cancelled", "needs_login", "needs_review"].includes(result.state);
  entry.verify = result.state === "succeeded";
  if (!loginViewActive) {
    clearQr();
    loginPanel.hidden = true;
    syncLoginButton();
    return;
  }
  loginPanel.hidden = false;
  syncLoginButton();
  loginRetry.hidden = !entry.terminal && !entry.verify && result.state !== "pending";
  loginRetry.disabled = false;
  loginStatus.textContent = {
    idle: "正在准备登录…", pending: "登录准备尚未完成，请重新获取以恢复原任务。",
    queued: "正在准备登录…", running: "正在准备登录…",
    starting: "正在准备登录…", resuming: "正在尝试恢复已有设备登录…",
    authenticating: "手机已确认，正在完成账号认证…",
    awaiting_scan: "请使用手机微信扫码登录。",
    awaiting_approval: "请在手机微信中确认登录。",
    succeeded: "登录任务已完成，正在确认微信上线。仍未上线时可重新获取二维码。",
    expired: "二维码或登录任务已过期，请重新获取二维码。",
    failed: "登录失败，请检查服务后重新获取二维码。",
    rejected: "手机端已拒绝登录，可重新获取二维码。",
    cancelled: "登录任务已取消，可重新获取二维码。",
    needs_login: "需要重新登录，请重新获取二维码。",
    needs_review: "登录结果待确认，请检查账号后手动重试。",
  }[result.state] || "登录状态暂不可用，请刷新检查。";
  if (result.state === "failed" && typeof result.service === "string"
      && Number.isInteger(result.service_code)) {
    loginStatus.textContent += ` 微信服务：${result.service} (${result.service_code})`;
  }
  if (entry.verify) setLoginStep(3);
  else if (result.state === "awaiting_approval" || result.state === "authenticating") setLoginStep(2);
  else setLoginStep(1);

  if (result.state !== "awaiting_scan" || result.qr_available !== true) {
    clearQr();
    return;
  }
  const generation = result.qr_generation;
  if (!Number.isInteger(generation) || generation < 1) throw new Error("invalid QR generation");
  if (loginQr.dataset.generation === String(generation) && loginQr.hasAttribute("src")) return;
  clearQr();
  const qr = await bridge.apiGet("connection/login/qr", {bot_id: botId, generation});
  if (!currentView(botId, revision) || document.hidden || !entry.allowed || !loginViewActive) return;
  if (qr.generation !== generation || typeof qr.image !== "string"
      || !/^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(qr.image) || qr.image.length > 1400000) {
    throw new Error("invalid QR image");
  }
  loginQr.src = qr.image;
  loginQr.dataset.generation = String(generation);
  loginQr.hidden = false;
}

function loginFailure(entry, botId, revision) {
  if (!currentView(botId, revision) || document.hidden || !entry.allowed) return;
  entry.terminal = true;
  entry.error = true;
  entry.verify = false;
  clearQr();
  setLoginStep(1);
  if (!loginViewActive) {
    loginPanel.hidden = true;
    syncLoginButton();
    return;
  }
  loginPanel.hidden = false;
  syncLoginButton();
  loginStatus.textContent = "登录请求失败，请检查管理员权限、Admin Token 与 Native 服务后重试。";
  loginRetry.hidden = false;
  loginRetry.disabled = false;
}

function isInProgressAuth(entry) {
  return Boolean(
    entry?.allowed
    && (entry.verify || ["awaiting_approval", "authenticating"].includes(entry.result?.state))
  );
}

function toggleLogin({openOnly = false} = {}) {
  const botId = select.value;
  if (!loginPanel.hidden && !openOnly) {
    const entry = loginEntries.get(botId);
    if (entry) entry.allowed = false;
    loginEntries.delete(botId);
    loginPanel.hidden = true;
    clearQr();
    syncLoginButton();
    return;
  }
  if (!loginPanel.hidden) return;
  loginViewActive = true;
  const existing = loginEntries.get(botId);
  if (existing?.allowed) {
    loginPanel.hidden = false;
    syncLoginButton();
    if (existing.verify) {
      void renderLogin(existing, {state: "succeeded", qr_available: false}, botId, viewRevision);
    } else if (existing.terminal) {
      if (existing.error) loginFailure(existing, botId, viewRevision);
      else void renderLogin(existing, existing.result, botId, viewRevision);
    } else if (existing.result) {
      void renderLogin(existing, existing.result, botId, viewRevision);
      void pollLogin();
    } else {
      void pollLogin();
    }
    return;
  }
  loginEntries.set(botId, {allowed: true, busy: false});
  void beginLogin(botId, viewRevision, false, {explicit: true});
}

toggleLogin.syncSelection = isCurrentSelected => {
  loginViewActive = Boolean(isCurrentSelected);
  const botId = select.value;
  const entry = loginEntries.get(botId);
  if (!loginViewActive) {
    clearQr();
    loginPanel.hidden = true;
    syncLoginButton();
    if (entry && !isInProgressAuth(entry)) {
      entry.allowed = false;
      loginEntries.delete(botId);
    }
    return;
  }
  if (isInProgressAuth(entry)) {
    loginPanel.hidden = false;
    syncLoginButton();
    if (entry.verify) {
      void renderLogin(entry, {state: "succeeded", qr_available: false}, botId, viewRevision);
    } else if (entry.result) {
      void renderLogin(entry, entry.result, botId, viewRevision);
      void pollLogin();
    } else {
      void pollLogin();
    }
  }
};

async function beginLogin(botId, revision, retry = false, {explicit = false} = {}) {
  const entry = loginEntries.get(botId);
  if (!entry?.allowed || entry.busy || document.hidden) return;
  entry.busy = true;
  entry.terminal = entry.verify = false;
  entry.error = false;
  clearQr();
  setLoginStep(1);
  loginPanel.hidden = false;
  syncLoginButton();
  loginStatus.textContent = "正在准备登录…";
  loginRetry.disabled = true;
  loginRetry.hidden = true;
  try {
    const params = retry ? {bot_id: botId, retry: true} : {bot_id: botId};
    let result = await bridge.apiPost("connection/login/start", params);
    if (!retry && explicit && result?.state === "needs_login") {
      if (!currentView(botId, revision) || document.hidden || !entry.allowed) return;
      result = await bridge.apiPost("connection/login/start", {bot_id: botId, retry: true});
    }
    await renderLogin(entry, result, botId, revision);
  } catch {
    loginFailure(entry, botId, revision);
  } finally {
    entry.busy = false;
  }
}

async function pollLogin() {
  const botId = select.value;
  const revision = viewRevision;
  const entry = loginEntries.get(botId);
  if (document.hidden || !entry?.allowed || entry.busy) return;
  if (entry.verify) {
    await checkConnection({background: true});
    return;
  }
  if (entry.terminal) return;
  entry.busy = true;
  try {
    await renderLogin(entry, await bridge.apiGet("connection/login/status", {bot_id: botId}), botId, revision);
    if (entry.verify && currentView(botId, revision)) await checkConnection({background: true});
  } catch {
    loginFailure(entry, botId, revision);
  } finally {
    entry.busy = false;
  }
}

async function onAccountSwitch(botId, {autoLogin = false, remoteConfirmed, removed = false, errorReason = ""} = {}) {
  loginEntries.delete(select.value);
  loginEntries.delete(botId);
  loginViewActive = true;
  if (select.selectedOptions[0]) {
    select.selectedOptions[0].value = botId;
    select.selectedOptions[0].textContent = botId;
  }
  profileView.reset();
  clearQr();
  loginPanel.hidden = true;
  syncLoginButton();
  expandedSessionThreads.clear();
  showAllThreads = false;
  renderPanel(null, "统计加载中…");
  const revision = ++viewRevision;
  render("checking");
  const loadingId = toast.show("正在加载账号状态…", "loading");
  try {
    await Promise.all([loadConnection(botId, revision, {autoLogin}), loadPanel(botId, revision)]);
  } finally {
    toast.hideLoading(loadingId);
  }
  if (!currentView(botId, revision)) return;
  if (errorReason) {
    toast.show(errorReason, "error");
  } else if (remoteConfirmed === false) {
    toast.show("本地已退出原账号，微信端未确认，请在手机上核查登录设备。", "error");
  } else if (removed) {
    toast.show("微信账号已移除");
  } else if (remoteConfirmed === true) {
    toast.show("已退出原账号并切换，请扫码登录");
  } else {
    toast.show(autoLogin ? "已切换账号，请扫码登录" : "已切换微信账号");
  }
}

async function onLogout(botId, result) {
  const revision = ++viewRevision;
  loginEntries.delete(botId);
  clearQr();
  await loadConnection(botId, revision);
  if (!currentView(botId, revision)) return;
  if (result?.state !== "logged_out") {
    toast.show("退出未确认，请检查管理员权限、Native 服务和手机登录设备。", "error");
  } else if (result.remote_confirmed === true) {
    toast.show("微信已退出登录，本地资料已保留");
  } else {
    toast.show("本地已退出，微信端未确认，请在手机上核查登录设备。", "error");
  }
}

function updateLogin(result, botId, revision) {
  const entry = loginEntries.get(botId);
  if (result.health === "online") {
    if (entry) entry.allowed = false;
    loginEntries.delete(botId);
    clearQr();
    loginPanel.hidden = true;
    syncLoginButton();
    return;
  }
  if (result.health === "offline" && result.auth_state === "unauthenticated") {
    if (!entry) return;
    entry.allowed = true;
    if (entry.terminal) {
      if (entry.error) loginFailure(entry, botId, revision);
      else void renderLogin(entry, entry.result, botId, revision);
    } else if (entry.verify) {
      void renderLogin(entry, {state: "succeeded", qr_available: false}, botId, revision);
    } else if (!entry.terminal && !entry.verify) {
      void pollLogin();
    }
    return;
  }
  clearQr();
  if (entry) entry.allowed = result.health === "offline" && entry.verify;
  loginPanel.hidden = !entry?.allowed || !loginViewActive;
  syncLoginButton();
  if (entry?.allowed && loginViewActive) {
    setLoginStep(3);
    loginStatus.textContent = "登录已完成，等待微信连接上线…";
    loginRetry.hidden = true;
  }
}

function render(state, wechatOnline = null, failureReason = "") {
  status.dataset.state = state;
  status.textContent = {
    unchecked: "未检测", checking: "检测中",
    connected: "已连接", failed: "连接失败",
  }[state];
  online.dataset.state = wechatOnline === true ? "online" : wechatOnline === false ? "offline" : "unknown";
  online.textContent = wechatOnline === true ? "在线" : wechatOnline === false ? "离线" : "未检测";
  notice.hidden = !failureReason;
  notice.dataset.state = wechatOnline === false ? "offline" : state;
  reason.textContent = failureReason;
}

function svgElement(name, attributes, text) {
  const element = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  if (text !== undefined) element.textContent = text;
  return element;
}

function buildMonthlyTokenChart(dates, monthlyTokens, today) {
  const days = dates.filter(date => date <= today);
  if (!days.length) return document.createTextNode("—");

  const values = days.map(date => monthlyTokens?.[date] ?? 0);
  const maxValue = Math.max(1, ...values);
  const trend = document.createElement("div");
  trend.className = "token-trend";
  trend.style.gridTemplateColumns = `repeat(${dates.length}, minmax(0, 1fr))`;
  trend.tabIndex = 0;
  trend.setAttribute("role", "group");
  trend.setAttribute("aria-label", "本月每日 Token 消耗");
  trend.setAttribute("aria-description", "使用左右方向键查看每日明细");

  const tooltip = document.createElement("span");
  tooltip.className = "token-trend-detail mono";
  tooltip.setAttribute("role", "status");
  tooltip.hidden = true;
  let activeIndex = days.length - 1;
  const showDay = index => {
    activeIndex = index;
    tooltip.hidden = false;
    const label = days[index].slice(5).replace("-", "/");
    tooltip.textContent = `${label} · ${formatTokenTotal(values[index])}`;
  };

  for (const [index, date] of days.entries()) {
    const bar = document.createElement("span");
    bar.className = "token-trend-day";
    bar.classList.toggle("has-tokens", values[index] > 0);
    bar.classList.toggle("is-today", date === today);
    bar.dataset.day = date;
    bar.style.setProperty("--token-height", `${(values[index] / maxValue) * 100}%`);
    bar.addEventListener("pointerenter", () => showDay(index));
    bar.addEventListener("pointerleave", () => {
      if (document.activeElement !== trend) tooltip.hidden = true;
    });
    trend.append(bar);
  }

  trend.addEventListener("focus", () => showDay(activeIndex));
  trend.addEventListener("blur", () => { tooltip.hidden = true; });
  trend.addEventListener("keydown", event => {
    if (event.key === "Escape") tooltip.hidden = true;
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const offset = event.key === "ArrowLeft" ? -1 : 1;
    showDay(Math.max(0, Math.min(days.length - 1, activeIndex + offset)));
  });
  trend.append(tooltip);
  return trend;
}

function renderChart() {
  const focusedDate = chart.contains(document.activeElement)
    ? document.activeElement.getAttribute("data-day") : null;
  let focusedGroup;
  chart.replaceChildren();
  const populated = chartDays.some(day => day.received !== null);
  document.getElementById("chart-empty").hidden = populated;
  if (!chartDays.length) return;
  const width = Math.max(220, chart.clientWidth);
  const height = 180;
  const left = 34;
  const plotHeight = 140;
  const step = (width - left - 6) / 7;
  const barWidth = Math.min(12, (step - 8) / 2);
  const max = Math.max(1, ...chartDays.flatMap(day => [day.received || 0, day.replied || 0]));
  const tick = Math.max(1, Math.ceil(max / 3));
  const ceiling = tick * 3;
  chart.setAttribute("viewBox", `0 0 ${width} ${height}`);
  for (let i = 0; i <= 3; i++) {
    const y = 8 + plotHeight * (1 - i / 3);
    chart.append(svgElement("line", {x1: left, x2: width, y1: y, y2: y, class: "grid-line"}));
    chart.append(svgElement("text", {x: left - 8, y: y + 4, "text-anchor": "end"}, number.format(i * tick)));
  }
  for (const [index, day] of chartDays.entries()) {
    const center = left + step * (index + 0.5);
    const splitInfo = day._split;
    const splitText = splitInfo && splitInfo.group_received !== null
      ? ` · 群 ${number.format(splitInfo.group_received)} / 私 ${number.format(splitInfo.private_received)}`
      : "";
    const tokText = splitInfo && typeof splitInfo.tokens === "number" && splitInfo.tokens > 0
      ? ` · Token ${formatTokens(splitInfo.tokens)}`
      : "";
    const label = day.received === null
      ? `${day.date} · 未采集`
      : `${day.date} · 接收 ${number.format(day.received)} · 已回复 ${number.format(day.replied)} · 失败 ${number.format(day.failed)} · 部分发送 ${number.format(day.partial)}${splitText}${tokText}`;
    const group = svgElement("g", {"data-day": day.date, tabindex: "0", role: "img", "aria-label": label});
    group.append(svgElement("title", {}, label));
    group.append(svgElement("rect", {x: center - step / 2 + 2, y: 4, width: step - 4, height: 148, rx: 4, class: "day-hit"}));
    for (const [series, offset] of [["received", -barWidth - 1.5], ["replied", 1.5]]) {
      const value = day[series];
      if (value === null) continue;
      const barHeight = value / ceiling * plotHeight;
      group.append(svgElement("rect", {x: center + offset, y: 8 + plotHeight - barHeight, width: barWidth, height: barHeight, rx: 2, class: series}));
    }
    if (day.received === null) group.append(svgElement("text", {x: center, y: 140, "text-anchor": "middle"}, "—"));
    group.append(svgElement("text", {x: center, y: 172, "text-anchor": "middle"}, day.date.slice(5).replace("-", "/")));
    group.addEventListener("pointerenter", () => { detail.textContent = label; });
    group.addEventListener("focus", () => { detail.textContent = label; });
    chart.append(group);
    if (day.date === focusedDate) focusedGroup = group;
  }
  focusedGroup?.focus({preventScroll: true});
}

function renderMetrics(stats, tokens) {
  const tokAvailable = tokens?.available === true;
  const summary = stats?.available === true ? stats.summary : null;
  const activeThreads = document.getElementById("metric-active-threads");
  const activeSplit = document.getElementById("metric-active-split");
  const receivedEl = document.getElementById("metric-received");
  const receivedSplit = document.getElementById("metric-received-split");
  const groupShareEl = document.getElementById("metric-group-share");
  const barGroup = document.getElementById("split-bar-group");
  const barPrivate = document.getElementById("split-bar-private");
  const repliedEl = document.getElementById("metric-replied");
  const replyRateEl = document.getElementById("metric-reply-rate");
  const healthBadge = document.getElementById("metric-health-badge");

  if (!summary) {
    activeThreads.textContent = "—";
    activeSplit.textContent = "";
    receivedEl.textContent = "—";
    receivedSplit.textContent = "";
    groupShareEl.textContent = "—";
    barGroup.style.width = "0%";
    barPrivate.style.width = "0%";
    repliedEl.textContent = "—";
    replyRateEl.textContent = "";
    healthBadge.className = "badge badge-neutral mono";
    healthBadge.textContent = "—";
  } else {
    activeThreads.textContent = Number.isInteger(summary.active_threads) ? number.format(summary.active_threads) : "—";
    activeSplit.textContent = Number.isInteger(summary.active_groups) && Number.isInteger(summary.active_privates)
      ? `群聊 ${number.format(summary.active_groups)} · 私聊 ${number.format(summary.active_privates)}`
      : "";

    receivedEl.textContent = number.format(summary.received);
    const hasSplit = (summary.group_received + summary.private_received) > 0;
    if (hasSplit) {
      const totalSplit = summary.group_received + summary.private_received;
      const gPct = (summary.group_received / totalSplit) * 100;
      const pPct = 100 - gPct;
      groupShareEl.textContent = `群 ${gPct.toFixed(1)}%`;
      receivedSplit.textContent = `群 ${number.format(summary.group_received)} · 私 ${number.format(summary.private_received)}`;
      barGroup.style.width = `${gPct.toFixed(1)}%`;
      barPrivate.style.width = `${pPct.toFixed(1)}%`;
    } else {
      groupShareEl.textContent = "总入站";
      receivedSplit.textContent = "";
      barGroup.style.width = summary.received > 0 ? "100%" : "0%";
      barPrivate.style.width = "0%";
    }

    repliedEl.textContent = number.format(summary.replied);
    const rate = summary.received > 0 ? ((summary.replied / summary.received) * 100).toFixed(1) : "0.0";
    replyRateEl.textContent = `互动率 ${rate}%`;

    const pending = summary.pending_review || 0;
    const failed = summary.failed || 0;
    if (failed > 0) {
      healthBadge.className = "badge badge-danger mono";
      healthBadge.textContent = `${number.format(pending)} 待核对 · ${number.format(failed)} 失败`;
    } else if (pending > 0) {
      healthBadge.className = "badge badge-amber mono";
      healthBadge.textContent = `${number.format(pending)} 待核对 · 0 失败`;
    } else {
      healthBadge.className = "badge badge-neutral mono";
      healthBadge.textContent = "0 异常";
    }
  }

  const tokensEl = document.getElementById("metric-tokens");
  const tokenCallsEl = document.getElementById("metric-token-calls");
  const cacheBadge = document.getElementById("metric-cache-badge");
  const tokenIo = document.getElementById("metric-token-io");
  if (!tokAvailable) {
    tokensEl.textContent = "—";
    tokensEl.removeAttribute("title");
    tokenCallsEl.textContent = "";
    cacheBadge.textContent = "待接入";
    tokenIo.textContent = "暂无 AstrBot Token 记录";
  } else {
    tokensEl.textContent = formatTokenTotal(tokens.total_tokens);
    tokensEl.title = `${number.format(tokens.total_tokens)} Token`;
    tokenCallsEl.textContent = `${number.format(tokens.calls)} 次调用`;
    cacheBadge.textContent = typeof tokens.cache_hit_rate === "number"
      ? `缓存 ${(tokens.cache_hit_rate * 100).toFixed(0)}%`
      : "无缓存";
    tokenIo.textContent = `输入 ${formatTokens(tokens.input_tokens)} · 输出 ${formatTokens(tokens.output_tokens)}`;
  }
}

function renderThreads(stats, tokens) {
  const body = document.getElementById("threads-body");
  const empty = document.getElementById("threads-empty");
  const summaryEl = document.getElementById("threads-summary");
  body.replaceChildren();

  const rawThreads = stats?.available === true && Array.isArray(stats.threads) ? stats.threads : [];
  const counts = {
    all: rawThreads.length,
    group: rawThreads.filter(t => t.kind === "group").length,
    private: rawThreads.filter(t => t.kind === "private").length,
  };
  for (const btn of filterButtons) {
    const key = btn.dataset.filter;
    const base = {all: "全部", group: "群聊", private: "私聊"}[key];
    btn.textContent = `${base} ${number.format(counts[key] || 0)}`;
    const active = key === threadFilter;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
  }
  for (const btn of sortButtons) {
    const active = btn.dataset.sort === threadSort;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
  }

  let filtered = threadFilter === "all"
    ? [...rawThreads]
    : rawThreads.filter(t => t.kind === threadFilter);

  filtered.sort((a, b) => {
    if (threadSort === "replied") return (b.replied - a.replied) || (b.received - a.received);
    if (threadSort === "tokens") return ((b.tokens || 0) - (a.tokens || 0)) || (b.received - a.received);
    if (threadSort === "recent") return ((b.last_active_at || 0) - (a.last_active_at || 0)) || (b.received - a.received);
    return (b.received - a.received) || ((b.tokens || 0) - (a.tokens || 0));
  });

  if (!filtered.length) {
    empty.hidden = false;
    expandThreadsButton.hidden = true;
    summaryEl.textContent = stats?.available === true ? "当前筛选暂无活跃会话" : "等待统计数据…";
    return;
  }

  empty.hidden = true;
  const maxVisible = showAllThreads ? filtered.length : 8;
  const visible = filtered.slice(0, maxVisible);
  const maxHeat = Math.max(1, ...rawThreads.map(t => Math.max(t.received || 0, t.replied || 0)));
  const totalTokens = tokens?.available && tokens.total_tokens > 0 ? tokens.total_tokens : 0;

  let groupIndex = 0;
  let privateIndex = 0;
  for (const item of visible) {
    const isGroup = item.kind === "group";
    if (isGroup) groupIndex += 1;
    else privateIndex += 1;

    const tr = document.createElement("tr");
    const th = document.createElement("th");
    th.scope = "row";
    const cell = document.createElement("div");
    cell.className = "chat-cell";

    const nameRow = document.createElement("div");
    nameRow.className = "chat-name-row";
    const typeTag = document.createElement("span");
    typeTag.className = `type-tag ${isGroup ? "type-group" : "type-private"}`;
    typeTag.textContent = isGroup ? "群聊" : "私聊";

    const nameSpan = document.createElement("span");
    nameSpan.className = "chat-name truncate";
    if (privacyMasked) {
      nameSpan.textContent = isGroup ? `群聊 #${groupIndex}` : `私聊 #${privateIndex}`;
    } else {
      nameSpan.textContent = item.name || item.short_id || item.thread;
    }
    nameRow.append(typeTag, nameSpan);

    const idRow = document.createElement("div");
    idRow.className = "chat-id-row";
    const idText = document.createElement("span");
    idText.className = "mono truncate";
    idText.textContent = privacyMasked ? (isGroup ? "***@chatroom" : "wxid_***") : (item.short_id || item.thread);
    idRow.append(idText);

    if (item.whitelisted) {
      const chip = document.createElement("span");
      chip.className = "flag-chip";
      chip.textContent = "白名单";
      idRow.append(chip);
    }

    const sessions = Array.isArray(item.sessions) ? item.sessions : [];
    const hasSubSessions = isGroup && sessions.length > 0;
    const isExpanded = expandedSessionThreads.has(item.thread);
    if (hasSubSessions) {
      const toggleBtn = document.createElement("button");
      toggleBtn.type = "button";
      toggleBtn.className = "session-toggle";
      toggleBtn.setAttribute("aria-expanded", String(isExpanded));
      toggleBtn.textContent = isExpanded ? `收起会话 (${sessions.length})` : `${sessions.length} 独立会话`;
      toggleBtn.addEventListener("click", () => {
        if (expandedSessionThreads.has(item.thread)) expandedSessionThreads.delete(item.thread);
        else expandedSessionThreads.add(item.thread);
        renderThreads(stats, tokens);
      });
      idRow.append(toggleBtn);
    }

    cell.append(nameRow, idRow);
    th.append(cell);

    // Activity cell
    const tdAct = document.createElement("td");
    const actCell = document.createElement("div");
    actCell.className = "activity-cell";
    const actNums = document.createElement("div");
    actNums.className = "activity-nums mono";
    const recSpan = document.createElement("span");
    recSpan.className = "truncate";
    const strongNum = document.createElement("span");
    strongNum.className = "strong";
    strongNum.textContent = number.format(item.received || 0);
    recSpan.append(strongNum, " 条");
    const repSpan = document.createElement("span");
    repSpan.className = "reply-meta truncate";
    const pct = item.received > 0 ? ((item.replied / item.received) * 100).toFixed(1) : "0.0";
    repSpan.textContent = `${number.format(item.replied || 0)} 回复`;
    actNums.append(recSpan, repSpan);
    actCell.title = `${strongNum.textContent} 条消息 · ${repSpan.textContent} · 回复率 ${pct}%`;

    const track = document.createElement("div");
    track.className = "dual-track";
    track.setAttribute("aria-hidden", "true");
    const incBar = document.createElement("span");
    incBar.className = "dual-incoming";
    incBar.style.width = `${Math.min(100, Math.round(((item.received || 0) / maxHeat) * 100))}%`;
    const repBar = document.createElement("span");
    repBar.className = "dual-replied";
    const repW = item.replied > 0 ? Math.max(3, Math.round((item.replied / maxHeat) * 100)) : 0;
    repBar.style.width = `${Math.min(100, repW)}%`;
    track.append(incBar, repBar);
    const rate = document.createElement("div");
    rate.className = "activity-rate mono";
    rate.append(track, `${pct}%`);
    actCell.append(actNums, rate);
    tdAct.append(actCell);

    const tdTrend = document.createElement("td");
    tdTrend.append(buildMonthlyTokenChart(
      stats.month_token_dates ?? [], item.monthly_tokens, stats.today?.date
    ));

    // Tokens cell
    const tdTok = document.createElement("td");
    const tokCell = document.createElement("div");
    tokCell.className = "token-cell mono";
    const tokMain = document.createElement("span");
    tokMain.className = "token-main";
    tokMain.textContent = item.tokens > 0 ? formatTokens(item.tokens) : "—";
    const tokShare = document.createElement("span");
    tokShare.className = "token-share";
    tokShare.textContent = item.tokens > 0 && totalTokens > 0
      ? `${((item.tokens / totalTokens) * 100).toFixed(1)}%`
      : (item.calls > 0 ? `${number.format(item.calls)} 次` : "—");
    tokCell.append(tokMain, tokShare);
    tdTok.append(tokCell);

    // Last active & status cell
    const tdTime = document.createElement("td");
    const timeCell = document.createElement("div");
    timeCell.className = "active-time-cell";
    const timeText = document.createElement("span");
    timeText.className = "mono";
    timeText.textContent = formatRelativeTime(item.last_active_at, item.last_active_day);
    timeCell.append(timeText);
    if ((item.pending_review || 0) > 0) {
      const warn = document.createElement("span");
      warn.className = "badge badge-amber mono";
      warn.textContent = `${number.format(item.pending_review)} 待核对`;
      timeCell.append(warn);
    } else if ((item.failed || 0) > 0) {
      const err = document.createElement("span");
      err.className = "badge badge-danger mono";
      err.textContent = `${number.format(item.failed)} 失败`;
      timeCell.append(err);
    }
    tdTime.append(timeCell);

    tr.append(th, tdAct, tdTrend, tdTok, tdTime);
    body.append(tr);

    if (hasSubSessions && isExpanded) {
      const subTr = document.createElement("tr");
      subTr.className = "sub-session-row";
      const subTd = document.createElement("td");
      subTd.colSpan = 5;
      const inner = document.createElement("div");
      inner.className = "sub-session-inner";
      const label = document.createElement("span");
      label.textContent = "↳ 群内独立会话 (UMO) 消耗：";
      const pills = document.createElement("div");
      pills.className = "sub-session-pills mono";
      for (const [sIdx, sess] of sessions.entries()) {
        const chip = document.createElement("span");
        chip.className = "sub-session-chip";
        const sName = privacyMasked ? `成员 #${sIdx + 1}` : (sess.label || sess.short_id || `成员 #${sIdx + 1}`);
        chip.textContent = `${sName} · ${formatTokens(sess.tokens)} (${number.format(sess.calls)} 次)`;
        pills.append(chip);
      }
      inner.append(label, pills);
      subTd.append(inner);
      subTr.append(subTd);
      body.append(subTr);
    }
  }

  summaryEl.textContent = `显示 ${number.format(visible.length)} / 共 ${number.format(filtered.length)} 个对话`;
  if (filtered.length > 8) {
    expandThreadsButton.hidden = false;
    expandThreadsButton.textContent = showAllThreads ? "收起列表" : `查看全部 (${number.format(filtered.length)})`;
  } else {
    expandThreadsButton.hidden = true;
  }
}

function renderBreakdown(tokens) {
  const container = document.getElementById("breakdown-list");
  const empty = document.getElementById("breakdown-empty");
  container.replaceChildren();

  for (const btn of breakdownButtons) {
    const active = btn.dataset.breakdown === breakdownMode;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
  }

  if (!tokens?.available || (tokens.calls || 0) === 0) {
    empty.hidden = false;
    return;
  }

  const total = Math.max(1, tokens.total_tokens || 0);
  const items = [];
  if (breakdownMode === "scene") {
    const group = tokens.by_scene?.group || {tokens: 0, calls: 0};
    const priv = tokens.by_scene?.private || {tokens: 0, calls: 0};
    items.push(
      {label: "群聊场景", tokens: group.tokens, meta: `${number.format(group.calls)} 次模型调用`, cls: ""},
      {label: "私聊场景", tokens: priv.tokens, meta: `${number.format(priv.calls)} 次模型调用`, cls: "is-secondary"},
    );
  } else {
    for (const [idx, p] of (tokens.by_plugin || []).entries()) {
      items.push({
        label: p.label || p.plugin_id,
        tokens: p.tokens || 0,
        meta: `群聊 ${number.format(p.group_calls || 0)} 次 · 私聊 ${number.format(p.private_calls || 0)} 次`,
        cls: idx === 0 ? "" : idx < 3 ? "is-secondary" : "is-muted",
      });
    }
  }

  if (!items.length) {
    empty.hidden = false;
    return;
  }
  empty.hidden = true;

  for (const item of items) {
    const pct = total > 0 ? (item.tokens / total) * 100 : 0;
    const row = document.createElement("div");
    row.className = "plugin-item";

    const top = document.createElement("div");
    top.className = "plugin-top";
    const name = document.createElement("span");
    name.className = "plugin-name truncate";
    name.textContent = item.label;
    const val = document.createElement("span");
    val.className = "plugin-tokens mono";
    val.textContent = formatTokens(item.tokens);
    top.append(name, val);

    const barBg = document.createElement("div");
    barBg.className = "plugin-bar-bg";
    const barFill = document.createElement("div");
    barFill.className = `plugin-bar-fill ${item.cls}`.trim();
    barFill.style.width = `${Math.min(100, pct).toFixed(1)}%`;
    barBg.append(barFill);

    const meta = document.createElement("div");
    meta.className = "plugin-meta mono";
    const leftMeta = document.createElement("span");
    leftMeta.textContent = item.meta;
    const rightMeta = document.createElement("span");
    rightMeta.textContent = `${pct.toFixed(1)}%`;
    meta.append(leftMeta, rightMeta);

    row.append(top, barBg, meta);
    container.append(row);
  }
}

function renderPanel(result, message = "") {
  lastPanelResult = result;
  lastPanelMessage = message;

  const stats = result?.statistics;
  const tokens = result?.tokens;
  const available = stats?.available === true;

  renderMetrics(stats, tokens);
  renderThreads(stats, tokens);
  renderBreakdown(tokens);

  const splitByDate = new Map(
    (Array.isArray(stats?.daily_split) ? stats.daily_split : []).map(item => [item.date, item]),
  );
  chartDays = available
    ? (stats.days || []).map(day => ({...day, _split: splitByDate.get(day.date) || null}))
    : [];
  detail.textContent = chartHint;
  renderChart();

  const noteEl = document.getElementById("panel-note");
  const noteText = message || (available
    ? ""
    : "暂无统计，请先启动升级后的机器人。已采集数据会在重启后保留。");
  noteEl.textContent = noteText;
  noteEl.hidden = !noteText;

  const config = result?.config || {};
  const mode = {mention: "仅 @回复", all: "全部回复", probability: "概率回复", disabled: "关闭"};
  const fields = [
    ["私聊回复", "enable_private_reply"], ["群聊模式", "group_reply_mode"],
    ["媒体识别", "enable_media"], ["群聊摘要", "enable_group_summary"],
    ["历史工具", "enable_history_tools"], ["微信操作工具", "enable_wechat_actions"],
    ["红包暖场", "enable_group_red_packet_reply"], ["独立会话", "unique_session"],
    ["私聊白名单", "allowed_users"], ["群聊白名单", "allowed_groups"],
  ];
  const content = document.getElementById("config-content");
  const chips = document.getElementById("config-chips");
  content.replaceChildren();
  chips.replaceChildren();

  const summaryKeys = new Set(["enable_private_reply", "group_reply_mode", "enable_media", "unique_session"]);
  for (const [label, key] of fields) {
    const value = config[key];
    let text = "—";
    if (typeof value === "boolean") text = value ? "开启" : "关闭";
    else if (key === "group_reply_mode") text = mode[value] || "—";
    else if (Number.isInteger(value)) text = value === 0 ? "不限" : `${value} ${key === "allowed_users" ? "人" : "个群"}`;

    const row = document.createElement("div");
    const term = document.createElement("dt");
    const description = document.createElement("dd");
    term.textContent = label;
    description.textContent = text;
    row.append(term, description);
    content.append(row);

    if (summaryKeys.has(key) && text !== "—") {
      const chip = document.createElement("span");
      chip.className = "config-chip";
      chip.textContent = `${label}：${text}`;
      chips.append(chip);
    }
  }
}

const toast = createToast("panel");

async function loadPanel(botId, revision) {
  const requestId = ++panelRequest;
  try {
    const result = await bridge.apiGet("connection/panel", {bot_id: botId, period: selectedPeriod});
    if (!currentView(botId, revision) || requestId !== panelRequest) return;
    renderPanel(result, result.reason || result.statistics?.reason || "");
    if (result.reason || result.statistics?.reason) return "failed";
    return result.statistics?.available ? "ready" : "empty";
  } catch {
    if (!currentView(botId, revision) || requestId !== panelRequest) return;
    renderPanel(null, "统计请求失败，请刷新重试");
    return "failed";
  }
}

async function loadConnection(botId, revision, {autoLogin = false} = {}) {
  try {
    const result = await bridge.apiGet("connection/check", {bot_id: botId});
    if (!currentView(botId, revision)) return;
    render(result.state === "connected" ? "connected" : "failed", result.wechat_online, result.reason || "");
    const needsLogin = result.health === "offline" && result.auth_state === "unauthenticated";
    updateLogin(result, botId, revision);
    profileView.connection(result);
    if (autoLogin && needsLogin && currentView(botId, revision)) {
      loginEntries.set(botId, {allowed: true, busy: false});
      await beginLogin(botId, revision, false, {explicit: true});
    }
    return result.state === "connected";
  } catch {
    if (!currentView(botId, revision)) return;
    clearQr();
    loginPanel.hidden = true;
    syncLoginButton();
    const entry = loginEntries.get(botId);
    if (entry) entry.allowed = false;
    profileView.connection({});
    render("failed", null, "检测请求失败，请确认 AstrBot 登录有效后重试");
  }
}

async function checkConnection({background = false, manual = false} = {}) {
  if (checking) return;
  checking = true;
  let loadingId = 0;
  if (manual) loadingId = toast.show("正在刷新…", "loading");
  button.disabled = select.disabled = true;
  if (!background) render("checking");
  try {
    if (!botsLoaded) {
      const result = await bridge.apiGet("connection/bots");
      select.replaceChildren();
      for (const bot of result.bots) {
        const option = document.createElement("option");
        option.value = bot.id;
        option.textContent = bot.id;
        select.append(option);
      }
      document.getElementById("robot-picker").hidden = result.bots.length < 2;
      botsLoaded = result.bots.length > 0;
    }
    if (!select.value) {
      if (manual) toast.show("请先配置机器人", "error");
      render("failed", null, "请先在机器人配置中保存 WeChat Native 机器人");
      renderPanel(null, "保存并启动机器人后，这里将显示每日消息统计。");
      return;
    }
    const botId = select.value;
    const revision = viewRevision;
    const [panel, connected] = await Promise.all([loadPanel(botId, revision), loadConnection(botId, revision)]);
    if (!currentView(botId, revision)) return;
    if (manual && panel !== undefined) {
      if (panel === "ready" && connected) toast.show("连接状态和统计已刷新");
      else if (panel === "empty" && connected) toast.show("连接状态已刷新，暂无统计数据");
      else if (connected) toast.show("连接状态已刷新，统计加载失败", "error");
      else if (panel === "ready") toast.show("统计已刷新，连接检测失败", "error");
      else toast.show("刷新失败，请检查连接后重试", "error");
    }
    const now = new Date();
    const updated = document.getElementById("updated-at");
    updated.dateTime = now.toISOString();
    updated.textContent = `更新于 ${now.toLocaleTimeString("zh-CN", {hour12: false})}`;
  } catch {
    if (manual) toast.show("刷新失败，请稍后重试", "error");
    render("failed", null, "检测请求失败，请确认 AstrBot 登录有效后重试");
    renderPanel(null, "统计请求失败，请刷新重试");
  } finally {
    if (manual) toast.hideLoading(loadingId);
    checking = false;
    button.disabled = select.disabled = false;
  }
}

for (const btn of rangeButtons) {
  btn.addEventListener("click", () => {
    const period = btn.dataset.period;
    if (period === selectedPeriod) return;
    selectedPeriod = period;
    for (const b of rangeButtons) {
      const active = b === btn;
      b.classList.toggle("active", active);
      b.setAttribute("aria-pressed", String(active));
    }
    if (select.value) {
      renderPanel(null, "统计加载中…");
      void loadPanel(select.value, viewRevision);
    }
  });
}

for (const btn of filterButtons) {
  btn.addEventListener("click", () => {
    threadFilter = btn.dataset.filter;
    showAllThreads = false;
    if (lastPanelResult) renderPanel(lastPanelResult, lastPanelMessage);
  });
}

for (const btn of sortButtons) {
  btn.addEventListener("click", () => {
    threadSort = btn.dataset.sort;
    if (lastPanelResult) renderPanel(lastPanelResult, lastPanelMessage);
  });
}

for (const btn of breakdownButtons) {
  btn.addEventListener("click", () => {
    breakdownMode = btn.dataset.breakdown;
    if (lastPanelResult) renderPanel(lastPanelResult, lastPanelMessage);
  });
}

privacyButton.addEventListener("click", () => {
  privacyMasked = !privacyMasked;
  privacyButton.setAttribute("aria-pressed", String(privacyMasked));
  privacyButton.querySelector("span").textContent = privacyMasked ? "显示昵称" : "隐藏昵称";
  if (lastPanelResult) renderPanel(lastPanelResult, lastPanelMessage);
});

expandThreadsButton.addEventListener("click", () => {
  showAllThreads = !showAllThreads;
  if (lastPanelResult) renderPanel(lastPanelResult, lastPanelMessage);
});

button.addEventListener("click", () => checkConnection({manual: true}));
select.addEventListener("change", () => {
  hideToast();
  profileView.reset();
  loginViewActive = true;
  viewRevision++;
  clearQr();
  expandedSessionThreads.clear();
  showAllThreads = false;
  loginPanel.hidden = true;
  renderPanel(null, "统计加载中…");
  checkConnection();
});
loginRetry.addEventListener("click", () => { void beginLogin(select.value, viewRevision, true); });
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    clearQr();
  } else {
    void pollLogin();
  }
});
new ResizeObserver(renderChart).observe(chart);
try {
  await bridge.ready();
  setInterval(() => { if (!document.hidden) checkConnection({background: true}); }, 30000);
  setInterval(pollLogin, 2000);
  await checkConnection();
} catch {
  render("failed", null, "检测请求失败，请确认 AstrBot 登录有效后重试");
  renderPanel(null, "统计请求失败，请刷新重试");
  button.disabled = false;
}

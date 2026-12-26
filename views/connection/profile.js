import {createAttachments} from "./attachments.js";
import {createGroupView} from "./groups.js";
import {createContacts} from "./contacts.js";
import {createToast} from "./toast.js";

const byId = id => document.getElementById(id);
const labels = {nickname: "昵称", gender: "性别", signature: "个性签名", patSuffix: "拍一拍"};
const genders = {unspecified: "未设置", male: "男", female: "女"};

function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

function button(text, onclick, className = "btn") {
  const node = element("button", text, className);
  node.type = "button";
  node.onclick = onclick;
  return node;
}

const profileToast = createToast("profile");
const hideToast = options => profileToast.hide(options);
const toast = (message, state = "success") => profileToast.show(message, state);

async function copyValue(target) {
  try {
    await navigator.clipboard.writeText(target.textContent);
    return true;
  } catch {
    // Embedded views may block the Clipboard API but allow a selection copy.
    if (!target.isConnected) return false;
    const selection = window.getSelection();
    selection.selectAllChildren(target);
    try {
      if (!document.execCommand("copy")) return false;
      selection.removeAllRanges();
      return true;
    } catch {
      return false;
    }
  }
}

function line(name, value, copy = false) {
  const row = element("div", "", "profile-line");
  const target = element("span", value || "未设置");
  row.append(element("span", name), target);
  if (copy && value) {
    const copyButton = button("", async () => {
      const copied = await copyValue(target);
      if (!target.isConnected) return;
      if (copied) toast(name + "已复制");
      else toast("浏览器限制了剪贴板访问，已选中内容", "error");
    }, "btn btn-ghost btn-icon profile-icon copy");
    copyButton.title = "复制" + name;
    copyButton.setAttribute("aria-label", copyButton.title);
    copyButton.append(byId("copy-icon").content.cloneNode(true));
    row.append(copyButton);
  }
  return row;
}

export function createProfileView(bridge, select, onLogout, onAccountSwitch, toggleLogin) {
  const attachments = createAttachments(bridge, select);
  const groups = createGroupView(bridge, select);
  const contacts = createContacts(bridge, select);
  byId("profile-content").querySelector(".profile-identity").prepend(buildHeroBackdrop());
  const overview = byId("overview-view");
  const account = byId("account-view");
  const content = byId("profile-content");
  const notice = byId("profile-notice");
  const logout = byId("logout-account");
  const modal = byId("profile-dialog");
  const body = byId("dialog-body");
  const images = {avatar: byId("profile-avatar"), cover: byId("view-cover")};
  let online = false, login = false, authenticated = false, checked = false, epoch = 0, dialogId = 0;
  let info = null, busy = false, signal, checkingSignal = false;
  let stale = false;

  // The bridge supports request/response only. Watch the running adapter's
  // own-contact SSE counter without opening a second Native stream.
  async function checkSignal() {
    if (checkingSignal || document.hidden || account.hidden || !online || busy || !info) return;
    const ticket = epoch;
    checkingSignal = true;
    try {
      const next = await bridge.apiPost("connection/profile", {bot_id: select.value, action: "signal"});
      if (ticket !== epoch || !Number.isInteger(next.signal)) return;
      if (signal !== undefined && signal !== next.signal) load();
      signal = next.signal;
    } catch {
      // The regular 30-second connection check also refreshes the profile.
    } finally {
      checkingSignal = false;
    }
  }
  setInterval(checkSignal, 3000);

  function editRevision(data) {
    return data.editRevision ?? data.revision;
  }

  function call(action, fields = {}) {
    const params = {bot_id: select.value, action, ...fields};
    if (!["read", "sync"].includes(action)) {
      params.revision = action.endsWith("_location") ? info.locations.revision :
        action === "patch" ? editRevision(info) : info.revision;
    }
    return bridge.apiPost("connection/profile", params);
  }

  function showAccount(active, showGroups = false, files = false) {
    attachments.show(files);
    groups.show(showGroups, online);
    overview.hidden = active || showGroups || files;
    account.hidden = !active;
    byId("overview-tab").setAttribute("aria-pressed", String(!active && !showGroups && !files));
    byId("account-tab").setAttribute("aria-pressed", String(active));
    byId("go-login").hidden = active || !login;
    if (active && online && (!accountItems.length || selectedAccount()?.current)) load();
    if (active) void manage("list");
    if (!active) clear();
  }

  function clear() {
    contacts.reset();
    hideToast();
    epoch++;
    busy = false;
    byId("sync-profile").disabled = false;
    info = null;
    byId("place-list").replaceChildren();
    byId("saved-locations").hidden = true;
    signal = undefined;
    modal.close();
    content.hidden = true;
    // Keep logout available if the profile cannot be loaded.
    notice.after(logout);
    notice.textContent = "";
    for (const id of ["profile-name", "profile-signature", "profile-alias", "profile-fields", "profile-info"]) {
      byId(id).replaceChildren();
    }
    for (const parent of Object.values(images)) parent.querySelector("img").removeAttribute("src");
  }

  function connection(result) {
    const wasOnline = online;
    const wasLogin = login;
    const wasAuth = authenticated;
    checked = Boolean(result && (result.health || typeof result.wechat_online === "boolean"));
    online = result.health === "online" || result.wechat_online === true;
    authenticated = online || result.auth_state === "authenticated";
    logout.hidden = !authenticated;
    const needsLogin = result.health === "offline" && result.auth_state === "unauthenticated";
    const firstLogin = needsLogin && !login;
    login = needsLogin;
    if (wasAuth !== authenticated) renderQuick();
    if (!online && (wasOnline || wasLogin !== login || wasAuth !== authenticated)) clear();
    if (firstLogin && byId('attachments-view').hidden) showAccount(true);
    else if (!account.hidden && (!accountsLoaded || online !== wasOnline || login !== wasLogin || authenticated !== wasAuth)) void manage("list");
    else if (account.hidden && online && !wasOnline) void loadCurrentIdentity();
    groups.connection(online);
    byId("go-login").hidden = !login || !account.hidden;
    if (online && !account.hidden) load();
    else if (!online && !login && byId("login-panel").hidden && accountSummary.hidden) {
      notice.textContent = "请检查连接状态，恢复在线后可管理资料。";
    }
  }

  function accountDialogOpen() {
    return modal.open && body.querySelector(".account-transfer, #account-label");
  }

  async function load(sync = false) {
    if (busy || !online || account.hidden || document.hidden) return;
    const ticket = ++epoch;
    busy = true;
    byId("sync-profile").disabled = true;
    if (!info) notice.textContent = "正在读取微信资料…";
    const loadingId = sync ? toast("正在同步微信资料…", "loading") : 0;
    try {
      const next = await call(sync ? "sync" : "read");
      if (ticket !== epoch) return;
      if (accountDialogOpen()) return;
      if (!next.profile) {
        if (sync) {
          toast(next.reason || "同步失败，请稍后重试", "error");
          return;
        }
        clear();
        notice.textContent = next.reason || "未获取资料，请检查管理员权限。";
        return;
      }
      if (sync) toast("微信资料同步成功");
      if (modal.open) {
        const changed = body.querySelector(".place-editor")
          ? next.locations?.revision !== info.locations?.revision
          : body.querySelector("form")
          ? editRevision(next) !== editRevision(info)
          : next.revision !== info.revision;
        if (changed && !stale) {
          stale = true;
          for (const button of body.querySelectorAll(".profile-write")) button.disabled = true;
          toast("资料已变化，请保留草稿并关闭后重新核对。", "error");
        }
        return;
      }
      const previous = info;
      info = next;
      const selected = selectedAccount();
      if (!selected || selected.current) {
        render();
      } else {
        return;
      }
      const assets = [];
      for (const [kind, parent] of Object.entries(images)) {
        const img = parent.querySelector("img");
        const available = kind === "avatar" ? info.profile.avatarAvailable : info.profile.cover?.available;
        if (available && previous?.revision === info.revision && img.hasAttribute("src") && !sync) continue;
        img.hidden = true;
        img.removeAttribute("src");
        if (kind === "cover") parent.hidden = true;
        else parent.querySelector("span").hidden = false;
        if (!available) continue;
        assets.push(call(kind).then(data => {
          if (ticket !== epoch) return;
          if (!data.image) throw new Error();
          img.src = data.image;
          img.hidden = parent.hidden = false;
          if (kind === "avatar") parent.querySelector("span").hidden = true;
        }));
      }
      const results = await Promise.allSettled(assets);
      if (ticket === epoch && results.some(r => r.status === "rejected")) {
        if (sync) toast("资料已同步，部分图片读取失败", "error");
        else notice.textContent += " 图片读取失败，请检查媒体权限或刷新重试。";
      }
    } catch {
      if (ticket !== epoch || accountDialogOpen()) return;
      if (sync) {
        toast("同步失败，请检查管理员权限和 Native 连接", "error");
        return;
      }
      clear();
      notice.textContent = "读取失败，请检查 Dashboard 管理员权限和 Native 连接。";
    } finally {
      if (loadingId) profileToast.hideLoading(loadingId);
      if (ticket === epoch) {
        busy = false;
        byId("sync-profile").disabled = false;
        if (signal === undefined) checkSignal();
      }
    }
  }

  function render() {
    const p = info.profile;
    const editable = info.editable;
    accountSummary.hidden = true;
    accountSummary.replaceChildren();
    logout.hidden = false;
    notice.textContent = editable ? "" : "微信个人资料只读，请检查 Admin Token 和 Native 服务身份。";
    byId("profile-name").textContent = p.nickname;
    byId("profile-alias").textContent = "微信号：" + (p.alias || "未设置");
    byId("profile-signature").textContent = p.signature;
    const fields = {...p, gender: genders[p.gender]};
    const rows = Object.entries(labels).map(([key, name]) => {
      const row = line(name, fields[key]);
      if (key === "signature" && editable) {
        const generate = button("", generateSignature, "btn btn-ghost btn-icon profile-icon signature-generate");
        generate.title = "AI 生成并保存签名";
        generate.setAttribute("aria-label", generate.title);
        generate.append(byId("signature-icon").content.cloneNode(true));
        row.append(generate);
      }
      return row;
    });
    byId("profile-fields").replaceChildren(...rows);
    byId("profile-info").replaceChildren(
      line("微信号", p.alias, true), line("账号 ID", p.accountId, true),
      line("机器人 ID", select.value, true), line("Native 版本", info.version || "未知")
    );
    const current = accountItems.find(item => item.current);
    if (current) byId("profile-info").append(remarkLine(current));
    images.avatar.title = editable ? "查看或更换头像" : "预览头像";
    images.avatar.setAttribute("aria-label", images.avatar.title);
    for (const id of ["change-cover", "edit-profile"]) byId(id).disabled = !editable;
    byId("personal-qr").disabled = !info.editable;
    byId("sync-profile").after(logout);
    renderPlaces(info.locations);
    content.hidden = false;
    contacts.bind(info.contactScope, p.nickname);
  }

  function renderPlaces(locations) {
    const list = byId("place-list");
    list.replaceChildren();
    byId("saved-locations").hidden = !locations;
    if (!locations) return;
    byId("place-hint").textContent = locations.enabled
      ? "仅保存在插件中。允许 AI 发送的位置可用于当前账号的聊天。"
      : "位置收发已关闭。可先维护位置，再在机器人配置中开启位置收发。";
    if (!locations.items.length) list.append(element("p", "暂无常用位置", "place-empty"));
    for (const item of locations.items) {
      const row = element("div", "", "place-row");
      const details = element("div", "", "place-details");
      const title = element("div", "", "place-tags");
      title.append(element("strong", item.name));
      if (item.default) title.append(element("span", "默认", "tag tag-blue"));
      title.append(element("small", item.enabled ? "允许 AI 发送" : "仅保存"));
      details.append(title, element("span", item.address || [item.latitude, item.longitude].join(", ")));
      const tags = element("div", "", "place-tags");
      for (const tag of item.tags) tags.append(element("span", tag, "tag tag-muted"));
      if (item.tags.length) details.append(tags);
      const remove = () => dialog("删除位置", element("p", "确认删除“" + item.name + "”？", "place-editor"),
        actions(button("取消", () => modal.close()), button("确认删除",
          () => submit("delete_location", {id: item.id}), "btn btn-danger-outline profile-write")));
      row.append(details, button("编辑", () => editPlace(item), "btn btn-sm"),
        button("删除", remove, "btn btn-sm btn-ghost"));
      list.append(row);
    }
  }

  byId("add-location").onclick = () => editPlace({});

  function editPlace(item) {
    const form = element("form", "", "place-editor");
    const fields = {};
    function field(key, title, type = "text") {
      const label = element("label", title);
      const input = element(type === "select" ? "select" : "input", "", "input");
      input.id = "place-" + key;
      label.htmlFor = input.id;
      if (type === "select") {
        input.add(new Option("GCJ-02 · 高德 / 腾讯地图", "gcj02"));
        input.add(new Option("WGS-84 · GPS", "wgs84"));
      } else input.type = type;
      input.value = key === "tags" ? (item.tags || []).join(", ") :
        item[key] ?? (type === "select" ? "gcj02" : "");
      if (type === "number") {
        input.required = true;
        input.step = "any";
        input.max = key === "latitude" ? 90 : 180;
        input.min = -Number(input.max);
      }
      const row = element("div");
      row.append(label, input);
      form.append(row);
      fields[key] = input;
    }
    field("name", "位置名称");
    fields.name.required = true;
    field("address", "详细地址");
    field("tags", "位置标签");
    fields.tags.placeholder = "如 公司，办公室，前台（逗号分隔）";
    field("coordinateSystem", "坐标系", "select");
    const coords = element("div", "", "place-coords");
    for (const [key, title] of [["latitude", "纬度"], ["longitude", "经度"]]) {
      field(key, title, "number");
      coords.append(form.lastElementChild);
    }
    form.append(coords);
    const options = element("div", "", "place-options");
    for (const [key, title] of [["default", "设为默认"], ["enabled", "允许 AI 发送"]]) {
      const label = element("label");
      const input = element("input");
      input.type = "checkbox";
      input.checked = item[key] === true;
      label.append(input, title);
      options.append(label);
      fields[key] = input;
    }
    const save = button("保存位置", () => form.requestSubmit(), "btn btn-primary profile-write");
    form.append(options, element("small", "默认位置仅在允许 AI 发送时参与匹配。请核对坐标系，避免定位偏差。"),
      actions(button("取消", () => modal.close()), save));
    form.onsubmit = e => {
      e.preventDefault();
      const tags = fields.tags.value.split(/[,，]/).map(t => t.trim()).filter(Boolean);
      submit("save_location", {item: {
        id: item.id || "", name: fields.name.value, address: fields.address.value, tags,
        latitude: fields.latitude.valueAsNumber, longitude: fields.longitude.valueAsNumber,
        coordinateSystem: fields.coordinateSystem.value, default: fields.default.checked,
        enabled: fields.enabled.checked,
      }});
    };
    dialog(item.id ? "编辑位置" : "添加位置", form);
  }

  function dialog(title, ...items) {
    dialogId++;
    stale = false;
    byId("dialog-title").textContent = title;
    hideToast();
    body.ondragover = body.ondragleave = body.ondrop = null;
    body.replaceChildren(...items);
    if (!modal.open) modal.showModal();
    return dialogId;
  }

  function actions(...items) {
    const row = element("div", "", "profile-actions dlg-foot");
    row.append(...items);
    return row;
  }

  const accountSplit = account.querySelector(".account-split");
  const accountList = byId("account-list");
  const accountSummary = byId("account-summary");
  const hint = byId("account-hint");
  const addAccount = byId("add-account");
  let managing = false, accountRequest = 0, accountsLoaded = false;
  let accountItems = [], selectedAccountId = null;
  accountSplit.classList.add("open");
  byId("account-back").onclick = () => accountSplit.classList.remove("open");

  function cleanLabel(item) {
    return item.label || "";
  }

  function accountTitle(item) {
    if (cleanLabel(item) || item.nickname) return cleanLabel(item) || item.nickname;
    if (item.bound !== false) return item.account_id;
    const number = accountItems.indexOf(item) + 1;
    return number ? "新微信 " + number : "新微信";
  }

  function isPendingAccount(item) {
    return ["creating", "created", "removing"].includes(item?.state);
  }

  function isAccountLoggedIn(item) {
    if (isPendingAccount(item)) return false;
    if (item.current && checked) return authenticated;
    return item.authenticated === true;
  }

  function loginState() {
    const logged = accountItems.filter(isAccountLoggedIn);
    return {active: logged.length === 1 ? logged[0] : null, count: logged.length};
  }

  function isAccountOnline(item) {
    if (isPendingAccount(item)) return false;
    if (item.current && checked) return online;
    return item.online === true;
  }

  function accountFace(item, title) {
    const face = element("span", Array.from(title)[0] || "微", "account-face");
    if (typeof item.avatar === "string" && item.avatar.length < 360000 &&
        /^data:image\/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+$/.test(item.avatar)) {
      const img = element("img");
      img.alt = "";
      img.onerror = () => img.remove();
      img.src = item.avatar;
      face.append(img);
    }
    return face;
  }

  function selectedAccount() {
    if (!accountItems.length) {
      selectedAccountId = null;
      return null;
    }
    const existing = selectedAccountId
      ? accountItems.find(item => item.account_id === selectedAccountId)
      : null;
    if (existing) return existing;
    const preferred = accountItems.find(isAccountLoggedIn)
      || accountItems.find(item => item.current)
      || accountItems[0];
    selectedAccountId = preferred.account_id;
    return preferred;
  }

  function selectAccount(item) {
    accountSplit.classList.add("open");
    if (selectedAccountId === item.account_id) return;
    selectedAccountId = item.account_id;
    toggleLogin.syncSelection?.(Boolean(item.current));
    renderAccountSplit();
  }

  function accountRow(item, selected) {
    const title = accountTitle(item);
    const itemAuth = isAccountLoggedIn(item);
    const itemOnline = isAccountOnline(item);
    const isSelected = selected?.account_id === item.account_id;
    const row = element("button", "", isSelected ? "account-row selected" : "account-row");
    row.type = "button";
    if (isSelected) row.setAttribute("aria-current", "true");
    row.onclick = () => selectAccount(item);

    const text = element("div");
    const subParts = [];
    const label = cleanLabel(item);
    if (isPendingAccount(item)) subParts.push("待核查");
    else if (item.bound === false && !itemAuth) subParts.push("未绑定");
    if (label && item.nickname && item.nickname !== title) subParts.push(item.nickname);
    if (item.alias) subParts.push(item.alias);
    if (!subParts.length || subParts.length < 2) subParts.push(item.account_id);
    text.append(element("strong", title), element("small", subParts.join(" · ")));

    const dotClass = isPendingAccount(item) || (itemAuth && !itemOnline)
      ? " is-auth"
      : itemOnline
        ? " is-online"
        : "";
    const dot = element("i", "", "account-dot" + dotClass);
    dot.setAttribute("aria-hidden", "true");
    row.append(accountFace(item, title), text, dot);
    return row;
  }

  function buildHeroBackdrop() {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 440 130");
    svg.setAttribute("preserveAspectRatio", "none");
    svg.setAttribute("aria-hidden", "true");
    const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    for (const [k, v] of [["cx", "288"], ["cy", "53"], ["r", "29"], ["fill", "var(--hero-sun)"]]) {
      circle.setAttribute(k, v);
    }
    svg.append(circle);
    for (const [fill, d] of [
      ["var(--hero-m1)", "M0 85L90 60 115 62 183 28 240 67 260 62 316 87 400 26 440 52V130H0"],
      ["var(--hero-m2)", "M0 111L110 66 164 92 216 69 254 82 311 69 335 71 395 41 440 55V130H0"],
      ["var(--hero-water)", "M0 91H440V130H0"],
      ["var(--hero-m3)", "M0 58L104 73 146 92 230 104H0M440 46L381 69 354 85 288 100H440"],
      ["var(--hero-m4)", "M440 70Q382 95 346 100L286 115 247 130H440"],
    ]) {
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("fill", fill);
      path.setAttribute("d", d);
      svg.append(path);
    }
    for (const [stroke, width, d] of [
      ["var(--hero-shimmer)", "2", "M250 96h32m-68 15h61m-78 8h39"],
      ["var(--hero-birds)", "1.6", "M212 26q6-2 10 4 4-7 10-7m-34 15q5-1 8 3 3-5 8-5"],
    ]) {
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("stroke", stroke);
      path.setAttribute("stroke-width", width);
      path.setAttribute("fill", "none");
      path.setAttribute("d", d);
      svg.append(path);
    }
    return svg;
  }

  const loginRemark = byId("login-remark");
  const loginLabel = byId("login-label");

  function saveLoginRemark() {
    const item = selectedAccount();
    if (loginRemark.hidden || !item?.current || item.bound !== false || !login || managing) return;
    const label = loginLabel.value.trim();
    if (label !== cleanLabel(item)) {
      void manage("rename", {account_id: item.account_id, label, confirm: true});
    }
  }

  loginRemark.onsubmit = event => {
    event.preventDefault();
    saveLoginRemark();
  };
  byId("login-retry").addEventListener("click", saveLoginRemark);

  function renderAccountDetail() {
    const selected = selectedAccount();
    if (!selected?.current || isPendingAccount(selected) || !online) contacts.reset();
    loginRemark.hidden = !login || !selected?.current || selected.bound !== false || isPendingAccount(selected);
    if (!loginRemark.hidden && loginLabel.defaultValue !== cleanLabel(selected)) {
      loginLabel.value = loginLabel.defaultValue = cleanLabel(selected);
    }
    if (!selected) {
      if (accountSummary.contains(logout)) notice.after(logout);
      accountSummary.hidden = true;
      accountSummary.replaceChildren();
      if (!online && !login && byId("login-panel").hidden) {
        notice.textContent = "请检查连接状态，恢复在线后可管理资料。";
      }
      return;
    }
    const pending = isPendingAccount(selected);
    const {active: loggedIn, count} = loginState();
    const multipleLoggedIn = count > 1;
    const serviceAvailable = online || authenticated || login;
    const title = accountTitle(selected);
    const itemAuth = isAccountLoggedIn(selected);
    const itemOnline = isAccountOnline(selected);
    const readyCount = accountItems.filter(item => !isPendingAccount(item)).length;
    const canRemove = !pending && readyCount > 1 && !itemAuth && selected.removable !== false;

    if (selected.current) {
      byId("login-title").textContent = "微信扫码登录 · " + title;
    }

    if (pending) {
      content.hidden = true;
      logout.hidden = true;
      if (accountSummary.contains(logout)) notice.after(logout);
      notice.textContent = "";

      const hero = element("div", "", "account-hero");
      hero.append(buildHeroBackdrop(), accountFace(selected, title));
      const heroInfo = element("div", "", "account-hero-info");
      const heading = element("h2");
      heading.append(element("span", title), element("span", "待核查", "tag tag-amber"));
      const sub = element("div", "", "account-hero-sub");
      sub.append(element("code", selected.account_id));
      heroInfo.append(heading, sub);
      hero.append(heroInfo);

      const heroActions = element("div", "", "account-hero-actions");
      heroActions.append(button("核查状态", () => {
        void manage("reconcile", {account_id: selected.account_id, confirm: true});
      }, "btn btn-primary"));
      hero.append(heroActions);

      const pane = element("div", "", "account-pane");
      const taskLabel = selected.state === "removing" ? "移除待核查" : "创建待核查";
      const noteText = selected.state === "removing"
        ? "上次移除未确认结果。点击「核查状态」，将按原账号 ID 查询 Native 后恢复可见或完成本地清理。"
        : "上次创建未确认结果。点击「核查状态」，将按原账号 ID 查询 Native 后补写停用机器人或清理待核查记录。";
      pane.append(
        line("任务状态", taskLabel),
        line("账号备注", cleanLabel(selected) || "未设置"),
        element("p", noteText, "account-pane-note"),
      );
      accountSummary.replaceChildren(hero, pane);
      accountSummary.hidden = false;
      return;
    }

    if (itemAuth && selected.current && online) {
      accountSummary.hidden = true;
      accountSummary.replaceChildren();
      logout.hidden = false;
      if (info) render();
      else {
        notice.after(logout);
        content.hidden = true;
        load();
      }
      return;
    }

    content.hidden = true;
    const isCurrentAuthOffline = itemAuth && selected.current && !online;
    logout.hidden = !isCurrentAuthOffline;
    notice.textContent = "";

    const hero = element("div", "", "account-hero");
    hero.append(buildHeroBackdrop(), accountFace(selected, title));

    const heroInfo = element("div", "", "account-hero-info");
    const heading = element("h2");
    heading.append(element("span", title));
    if (itemAuth) {
      heading.append(element("span", "当前登录", "tag tag-blue"));
      heading.append(element("span", itemOnline ? "在线" : "离线",
        itemOnline ? "tag tag-green" : "tag tag-muted"));
    } else if (selected.bound === false) {
      heading.append(element("span", "未绑定", "tag tag-muted"));
    } else if (!multipleLoggedIn && !loggedIn && serviceAvailable) {
      heading.append(element("span", "离线", "tag tag-muted"));
    } else {
      heading.append(element("span", "未登录", "tag tag-muted"));
    }
    const sub = element("div", "", "account-hero-sub");
    const idCode = element("code", selected.account_id);
    const copyId = button("", async () => {
      const copied = await copyValue(idCode);
      if (!idCode.isConnected) return;
      if (copied) toast("账号 ID 已复制");
      else toast("浏览器限制了剪贴板访问，已选中内容", "error");
    }, "btn btn-ghost btn-icon profile-icon");
    copyId.title = "复制账号 ID";
    copyId.setAttribute("aria-label", copyId.title);
    copyId.append(byId("copy-icon").content.cloneNode(true));
    sub.append(idCode, copyId);
    heroInfo.append(heading, sub);
    hero.append(heroInfo);

    const heroActions = element("div", "", "account-hero-actions");
    if (!multipleLoggedIn && !loggedIn && serviceAvailable) {
      const loginLabel = selected.bound === false ? "扫码登录" : "重新登录";
      const panel = byId("login-panel");
      if (selected.current) {
        const action = button("", () => {
          if (!login) return;
          toggleLogin();
        }, "btn btn-primary");
        action.dataset.loginLabel = loginLabel;
        action.setAttribute("aria-controls", "login-panel");
        action.textContent = panel.hidden ? loginLabel : "收起扫码";
        action.setAttribute("aria-expanded", String(!panel.hidden));
        heroActions.append(action);
      } else {
        heroActions.append(button(loginLabel, () => {
          void manage("switch", {account_id: selected.account_id, confirm: true}, {autoLogin: true});
        }, "btn btn-primary"));
      }
      if (canRemove) {
        heroActions.append(button("移除", () => confirmAccount(selected, "remove"), "btn btn-danger-outline"));
      }
    } else if (loggedIn && !itemAuth) {
      heroActions.append(button("切换", () => confirmAccount(selected, "switch", loggedIn), "btn btn-primary"));
      if (canRemove) {
        heroActions.append(button("移除", () => confirmAccount(selected, "remove"), "btn btn-danger-outline"));
      }
    } else if (multipleLoggedIn && !itemAuth) {
      if (canRemove) {
        heroActions.append(button("移除", () => confirmAccount(selected, "remove"), "btn btn-danger-outline"));
      }
    } else if (itemAuth && !selected.current) {
      heroActions.append(button("退出登录", () => confirmAccount(selected, "logout"), "btn btn-danger-outline"));
    } else if (isCurrentAuthOffline) {
      heroActions.append(logout);
    }

    if (!isCurrentAuthOffline && !content.contains(logout)) notice.after(logout);

    const pane = element("div", "", "account-pane");

    pane.append(
      line("微信昵称", selected.nickname || "扫码后获取"),
      line("微信号", selected.alias || "尚未绑定", Boolean(selected.alias)),
      remarkLine(selected),
    );


    let noteText = "";
    if (multipleLoggedIn && !itemAuth) {
      noteText = "检测到多个账号处于登录状态，请先在对应已登录账号中退出后再切换。";
    } else if (loggedIn && !itemAuth) {
      noteText = `当前已登录账号「${accountTitle(loggedIn)}」。点击「切换」将先退出当前账号的微信登录，再自动展开「${title}」的扫码登录。`;
    } else if (!itemAuth && serviceAvailable) {
      const verb = selected.bound === false ? "扫码登录" : "重新登录";
      noteText = `点击「${verb}」即可展开扫码二维码；各账号的本地聊天记录与资料目录独立保存。`;
    } else if (itemAuth && !selected.current) {
      noteText = "该账号当前处于登录状态。点击「退出登录」可单独退出，不影响其他账号。";
    } else if (itemAuth) {
      noteText = "当前账号已认证但暂未连上微信，请检查网络或 Native 服务状态。";
    } else {
      noteText = "请检查 Native 连接状态，服务就绪后可登录或切换账号。";
    }
    pane.append(element("p", noteText, "account-pane-note"));

    accountSummary.replaceChildren(hero, pane);
    if (heroActions.childElementCount) {
      heroActions.className = "account-footer";
      accountSummary.append(heroActions);
    }
    accountSummary.hidden = false;
  }

  async function loadCurrentIdentity() {
    const ticket = accountRequest;
    const botId = select.value;
    try {
      const data = await bridge.apiPost("connection/login/accounts", {bot_id: botId, action: "current"});
      if (ticket !== accountRequest || select.value !== botId || !authenticated) return;
      const item = data.accounts?.find(row => row.current);
      if (item) showQuickIdentity(item);
    } catch {
      // An unavailable profile must not block overview statistics.
    }
  }

  const quick = byId("quick-account");
  const menu = byId("account-menu");
  const overviewSwitch = byId("overview-switch");
  menu.ontoggle = async () => {
    for (const trigger of [quick, overviewSwitch]) {
      trigger.setAttribute("aria-expanded", String(menu.matches(":popover-open")));
    }
    if (!menu.matches(":popover-open")) return;
    await manage("list");
    if (menu.textContent === "正在加载…") menu.textContent = "无法加载账号，请重试";
  };
  quick.onclick = overviewSwitch.onclick = event => {
    if (managing || !select.value) return event.preventDefault();
    if (menu.matches(":popover-open")) return;
    const trigger = event.currentTarget;
    const rect = trigger.getBoundingClientRect();
    const width = Math.min(330, innerWidth * .92);
    menu.style.right = Math.min(innerWidth - width - 8, Math.max(8, innerWidth - rect.right)) + "px";
    menu.style.top = rect.bottom + 6 + "px";
    menu.style.maxHeight = Math.max(100, innerHeight - rect.bottom - 18) + "px";
    menu.textContent = "正在加载…";
  };

  function showQuickIdentity(active) {
    const name = active ? accountTitle(active) : "选择微信";
    quick.replaceChildren(element("strong", name));
    if (active) quick.prepend(accountFace(active, name));
  }

  function renderQuick() {
    const {active, count} = loginState();
    showQuickIdentity(active);
    if (!menu.matches(":popover-open")) return;
    const rows = accountItems.map(item => {
      const row = accountRow(item, active);
      row.onclick = () => {
        menu.hidePopover();
        selectAccount(item);
        if (account.hidden) showAccount(true);
        if (isPendingAccount(item) || isAccountLoggedIn(item) || count > 1) return;
        if (active) confirmAccount(item, "switch", active);
        else if (login) {
          if (item.current) toggleLogin({openOnly: true});
          else void manage("switch", {account_id: item.account_id, confirm: true}, {autoLogin: true});
        }
      };
      return row;
    });
    menu.replaceChildren(...rows,
      button("＋ 添加微信", () => {
        menu.hidePopover();
        if (account.hidden) showAccount(true);
        addAccount.click();
      }, "btn btn-primary"),
      button("管理微信账号", () => {
        menu.hidePopover();
        showAccount(true);
      }, "btn btn-ghost"));
  }

  function renderAccountSplit() {
    renderQuick();
    if (account.hidden) return;
    const selected = selectedAccount();
    accountList.replaceChildren(...accountItems.map(item => accountRow(item, selected)));
    renderAccountDetail();
  }

  async function manage(action, fields = {}, options = {}) {
    if (managing) return;
    const botId = select.value;
    const ticket = ++accountRequest;
    const current = () => ticket === accountRequest && select.value === botId;
    let loadingId = 0;
    let needsListRefresh = false;
    if (action !== "list") {
      managing = true;
      modal.close();
      const loadingMsg = action === "rename" ? "正在保存备注…" : action === "add"
        ? "正在添加账号…"
        : action === "remove"
          ? "正在移除账号…"
          : action === "reconcile"
            ? "正在核查账号状态…"
            : action === "logout"
              ? "正在退出微信登录…"
              : fields.logout
                ? "正在退出当前账号并切换…"
                : "正在切换账号…";
      loadingId = toast(loadingMsg, "loading");
      accountList.inert = accountSummary.inert = addAccount.disabled = true;
    }
    try {
      const data = await bridge.apiPost("connection/login/accounts", {bot_id: botId, action, ...fields});
      if (!current()) return;
      if (data.reason) {
        if (data.bot_id && data.bot_id !== botId) {
          await onAccountSwitch(data.bot_id, {errorReason: data.reason});
          return;
        }
        toast(data.reason, "error");
        if (action === "switch") needsListRefresh = true;
        if (action === "list" && login && !accountItems.length) toggleLogin({openOnly: true});
        return;
      }
      if (action === "switch" && data.bot_id) {
        await onAccountSwitch(data.bot_id, {
          autoLogin: options.autoLogin === true,
          remoteConfirmed: data.remote_confirmed,
        });
        return;
      }
      if (action === "remove" && data.bot_id && data.bot_id !== botId) {
        await onAccountSwitch(data.bot_id, {removed: true});
        return;
      }
      if (!Array.isArray(data.accounts)) return;
      accountsLoaded = true;
      accountItems = data.accounts;
      if (action === "add") {
        const created = accountItems.find(item => item.account_id === data.created_account_id);
        if (created) {
          selectAccount(created);
          const {active, count} = loginState();
          if (!isPendingAccount(created) && (options.source
            ? active?.account_id === options.source
            : !count && login)) {
            managing = false;
            return await manage("switch", {
              account_id: created.account_id, confirm: true,
              ...(options.source ? {logout: true, source_account_id: options.source} : {}),
            }, {autoLogin: true});
          }
        } else {
          accountSplit.classList.add("open");
          renderAccountSplit();
        }
      } else {
        renderAccountSplit();
      }
      hint.textContent = "每个账号绑定一个微信，点击左侧账号查看详情或切换。";
      if (action === "rename") toast("备注已更新");
      else if (action === "add") toast("微信账号已添加");
      else if (action === "remove") toast("微信账号已移除");
      else if (action === "reconcile") toast("账号状态核查完成");
      else if (action === "logout") {
        if (data.remote_confirmed === false) {
          toast("本地已退出，微信端未确认，请在手机上核查登录设备。", "error");
        } else {
          toast("微信已退出登录，本地资料已保留");
        }
      }
    } catch {
      if (current()) {
        toast(
          action === "list"
            ? "账号列表加载失败，请检查管理员权限和 Native 连接。"
            : "操作未确认，请刷新并检查账号状态、管理员权限和 Native 连接。",
          "error",
        );
        if (action === "switch") needsListRefresh = true;
        if (action === "list" && login && !accountItems.length) toggleLogin({openOnly: true});
      }
    } finally {
      if (loadingId) profileToast.hideLoading(loadingId);
      if (current()) managing = loginRemark.inert = accountList.inert = accountSummary.inert = addAccount.disabled = false;
      if (needsListRefresh && current()) void manage("list");
    }
  }

  function confirmAccount(item, action, loggedIn = null) {
    const remove = action === "remove";
    const targetName = accountTitle(item);
    const cancel = button("取消", () => modal.close());
    cancel.autofocus = true;
    if (remove) {
      const summary = item.label && item.label !== targetName
        ? `${targetName}（${item.label} · ${item.account_id}）`
        : `${targetName}（${item.account_id}）`;
      dialog("移除微信账号？", element("p", summary),
        element("p", "移除后将取消注册并移除对应机器人，保留本地文件。"),
        actions(cancel,
          button("确认移除", () => void manage("remove", {account_id: item.account_id, confirm: true}),
            "btn btn-danger-outline")));
      return;
    }
    if (action === "logout") {
      dialog("退出微信登录？",
        element("p", `将退出账号「${targetName}」（${item.account_id}）的微信登录。`),
        element("p", "退出后将停止该账号的登录状态，保留本地资料和聊天记录，可重新扫码登录。"),
        actions(cancel,
          button("确认退出", () => void manage("logout", {account_id: item.account_id, confirm: true}),
            "btn btn-danger-outline")));
      return;
    }
    const currentName = loggedIn ? accountTitle(loggedIn) : "";
    const lead = currentName
      ? `将退出「${currentName}」，再扫码登录「${targetName}」。`
      : `即将切换到账号「${targetName}」（${item.account_id}）。`;
    const note = currentName
      ? "原账号的聊天记录和配置会保留。"
      : "切换完成后将自动展开目标账号的扫码二维码。";
    dialog("切换微信账号？", ...(loggedIn ? [transfer(loggedIn, item)] : []), element("p", lead), element("p", note),
      actions(cancel,
        button(currentName ? "确认退出并切换" : "确认切换",
          () => void manage("switch", {
            account_id: item.account_id,
            confirm: true,
            ...(loggedIn ? {logout: true, source_account_id: loggedIn.account_id} : {}),
          }, {autoLogin: true}),
          "btn btn-primary")));
  }

  function remarkLine(item) {
    const row = line("账号备注", cleanLabel(item) || "未设置");
    const edit = button("", () => editRemark(item), "btn btn-ghost btn-icon profile-icon");
    edit.title = "修改备注";
    edit.setAttribute("aria-label", edit.title);
    edit.append(byId("edit-profile").querySelector("svg").cloneNode(true));
    row.append(edit);
    return row;
  }

  function transfer(source, target) {
    const block = element("div", "", "account-transfer");
    for (const item of [source, target]) {
      const name = item ? accountTitle(item) : "新微信";
      const portrait = element("div");
      portrait.append(accountFace(item || {}, name), element("strong", name));
      if (item) {
        const identity = item.nickname && item.nickname !== name ? item.nickname : item.alias;
        portrait.append(element("small", identity || (item.bound === false ? "等待扫码" : item.account_id)));
      }
      if (!block.childElementCount) block.append(portrait, "→");
      else block.append(portrait);
    }
    return block;
  }

  addAccount.onclick = () => editRemark(null);

  function editRemark(item) {
    const {active, count} = loginState();
    const source = item ? null : active;
    const form = element("form");
    form.noValidate = true;
    const input = element("input", "", "input");
    input.id = "account-label";
    input.value = item ? cleanLabel(item) : "";
    input.maxLength = 32;
    input.placeholder = "选填，留空使用微信昵称";
    if (source) form.append(transfer(source, null),
      element("p", "将退出「" + accountTitle(source) + "」并打开扫码登录。原账号的聊天记录和配置会保留。"));
    const label = element("label", "账号备注");
    label.htmlFor = input.id;
    const caption = source ? "确认退出并扫码" : count || !login ? "确认添加" : "开始扫码";
    const save = button(item ? "保存" : caption, null, "btn btn-primary");
    save.type = "submit";
    form.append(label, input);
    if (!item) form.append(element("p", "将创建独立的机器人和微信资料目录，默认关闭私聊和群聊自动回复。"));
    form.append(actions(button("取消", () => modal.close()), save));
    form.onsubmit = event => {
      event.preventDefault();
      const fields = {label: input.value.trim(), confirm: true};
      if (item) void manage("rename", {...fields, account_id: item.account_id});
      else void manage("add", fields, {source: source?.account_id});
    };
    dialog(item ? "修改账号备注" : "添加微信账号", form);
    input.select();
  }

  logout.onclick = () => {
    const botId = select.value;
    const confirm = button("确认退出", async () => {
      if (logout.disabled || logout.hidden || select.value !== botId) return;
      logout.disabled = true;
      modal.close();
      const loadingId = toast("正在退出微信登录…", "loading");
      let result;
      try {
        result = await bridge.apiPost("connection/login/logout", {bot_id: botId, confirm: true});
      } catch {
        // Bridge errors can include private upstream details.
      } finally {
        profileToast.hideLoading(loadingId);
        logout.disabled = false;
      }
      if (select.value === botId) onLogout(botId, result);
    }, "btn btn-danger-outline");
    dialog("退出微信登录？",
      element("p", "将退出机器人「" + botId + "」当前登录的微信。退出后将停止收发消息，保留本地资料和聊天记录，可重新扫码登录。"),
      actions(button("取消", () => modal.close()), confirm));
  };

  async function submit(action, fields = {}) {
    if (stale) return;
    if (busy) {
      toast("正在加载，请稍后再试。", "error");
      return;
    }
    busy = true;
    const ticket = epoch, id = dialogId;
    body.inert = true;
    const loadingId = toast("处理中…", "loading");
    try {
      const data = await call(action, fields);
      if (ticket !== epoch || id !== dialogId || !modal.open) return;
      if (data.image) qrDialog(data.image);
      else if (data.ok) {
        modal.close();
        toast("保存成功");
      } else toast(data.reason || "保存失败，请稍后再试。", "error");
    } catch {
      if (id === dialogId && modal.open) toast("请求未完成，请稍后刷新。", "error");
    } finally {
      profileToast.hideLoading(loadingId);
      if (ticket === epoch) {
        busy = false;
        body.inert = false;
        if (!modal.open && dialogId !== id) load();
      }
    }
  }

  async function generateSignature(event) {
    if (!info?.editable) return;
    if (busy) {
      toast("资料加载中，请稍后再试。", "error");
      return;
    }
    const trigger = event.currentTarget;
    const ticket = epoch;
    const botId = select.value;
    busy = true;
    trigger.disabled = true;
    byId("edit-profile").disabled = byId("sync-profile").disabled = true;
    let loadingId = toast("正在生成签名…", "loading");
    let saving = false;
    try {
      const draft = await bridge.apiPost("connection/profile", {bot_id: botId, action: "signature"});
      if (ticket !== epoch || botId !== select.value) return;
      if (!draft.signature) {
        toast(draft.reason || "生成失败，请稍后再试。", "error");
        return;
      }
      if (draft.signature === info.profile.signature) {
        toast("生成的签名与当前相同，未修改。");
        return;
      }
      saving = true;
      loadingId = toast("正在保存签名…", "loading");
      const result = await call("patch", {fields: {signature: draft.signature}});
      if (ticket !== epoch) return;
      if (result.ok) toast("签名已更新");
      else toast(result.reason || "签名保存失败", "error");
    } catch {
      if (ticket === epoch) {
        toast(saving ? "未能确认保存结果，正在刷新资料。" : "生成失败，请稍后再试。", "error");
      }
    } finally {
      profileToast.hideLoading(loadingId);
      if (ticket === epoch) {
        busy = false;
        trigger.disabled = false;
        byId("edit-profile").disabled = byId("sync-profile").disabled = false;
        if (saving) load();
      }
    }
  }

  function edit() {
    const p = info.profile;
    const form = element("form");
    const inputs = {};
    const preview = element("small");
    const save = button("保存修改", () => submit("patch", {fields: changes()}), "btn btn-primary profile-write");
    const bytes = text => new TextEncoder().encode(text).length;
    const changes = () => {
      const fields = {};
      for (const key of Object.keys(labels)) {
        if (inputs[key].value !== (p[key] || "")) fields[key] = inputs[key].value;
      }
      return fields;
    };
    function add(key, label, value) {
      const row = element("div", "", "profile-line");
      const caption = element("label", label);
      const field = element(key === "gender" ? "select" : "input");
      if (key === "gender") {
        for (const [v, name] of Object.entries(genders)) {
          if (v !== "unspecified" || v === value) field.add(new Option(name, v));
        }
      }
      field.value = value || "";
      inputs[key] = field;
      field.className = "input";
      field.id = "profile-input-" + key;
      caption.htmlFor = field.id;
      row.append(caption, field);
      form.append(row);
    }
    for (const [key, name] of Object.entries(labels)) {
      add(key, name, p[key]);
    }
    form.oninput = () => {
      const nick = bytes(inputs.nickname.value), pat = bytes(inputs.patSuffix.value);
      const sig = Array.from(inputs.signature.value).reduce((n,c) => n + (c.codePointAt(0) < 128 ? 1 : 2), 0);
      preview.textContent = "昵称 " + nick + "/64 字节 · 签名 " + sig + "/60 · 后缀 " + pat +
        "/16 字节。预览：朋友拍了拍我" + inputs.patSuffix.value;
      const fields = changes();
      if (!stale) hideToast();
      const dirty = Object.keys(fields).length > 0;
      save.disabled = stale || !dirty || !inputs.nickname.value.trim() || nick > 64 || pat > 16 || sig > 60;
    };
    form.onsubmit = e => e.preventDefault();
    form.append(preview, actions(button("取消", () => modal.close()), save));
    dialog("编辑个人资料", form);
    form.oninput();
  }

  function qrDialog(src) {
    const img = element("img");
    img.alt = "个人名片二维码";
    img.src = src;
    const download = element("a", "保存二维码", "btn btn-primary");
    download.href = src;
    download.download = "wechat-qr." + src.split(";")[0].split("/")[1];
    const reset = button("重置二维码", () => {
      dialog("重置个人二维码？", element("p", "原有二维码将失效，已分享的旧码将无法继续使用。"),
        actions(button("取消", () => modal.close()), button("确认重置", () => submit("reset"), "btn btn-danger-outline profile-write")));
    }, "btn btn-danger-outline profile-write");
    dialog("我的二维码", img, actions(reset, download));
  }

  function photo(kind) {
    const face = kind === "avatar";
    const defaultPrompt = "拖拽图片到此处，或点击选择";
    const defaultHint = "支持 JPG / PNG / WebP / GIF · 单文件 ≤ 10 MiB · 动图仅保留静态画面";
    const zone = element("label", "", "dropzone");
    const prompt = element("strong", defaultPrompt);
    const hint = element("small", defaultHint, "field-hint");
    const file = element("input");
    file.type = "file";
    file.accept = "image/jpeg,image/png,image/webp,image/gif";
    zone.append(byId("upload-icon").content.cloneNode(true), prompt, hint, file);

    const stage = element("div", "", "photo-stage");
    const canvasWrap = element("div", "", "photo-canvas-wrap");
    const canvas = element("canvas");
    canvas.width = face ? 1080 : 1920;
    canvas.height = 1080;
    canvasWrap.append(canvas);

    const zoomRow = element("div", "", "photo-zoom");
    const zoomLabel = element("label", "缩放");
    zoomLabel.htmlFor = "profile-photo-zoom";
    const zoom = element("input");
    zoom.id = "profile-photo-zoom";
    zoom.type = "range";
    zoom.setAttribute("aria-label", "缩放");
    zoom.min = "1"; zoom.max = "3"; zoom.step = "0.01"; zoom.value = "1";
    const zoomValue = element("output", "100%", "mono");
    zoomRow.append(zoomLabel, zoom, zoomValue);
    stage.append(canvasWrap, zoomRow);
    stage.hidden = true;

    const save = button("确认更换", () => {
      const image = canvas.toDataURL(face ? "image/png" : "image/jpeg", .94).split(",")[1];
      if (image.length > 13981016) toast("图片过大，请选择较小的图片。", "error");
      else submit("upload", {kind, image});
    }, "btn btn-primary profile-write");
    save.disabled = true;
    const id = dialog(
      face ? "更换头像" : "更换朋友圈封面",
      zone,
      stage,
      actions(button("取消", () => modal.close()), save)
    );
    let pickSeq = 0;
    function resetSelection() {
      zone.classList.remove("has-file");
      prompt.textContent = defaultPrompt;
      hint.textContent = defaultHint;
      stage.hidden = true;
      save.disabled = true;
    }
    async function pick(source) {
      const seq = ++pickSeq;
      if (!source || source.size > 10485760 || !file.accept.split(",").includes(source.type)) {
        resetSelection();
        toast("请检查图片大小和格式。", "error");
        return;
      }
      let img;
      try {
        img = await createImageBitmap(source);
      } catch {
        if (dialogId === id && seq === pickSeq && modal.open) {
          resetSelection();
          toast("无法读取图片。", "error");
        }
        return;
      }
      if (dialogId !== id || seq !== pickSeq || !modal.open) return;
      hideToast();
      zone.classList.add("has-file");
      prompt.textContent = source.name || "已选择图片";
      hint.textContent = "点击或拖拽可重新选择图片 · 拖动下方画面调整裁剪位置";
      stage.hidden = false;
      save.disabled = stale;
      zoom.value = "1";
      zoomValue.textContent = "100%";
      const w = canvas.width, h = canvas.height;
      let x = 0, y = 0, last;
      function draw() {
        const value = Number(zoom.value);
        zoomValue.textContent = Math.round(value * 100) + "%";
        const scale = Math.max(w/img.width, h/img.height) * value;
        const width = img.width * scale, height = img.height * scale;
        x = Math.min((width-w)/2, Math.max((w-width)/2, x));
        y = Math.min((height-h)/2, Math.max((h-height)/2, y));
        const ctx = canvas.getContext("2d");
        ctx.clearRect(0,0,w,h);
        ctx.drawImage(img, (w-width)/2+x, (h-height)/2+y, width, height);
      }
      canvas.onpointerdown = e => { last = e; canvas.setPointerCapture(e.pointerId); };
      canvas.onpointermove = e => {
        if (!canvas.hasPointerCapture(e.pointerId)) return;
        x += (e.clientX-last.clientX)*w/canvas.clientWidth;
        y += (e.clientY-last.clientY)*h/canvas.clientHeight;
        last = e;
        draw();
      };
      zoom.oninput = draw;
      draw();
    }
    file.onchange = () => void pick(file.files[0]);
    body.ondragover = e => { e.preventDefault(); zone.classList.add("dragover"); };
    body.ondragleave = e => { if (!body.contains(e.relatedTarget)) zone.classList.remove("dragover"); };
    body.ondrop = e => {
      e.preventDefault();
      zone.classList.remove("dragover");
      void pick(e.dataTransfer?.files?.[0]);
    };
  }

  modal.onclose = () => {
    hideToast({modal});
    dialogId++;
    body.ondragover = body.ondragleave = body.ondrop = null;
    body.replaceChildren();
    body.inert = false;
    if (info && online && !account.hidden) load();
  };
  byId("close-profile").onclick = () => modal.close();
  byId("overview-tab").onclick = () => showAccount(false);
  byId("attachments-tab").onclick = () => showAccount(false, false, true);
  byId("groups-tab").onclick = () => showAccount(false, true);
  byId("go-login").onclick = () => {
    const cur = accountItems.find(item => item.current);
    selectedAccountId = cur ? cur.account_id : null;
    accountSplit.classList.add("open");
    showAccount(true);
  };
  byId("account-tab").onclick = () => showAccount(true);
  byId("sync-profile").onclick = () => load(true);
  byId("edit-profile").onclick = edit;
  byId("personal-qr").onclick = () => { dialog("我的二维码"); submit("qr-code"); };
  byId("change-cover").onclick = () => photo("cover");
  for (const [kind, parent] of Object.entries(images)) {
    parent.onclick = () => {
      const img = parent.querySelector("img");
      if (!img.hasAttribute("src")) {
        if (info.editable) photo(kind);
        return;
      }
      dialog(img.alt, img.cloneNode());
      if (kind === "avatar" && info.editable) {
        body.append(actions(button("更换头像", () => photo(kind), "btn btn-primary profile-write")));
      }
    };
  }
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && body.querySelector("a[download]")) modal.close();
    if (!document.hidden && !account.hidden && online) load();
  });
  return {connection, reset() {
    menu.hidePopover();
    menu.replaceChildren();
    loginRemark.hidden = true;
    loginLabel.value = loginLabel.defaultValue = "";
    showQuickIdentity(null);
    accountRequest++;
    accountsLoaded = false;
    managing = loginRemark.inert = accountList.inert = accountSummary.inert = addAccount.disabled = false;
    accountItems = [];
    selectedAccountId = null;
    accountSplit.classList.add("open");
    accountList.replaceChildren();
    if (accountSummary.contains(logout)) notice.after(logout);
    accountSummary.hidden = true;
    accountSummary.replaceChildren();
    hint.textContent = "";
    byId("login-title").textContent = "微信扫码登录";
    online = login = authenticated = checked = false;
    logout.hidden = true;
    attachments.reset();
    groups.connection(false);
    clear();
    byId("go-login").hidden = true;
  }};
}

import {createAttachments} from "./attachments.js";
import {createGroupView} from "./groups.js";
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

export function createProfileView(bridge, select) {
  const attachments = createAttachments(bridge, select);
  const groups = createGroupView(bridge, select);
  const overview = byId("overview-view");
  const account = byId("account-view");
  const content = byId("profile-content");
  const notice = byId("profile-notice");
  const modal = byId("profile-dialog");
  const body = byId("dialog-body");
  const images = {avatar: byId("profile-avatar"), cover: byId("view-cover")};
  let online = false, login = false, epoch = 0, dialogId = 0;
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
      params.revision = action === "patch" ? editRevision(info) : info.revision;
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
    if (active && online) load();
    if (!active) clear();
  }

  function clear() {
    hideToast();
    epoch++;
    busy = false;
    byId("sync-profile").disabled = false;
    info = null;
    signal = undefined;
    modal.close();
    content.hidden = true;
    notice.textContent = "";
    for (const id of ["profile-name", "profile-signature", "profile-alias", "profile-fields", "profile-info"]) {
      byId(id).replaceChildren();
    }
    for (const parent of Object.values(images)) parent.querySelector("img").removeAttribute("src");
  }

  function connection(result) {
    online = result.health === "online" || result.wechat_online === true;
    const needsLogin = result.health === "offline" && result.auth_state === "unauthenticated";
    const firstLogin = needsLogin && !login;
    login = needsLogin;
    if (!online) clear();
    if (firstLogin && byId('attachments-view').hidden) showAccount(true);
    groups.connection(online);
    byId("go-login").hidden = !login || !account.hidden;
    if (online && !account.hidden) load();
    else if (!online && !login && byId("login-panel").hidden) {
      notice.textContent = "请检查连接状态，恢复在线后可管理资料。";
    }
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
        const changed = body.querySelector("form")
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
      render();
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
      if (ticket !== epoch) return;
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
    notice.textContent = editable ? "" : "只读模式，请检查 Admin Token 和 Native 服务身份。";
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
    images.avatar.title = editable ? "查看或更换头像" : "预览头像";
    images.avatar.setAttribute("aria-label", images.avatar.title);
    for (const id of ["change-cover", "edit-profile"]) byId(id).disabled = !editable;
    byId("personal-qr").disabled = !info.editable;
    content.hidden = false;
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
  byId("go-login").onclick = byId("account-tab").onclick = () => showAccount(true);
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
    online = login = false;
    attachments.reset();
    groups.connection(false);
    clear();
    byId("go-login").hidden = true;
  }};
}

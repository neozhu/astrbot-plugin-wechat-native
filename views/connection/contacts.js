import {createToast} from "./toast.js";
import {formatRelativeTime} from "./time.js";

const byId = id => document.getElementById(id);
const flags = {chatsOnly:"仅聊天", hideMyPosts:"不让他看我的朋友圈", hideTheirPosts:"不看他的朋友圈"};
const relations = {friend:"好友", non_contact:"非好友", unknown:"关系未知", all:"全部关系"};
const nameOf = p => p.remark || p.nickname || p.displayName || p.username;
function node(tag, text = "", cls = "") {
  const el = document.createElement(tag);
  el.className = cls;
  el.textContent = text;
  return el;
}
function row(...items) {
  const el = node("div", "", "contact-row");
  el.append(...items);
  return el;
}
function button(text, fn, cls = "btn") {
  const el = node("button", text, cls);
  el.type = "button";
  el.onclick = fn;
  return el;
}
function iconButton(title, source, fn) {
  const el = button("", fn, "btn btn-ghost btn-icon profile-icon");
  el.title = title;
  el.setAttribute("aria-label", title);
  const icon = byId(source);
  el.append((icon.content || icon.querySelector("svg")).cloneNode(true));
  return el;
}
function input(title, value = "") {
  const el = node("input");
  el.className = "input";
  el.placeholder = title;
  el.setAttribute("aria-label", title);
  el.value = value;
  return el;
}
function select(title, entries, value, change) {
  const el = node("select");
  el.setAttribute("aria-label", title);
  for (const [id, name] of entries) el.add(new Option(name, id));
  el.value = value;
  el.onchange = () => change(el.value);
  return el;
}
function check(title, on = false) {
  const label = node("label");
  const box = node("input");
  box.type = "checkbox";
  box.checked = on;
  label.append(box, " ", title);
  return label;
}
function field(title, value) {
  const el = node("div", "", "profile-line contact-field");
  el.append(node("span", title), node("span", (typeof value === "string" ? value.trim() : value) || "未提供", "flexible"));
  return el;
}

export function createContacts(bridge, robot) {
  const pane = byId("contacts-pane"), tabs = byId("account-tabs");
  const drawer = byId("contact-drawer"), editor = byId("contact-editor");
  const badge = tabs.querySelector("small"), toast = createToast("contacts");
  let scope, owner, bot, tab = "profile", epoch = 0, request = 0, timer;
  let people = [], labels = [], selected = new Set(), batch = false;
  let search = "", relation = "friend", filter = "", direction = "incoming";
  let focus, list, counter, more, partial, writing = false;
  let query, categorySelect, canEdit, composing = false;
  let loadedPages = 0;
  let detailId = 0, loadingAvatars = false;
  const avatarQueue = [];
  const avatarCache = new Map();
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) if (entry.isIntersecting) {
      observer.unobserve(entry.target);
      avatarQueue.push(entry.target);
    }
    drainAvatars();
  });
  const requestIds = new Set();
  const accepted = new Map();
  let badgeVersion = 0, requestClock;
  const active = () => scope && robot.value === bot && !byId("profile-content").hidden;
  async function api(action, args = {}) {
    const ticket = epoch;
    if (!active()) throw new Error();
    const data = await bridge.apiPost("connection/contacts", {bot_id:bot, scope, action, ...args});
    if ((ticket !== epoch && action !== "pending_count") || !active() || (data.scope && data.scope !== scope)) throw new Error();
    return data;
  }
  function error(text) {
    const msg = text || "请求未完成，请核对账号、权限和连接。";
    const target = editor.open ? editor : drawer.open ? drawer : null;
    if (target) target.querySelector("[role=status]").textContent = msg;
    else toast.show(msg, "error");
  }
  function openDialog(target, title, ...children) {
    const head = row(node("h3", title, "flexible"), iconButton("关闭", "close-profile", () => target.close()));
    head.classList.add("contact-heading");
    target.setAttribute("aria-label", title);
    const notice = node("p");
    notice.setAttribute("role", "status");
    target.replaceChildren(head, notice, ...children);
    if (!target.open) target.showModal();
  }
  function submitButton(submit, save, cls) {
    const confirm = button(submit, async () => {
      if (writing) return;
      const ticket = epoch;
      writing = confirm.disabled = true;
      try { await save(); }
      catch { if (ticket === epoch && editor.open && confirm.isConnected) error(); }
      finally {
        if (ticket === epoch) writing = false;
        confirm.disabled = false;
      }
    }, cls);
    return confirm;
  }
  function edit(title, children, submit, save, danger = false) {
    const confirm = submitButton(submit, save, danger ? "btn btn-danger-outline" : "btn btn-primary");
    openDialog(editor, title, ...children, row(button("取消", () => editor.close()), confirm));
  }
  function confirm(title, msg, action, args) {
    edit(title, [node("p", msg)], "确认"+title, () => mutate(action, {...args, confirm:true}), true);
  }
  function invalidate() {
    epoch++;
    request++;
    detailId++;
    clearTimeout(timer);
    clearInterval(requestClock);
    observer.disconnect();
    avatarQueue.length = 0;
    editor.close();
    drawer.close();
    editor.replaceChildren();
    drawer.replaceChildren();
    pane.replaceChildren();
    writing = batch = false;
    people = [];
    loadedPages = 0;
    selected.clear();
    list = counter = more = focus = query = categorySelect = null;
    drawer.inert = composing = false;
  }
  function show(next, category = "", term = "") {
    invalidate();
    tab = next;
    search = term;
    relation = "friend";
    filter = category;
    direction = "incoming";
    for (const b of tabs.children) b.setAttribute("aria-pressed", String(b.dataset.accountTab === tab));
    pane.hidden = tab === "profile";
    byId("personal-pane").hidden = !pane.hidden;
    if (tab === "requests") requestClock = setInterval(updateRequestTimes, 60000);
    if (!pane.hidden) void load();
  }
  function reset() {
    scope = bot = owner = null;
    avatarCache.clear();
    labels = [];
    badge.hidden = true;
    badge.textContent = "";
    toast.hide();
    badgeVersion++;
    accepted.clear();
    requestIds.clear();
    invalidate();
  }
  for (const b of tabs.children) b.onclick = () => show(b.dataset.accountTab);
  drawer.onclose = () => {
    if (drawer.open) return;
    detailId++;
    drawer.replaceChildren();
    (focus?.isConnected ? focus : query)?.focus({preventScroll:true});
  };
  if (!("closedBy" in HTMLDialogElement.prototype)) {
    drawer.addEventListener("click", event => {
      if (event.target !== drawer || editor.open) return;
      const rect = drawer.getBoundingClientRect();
      if (
        rect.top <= event.clientY && event.clientY <= rect.bottom &&
        rect.left <= event.clientX && event.clientX <= rect.right
      ) return;
      drawer.close();
    });
  }
  editor.onclose = () => { if (!editor.open) editor.replaceChildren(); };
  function bind(next, name) {
    if (next !== scope || robot.value !== bot) {
      reset();
      scope = next;
      bot = robot.value;
      show(tab);
      if (scope && tab !== "requests") {
        const version = badgeVersion;
        void api("pending_count").then(data=>{
          if (version === badgeVersion) updateBadge(data.pending);
        }).catch(()=>{});
      }
    }
    owner = name;
  }
  async function mutate(action, args, requestState) {
    const ticket = epoch;
    const source = editor.open ? editor.firstChild : drawer.firstChild;
    const result = await api(action, args);
    if (source && !source.isConnected) return;
    if (result.reason || !["confirmed","accepted"].includes(result.status)) {
      error(result.reason || "操作结果待核对，请勿重复提交。");
      return;
    }
    editor.close();
    if (action === "accept_request") {
      accepted.set(args.target,requestState);
      followUp(args.target);
      await load();
      return;
    }
    const outcome = {requested:"申请已提交，等待对方接受", sync_pending:"已添加，资料待同步",
      contact:"已是好友，可在联系人中设置备注和标签"}[result.relationship];
    toast.show(outcome || (action === "delete_request" ? "已删除本地申请记录" :
      result.status === "confirmed" ? "已核对当前状态" : "已受理，等待微信同步"));
    if (action === "delete_contact") drawer.close();
    if (action === "send_request") direction = "outgoing";
    if (drawer.open && args.target) {
      const expect = ["remark","set_labels","starred","blocked","privacy"].includes(action)
        ? {action, value: args.value} : null;
      await detail(args.target, false, true, expect);
      return;
    }
    if (ticket === epoch) await load();
  }
  function avatar(p) {
    const el = node("span", Array.from(nameOf(p))[0], "contact-avatar");
    el.dataset.uid = p.username;
    const cached = avatarCache.get(p.username);
    if (cached) showAvatar(el, cached);
    else observer.observe(el);
    return el;
  }
  function showAvatar(el, src) {
    avatarNotice(el, "");
    const img = node("img");
    img.alt = "";
    img.src = src;
    el.replaceChildren(img);
  }
  function avatarNotice(el, message) {
    el.title = message;
    const hint = el.closest(".contact-identity")?.querySelector(".avatar-notice");
    if (hint) hint.textContent = message;
  }
  async function drainAvatars() {
    if (loadingAvatars || !active()) return;
    const entries = new Map();
    while (entries.size < 3 && avatarQueue.length) {
      const el = avatarQueue.shift();
      if (!el.isConnected) continue;
      const uid = el.dataset.uid;
      const cached = avatarCache.get(uid);
      if (cached) showAvatar(el, cached);
      else {
        if (!entries.has(uid)) entries.set(uid, []);
        entries.get(uid).push(el);
      }
    }
    if (!entries.size) return;
    loadingAvatars = true;
    try {
      const targets = [...entries.keys()];
      const data = await api("avatars", {targets});
      targets.forEach((uid, i) => {
        const src = data.images?.[i];
        if (typeof src !== "string" || !/^data:image\/(png|jpeg|gif|webp);base64,/.test(src)) {
          for (const el of entries.get(uid)) {
            if (!el.isConnected) continue;
            avatarNotice(el, data.reasons?.[i] || "头像暂时不可用。");
            if (data.pending?.[i] && !el.dataset.rechecked) {
              el.dataset.rechecked = "true";
              setTimeout(() => { if (el.isConnected) observer.observe(el); }, 2000);
            }
          }
          return;
        }
        if (src.length <= 128 * 1024) {
          avatarCache.set(uid, src);
          if (avatarCache.size > 200) avatarCache.delete(avatarCache.keys().next().value);
        }
        for (const el of entries.get(uid)) if (el.isConnected) showAvatar(el, src);
      });
    } catch { /* Keep initials for missing images. */ }
    finally { loadingAvatars = false; void drainAvatars(); }
  }
  function toolbar(...items) {
    const bar = row(...items);
    bar.classList.add("contact-bar");
    return bar;
  }
  function retry(message) {
    if (query?.isConnected) {
      more.hidden = true;
      list.replaceChildren(row(node("p",message || "暂时无法读取。"),button("重试",()=>load())));
      return;
    }
    pane.replaceChildren(row(node("p", message || "暂时无法读取，请检查连接。"),
      button("重试", () => load())));
  }
  async function load(cursor = "", sync = false, keepPages = 1, manual = false) {
    const id = ++request;
    if (!scope) { pane.textContent = "无法确认账号身份，请同步微信资料。"; return; }
    const messages = {
      labels: ["正在同步标签…", "标签已同步"],
      requests: ["正在刷新好友申请…", "好友申请已刷新"],
      contacts: ["正在刷新联系人列表…", "联系人列表已刷新"],
    }[tab];
    const loadingId = manual && messages ? toast.show(messages[0], "loading") : 0;
    const y = list?.scrollTop || 0;
    if (!cursor && !list) pane.textContent = "正在读取…";
    if (more) more.disabled = true;
    try {
      if (tab === "labels") {
        const data = await api(sync ? "sync_labels" : "labels");
        if (id !== request) return;
        if (!data.items) return retry(data.reason);
        labels = data.items;
        renderLabels(data);
        if (manual) toast.show(messages[1]);
      } else if (tab === "requests") {
        const data = await api("requests", {cursor, direction});
        if (id !== request) return;
        if (!data.items) return retry(data.reason);
        renderRequests(data, cursor);
        if (manual) toast.show(messages[1]);
      } else if (tab === "contacts") {
        const [data, tags] = await Promise.all([
          api("list", {search, relation, cursor}),
          cursor ? null : api("labels").catch(() => null)
        ]);
        if (id !== request) return;
        if (!data.items) return retry(data.reason);
        if (tags?.items) labels = tags.items;
        if (!cursor) {
          loadedPages = 0;
          people = [];
          selected.clear();
          partial = false;
          if (!query?.isConnected || canEdit !== data.editable) directory(data.editable);
          updateCategories();
        }
        const seen = new Set(people.map(p => p.username));
        let page = data;
        while (true) {
          loadedPages++;
          partial ||= page.partial;
          for (const p of page.items) {
            if (!seen.has(p.username)) people.push(p);
            seen.add(p.username);
          }
          if (loadedPages >= keepPages || !page.cursor || page.cursor === cursor) break;
          cursor = page.cursor;
          page = await api("list", {search,relation,cursor});
          if (id !== request) return;
          if (!page.items) return retry(page.reason);
        }
        more.hidden = !page.cursor || page.cursor === cursor;
        more.disabled = false;
        more.onclick = () => load(page.cursor);
        renderPeople();
        list.scrollTop = y;
        if (manual) toast.show(messages[1]);
      }
    } catch { if (id === request) retry(); }
    finally { if (loadingId) toast.hideLoading(loadingId); }
  }
  function updateCategories() {
    const choices = [["","全部分类"],["starred","星标好友"],["blocked","黑名单"],
      ["none","未分类"],...labels.map(t => [String(t.id), t.name])];
    if (!choices.some(([id]) => id === filter)) filter = "";
    categorySelect.replaceChildren(...choices.map(([id,name])=>new Option(name,id)));
    categorySelect.value = filter;
  }
  function directory(editable) {
    canEdit = editable;
    query = input("搜索昵称、备注、微信号或标签", search);
    query.type = "search";
    query.addEventListener("compositionstart", () => { composing = true; request++; clearTimeout(timer); });
    query.addEventListener("compositionend", () => { composing = false; query.oninput(); });
    query.oninput = () => {
      if (composing) return;
      request++;
      clearTimeout(timer);
      search = query.value;
      selected.clear();
      people = [];
      list.replaceChildren();
      counter.textContent = "搜索中…";
      more.hidden = true;
      timer = setTimeout(() => load(), 300);
    };
    categorySelect = select("分类", [], filter, v => {
      filter = v; selected.clear(); renderPeople();
    });
    const bar = toolbar(query, select("关系", Object.entries(relations), relation, v => {
      relation = v; selected.clear(); people = []; renderPeople(); more.hidden = true; void load();
    }), categorySelect);
    if (editable) {
      const toggle = button(batch ? "退出批量" : "批量管理", () => {
        batch = !batch;
        selected.clear();
        toggle.textContent = batch ? "退出批量" : "批量管理";
        renderPeople();
      });
      bar.append(toggle, button("添加好友", addFriend, "btn btn-primary"));
    } else bar.append(node("small","只读"));
    list = node("div", "", "contact-list");
    counter = toolbar();
    more = button("加载更多", () => {});
    pane.replaceChildren(bar, counter, list, more);
  }
  function renderPeople() {
    observer.disconnect();
    avatarQueue.length = 0;
    const visible = people.filter(p => {
      if (!filter) return true;
      if (filter === "none") return p.labels?.length === 0;
      if (["starred","blocked"].includes(filter)) return p[filter] === true;
      return p.labels?.some(t => String(t.id) === filter);
    });
    list.replaceChildren();
    const eligible = visible.filter(p => p.relation === "friend" && p.versioned && p.labels && !p.privacyPending && !p.remarkPending
      && !p.username.endsWith("@openim"));
    function selection() {
      counter.replaceChildren(node("small", "已加载 "+people.length+" 人 · 匹配 "+visible.length+
        (partial ? " · 资料不完整" : ""), "flexible"));
      if (!batch) {
        counter.append(button("刷新列表", () => { avatarCache.clear(); void load("", false, 1, true); }));
        return;
      }
      const all = check("全选本页", eligible.length && eligible.every(p => selected.has(p)));
      all.onchange = () => { selected = new Set(all.firstChild.checked ? eligible : []); renderPeople(); };
      counter.append(all, "已选 "+selected.size);
      if (selected.size) counter.append(button("添加标签", () => batchLabels(true)),
        button("移除标签", () => batchLabels(false)));
    }
    selection();
    for (const p of visible) {
      const entry = row();
      entry.classList.add("contact-entry");
      if (batch && eligible.includes(p)) {
        const box = check(nameOf(p), selected.has(p)).firstChild;
        box.setAttribute("aria-label", "选择"+nameOf(p));
        box.onchange = () => { if (box.checked) selected.add(p); else selected.delete(p); selection(); };
        entry.append(box);
      }
      const open = button("", () => { focus = open; void detail(p.username); }, "contact-person");
      if (focus?.dataset.uid === p.username) focus = open;
      open.dataset.uid = p.username;
      const bio = node("span","","flexible");
      bio.append(node("b",nameOf(p)),node("small",p.alias || p.username));
      open.append(avatar(p), bio);
      if (p.starred) open.append(node("span","★","contact-star"));
      if (p.blocked) open.append(node("small","已拉黑"));
      for (const t of (p.labels || []).slice(0,2)) open.append(node("span",t.name,"tag tag-blue"));
      open.append(node("span","›"));
      entry.append(open);
      list.append(entry);
    }
    if (!visible.length) list.append(node("p", people.length || search ? "已加载范围内没有匹配的联系人" : "暂无联系人"));
  }
  function editSynced(p, expect) {
    if (!p || p.privacyPending || p.remarkPending) return false;
    if (expect.action === "remark") return (p.remark || "") === String(expect.value ?? "").trim();
    if (expect.action === "set_labels") {
      return Array.isArray(p.labels) && Array.isArray(expect.value)
        && p.labels.length === expect.value.length
        && expect.value.every(labelId => p.labels.some(t => t.id === labelId));
    }
    if (expect.action === "starred" || expect.action === "blocked") {
      return p[expect.action] === expect.value;
    }
    if (expect.action === "privacy") {
      return Boolean(p.privacy)
        && Object.keys(expect.value || {}).every(k => p.privacy[k] === expect.value[k]);
    }
    return true;
  }
  async function syncListRow(target, p, ticket) {
    if (tab !== "contacts" || ticket !== epoch || !list?.isConnected) return;
    if (search) {
      await load("", false, loadedPages);
      return;
    }
    const y = list.scrollTop;
    people = people.map(item => item.username === target ? p : item);
    selected.clear();
    renderPeople();
    list.scrollTop = y;
  }
  function renderDetail(target, data, id) {
    const p = data.contact;
    const profile = p.profile || {};
    const identity = node("div", "", "flexible");
    identity.append(node("h3",nameOf(p)));
    if (profile.signature) identity.append(node("small",profile.signature,"contact-signature"));
    identity.append(node("small","","avatar-notice"));
    const header = row(avatar(p), identity);
    header.classList.add("contact-identity");
    const remark = field("备注",p.remark || "未设置");
    const tags = field("标签",p.labels ? p.labels.map(t=>t.name).join("、") || "未分类" : "资料不完整");
    const copy = iconButton("复制联系人 ID","copy-icon",async()=>{
      try { await navigator.clipboard.writeText(target); toast.show("联系人 ID 已复制"); }
      catch { error("请手动复制 ID"); }
    });
    const uid = field("联系人 ID",target);uid.append(copy);
    openDialog(drawer,"联系人详情",header,uid,field("昵称",p.nickname),field("微信号",p.alias),
      field("关系",relations[p.relation]),remark,tags,field("地区",Object.values(profile.region || {}).join(" ") || null),
      field("性别",({male:"男",female:"女"})[profile.gender]),
      field("添加来源",profile.source),field("添加时间",profile.addedAt));
    if (profile.wecom) for (const x of profile.wecom) drawer.append(field(x.title,x.text));
    if (p.privacy) drawer.append(field("朋友权限",Object.keys(flags)
      .filter(k=>p.privacy[k]).map(k=>flags[k]).join("、") ||
      (Object.keys(flags).every(k=>p.privacy[k]===false) ? "聊天和朋友圈" : "未提供")));
    if (!data.editable || p.relation !== "friend") {drawer.append(node("p","只读")); return;}
    const actions = node("div", "", "contact-actions");
    const args = {target,revision:p.revision};
    const change = (action,value) => mutate(action,{...args,value});
    if (p.versioned && !p.privacyPending && !p.remarkPending) {
      remark.append(iconButton("修改备注","edit-profile",()=>{
        const text = input("留空清除备注",p.remark);
        edit("修改备注",[text],"保存",()=>change("remark",text.value));
      }));
      if (p.labels && !target.endsWith("@openim")) tags.append(iconButton("编辑标签","edit-profile",async()=>{
        try {
          const data = await api("labels");
          if (id !== detailId) return;
          if (!data.items || !p.labels.every(t=>data.items.some(k=>k.id===t.id))) return error("标签资料不完整，请同步。");
          labels = data.items;
          chooseLabels("编辑标签",p.labels,ids=>change("set_labels",ids));
        } catch { error(); }
      }));
      if (typeof p.starred === "boolean") {
        const star = iconButton(p.starred ? "取消星标" : "设为星标","contact-star-icon",async event=>{
          if (writing) return;
          const ticket = epoch;
          const trigger = event.currentTarget;
          writing = drawer.inert = trigger.disabled = true;
          try { await change("starred",!p.starred); }
          catch { if (id === detailId) error(); }
          finally { if (ticket === epoch) writing = drawer.inert = trigger.disabled = false; }
        });
        star.setAttribute("aria-pressed", String(p.starred));
        header.append(star);
      }
      if (p.privacy && Object.keys(flags).every(k=>typeof p.privacy[k]==="boolean") && !target.endsWith("@openim")) actions.append(button("朋友权限",()=>{
        const prefs = privacyFields(p.privacy);
        edit("朋友权限",prefs.nodes,"保存",()=>{
          const value = prefs.read();
          if (!Object.keys(value).length) return editor.close();
          return change("privacy",value);
        });
      }));
      if (typeof p.blocked === "boolean") {
        const title = p.blocked ? "解除拉黑" : "加入黑名单";
        actions.append(button(title,()=>confirm(title,nameOf(p)+(p.blocked?" 将恢复消息和通话。":" 的消息和通话将被拦截，保留聊天历史。"),
          "blocked",{...args,value:!p.blocked})));
      }
    } else drawer.append(row(node("p","资料尚未同步，同步后可编辑。","flexible"), button("同步资料",()=>detail(target,true))));
    actions.append(button("删除好友",()=>confirm("删除好友","从「"+owner+"」移除 "+nameOf(p)+"（"+target+"），保留聊天历史。","delete_contact",args),"btn btn-danger-outline"));
    drawer.append(actions);
  }
  async function autoSyncDetail(id, ticket, target, expect) {
    const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
    const steps = [[600, "detail"], [0, "sync"], [1200, "detail"]];
    for (const [delay, action] of steps) {
      if (delay) await wait(delay);
      if (ticket !== epoch) return;
      let data;
      try { data = await api(action, {target}); } catch { continue; }
      if (ticket !== epoch) return;
      if (!data?.contact) continue;
      if (tab === "contacts") {
        await syncListRow(target, data.contact, ticket);
        if (ticket !== epoch) return;
      }
      if (id === detailId && drawer.open && !editor.open) renderDetail(target, data, id);
      if (editSynced(data.contact, expect)) {
        toast.show("已同步最新资料");
        return;
      }
    }
  }
  async function detail(target, sync = false, updated = false, expect = null) {
    const id = ++detailId;
    const ticket = epoch;
    openDialog(drawer, "联系人详情", node("p","正在读取…"));
    try {
      const data = await api(sync ? "sync" : "detail", {target});
      if (id !== detailId || !drawer.open) return;
      const p = data.contact;
      if (!p) { openDialog(drawer,"联系人详情",node("p",data.reason || "读取失败"),button("重试",()=>detail(target,sync))); return; }
      if (sync) avatarCache.delete(target);
      if (sync || updated) {
        await syncListRow(target, p, ticket);
        if (id !== detailId || !drawer.open) return;
      }
      renderDetail(target, data, id);
      if (expect && !editSynced(p, expect)) {
        toast.show("已受理，正在自动同步最新资料…");
        void autoSyncDetail(id, ticket, target, expect);
      }
    } catch { if (id === detailId) error(); }
  }

  function chooseLabels(title, initial, save) {
    const boxes = labels.map(t=>check(t.name,initial.some(x=>x.id===t.id)));
    if (!boxes.length) return error("请先在标签管理中创建或同步标签。");
    edit(title,boxes,"保存",()=>save(labels.filter((_,i)=>boxes[i].firstChild.checked).map(t=>t.id)));
  }
  function batchLabels(add) {
    const targets = [...selected];
    chooseLabels((add?"添加":"移除")+"标签 · "+targets.length+" 人",[], async value=>{
      if (!value.length) return error("请选择标签。");
      confirmBatch(add,targets,value);
    });
  }
  function confirmBatch(add, targets, value) {
    const title = add ? "添加标签" : "移除标签";
    const names = labels.filter(t=>value.includes(t.id)).map(t=>t.name).join("、");
    const summary = node("p","为「"+owner+"」的 "+targets.length+" 人"+title+"「"+names+"」");
    const recipients = node("p",targets.map(nameOf).join("、"));
    edit(title,[summary,recipients],"确认"+title,()=>runBatch(add,targets,value));
  }
  async function runBatch(add, targets, value) {
    const ticket = epoch;
    const output = node("div");
    openDialog(editor,"批量操作进度",output);
    const failed = [];
    let done = 0;
    selected.clear();
    for (const p of targets) {
      if (epoch !== ticket || !editor.open || !output.isConnected) break;
      let result;
      try {
        result = await api(add?"add_labels":"remove_labels",{target:p.username,revision:p.revision,value});
      } catch { result = {}; }
      if (epoch !== ticket) return;
      const status = result.status === "accepted" ? "已受理" : result.status === "confirmed" ? "已确认"
        : result.status === "failed" ? "失败" : "待核对";
      output.append(node("p",nameOf(p)+" · "+status+(result.reason?" · "+result.reason:"")));
      output.parentElement?.querySelector("h3")?.replaceChildren("已处理 "+(++done)+" / "+targets.length);
      // Even after Escape, refresh the submitted row before allowing another edit.
      let fresh;
      try { fresh = (await api("detail",{target:p.username})).contact; } catch {}
      if (epoch !== ticket) return;
      const index = people.indexOf(p);
      if (index < 0) continue;
      people[index] = fresh || {...p,versioned:false};
      if (result.status === "failed" && fresh?.versioned && fresh.relation==="friend" && fresh.labels)
        failed.push(fresh);
    }
    if (epoch !== ticket) return;
    const y = list.scrollTop;
    renderPeople();
    list.scrollTop = y;
    if (failed.length && editor.open && output.isConnected) {
      editor.append(button("重试失败项",()=>confirmBatch(add,failed,value)));
    }
  }
  function renderLabels(data) {
    const bar = toolbar(node("h3","好友标签","flexible"),button("同步标签",()=>load("",true,1,true)));
    const revision = data.revision;
    function change(t) {
      const name = input("标签名称", t?.name);
      const help = node("small","最多 36 个单位，表情按 2 个计。不能使用 、，；,; 等分隔符。");
      edit(t?"重命名标签":"新建标签",[name,help],"保存",()=>{
        const value = name.value.trim();
        if (!value || value.length > 36 || /[、，；,;\x00-\x1f\x7f-\x9f]/.test(value))
          return error("标签不能为空、超过 36 个单位或包含分隔符。");
        if (labels.some(item=>item.name===value)) return error("标签名称已存在。");
        return mutate(t?"rename_label":"create_label",{revision,target:t?.id,value});
      });
    }
    if (data.editable) bar.append(button("新建标签",()=>change(),"btn btn-primary"));
    pane.replaceChildren(bar);
    for (const t of labels) {
      const item = row(node("b",t.name,"flexible"),button("查看成员",()=>show("contacts",String(t.id),t.name)));
      if (data.editable) item.append(button("重命名",()=>change(t)),button("删除",()=>confirm(
        "删除标签","将从所有相关好友移除「"+t.name+"」，不会删除好友。","delete_label",{revision,target:t.id}
      ),"btn btn-danger-outline"));
      item.classList.add("contact-entry");
      pane.append(item);
    }
    if (!labels.length) pane.append(node("p","暂无标签"));
  }
  function privacyFields(current, wecom = false) {
    const fields = Object.keys(flags).filter(k=>wecom ? k==="hideTheirPosts" : !current || typeof current[k]==="boolean");
    const nodes = fields.map(k=>check(flags[k], current?.[k]));
    const sync = () => {
      for (const [i,k] of fields.entries()) nodes[i].firstChild.disabled =
        k!=="chatsOnly" && fields[0]==="chatsOnly" && nodes[0].firstChild.checked;
    };
    if (nodes.length) nodes[0].onchange=sync;
    sync();
    return {nodes,read:()=>{
      const changes = {};
      for (const [i,k] of fields.entries()) {
        const box = nodes[i].firstChild;
        if (!box.disabled && box.checked !== Boolean(current?.[k])) changes[k]=box.checked;
      }
      return changes;
    }};
  }
  function requestForm(found, incoming, initialPrivacy) {
    const message = node("textarea");
    message.placeholder="验证消息";
    const prefs = privacyFields(null,found.wecom);
    const fields = [node("p",found.displayName)];
    if (!incoming) fields.push(message);
    if (initialPrivacy) fields.push(node("small","朋友权限（可选）"),...prefs.nodes);
    edit(incoming?"接受好友申请":"添加好友",fields,incoming?"确认接受":"发送申请",()=>{
      const privacy = prefs.read();
      const args = Object.keys(privacy).length ? {privacy} : {};
      return incoming ? mutate("accept_request",{...args,target:found.requestId,revision:found.revision},found.stateKey)
        : mutate("send_request",{...args,target:found.handle,value:message.value});
    });
  }
  function addFriend() {
    const query = input("确切微信号或企微 ID");
    const group = input("共同微信群 ID（以 @chatroom 结尾）");
    group.hidden = true;
    query.oninput = () => { group.hidden = !query.value.trim().endsWith("@openim"); };
    edit("添加好友",[query,group],"搜索",async()=>{
      const found = await api("search",{value:query.value.trim(),group:group.hidden?"":group.value.trim()});
      if (!editor.open || !query.isConnected) return;
      if (!found.handle) return error(found.friend?"已经是好友。":found.reason || "未找到可添加的用户。");
      requestForm(found,false,found.initialPrivacy);
    });
  }
  function followUp(target) {
    edit("好友申请已受理",[node("p","好友关系同步后，可以单独设置备注和标签。")],
      "设置备注和标签",()=>openFriend(target));
  }
  async function openFriend(target) {
    const source = editor.firstChild;
    const data = await api("request_detail",{target});
    if (!editor.open || !source?.isConnected) return;
    if (!data.request?.friend || !data.request.username) return error(data.reason || "好友关系尚未同步，请稍后再试。");
    editor.close();
    await detail(data.request.username);
  }
  function wasAccepted(r) {
    return accepted.has(r.requestId) && accepted.get(r.requestId) === r.stateKey;
  }
  function requestStatus(r) {
    if (r.friend) return {label:"已是好友", color:"green"};
    if (wasAccepted(r)) return {label:"等待同步", color:"sync", detail:"已受理 · 等待同步"};
    if (r.actionable) return {label:"待处理", color:"amber"};
    if ((r.direction || direction) === "outgoing")
      return {label:"已发送", color:"blue", detail:"已发送 · 好友关系未确认"};
    return {label:"不可处理", color:"muted"};
  }
  function updateRequestTimes() {
    for (const el of pane.querySelectorAll(".request-line time")) {
      el.textContent = formatRelativeTime(Date.parse(el.dateTime) / 1000);
    }
  }
  function requestInfo(r) {
    const info = node("div", "", "flexible request-info");
    const line = node("div", "", "request-line");
    const message = node("p", r.message || "无验证消息");
    message.title = message.textContent;
    const status = requestStatus(r);
    const tag = node("span", status.label, "tag tag-" + status.color);
    tag.title = status.detail || status.label;
    const meta = node("div", "", "request-meta");
    meta.append(tag);
    const date = new Date(r.updatedAt * 1000);
    if (Number.isSafeInteger(r.updatedAt) && r.updatedAt > 0 && Number.isFinite(date.getTime())) {
      const time = node("time", formatRelativeTime(r.updatedAt));
      time.dateTime = date.toISOString();
      time.title = date.toLocaleString("zh-CN", {hour12:false});
      meta.append(time);
    }
    line.append(message, meta);
    info.append(node("b", r.displayName || "微信用户"), line);
    return info;
  }
  async function requestDetail(target) {
    const loading = node("p","正在读取…");
    openDialog(editor,"申请详情",loading);
    try {
      const data = await api("request_detail",{target});
      if (!editor.open || !loading.isConnected) return;
      const r = data.request;
      if (!r) { loading.textContent = data.reason || "读取失败"; return; }
      const status = requestStatus(r);
      const fields = [node("h3",r.displayName || "微信用户"),
        field("状态",status.detail || status.label)];
      for (const h of r.history || []) fields.push(field(h.direction === "incoming" ? "对方" : "我", h.message));
      if (!r.history?.length) fields.push(field("验证消息",r.message));
      if (data.editable && (r.friend || wasAccepted(r))) fields.push(submitButton("设置备注和标签",()=>openFriend(target)));
      else if (data.editable && r.actionable) fields.push(button("接受",()=>requestForm(r,true,data.initialPrivacy),"btn btn-primary"));
      openDialog(editor,"申请详情",...fields);
    } catch { if (loading.isConnected) loading.textContent = "无法读取，请刷新申请列表。"; }
  }
  function updateBadge(count) {
    if (!Number.isSafeInteger(count) || count < 0) return;
    badgeVersion++;
    badge.hidden = count === 0;
    badge.textContent = count ? String(count) : "";
  }
  function renderRequests(data,cursor) {
    updateBadge(data.pending);
    if (!cursor) {
      requestIds.clear();
      const bar = toolbar(select("申请方向",[["incoming","收到的申请"],["outgoing","已发送"]],direction,v=>{
        direction=v;list.inert=true;more.disabled=true;void load();
      }),button("刷新",()=>load("",false,1,true)));
      if (data.editable) bar.append(button("添加好友",addFriend,"btn btn-primary"));
      list = node("div","","contact-list");
      more = button("加载更多",()=>{});
      pane.replaceChildren(bar,list,more);
    }
    for (const r of data.items) {
      if (requestIds.has(r.requestId)) continue;
      requestIds.add(r.requestId);
      const actions = row(button("详情",()=>requestDetail(r.requestId)));
      actions.classList.add("request-actions");
      const item = row(requestInfo(r), actions);
      item.classList.add("contact-entry", "request-entry");
      if (data.editable) {
        if (r.actionable && !wasAccepted(r)) actions.append(button("接受",()=>requestForm(r,true,data.initialPrivacy),"btn btn-primary"));
        actions.append(button("删除记录",()=>confirm("删除记录","仅删除本地申请历史，不会撤回请求或通知对方。",
          "delete_request",{target:r.requestId,revision:r.revision})));
      }
      list.append(item);
    }
    if (!list.children.length) list.append(node("p","暂无申请记录"));
    more.hidden=!data.cursor || cursor===data.cursor;
    more.disabled=false;
    more.onclick=()=>load(data.cursor);
  }
  return {bind,reset};
}

import {createToast} from "./toast.js"

const paths={
qr:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h3v3h4v4h-3m-4-2v2m7-7v1',
edit:'M4 16 16 4l4 4L8 20l-5 1zM13 7l4 4',
plus:'M12 4v16M4 12h16',
sync:'M21 12a9 9 0 1 1-3-7l3 3m0-6v6h-6',
search:'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0m-2 5 6 6',
left:'M15 5l-7 7 7 7',close:'M5 5l14 14M5 19 19 5',
copy:'M8 8h12v13H8zM4 16H3V3h12v1',
bot:'M4 7h16v13H4zM12 7V3h-2M8 12v2m8-2v2M2 12v3m20-3v3M10 17h4',
notice:'M3 9h5l12-5v16L8 15H3zM6 15l2 6h3l-2-5',
trash:"M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7"}
const $=id=>document.getElementById(id)
const icon=k=>`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[k]}"/></svg>`
const landscape=`<svg viewBox="0 0 440 130" preserveAspectRatio="none" aria-hidden="true">
<circle cx="288" cy="53" r="29" fill="#fff9de"/>
<path fill="#abcdf7" d="M0 85L90 60 115 62 183 28 240 67 260 62 316 87 400 26 440 52V130H0"/>
<path fill="#82b4ee" d="M0 111L110 66 164 92 216 69 254 82 311 69 335 71 395 41 440 55V130H0"/>
<path fill="#d8efff" d="M0 91H440V130H0"/>
<path fill="#588fe1" d="M0 58L104 73 146 92 230 104H0M440 46L381 69 354 85 288 100H440"/>
<path fill="#3264bd" d="M440 70Q382 95 346 100L286 115 247 130H440"/>
<path stroke="white" stroke-width="2" opacity=".7" d="M250 96h32m-68 15h61m-78 8h39"/>
<path stroke="#5689ca" fill="none" stroke-width="1.6" d="M212 26q6-2 10 4 4-7 10-7m-34 15q5-1 8 3 3-5 8-5"/>
</svg>`

export function createGroupView(bridge, select) {
  const view=$("groups-view"), root=$("group-content"), dialog=$("group-dialog")
  const groupToast=createToast("groups")
  const labels={name:"群名称",nick:"我的群昵称",remark:"群备注",notice:"群公告",saved:"保存到通讯录",pin:"置顶聊天"}
  const esc=v=>String(v??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;").replaceAll("'","&#39;")
  const avatar=(g,i)=>`<span class="avatar" style="--hue:${218+i*53}">${esc(Array.from(g.name)[0])}</span>`
  const empty=text=>`<div class="empty">${esc(text)}</div>`
  const manager=()=>editable && ["群主","管理员"].includes(group.role)
  const actionIcon=(key,title,svg)=>`<button class="btn btn-ghost btn-icon icon ${key==="clear"?"red":""}" data-do="${key}" title="${title}" aria-label="${title}">${icon(svg)}</button>`
  let epoch=0, online=false, scope, groups=[], group, revision, editable, tab, people=[], contacts=[]
  let listCursor="", searchTimer, busy=false, directoryId=0, modalId=0
  let category="joined", canEnumerate=true, syncingBot=null

  function notify(text, state="success") {
    return groupToast.show(text, state)
  }
  function close() {
    modalId++
    dialog.close()
    groupToast.hide({modal:dialog})
    dialog.replaceChildren()
  }
  function modal(title,body) {
    close()
    dialog.innerHTML=`<div class="dlg-head">
      <h3 id="group-title">${esc(title)}</h3>
      <button class="btn btn-ghost btn-icon" aria-label="关闭" data-do="close">${icon("close")}</button>
    </div><div class="dlg-body">${body}</div>`
    dialog.showModal()
  }
  dialog.oncancel=e=>{e.preventDefault();if(!busy)close()}
  async function api(action, fields={}) {
    const bot=select.value, version=epoch
    const params={bot_id:bot,action,...fields}
    if(action!=="list" && action!=="cancel_sync" && scope)params.scope=scope
    if(!["list","sync_status","cancel_sync"].includes(action) && group)params.room=group.room
    let data
    try { data=await bridge.apiPost("connection/groups",params) } catch {}
    if(version!==epoch || bot!==select.value || view.hidden)return null
    if(!data || data.reason) {
      if(!data?.unsupported)notify(data?.reason||"请求未完成，请刷新核对。","error")
      return data?.unsupported?data:null
    }
    return data
  }
  function clear() {
    epoch++
    clearTimeout(searchTimer)
    if(syncingBot){
      const bot=syncingBot
      syncingBot=null
      void bridge.apiPost("connection/groups",{bot_id:bot,action:"cancel_sync"}).catch(()=>{})
    }
    close()
    groupToast.hide()
    category="joined";canEnumerate=true;listCursor=""
    groups=[];people=[];contacts=[];group=null;scope=null;busy=false
    root.inert=false
    dialog.inert=false
    root.replaceChildren()
  }
  function connection(value) {
    const changed=online!==value
    online=value
    if(view.hidden)return
    if(!online) {
      clear()
      root.innerHTML=empty("请检查连接，微信在线后可管理群聊。")
    } else if(changed || !root.children.length)start()
  }
  function show(active,value) {
    clear()
    view.hidden=!active
    $("groups-tab").setAttribute("aria-pressed",String(active))
    if(active)connection(value)
  }
  function updateSyncBar() {
    const btn=root.querySelector('[data-do="sync_status"]')
    const hint=$("group-sync-hint")
    if(btn)btn.hidden=btn.disabled=!canEnumerate
    if(hint)hint.hidden=canEnumerate
  }
  function start(){
    root.innerHTML=`<div class="split"><aside class="box">
      <h3>群聊列表<button class="push link" data-do="refresh" aria-label="刷新群列表">${icon("sync")}</button></h3>
      <div class="cat-tabs" role="group" aria-label="群列表分类">
        <button type="button" data-category="joined" aria-pressed="true">在群</button>
        <button type="button" data-category="unknown" aria-pressed="false">状态未知</button>
        <button type="button" data-category="hidden" aria-pressed="false">已隐藏</button>
      </div>
      <label>${icon("search")}<input id="group-search" type="search" placeholder="搜索群名、备注或群 ID"></label>
      <div id="group-sync-bar" class="sync-bar">
        <button type="button" class="btn btn-sm btn-soft" data-do="sync_status">${icon("sync")}同步群状态</button>
        <small id="group-sync-hint" hidden>当前 Native 不支持全量列举，仅提供单群同步。</small>
      </div>
      <div id="group-sync-summary" class="sync-summary" role="status" hidden></div>
      <div id="group-entries"></div><div class="row legend muted"><i class="dot"></i>允许回复<i class="dot off"></i>限制回复</div>
      </aside><article id="group-detail"></article></div>`
    $("group-search").oninput=()=>{
      epoch++
      clearTimeout(searchTimer)
      listCursor=""
      $("group-detail").replaceChildren()
      $("group-entries").innerHTML=empty("搜索中…")
      searchTimer=setTimeout(()=>list(),280)
    }
    list()
  }
  async function list(more=false,manual=false) {
    clearTimeout(searchTimer)
    const ticket=++epoch
    const loadingId=manual?notify("正在刷新群列表…","loading"):0
    const args={search:$("group-search").value.trim(),category}
    if(more)Object.assign(args,{cursor:listCursor,scope})
    else {
      listCursor=""
      groups=[];group=null
      $("group-entries").innerHTML=empty("加载中…")
      $("group-detail").replaceChildren()
      root.firstElementChild?.classList.remove("open")
    }
    const data=await api("list",args)
    if(ticket!==epoch){if(loadingId)groupToast.hideLoading(loadingId);return}
    if(!data){if(loadingId)groupToast.hideLoading(loadingId);if(!more)$("group-entries").innerHTML=empty("群列表加载失败，请刷新重试。");return}
    scope=data.scope
    listCursor=data.cursor||""
    if(typeof data.can_enumerate==="boolean"){
      canEnumerate=data.can_enumerate
      updateSyncBar()
    }
    groups.push(...data.items)
    entries()
    if(manual)notify("群列表已刷新")
    if(!group && groups.length && !matchMedia("(max-width:780px)").matches)choose(0,false)
  }
  function entries() {
    const emptyText=listCursor
      ? "当前页暂无匹配群聊，可继续加载下一页"
      : !canEnumerate && !$("group-search").value.trim()
        ? "当前 Native 不支持列举全部群聊，请输入关键词搜索。"
        : category==="hidden"
          ? "暂无已隐藏群聊"
          : category==="unknown"
            ? "暂无状态未知的群聊"
            : "暂无匹配群聊"
    $("group-entries").innerHTML=groups.map((g,i)=>`<button class="item ${group?.room===g.room?"selected":""}" data-index="${i}">
      ${avatar(g,i)}<span><strong>${esc(g.name)}</strong><small>${esc(g.role)} · ${g.hidden?"已手动隐藏":g.joined?esc(g.rule):"在群状态未知"}</small></span>
      <i class="dot push ${["白名单外","群回复已关闭"].includes(g.rule)?"off":""}"></i></button>`).join("")+
      (groups.length?"":empty(emptyText))+
      (listCursor?'<button class="link more-groups" data-do="more">加载更多</button>':"")
  }
  function removeCurrentGroup() {
    const idx=groups.indexOf(group)
    if(idx>=0)groups.splice(idx,1)
    group=null;people=[];contacts=[]
    $("group-detail").replaceChildren()
    root.firstElementChild?.classList.remove("open")
    entries()
  }
  async function choose(index,open=true,nextTab=0) {
    const version=++epoch
    group=groups[index];tab=nextTab;people=[];contacts=[]
    entries()
    root.firstElementChild.classList.toggle("open",open)
    const detail=$("group-detail")
    const back=`<button class="back link" data-do="back">${icon("left")}返回群列表</button>`
    detail.innerHTML=back+empty("加载中…")
    const data=await api("detail")
    if(version!==epoch)return
    if(!data){detail.innerHTML=back+empty("无法读取群资料，请刷新重试。");return}
    group=groups[index]=data.group;revision=data.revision;editable=data.editable
    entries()
    const explanation={"白名单外":"当前群不在白名单内，机器人不会在此群回复。","群回复已关闭":"此机器人已关闭所有群回复。",
      "仅 @ 回复":"需要在微信中真正 @ 机器人，手动输入昵称不会触发回复。","概率回复":"真实 @ 可唤醒，其他消息按会话唤醒词和主动回复设置处理。",
      "全部回复":"支持的群消息会唤醒 AstrBot。"}
    detail.innerHTML=back+`<div class="box"><div class="hero row">${landscape}${avatar(group,index)}
      <div><h2>${esc(group.name)}</h2><div class="row"><code>${esc(group.room)}</code>${actionIcon("copy","复制群 ID","copy")}</div></div>
      <span class="push"></span>${editable?`<button class="btn btn-icon" data-do="qr" title="群二维码" aria-label="群二维码">${icon("qr")}</button>`:""}
      <button class="btn btn-icon" data-do="sync" title="同步群资料" aria-label="同步群资料">${icon("sync")}</button>
      <button class="btn btn-sm" data-do="${group.hidden?"unhide":"hide"}">${group.hidden?"恢复显示":"从列表隐藏"}</button></div>
      <div class="tabs">${["群资料","群成员","群设置"].map((name,n)=>`<button data-tab="${n}">${name}</button>`).join("")}</div>
      <div id="group-pane" class="pane"></div></div>
      <div class="box rule"><h3>${icon("bot")}机器人回复规则 <span class="tag tag-blue">${esc(group.rule)}</span><small class="push">只读</small></h3>
      <p>${esc(explanation[group.rule])}</p><small>按已保存配置判断。如需调整，请前往 AstrBot → 机器人配置。</small></div>`
    pane()
  }
  const field=(title,value,action="")=>`<div class="field"><small>${title}</small><span>${value}</span>${action}</div>`
  function pane(){
    directoryId++
    clearTimeout(searchTimer)
    view.querySelectorAll("[data-tab]").forEach((node,n)=>node.classList.toggle("active",n===tab))
    const target=$("group-pane")
    if(tab===0){
      const edit=k=>actionIcon(k,"编辑"+labels[k],"edit")
      target.innerHTML=field("群名称",esc(group.name),manager()?edit("name"):"")+
        field("群主",esc(group.owner||"未知"))+field("我的身份",`<span class="tag tag-blue">${esc(group.role)}</span>`)+
        ["nick","remark"].map(k=>field(labels[k],esc(group[k]||"未设置"),editable?edit(k):"")).join("")+
        `<div class="notice"><div class="row"><b>${icon("notice")} 群公告</b><span class="push"></span>
        ${manager()?edit("notice")+(group.notice?actionIcon("clear","清空群公告","trash"):""):""}</div><p>${esc(group.notice||"暂无群公告")}</p></div>`+
        (editable?"":"<small>只读模式，请检查在群状态和管理凭据。</small>")
    } else if(tab===1) {
      target.innerHTML=`<div class="row toolbar"><label>${icon("search")}<input type="search" id="members-search" placeholder="搜索群成员"></label>
        <button class="btn" data-do="sync_members">${icon("sync")}同步成员</button>
        ${manager()?`<button class="btn btn-primary" data-do="invite">${icon("plus")}添加成员</button>`:""}</div>
        <small>本地成员记录可能不完整</small><div class="roster" id="members-list"></div>`
      directory("members")
    } else {
      const toggle=(k,value)=>field(labels[k],"",typeof value==="boolean"?`<button class="switch" role="switch" aria-label="${labels[k]}" aria-checked="${value}" data-do="${k}" ${editable?"":"disabled"}></button>`:"未知")
      target.innerHTML=toggle("saved",group.saved)+`<div id="pin-state"></div><small>仅影响当前微信账号，不改变机器人回复规则。</small>`
      const node=$("pin-state")
      api("settings").then(data=>node.innerHTML=toggle("pin",data?.pin))
    }
  }
  function directory(kind){
    const input=$(kind+"-search"), node=$(kind+"-list")
    let cursor=""
    async function load(more=false){
      const id=++directoryId
      if(!more)node.innerHTML=empty("加载中…")
      const data=await api(kind,{search:input.value.trim(),cursor:more?cursor:""})
      if(!node.isConnected || id!==directoryId)return
      if(!data){node.innerHTML=empty("无法获取列表");return}
      const friends=kind==="friends"
      const rows=more?(friends?contacts:people):[]
      rows.push(...data.items)
      if(friends)contacts=rows
      else people=rows
      cursor=data.cursor
      node.innerHTML=rows.map((p,i)=>`<div class="row member"><div>${esc(p.name)}${p.me?"（我）":""}<small>${esc(p.uid)}</small></div>
        <span class="push"></span>${friends?`<button class="link" data-add="${i}">添加</button>`:
        `<span class="tag tag-blue">${esc(p.role)}</span><button class="link" data-person="${i}">查看</button>`+
        (manager()&&!p.me&&p.role==="普通成员"?`<button class="red" data-remove="${i}">移除</button>`:"")}</div>`).join("")+
        (cursor?'<button class="link more">加载更多</button>':rows.length?"":empty("暂无匹配结果"))
      if(cursor)node.querySelector(".more").onclick=()=>load(true)
    }
    input.oninput=()=>{
      directoryId++
      clearTimeout(searchTimer)
      searchTimer=setTimeout(()=>{if(input.isConnected)load()},280)
    }
    load()
  }
  async function runSyncStatus(){
    if(busy || !canEnumerate)return
    close()
    const version=epoch, bot=select.value
    syncingBot=bot
    busy=root.inert=true
    const loadingId=notify("正在同步群状态…","loading")
    const data=await api("sync_status")
    if(syncingBot===bot)syncingBot=null
    if(epoch!==version){groupToast.hideLoading(loadingId);return}
    busy=root.inert=false
    if(!data){groupToast.hideLoading(loadingId);return}
    if(data.unsupported){
      canEnumerate=false
      updateSyncBar()
      notify(data.reason||"当前 Native 不支持全量列举","error")
      return
    }
    const summary=$("group-sync-summary")
    if(summary){
      const prefix=data.partial?"仅完成部分检查 · ":""
      summary.textContent=`${prefix}共检查 ${data.checked} 个群：在群 ${data.joined} · 退群 ${data.left} · 已删除 ${data.deleted} · 状态未知 ${data.unknown} · 失败 ${data.failed}`
      summary.hidden=false
    }
    const allFailed=data.failed>0 && data.checked===data.failed
    notify(allFailed?"群状态同步失败":data.partial?"已完成部分群状态同步":"群状态同步完成",allFailed?"error":"success")
    await list(false,false)
  }
  async function submit(action,value){
    if(busy)return
    const version=epoch
    busy=root.inert=dialog.inert=true
    const sync=action.startsWith("sync")
    const label=action==="hide"?"正在隐藏…":action==="unhide"?"正在恢复…":sync?"正在同步…":"正在提交…"
    const loadingId=notify(label,"loading")
    const data=await api(action,action==="hide"||action==="unhide"||sync?{}:{value,revision})
    if(epoch!==version){groupToast.hideLoading(loadingId);return}
    busy=root.inert=dialog.inert=false
    if(!data){groupToast.hideLoading(loadingId);return}
    if(action==="hide"){
      close()
      removeCurrentGroup()
      notify(data.category===null?"该群已不在群内，已从列表移除":"已从列表隐藏，可在「已隐藏」中恢复")
      return
    }
    if(action==="unhide"){
      close()
      removeCurrentGroup()
      notify(data.category==="joined"?"已恢复显示，归入「在群」":data.category==="unknown"?"已恢复显示，归入「状态未知」":"该群已不在群内，已从列表移除")
      return
    }
    if(!sync && data.status!=="accepted"){notify("请刷新核对操作结果。","error");return}
    close()
    if(sync){
      if("category" in data && data.category!==category){
        removeCurrentGroup()
        const msg=data.outcome==="left"?"已确认退群，已从列表移除"
          :data.outcome==="deleted"?"群已删除，已从列表移除"
          :data.category==="joined"?"已确认在群，已移至「在群」"
          :data.category==="unknown"?"在群状态未知，已移至「状态未知」"
          :"同步完成"
        notify(msg)
        return
      }
      const idx=groups.indexOf(group)
      if(data.group && idx>=0){
        group=groups[idx]=data.group
        entries()
      }
      notify("同步完成")
      if(idx>=0)choose(idx,true,tab)
      return
    }
    notify("Native 已受理，请以微信实际结果为准。")
    choose(groups.indexOf(group),true,tab)
  }
  function confirmAction(action,value,message,label){
    modal(label,`<p>${esc(group.name)} · ${esc(group.room)}</p><p>${esc(message)}</p>
      <div class="dlg-foot"><button class="btn" data-do="close">取消</button><button id="group-confirm" class="btn ${action==="add"?"btn-primary":"btn-danger-outline"}">${label}</button></div>`)
    $("group-confirm").onclick=()=>submit(action,value)
  }
  function edit(key,draft=group[key]){
    modal("编辑"+labels[key],`<form id="group-form">
      ${key==="notice"?'<textarea rows="6" maxlength="2000" class="input" id="group-value"></textarea>':'<input class="input" id="group-value">'}
      <div class="dlg-foot"><button type="button" class="btn" data-do="close">取消</button>
      <button class="btn btn-primary">${key==="notice"?"预览":"保存"}</button></div></form>`)
    const input=$("group-value")
    input.value=draft??""
    input.focus()
    $("group-form").onsubmit=e=>{
      e.preventDefault()
      const value=input.value.trim()
      if(!value && key!=="remark"){notify(labels[key]+"不能为空","error");return}
      if(key!=="notice")return submit(key,value)
      modal("群公告预览",`<p id="group-notice-preview"></p><div class="dlg-foot"><button class="btn" id="group-revise">返回编辑</button><button class="btn btn-primary" id="group-publish">发布</button></div>`)
      $("group-notice-preview").textContent=value
      $("group-revise").onclick=()=>edit(key,value)
      $("group-publish").onclick=()=>submit(key,value)
    }
  }
  view.onclick=async event=>{
    const button=event.target.closest("button")
    if(!button||busy)return
    const {index,tab:next,category:nextCat,do:key,person,add,remove}=button.dataset
    if(nextCat!==undefined){
      if(nextCat===category)return
      category=nextCat
      view.querySelectorAll("[data-category]").forEach(node=>node.setAttribute("aria-pressed",String(node.dataset.category===category)))
      listCursor=""
      list()
      return
    }
    if(index!==undefined)return choose(Number(index))
    if(next!==undefined){tab=Number(next);pane();return}
    if(person!==undefined){
      const p=people[person]
      modal("成员资料",`<p>${esc(p.name)} · ${esc(p.role)}</p><p>${esc(p.uid)}</p>`)
      return
    }
    if(add!==undefined || remove!==undefined){
      const p=add!==undefined?contacts[add]:people[remove]
      const label=add!==undefined?"添加成员":"移除成员"
      return confirmAction(add!==undefined?"add":"remove",p.uid,`${p.name}（${p.uid}）`,label)
    }
    switch(key){
      case "close":return close()
      case "back":root.firstElementChild.classList.remove("open");return
      case "refresh":return list(false,true)
      case "more":return list(true)
      case "sync_status":
        modal("同步群状态",`<p>将核验当前微信账号可列举的全部群聊状态（包含尚未加载的分页），按群 ID 去重并限速刷新。仅调整面板展示，不影响群资料、历史消息、白名单和回复策略。</p>
          <div class="dlg-foot"><button class="btn" data-do="close">取消</button><button id="group-sync-confirm" class="btn btn-primary">开始同步</button></div>`)
        $("group-sync-confirm").onclick=()=>void runSyncStatus()
        return
      case "hide":
        modal("从列表隐藏",`<p>${esc(group.name)} · ${esc(group.room)}</p><p>仅调整面板展示，不会退群，也不影响历史消息、白名单或机器人回复策略。之后可在「已隐藏」分类中恢复。</p>
          <div class="dlg-foot"><button class="btn" data-do="close">取消</button><button id="group-hide-confirm" class="btn btn-danger-outline">确认隐藏</button></div>`)
        $("group-hide-confirm").onclick=()=>submit("hide")
        return
      case "unhide":return submit("unhide")
      case "sync":case "sync_members":return submit(key)
      case "name":case "remark":case "nick":case "notice":return edit(key)
      case "pin":case "saved":return submit(key,button.getAttribute("aria-checked")!=="true")
      case "clear":return confirmAction("clear",null,"确定清空当前群公告？","清空公告")
      case "copy":
        try{await navigator.clipboard.writeText(group.room);notify("群 ID 已复制")}
        catch{notify("请手动复制群 ID","error")}
        return
      case "invite":
        modal("添加成员",`<div class="toolbar"><label>${icon("search")}<input id="friends-search" type="search" placeholder="搜索微信好友"></label></div><div class="roster" id="friends-list"></div>`)
        directory("friends")
        return
      case "qr":{
        modal("群邀请二维码",empty("加载中…"))
        const ticket=modalId
        const data=await api("qr")
        if(ticket!==modalId)return
        dialog.querySelector(".empty").remove()
        if(data?.image){
          const img=document.createElement("img")
          img.src=data.image
          img.alt="群邀请二维码"
          dialog.querySelector(".dlg-body").append(img)
        }
      }
    }
  }
  document.addEventListener("visibilitychange",()=>{
    if(document.hidden && dialog.querySelector("img"))close()
  })
  return {show,connection}
}

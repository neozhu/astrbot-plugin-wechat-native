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
  const labels={approval:"入群需审批",name:"群名称",nick:"我的群昵称",remark:"群备注",notice:"群公告",saved:"保存到通讯录",pin:"置顶聊天"}
  const esc=v=>String(v??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;").replaceAll("'","&#39;")
  const avatar=(g,i)=>`<span class="avatar" style="--hue:${218+i*53}">${esc(Array.from(g.name)[0])}</span>`
  const empty=text=>`<div class="empty">${esc(text)}</div>`
  const manager=()=>editable && ["群主","管理员"].includes(group.role)
  const actionIcon=(key,title,svg)=>`<button class="btn btn-ghost btn-icon icon ${key==="clear"?"red":""}" data-do="${key}" title="${title}" aria-label="${title}">${icon(svg)}</button>`
  let epoch=0, online=false, scope, groups=[], group, revision, editable, tab, people=[], contacts=[]
  let listCursor="", searchTimer, busy=false, directoryId=0, modalId=0
  let canEnumerate=true, syncingBot=null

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
    if(data?.status==="needs_review" && ["promote","demote","approval"].includes(action))return data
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
    canEnumerate=true;listCursor=""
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
  function start(){
    root.innerHTML=`<div class="split"><aside class="box">
      <h3>群聊列表<button class="push link" data-do="refresh" aria-label="刷新群列表" title="刷新并同步群状态">${icon("sync")}</button></h3>
      <label>${icon("search")}<input id="group-search" type="search" placeholder="搜索群名、备注或群 ID"></label>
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
    const args={search:$("group-search").value.trim()}
    if(more)Object.assign(args,{cursor:listCursor,scope})
    else {
      listCursor=""
      groups=[];group=null
      $("group-entries").innerHTML=empty("加载中…")
      $("group-detail").replaceChildren()
      root.firstElementChild?.classList.remove("open")
    }
    const data=await api("list",args)
    if(ticket!==epoch){if(loadingId)groupToast.hideLoading(loadingId);return false}
    if(!data){if(loadingId)groupToast.hideLoading(loadingId);if(!more)$("group-entries").innerHTML=empty("群列表加载失败，请刷新重试。");return false}
    scope=data.scope
    listCursor=data.cursor||""
    if(typeof data.can_enumerate==="boolean")canEnumerate=data.can_enumerate
    groups.push(...data.items)
    entries()
    if(manual)notify("群列表已刷新")
    if(!group && groups.length && !matchMedia("(max-width:780px)").matches)choose(0,false)
    return true
  }
  function entries() {
    const emptyText=listCursor
      ? "当前页暂无匹配群聊，可继续加载下一页"
      : !canEnumerate && !$("group-search").value.trim()
        ? "当前 Native 不支持列举全部群聊，请输入关键词搜索。"
        : "暂无匹配群聊"
    $("group-entries").innerHTML=groups.map((g,i)=>`<button class="item ${group?.room===g.room?"selected":""}" data-index="${i}">
      ${avatar(g,i)}<span><strong>${esc(g.name)}</strong><small>${esc(g.role)} · ${g.joined?esc(g.rule):"在群状态未知"}</small></span>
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
    if(data.verified)notify("已核实当前状态。")
    entries()
    const explanation={"白名单外":"当前群不在白名单内，机器人不会在此群回复。","群回复已关闭":"此机器人已关闭所有群回复。",
      "仅 @ 回复":"需要在微信中真正 @ 机器人，手动输入昵称不会触发回复。","概率回复":"真实 @ 可唤醒，其他消息按会话唤醒词和主动回复设置处理。",
      "全部回复":"支持的群消息会唤醒 AstrBot。"}
    detail.innerHTML=back+`<div class="box"><div class="hero row">${landscape}${avatar(group,index)}
      <div><h2>${esc(group.name)}</h2><div class="row"><code>${esc(group.room)}</code>${actionIcon("copy","复制群 ID","copy")}</div></div>
      <span class="push"></span>${editable?`<button class="btn btn-icon" data-do="qr" title="群二维码" aria-label="群二维码">${icon("qr")}</button>`:""}
      <button class="btn btn-icon" data-do="sync" title="同步群资料" aria-label="同步群资料">${icon("sync")}</button></div>
      <div class="tabs">${["群资料","群成员","群设置",...(group.advanced&&group.joined?["群消息置顶"]:[])].map((name,n)=>`<button data-tab="${n}">${name}</button>`).join("")}</div>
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
        <small>${group.administratorPending?"管理员变更待核对，请同步群资料。":"本地成员记录可能不完整"}</small><div class="roster" id="members-list"></div>`
      directory("members")
    } else if(tab===3){
      const id=directoryId
      target.innerHTML=empty("加载中…")
      api("pins").then(data=>{
        if(!target.isConnected||id!==directoryId)return
        target.innerHTML='<div class="row toolbar"><small>所有群成员可见，置顶新消息请在群里引用原消息。</small><button class="btn push" data-tab="3">刷新</button></div>'
        if(data?.verified)notify("已核实此前取消置顶的结果。")
        if(!data?.items?.length){target.insertAdjacentHTML("beforeend",empty(data?"暂无置顶消息":"读取失败，请刷新重试。"));return}
        for(const pin of data.items){
          const row=document.createElement("div")
          row.className="row member"
          const text=document.createElement("div")
          text.textContent=pin.summary
          row.append(text)
          if(manager()){
            const button=document.createElement("button")
            button.className="red push"
            button.disabled=!!pin.pending
            button.textContent=pin.pending?"结果待核对":"取消置顶"
            button.onclick=()=>confirmAction("unpin",pin.selection,pin.summary,"取消置顶")
            row.append(button)
          }
          target.append(row)
        }
      })
    } else {
      const toggle=(k,value,enabled=editable)=>field(labels[k],"",typeof value==="boolean"?`<button class="switch" role="switch" aria-label="${labels[k]}" aria-checked="${value}" data-do="${k}" ${enabled?"":"disabled"}></button>`:"未知")
      target.innerHTML=toggle("saved",group.saved)+`<div id="pin-state"></div><small>仅影响当前微信账号，不改变机器人回复规则。</small>`
      const owner=editable&&group.role==="群主"
      target.insertAdjacentHTML("beforeend",group.advanced?
        toggle("approval",group.approval,owner&&!group.approvalPending)+"<small>"+
        (group.approvalPending?"审批变更待核对，请同步群资料。":typeof group.approval!=="boolean"?"请同步群资料后核对审批状态。":owner?"开启后，新成员需审核才能入群。":"仅群主使用管理凭据可修改。")+"</small>":
        "<small>入群审批、管理员设置及群消息置顶需要 Native v4.15.0 或更高版本。</small>")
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
        (p.pending?"<small>管理员变更待核对</small>":group.advanced&&editable&&group.role==="群主"&&!p.me&&["管理员","普通成员"].includes(p.role)?
          `<button class="link" data-admin="${i}">${p.role==="管理员"?"移除管理员":"设为管理员"}</button>`:"")+
        (manager()&&!p.pending&&!p.me&&p.role==="普通成员"?`<button class="red" data-remove="${i}">移除</button>`:"")}</div>`).join("")+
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
  async function refreshAll(){
    if(busy)return
    if(!scope || !canEnumerate)return list(false,true)
    clearTimeout(searchTimer)
    const version=++epoch, bot=select.value
    syncingBot=bot
    busy=root.inert=true
    const loadingId=notify("正在刷新并同步群状态…","loading")
    const data=await api("sync_status")
    if(syncingBot===bot)syncingBot=null
    if(epoch!==version){groupToast.hideLoading(loadingId);return}
    busy=root.inert=false
    if(!data){groupToast.hideLoading(loadingId);return}
    if(data.unsupported)canEnumerate=false
    const ok=await list(false,false)
    if(!ok){groupToast.hideLoading(loadingId);return}
    if(typeof data.checked!=="number"){
      notify("群列表已刷新")
      return
    }
    const removed=(data.left||0)+(data.deleted||0)
    const failed=data.failed||0
    if(failed>0 && failed===data.checked)notify("群列表已刷新，群状态同步失败","error")
    else if(data.partial)notify("群列表已刷新（仅完成部分状态同步）")
    else if(removed>0 && failed>0)notify(`群列表已刷新，已清理 ${removed} 个退群或已删群，${failed} 个核验失败`)
    else if(removed>0)notify(`群列表已刷新，已清理 ${removed} 个退群或已删群`)
    else if(failed>0)notify(`群列表已刷新，${failed} 个群状态核验失败`)
    else notify("群列表已刷新")
  }
  async function submit(action,value){
    if(busy)return
    const version=epoch
    busy=root.inert=dialog.inert=true
    const sync=action.startsWith("sync")
    const loadingId=notify(sync?"正在同步…":"正在提交…","loading")
    const data=await api(action,sync?{}:{value,revision})
    if(epoch!==version){groupToast.hideLoading(loadingId);return}
    busy=root.inert=dialog.inert=false
    if(!data){groupToast.hideLoading(loadingId);return}
    if(data.status==="needs_review"){
      close()
      const reviewId=notify("变更结果待核对，正在同步群资料。","loading")
      await choose(groups.indexOf(group),true,tab)
      groupToast.hideLoading(reviewId)
      return
    }
    if(!sync && data.status!=="accepted"){notify("请刷新核对操作结果。","error");return}
    close()
    if(sync){
      if(data.removed){
        removeCurrentGroup()
        notify(data.outcome==="left"?"已确认退群，已从列表移除"
          :data.outcome==="deleted"?"群已删除，已从列表移除"
          :"同步完成")
        return
      }
      const idx=groups.indexOf(group)
      if(data.group && idx>=0){
        group=groups[idx]=data.group
        entries()
      }
      notify(data.verified?"已核实当前状态。":"同步完成")
      if(idx>=0)choose(idx,true,tab)
      return
    }
    notify(data.verified?"已核实当前状态。":"Native 已受理，请以微信实际结果为准。")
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
    const {index,tab:next,do:key,person,add,remove}=button.dataset
    if(index!==undefined)return choose(Number(index))
    if(next!==undefined){tab=Number(next);pane();return}
    if(person!==undefined){
      const p=people[person]
      modal("成员资料",`<p>${esc(p.name)} · ${esc(p.role)}</p><p>${esc(p.uid)}</p>`)
      return
    }
    if(button.dataset.admin!==undefined){
      const p=people[button.dataset.admin], removeRole=p.role==="管理员"
      return confirmAction(removeRole?"demote":"promote",p.uid,
        `${p.name}（${p.uid}）${removeRole?"，仅取消管理员身份，成员仍留在群内。":"，将获得群管理权限。"}`,
        removeRole?"移除管理员":"设为管理员")
    }
    if(add!==undefined || remove!==undefined){
      const p=add!==undefined?contacts[add]:people[remove]
      const label=add!==undefined?"添加成员":"移除成员"
      return confirmAction(add!==undefined?"add":"remove",p.uid,`${p.name}（${p.uid}）`,label)
    }
    switch(key){
      case "close":return close()
      case "back":root.firstElementChild.classList.remove("open");return
      case "refresh":return refreshAll()
      case "more":return list(true)
      case "sync":case "sync_members":return submit(key)
      case "name":case "remark":case "nick":case "notice":return edit(key)
      case "approval":return confirmAction(key,!group.approval,
        group.approval?"关闭后，新成员可直接入群。":"开启后，新成员需审核才能入群。",group.approval?"关闭入群审批":"开启入群审批")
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

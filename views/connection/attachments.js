import {createToast} from "./toast.js";

// All attachment and contact strings are rendered as text, never as markup.
const labels = {admin_only:"仅管理员", selected:"仅指定会话", public:"公开"};
const bytes = n => n < 1024 ? n+" B" : n < 1048576 ? Math.ceil(n/1024)+" KiB" : (n/1048576).toFixed(1)+" MiB";
const date = t => t ? new Date(t*1000).toLocaleString() : "—";
const endpoint = "connection/attachments";

function el(tag, text="", cls="") {
  const node=document.createElement(tag);
  node.textContent=text;
  node.className=cls;
  return node;
}
const icons={
upload: 'M12 16V4m0 0-4 4m4-4 4 4M4 17v2a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-2',
download: 'M12 4v12m0 0-4-4m4 4 4-4M4 17v2a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-2',
folder: 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z',
inbox: 'M4 13h4l2 3h4l2-3h4M5 19h14a1 1 0 0 0 1-1l-2-11a1 1 0 0 0-1-1H7a1 1 0 0 0-1 1L4 18a1 1 0 0 0 1 1z',
search: 'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0m-2 5 6 6',
trash: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6m4-6v6',
edit: 'M4 20l4-1L19 8l-3-3L5 16l-1 4zM13 6l3 3',
copy: 'M8 8h12v12H8zM4 16H3V3h13v1',
refresh: 'M21 12a9 9 0 1 1-2.64-6.36M21 3v6h-6',
left: 'M15 5l-7 7 7 7',
close: 'M6 6l12 12M6 18 18 6',
all: 'M4 6h16M4 12h16M4 18h16',
};
function icon(name) {
  const span=el("span");
  span.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="'+icons[name]+'"/></svg>';
  return span.firstChild;
}
function group(cls,...children) {
  const box=el("div","",cls);
  box.append(...children);
  return box;
}
function imagePreview(img) {
  const frame=group("image-viewport",img);
  img.draggable=false;
  let scale=1,x=0,y=0,drag=null;
  const reset=button("100%",()=>zoom(1),"btn btn-sm mono");
  reset.title="还原至适应窗口";
  const smaller=button("−",()=>zoom(scale/1.25),"btn btn-sm");
  const larger=button("+",()=>zoom(scale*1.25),"btn btn-sm");
  smaller.setAttribute("aria-label","缩小图片");
  larger.setAttribute("aria-label","放大图片");
  function draw() {
    const w=frame.clientWidth,h=frame.clientHeight;
    const fit=Math.min(w/img.naturalWidth,h/img.naturalHeight);
    // Keep the fitted image area covered, even with letterboxing.
    const limit=fit*(scale-1)/2;
    const clamp=(value,max)=>Math.max(-max,Math.min(value,max));
    x=clamp(x,img.naturalWidth*limit);
    y=clamp(y,img.naturalHeight*limit);
    img.style.transform=`translate(${x}px,${y}px) scale(${scale})`;
    frame.classList.toggle("zoomed",scale>1);
    reset.textContent=Math.round(scale*100)+"%";
    smaller.disabled=scale===1;
    larger.disabled=scale===8;
  }
  function zoom(target,cx=0,cy=0) {
    if(!img.naturalWidth)return;
    const next=Math.min(8,Math.max(1,target));
    x=cx+(x-cx)*next/scale;
    y=cy+(y-cy)*next/scale;
    scale=next;
    draw();
  }
  frame.addEventListener("wheel",e=>{
    if(!e.deltaY||e.ctrlKey||e.metaKey)return;
    e.preventDefault();
    const rect=frame.getBoundingClientRect();
    const delta=e.deltaY*(e.deltaMode?0.08:0.002);
    zoom(scale*Math.exp(-Math.max(-0.25,Math.min(delta,0.25))),
      e.clientX-rect.left-rect.width/2,e.clientY-rect.top-rect.height/2);
  },{passive:false});
  frame.onpointerdown=e=>{
    if(scale===1||e.button!==0||!e.isPrimary)return;
    frame.setPointerCapture(e.pointerId);
    drag={x:e.clientX-x,y:e.clientY-y};
  };
  frame.onpointermove=e=>{
    if(!drag||!frame.hasPointerCapture(e.pointerId))return;
    x=e.clientX-drag.x;
    y=e.clientY-drag.y;
    draw();
  };
  frame.onlostpointercapture=()=>{drag=null;};
  frame.ondblclick=()=>zoom(1);
  smaller.disabled=true;
  return group("image-preview",frame,group("image-zoom",smaller,reset,larger));
}
function badge(a) {
  return el("span",a.ext.toUpperCase().slice(0,4),"ext-badge ext-"+a.ext);
}
function dot(d) {
  return el("i","","dir-dot "+d.visibility);
}
function button(text, click, cls="btn",symbol) {
  const b=el("button",text,cls);
  if(symbol)b.prepend(icon(symbol));
  b.type="button";
  b.onclick=click;
  return b;
}
function field(parent,label,name,value="",type="text",max=120) {
  const wrap=el("label","","field-group");
  const caption=el("span",label,"field-label");
  wrap.append(caption);
  const input=el(type==="textarea"?"textarea":type==="select"?"select":"input");
  if(input.tagName==="INPUT") input.type=type;
  input.name=name;
  input.className=({select:"select-full",textarea:"textarea",checkbox:"switch"})[type]||"input";
  if (type==="checkbox") input.checked=!!value;
  else if (type==="select") for(const [key,title] of Object.entries(value)) input.add(new Option(title,key));
  else {input.maxLength=max;input.value=value??"";}
  if(type==="checkbox"){
    wrap.className="switch-wrap";
    wrap.prepend(input);
  } else {
    if(type==="text"||type==="textarea"){
      const counter=el("span","","hint-count");
      caption.append(counter);
      const update=()=>{counter.textContent=input.value.length+"/"+max;};
      input.addEventListener("input",update);
      update();
    }
    wrap.append(input);
  }
  parent.append(wrap);
  return input;
}
function row(...children) {
  const group=el("div","","af-row");
  group.append(...children);
  return group;
}

function aliasEditor(form,initial) {
  const group=el("div","","af-alias-field"), count=el("small"), box=el("div","","chips-box");
  const input=el("input"), hint=el("small","回车或逗号添加，最多 8 个，每个 30 字。");
  input.name="aliases";
  input.className="chips-input";
  input.setAttribute("aria-label","别名 / 同义词");
  hint.className="field-hint";
  group.append(row(el("span","别名 / 同义词"),count),box,hint);
  form.append(group);
  let values=[];
  function set(items) {
    values=[...new Set(items.map(s=>s.trim()).filter(Boolean))];
    box.replaceChildren();
    for(const name of values) {
      const chip=el("span",name,"chip");
      const remove=button("×",()=>{
        values=values.filter(s=>s!==name);
        chip.remove();
        group.dispatchEvent(new Event("input",{bubbles:true}));
        update();
        input.focus();
      });
      remove.className="";
      remove.setAttribute("aria-label","移除别名 "+name);
      chip.append(remove);
      box.append(chip);
    }
    input.value="";
    box.append(input);
    update();
  }
  function update() {
    count.textContent=values.length+"/8";
    input.disabled=values.length>=8;
    input.placeholder=input.disabled?"已达上限":"输入别名";
    hint.classList.remove("af-invalid");
    input.removeAttribute("aria-invalid");
  }
  function commit() {
    const items=input.value.split(/[,，]/).map(s=>s.trim()).filter(Boolean);
    const next=[...new Set([...values,...items])];
    if(next.length>8 || next.some(s=>[...s].length>30)){
      hint.classList.add("af-invalid");
      input.setAttribute("aria-invalid","true");
      return null;
    }
    const focused=document.activeElement===input;
    if(input.value){set(next);group.dispatchEvent(new Event("input",{bubbles:true}));}
    if(focused)input.focus();
    return values;
  }
  input.onkeydown=e=>{
    if(!e.isComposing && ["Enter",",","，"].includes(e.key)){
      e.preventDefault();
      commit();
    }
  };
  input.oninput=e=>{
    update();
    if(!e.isComposing && /[,，]/.test(input.value))commit();
  };
  set(initial);
  return {set,commit,current:()=>[...values,input.value]};
}

function category(a) {
  if(a.archive_type==="chat")return "chat";
  if(["mp4","mov"].includes(a.ext))return "video";
  if(["wav","mp3","m4a","ogg"].includes(a.ext))return "audio";
  if(["jpg","jpeg","png","gif","webp"].includes(a.ext))return "image";
  if(["pdf","doc","docx","ppt","pptx","xls","xlsx","txt","csv","md"].includes(a.ext))return "doc";
  return "other";
}

function conversation(parent,items) {
  const labels={image:"图片",file:"文件",voice:"语音",video:"视频",chat_history:"聊天记录",link:"链接"};
  for(const entry of items){
    const line=group("archive-entry");
    line.append(el("small",[entry.senderName||"未知发言人",entry.sentAtText||entry.sentAt].filter(Boolean).join(" · ")));
    const marker=entry.kind==="text"?"":"["+(labels[entry.kind]||"其他消息")+"]";
    line.append(el("p",[marker,entry.title,entry.text].filter(Boolean).join(" ")));
    if(entry.items)conversation(line,entry.items);
    parent.append(line);
  }
}

function attachmentStats(a,call) {
  const info=el("details","","fold af-audit"), fields=el("dl","","audit-dl");
  const source=a.source_kind==="chat"
    ? ["微信保存",a.source_thread,a.source_message_id].filter(Boolean).join(" / ")
    : "管理面板上传";
  for(const [label,value] of [
    ["文件名",a.filename],["原件版本","#"+(a.file_revision||1)],["SHA-256",a.sha256],
    ["MIME",a.mime_type],["来源方式",source],
    ...(a.source_kind==="chat"?[["原消息发送人",a.source_sender],["原消息时间",a.source_time?new Date(a.source_time).toLocaleString():"—"],
      ["微信消息 ID",a.source_server_id],["保存人",a.created_by]]:[]),
    ...(a.media_variant?[["视频版本",a.media_variant==="original"?"原画":"普通"]]:[]),
    ["保存时间",date(a.created_at)],
    ["最近替换时间",date(a.replaced_at)],["最近发送时间",date(a.last_sent_at)],
    ["发送次数","共 "+(a.send_count||0)+" 次"]
  ]) fields.append(el("dt",label),el("dd",value||"—",["SHA-256","MIME"].includes(label)?"af-mono":""));
  if(a.source_thread)info.addEventListener("toggle",async()=>{
    const res=await call("source_names",{id:a.id});
    if(!res?.names||!info.isConnected)return;
    const names=[a.source_thread,a.source_sender].map(id=>res.names[id]).filter(Boolean);
    if(names.length)fields.prepend(el("dt","当前名称"),el("dd",names.join(" / ")));
  },{once:true});
  info.append(el("summary","原件校验与发送统计"),fields);
  return info;
}

export function createAttachments(bridge,select) {
  const root=document.getElementById("attachments-view");
  const tab=document.getElementById("attachments-tab");
  const attachmentToast=createToast("attachments");
  let epoch=0;
  function show(active) {
    const current=++epoch, bot_id=select.value;
    attachmentToast.hide();
    const valid=()=>current===epoch && select.value===bot_id;
    for(const dlg of root.querySelectorAll("dialog[open]"))dlg.close();
    root.replaceChildren();
    tab.setAttribute("aria-pressed",String(active));
    root.hidden=!active;
    if(!active)return;
    const notice=el("div","正在读取附件库…","af-note");
    notice.setAttribute("role","status");
    const volume=group("volume-bar"), layout=group("workspace");
    const folders=group("dir-list"), legend=group("dir-legend");
    const dirs=el("aside","","card dir-tree");
    dirs.append(group("dir-header",el("h2","资料目录"),button("+ 新建",()=>directory(),"btn btn-sm btn-soft")),folders,legend);
    for(const [visibility,title] of Object.entries(labels)){
      const entry=el("span",title);
      entry.prepend(dot({visibility}));
      legend.append(entry);
    }
    const center=el("section","","card att-list-pane"), detail=el("article","","card att-inspector");
    const strip=group("dir-strip"), list=group("att-items af-list");
    const search=el("input");
    search.name="search";
    search.type="search";
    search.placeholder="搜索标题、别名、适用场景、文件名或目录…";
    search.setAttribute("aria-label","搜索附件");
    const filters=group("filter-bar",group("search-box",icon("search"),search));
    function filter(name,options) {
      const control=el("select","","select-ctrl");
      control.name=name;
      control.setAttribute("aria-label",options.all);
      for(const [key,title] of Object.entries(options))control.add(new Option(title,key));
      filters.append(control);
      return control;
    }
    const type=filter("category",{all:"全部类型",doc:"文档",image:"图片",video:"视频",audio:"语音",chat:"聊天记录",other:"其他"});
    const source=filter("source",{all:"全部来源",chat:"微信保存",panel:"面板上传"});
    const status=filter("filter",{all:"全部状态",active:"已启用",disabled:"已停用"});
    center.append(strip,filters,list);
    layout.append(dirs,center,detail);
    let draftRequest=0;
    root.append(notice,volume,layout);
    let data,selected="",folder="",revision=0;
    const dir=id=>data.directories.find(d=>d.id===id);
    const permissions=(d,names)=>labels[d.visibility]+(d.visibility==="selected"?" · "+
      d.targets.map(id=>names?.has(id)?names.get(id)+"（"+id+"）":id).join("、"):"");
    function error(message) {
      if(!valid())return;
      const inline=root.querySelector("dialog[open] .af-note");
      if(inline)inline.textContent=message;
      else if(message)notify(message,"error");
    }
    async function call(action,params={},onError=error) {
      if(!valid())return;
      try {
        const res=await bridge.apiPost(endpoint,{...params,bot_id,action});
        if(!valid())return;
        // AstrBot's PluginViewFrame unwraps a top-level data field.
        if(action==="preview" && typeof res==="string")return {ok:true,data:res};
        if(res?.ok)return res;
        onError(res?.reason||"操作未完成，请刷新核对。");
      } catch {onError("附件库不可用，请检查是否启用附件库及管理员权限。");}
    }
    function modal(title) {
      const dlg=el("dialog"),body=group("dlg-body");
      const close=button("",()=>dlg.close(),"btn btn-ghost btn-icon","close");
      close.setAttribute("aria-label","关闭");
      dlg.setAttribute("aria-label",title);
      body.append(el("div","","af-note dlg-error"));
      dlg.append(group("dlg-head",el("h3",title),close),body);
      dlg.onclose=()=>{attachmentToast.hide({modal:dlg});dlg.remove();};
      root.append(dlg);
      attachmentToast.hide();
      dlg.showModal();
      return {dlg,body};
    }
    function confirmChange(text,run) {
      const {dlg,body}=modal("请核对变更");
      body.append(el("p",text),row(button("取消",()=>dlg.close()),button("确认保存",()=>{
        dlg.close();run();
      },"btn btn-primary")));
    }
    async function load(manual=false) {
      const seq=++revision;
      const loadingId=manual?notify("正在刷新附件库…","loading"):0;
      const res=await call("overview");
      if(revision!==seq||!valid()){
        if(loadingId)attachmentToast.hideLoading(loadingId);
        return;
      }
      if(!res){
        if(loadingId)attachmentToast.hideLoading(loadingId);
        if(!data)notice.textContent="";
        return;
      }
      data=res;
      const st=data.stats;
      notice.textContent="";
      if(st.missing)notice.append(" 缺失或损坏 "+st.missing+" 份，请重新上传。");
      if(st.orphans)notice.append(" 孤立文件 "+st.orphans+" 份。",button("清理过期残片",()=>save("gc_check")));
      const progress=el("progress");
      progress.max=st.quota;progress.value=st.used+(st.reserved||0);
      progress.className="quota-progress";
      progress.setAttribute("aria-label","附件库容量使用率");
      volume.replaceChildren(group("volume-meta",
        group("volume-head",el("span","附件库","tag tag-muted"),el("strong","attachments","mono")),
        group("quota-row",progress,el("span",bytes(progress.value)+" / "+bytes(st.quota),"mono"),
          el("span","去重节省 "+bytes(Math.max(0,st.logical-st.used))),el("span","共 "+data.items.length+" 份"))),
        group("volume-actions",button("刷新",()=>load(true),"btn","refresh"),button("上传文件",()=>upload(),"btn btn-primary","upload")));
      folders.replaceChildren();
      if(!dir(folder))folder="";
      for(const d of [{id:"",name:"全部附件"},...data.directories]) {
        const n=data.items.filter(a=>!d.id||a.dir_id===d.id).length;
        const b=button("",()=>{folder=d.id;selected="";render();},"dir-item",
          !d.id?"all":d.id==="inbox"?"inbox":"folder");
        b.dataset.folder=d.id;
        b.append(el("span",d.name,"dir-item-name"));
        if(d.id)b.append(dot(d));
        b.append(el("span",n,"dir-count mono"));
        folders.append(b);
        if(d.id==="inbox")folders.append(group("dir-divider"));
      }
      render();
      if(manual)notify("附件库已刷新");
    }
    async function save(action,v={},dlg) {
      const res=await call(action,v);
      if(!res)return;
      if(dlg)dlg.dataset.committed="true";
      dlg?.close();
      notify(({update:"附件修改已保存",commit_upload:"附件已入库",replace_file:"原件已替换",
        delete:"附件已删除",dir_create:"目录已创建",dir_update:"目录已保存",dir_delete:"目录已删除",
        gc_check:"清理已完成"})[action]);
      if(res.id && !action.startsWith("dir_"))selected=res.id;
      await load();
    }
    function notify(message,state="success"){
      if(!valid()||!message)return 0;
      return attachmentToast.show(message,state);
    }
    function render() {
      const d=dir(folder);
      for(const b of folders.querySelectorAll("button"))b.setAttribute("aria-current",String(b.dataset.folder===folder));
      const old=list.scrollTop;
      list.replaceChildren();
      const heading=group("dir-strip-title",el("h2",d?.name||"全部附件"));
      if(d)heading.append(el("span",labels[d.visibility],"tag "+({public:"tag-green",selected:"tag-blue",admin_only:"tag-muted"})[d.visibility]));
      strip.replaceChildren(group("dir-strip-info",heading,el("p",d?d.description||"暂无目录用途描述。":
        "1 个目录即 1 个权限区，把文件移入不同目录即可切换可见范围。","dir-strip-desc")));
      if(d && !d.is_system && d.id!=="inbox")strip.append(group("dir-strip-actions",
        button("编辑目录权限",()=>directory(d),"btn btn-sm","edit"),
        button("删除",()=>deleteDirectory(d),"btn btn-sm btn-danger-outline","trash")));
      const items=data.items.filter(a=>(!folder||a.dir_id===folder) &&
        (type.value==="all"||category(a)===type.value) &&
        (source.value==="all"||a.source_kind===source.value) &&
        (status.value==="all"||a.status===status.value) &&
        [a.title,a.filename,a.when_to_send,a.summary,dir(a.dir_id).name,...a.aliases].join(" ").toLowerCase().includes(search.value.trim().toLowerCase()));
      const item=items.find(a=>a.id===selected)||items[0];
      selected=item?.id||"";
      for(const a of items) {
        const folderInfo=dir(a.dir_id);
        const b=button("",()=>{selected=a.id;layout.classList.add("mobile-detail");render();},"att-row");
        b.setAttribute("aria-current",String(a.id===selected));
        const title=group("att-title-line",el("span",a.title,"att-title"));
        if(a.version_note)title.append(el("span",a.version_note,"att-ver"));
        if(a.status==="disabled"){
          b.classList.add("is-disabled");
          title.append(el("span","已停用","tag tag-amber"));
        }
        b.append(badge(a),group("att-body",title,
          group("att-sub",el("span",a.filename,"truncate"),el("span","· "+bytes(a.byte_size)),
            el("span",a.source_kind==="chat"?"· 微信保存":"· 面板上传")),
          el("span",a.when_to_send||"未填写适用场景描述",a.when_to_send?"att-usage":"att-usage is-empty"),
          group("att-meta-row",group("att-meta-grant",dot(folderInfo),folderInfo.name+" · "+labels[folderInfo.visibility]),
            el("span","·","att-meta-sep"),el("span","已发 "+(a.send_count||0)+" 次"))));
        list.append(b);
      }
      list.scrollTop=old;
      detail.replaceChildren();
      if(item)editor(detail,item);
      else {
        list.append(group("empty-state",icon("folder"),el("p","当前筛选条件下没有匹配的附件"),
          button("清空筛选条件",()=>{search.value="";type.value=source.value=status.value="all";folder="";render();},"btn btn-sm btn-soft")));
        detail.append(group("empty-state",el("p","选择附件查看详情与编辑")));
        layout.classList.remove("mobile-detail");
      }
    }
    for(const f of [search,type,source,status])f.oninput=render;
    function directory(d) {
      const {dlg,body}=modal(d?"编辑目录权限":"新建目录");
      const name=field(body,"名称","name",d?.name,"text",60);
      const desc=field(body,"用途","description",d?.description,"textarea",300);
      const cards=group("radio-cards"), pick=group("form-grid");
      cards.setAttribute("role","radiogroup");
      cards.setAttribute("aria-label","目录可见范围");
      let visibility=d?.visibility||"admin_only";
      const descriptions={admin_only:"只有管理员私聊可检索与取用。",public:"允许回复的私聊和群聊均可取用。",selected:"仅向下方授权的群聊或好友开放。"};
      for(const [key,title] of Object.entries(labels)){
        const radio=el("input"), card=el("label","","radio-card");
        radio.type="radio";radio.name="visibility";radio.value=key;radio.checked=key===visibility;
        radio.onchange=()=>{visibility=key;pick.hidden=key!=="selected";};
        card.append(radio,group("",el("strong",title),el("small",descriptions[key])));
        cards.append(card);
      }
      pick.hidden=visibility!=="selected";
      body.append(group("field-group",el("span","目录可见范围","field-label"),cards),pick);
      const manual=el("details","","fold");
      const manualBody=group("fold-body");
      manual.append(el("summary","手动编辑会话 ID"),manualBody);
      const ids=field(manualBody,"每行一个会话 ID，离线时也可编辑","targets",d?.targets.join("\n"),"textarea",16000);
      const query=field(pick,"群名或联系人","query");
      const results=el("div","","af-results");
      const targets=()=>new Set(ids.value.split("\n").map(t=>t.trim()).filter(Boolean));
      const names=new Map();
      const heading=el("h4"), grants=group("af-grants");
      const effective=group("grant-section",heading,grants,
        el("small","保存后对整个目录生效。","field-hint"));
      let resolving=!!d?.targets.length;
      function setTarget(room,checked){
        const selected=targets();
        if(checked)selected.add(room);
        else selected.delete(room);
        ids.value=[...selected].join("\n");
        syncTargets();
      }
      const syncTargets=()=>{
        const selected=targets();
        for(const check of results.querySelectorAll("input"))check.checked=selected.has(check.value);
        heading.textContent="已选会话 · "+selected.size;
        grants.replaceChildren();
        for(const room of selected){
          const title=names.get(room);
          const remove=button("",()=>setTarget(room,false),"btn btn-ghost btn-icon","close");
          remove.setAttribute("aria-label","移除"+(title||room));
          remove.title="移除 "+room;
          grants.append(group("af-grant",
            el("span",room.endsWith("@chatroom")?"群聊":"私聊","tag tag-muted"),
            group("grant-check-meta",el("strong",title||(resolving?"正在读取名称…":"名称暂不可用")),el("small",room)),remove));
        }
        if(!selected.size)grants.append(el("small","查找群聊或好友，也可手动填写会话 ID。","field-hint"));
      };
      ids.oninput=syncTargets;
      syncTargets();
      if(resolving){
        call("target_names",{id:d.id}).then(res=>{
          if(!valid() || !dlg.open)return;
          resolving=false;
          for(const [room,title] of Object.entries(res?.names||{})){
            if(!names.has(room))names.set(room,title);
          }
          syncTargets();
        });
      }
      let requestId=0;
      async function find(friends) {
        const id=++requestId;
        const res=await call("targets",{friends,query:query.value});
        if(id!==requestId || !dlg.open)return;
        if(!res)return;
        results.replaceChildren();
        error("");
        if(!res.items.length)results.append(el("small","没有匹配的会话","field-hint"));
        for(const r of res.items){
          const check=el("input"), entry=el("label","","grant-check");
          check.type="checkbox";check.value=r.room;
          if(r.name && r.name!==r.room)names.set(r.room,r.name);
          check.onchange=()=>setTarget(r.room,check.checked);
          entry.append(check,group("grant-check-meta",el("strong",r.name),el("small",r.room)),
            el("span",r.rule,"tag tag-muted push"));
          results.append(entry);
        }
        syncTargets();
      }
      pick.prepend(effective);
      pick.append(row(button("查找群聊",()=>find(false)),button("查找好友",()=>find(true))),results,
        manual);

      const actions=row(button("保存目录",()=>{
        const v={id:d?.id,name:name.value,description:desc.value,visibility,targets:visibility==="selected"?[...targets()]:[]};
        const run=()=>save(d?"dir_update":"dir_create",v,dlg);
        if(d && permissions(d)!==permissions(v))confirmChange("目录下全部文件的权限将从 "+permissions(d,names)+" 改为 "+permissions(v,names),run);
        else run();
      },"btn btn-primary"));
      actions.prepend(button("取消",()=>dlg.close()));
      actions.className="dlg-foot";
      dlg.append(actions);
    }
    function deleteDirectory(d) {
      confirmChange("删除目录「"+d.name+"」？附件将移回仅管理员可见的待整理区。",()=>save("dir_delete",{id:d.id}));
    }

    const INLINE_VIDEO_WARN_BYTES = 25 * 1024 * 1024;
    async function downloadAttachment(a) {
      try {
        await bridge.download(endpoint+"/download",{bot_id,attachment_id:a.id},a.filename);
        notify("已发起下载");
      } catch {error("无法下载原件");}
    }
    async function openPreview(a) {
      const {dlg,body}=modal(a.title);
      if(a.ext==="pdf"){
        dlg.classList.add("wide","pdf-reader");
        const download=button("下载原件",()=>downloadAttachment(a),"btn btn-sm","download");
        dlg.append(group("dlg-foot",download));
      }
      async function loadPreview() {
        const progress=el("p","正在校验原件…","field-hint");
        body.replaceChildren(progress);
        const parts=[];
        try {
          const pdf=a.ext==="pdf"?new Uint8Array(a.byte_size):null;
          for(let offset=0;offset<a.byte_size;){
            const res=await call("preview",{id:a.id,sha256:a.sha256,offset});
            if(!dlg.open||!valid())return;
            if(!res?.data)throw new Error();
            const raw=atob(res.data);
            const part=new Uint8Array(raw.length);
            for(let i=0;i<raw.length;i++)part[i]=raw.charCodeAt(i);
            if(pdf)pdf.set(part,offset);
            else parts.push(part);
            offset+=part.length;
            progress.textContent="正在加载 "+Math.round(offset/a.byte_size*100)+"%";
          }
          if(pdf){
            const {openPdf}=await import("./pdf-preview.js");
            if(dlg.open&&valid())await openPdf(dlg,body,pdf);
            return;
          }
          if(category(a)==="chat"){
            const archive=JSON.parse(await new Blob(parts).text());
            conversation(body,archive.items);
            progress.remove();
            return;
          }
          const video=category(a)==="video";
          const audio=category(a)==="audio";
          const audioMime={wav:"audio/wav",mp3:"audio/mpeg",m4a:"audio/mp4",ogg:"audio/ogg"};
          const mime=video
            ?(a.ext==="mp4"?"video/mp4":"video/quicktime")
            :audio
              ?audioMime[a.ext]
              :"image/"+(a.ext==="jpg"?"jpeg":a.ext);
          const url=URL.createObjectURL(new Blob(parts,{type:mime}));
          const media=el(video?"video":audio?"audio":"img","",audio?"archive-audio":"archive-media");
          dlg.addEventListener("close",()=>{
            if(video||audio)media.pause();
            media.removeAttribute("src");
            URL.revokeObjectURL(url);
          },{once:true});
          media.onerror=()=>{progress.textContent="浏览器无法预览此格式，请下载原件。";};
          if(video||audio){
            media.controls=true;
            media.preload="auto";
            if(video)media.playsInline=true;
          }
          media.src=url;
          progress.textContent=a.filename+" · "+bytes(a.byte_size);
          if(video||audio)body.prepend(media);
          else {
            dlg.classList.add("wide");
            media.alt=a.filename;
            body.prepend(imagePreview(media));
          }
        } catch {progress.textContent="无法预览，请刷新后重试或下载原件。";}
      }
      if(category(a)==="video"&&a.byte_size>INLINE_VIDEO_WARN_BYTES){
        body.append(
          el("p","该视频较大（"+bytes(a.byte_size)+"），在线播放需完整加载到浏览器内存，建议直接下载观看。","field-hint"),
          row(
            button("下载原件",()=>downloadAttachment(a),"btn btn-primary","download"),
            button("仍要在线播放",loadPreview,"btn btn-soft")
          )
        );
        return;
      }
      await loadPreview();
    }

    function editor(parent,a,token,dlg) {
      const editing=!token;
      const form=group(editing?"insp-body":"form-grid");
      const previewLabel=a.ext==="pdf"?"查看 PDF":
        {chat:"查看对话",video:"播放视频",audio:"播放语音",image:"查看图片"}[category(a)];
      if(editing&&previewLabel)form.append(button(previewLabel,()=>openPreview(a),"btn btn-soft"));
      const active=field(form,"启用附件","status",a.status==="active","checkbox");
      const stateText=active.nextElementSibling;
      const updateState=()=>{stateText.textContent=active.checked?"已启用":"已停用";};
      active.onchange=updateState;
      updateState();
      parent.replaceChildren(form);
      if(editing) {
        const copy=button("",async()=>{
          try {await navigator.clipboard.writeText(a.id);notify("附件 ID 已复制");}
          catch {error("无法访问剪贴板，请手动复制附件 ID。");}
        },"btn btn-ghost btn-icon","copy");
        copy.setAttribute("aria-label","复制附件 ID");
        const identity=group("insp-identity",badge(a),group("",el("h2",a.title),
          group("insp-id-line",el("code",a.id,"mono"),copy,"· v"+(a.file_revision||1)+" · "+bytes(a.byte_size))));
        const quick=group("insp-quick-btns",button("替换新版",()=>upload(a),"btn btn-sm","refresh"),
          button("下载",()=>downloadAttachment(a),"btn btn-sm","download"),
          button("删除",()=>confirmChange("确认删除「"+a.title+"」及无引用的原件？",()=>save("delete",{id:a.id})),"btn btn-sm btn-danger-outline","trash"));
        parent.prepend(button("返回列表",()=>layout.classList.remove("mobile-detail"),"btn btn-sm back-btn","left"),
          group("insp-head",identity,group("insp-quick",active.parentElement,quick)));
      }
      const folderInput=field(form,"所属目录（决定可见权限，保存后生效）","dir_id",
        Object.fromEntries(data.directories.map(d=>[d.id,d.name+"（"+labels[d.visibility]+"）"])),"select");
      folderInput.value=a.dir_id;
      const perm=group("perm-readout");
      folderInput.onchange=()=>{
        const d=dir(folderInput.value);
        perm.replaceChildren(group("perm-readout-text",dot(d),permissions(d)));
        if(editing && d.id!=="inbox")perm.append(button("编辑目录权限",()=>directory(d),"btn btn-sm btn-ghost"));
      };
      folderInput.onchange();
      form.append(perm);
      const pair=group("form-row-2");
      form.append(pair);
      const title=field(pair,"标题","title",a.title,"text",80);
      const version=field(pair,"版本标注","version_note",a.version_note,"text",60);
      version.placeholder="如 v2.4";
      const when=field(form,"适用场景","when_to_send",a.when_to_send,"textarea",300);
      when.placeholder="描述什么问题下适合发送";
      const generate=button("生成描述草稿",()=>draft(true),"btn btn-sm btn-soft","edit");
      const disclosure=a.ext==="pdf"?"PDF 限 10 MiB，默认模型仅接收文件名和最多 3 页的文字抽样（共 5000 字符以内）。":
        category(a)==="image"?"图片原件将发给默认对话模型，限 10 MiB。":"文件名与预览片段将发给默认对话模型。";
      const hint=el("small",disclosure,"field-hint");
      when.parentElement.before(group("af-row",generate,hint));
      let stem;
      if(editing){
        stem=field(form,"微信展示文件名（扩展名只读）","stem",a.filename.slice(0,-a.ext.length-1),"text",119-a.ext.length);
        const label=stem.parentElement, preview=el("small","","field-hint");
        label.append(group("fname-stem-wrap",stem,el("span","."+a.ext,"fname-ext mono")),preview);
        stem.oninput=()=>{preview.textContent="最终展示："+stem.value+"."+a.ext;};
        stem.oninput();
      }
      const aliases=aliasEditor(form,a.aliases);
      const summary=field(form,"内容概览","summary",a.summary,"textarea",400);

      async function draft(manual) {
        if(generate.disabled)return;
        const request=++draftRequest;
        generate.disabled=true;
        const loadingId=notify("正在生成描述草稿…","loading");
        let failure="草稿生成失败，请重试。";
        const res=await call("ai_draft",{id:a.id,upload_id:token,dir_id:folderInput.value,manual},
          message=>{failure=message;});
        generate.disabled=false;
        if(request!==draftRequest){
          attachmentToast.hideLoading(loadingId);
          return;
        }
        if(!form.isConnected||!valid()){
          attachmentToast.hideLoading(loadingId);
          return;
        }
        if(!res?.draft)return notify(failure,"error");
        const m=res.draft;
        if(!m.title&&!m.when_to_send&&!m.aliases?.length&&!m.summary)return notify(failure,"error");
        if(m.title)title.value=m.title;
        if(m.version_note)version.value=m.version_note;
        if(m.aliases?.length)aliases.set(m.aliases);
        if(m.when_to_send)when.value=m.when_to_send;
        if(m.summary)summary.value=m.summary;
        for(const f of [title,version,when,summary])f.dispatchEvent(new Event("input",{bubbles:true}));
        hint.textContent=disclosure+(m.suggested_dir_id?"建议目录："+dir(m.suggested_dir_id)?.name:"");
        const complete=m.title&&m.when_to_send&&m.aliases?.length&&m.summary;
        notify(complete?"描述草稿已生成，请核对后保存。":"仅生成部分字段，请核对并补充。");
      }

      if(editing)form.append(attachmentStats(a,call));
      const actions=row(button(editing?"放弃修改":"取消",()=>editing?editor(parent,a):dlg.close()),
        button(editing?"保存修改":"入库",()=>{
          const v={id:a.id,upload_id:token,status:active.checked?"active":"disabled",title:title.value.trim(),
            version_note:version.value,when_to_send:when.value,dir_id:folderInput.value,
            aliases:aliases.commit(),summary:summary.value};
          if(!v.title||!v.aliases)return error("请核对标题与别名（最多 8 个，每个 30 字）。");
          if(stem)v.filename=stem.value+"."+a.ext;
          const run=()=>save(editing?"update":"commit_upload",v,dlg);
          if(v.dir_id!==a.dir_id)confirmChange("可见范围从 "+permissions(dir(a.dir_id))+" 改为 "+permissions(dir(v.dir_id)),run);
          else run();
        },"btn btn-primary"));
      if(editing){
        const dirty=el("span","有未保存修改","dirty-hint");
        actions.className="insp-foot-actions";
        form.append(group("insp-foot",dirty,actions));
        const snapshot=()=>JSON.stringify([active.checked,folderInput.value,title.value,version.value,
          when.value,summary.value,stem.value,aliases.current()]);
        const initial=snapshot();
        const sync=()=>{
          dirty.hidden=snapshot()===initial;
          for(const b of actions.children)b.disabled=dirty.hidden;
        };
        form.oninput=sync;
        active.oninput=sync;
        sync();
      } else dlg.querySelector(".dlg-foot").append(actions.lastElementChild);
      return draft;
    }

    function upload(a) {
      const {dlg,body}=modal(a?"替换新版 · "+a.title:"上传文件");
      const info=el("p","","field-hint");
      const auto=el("input"), privacy=el("label","","privacy-row");
      auto.type="checkbox";auto.name="auto";auto.checked=!!data.auto;
      privacy.append(auto,group("",el("strong","选文件后自动调用 AstrBot 默认模型生成描述草稿"),
        el("small","开启后会发送图片原件或文件名和受限预览片段。仅管理员可见的目录跳过自动分析。")));
      if(a)body.append(group("inline-banner info","保留附件 ID 和目录权限。原件版本将从 #"+a.file_revision+" 升至 #"+(a.file_revision+1)+"。"));
      body.append(privacy,info);
      const zone=el("label","","dropzone"), file=el("input");
      file.type="file";file.name="file";
      zone.append(icon(a?"refresh":"upload"),el("strong",a?"选择新版原件":"拖拽文件到此处，或点击选择"),
        el("small","单文件 ≤ "+bytes(data.stats.max)+" · 剩余配额 "+bytes(Math.max(0,data.stats.quota-data.stats.used-(data.stats.reserved||0)))+" · 拦截高危后缀","field-hint"),file);
      privacy.before(zone);
      const foot=group("dlg-foot",button("取消",()=>dlg.close()));
      dlg.append(foot);
      dlg.classList.toggle("wide",!a);
      const stage=group("af-stage");
      body.append(stage);
      let token,sequence=0;
      auto.onchange=()=>{
        info.textContent="此开关对下一次选文件生效。已发送给默认模型的预览无法撤回。";
      };
      async function release(upload_id) {
        // 迟到的上传仍归原机器人所有，不能被当前视图的 valid() 拦截。
        try {await bridge.apiPost(endpoint,{bot_id,action:"discard",upload_id});}
        catch { /* 网络不可用时由暂存过期清理回收。 */ }
      }
      function discard() {
        const id=token;
        token=null;
        if(id && !dlg.dataset.committed)return release(id);
      }
      dlg.addEventListener("close",discard);
      if(a)auto.parentElement.hidden=true;
      async function pick(f) {
        const seq=++sequence;
        const released=discard();
        foot.querySelector(".btn-primary")?.remove();
        stage.replaceChildren();
        const {max,quota,used,reserved=0}=data.stats;
        if(!f || !f.size || f.size>max)return error("文件为空或超限");
        if(f.size>quota-used-reserved)return error("附件库剩余配额不足");
        const name=f.name.replace(/^[ .]+|[ .]+$/g,"");
        const ext=name.slice(name.lastIndexOf(".")+1).toLowerCase();
        if(!name.includes(".") || ext.length>20 || data.blocked_extensions?.includes(ext))return error("不支持此文件后缀");
        await released;
        if(!valid()||!dlg.open||seq!==sequence)return;
        error("");
        stage.textContent="正在校验…";
        try {
          // AstrBot rejects query strings and encodes each endpoint segment.
          const res=await bridge.upload(endpoint+"/upload/"+bot_id,f);
          if(!valid()||!dlg.open||seq!==sequence){
            if(res?.upload_id)void release(res.upload_id);
            return;
          }
          stage.replaceChildren();
          if(!res?.ok)return error(res?.reason||"上传失败");
          token=res.upload_id;
          if(!a)stage.append(el("strong",res.filename+" · "+bytes(f.size)));
          const target=a?.dir_id||folder||"inbox";
          if(a) {
            stage.append(group("compare-grid",
              group("compare-card",el("small","当前原件"),el("strong",a.filename),bytes(a.byte_size)),
              group("compare-card",el("small","新版原件"),el("strong",res.filename),bytes(f.size))));
            const version=field(stage,"版本标注","version_note",res.draft.version_note,"text",60);
            foot.append(button("确认替换",()=>save("replace_file",{id:a.id,upload_id:token,version_note:version.value},dlg),"btn btn-primary"));
          } else {
            const fields=el("div");stage.append(fields);
            const ext=(res.filename||f.name).split(".").pop().toLowerCase();
            const draft=editor(fields,{...res.draft,ext,aliases:[],dir_id:target,status:"active"},token,dlg);
            if(auto.checked && dir(target).visibility!=="admin_only")await draft(!data.auto);
          }
        } catch {if(seq===sequence){stage.replaceChildren();error("上传未完成，请检查面板连接和服务端上传限制。");}}
      }
      file.onchange=()=>pick(file.files[0]);
      body.ondragover=e=>{e.preventDefault();zone.classList.add("dragover");};
      body.ondragleave=e=>{if(!body.contains(e.relatedTarget))zone.classList.remove("dragover");};
      body.ondrop=e=>{e.preventDefault();zone.classList.remove("dragover");void pick(e.dataTransfer.files[0]);};
    }
    void load();
  }
  return {show,reset(){if(!root.hidden)show(true);}};
}

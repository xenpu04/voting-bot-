(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const state = {
    tg: window.Telegram?.WebApp || null,
    initData: "",
    user: null,
    config: {},
    owner: false,
    page: "home",
    history: [],
    campaigns: [],
    participations: [],
    myVotes: [],
    inbox: [],
    channels: [],
    giveawayTab: "hosting",
    statusFilter: "active",
    giveawayQuery: "",
    ownerTab: "users",
    selectedOwnerUser: null,
    theme: "dusk",
    resolvedTheme: "dusk",
    loading: new Set()
  };

  const ICONS = {
    home:'<path d="m3 10 9-7 9 7v10a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1Z"/>',
    grid:'<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    vote:'<path d="M8 5h12M8 12h12M8 19h12"/><path d="m3 5 1.3 1.3L6.5 4M3 12l1.3 1.3L6.5 11M3 19l1.3 1.3L6.5 18"/>',
    inbox:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 13h4l2 3h6l2-3h4"/>',
    settings:'<circle cx="12" cy="12" r="3"/><path d="m19.4 15 .1.1a1.7 1.7 0 0 1-2.4 2.4l-.1-.1a1.7 1.7 0 0 0-2.9 1.2v.2a1.7 1.7 0 0 1-3.4 0v-.2a1.7 1.7 0 0 0-2.9-1.2l-.1.1a1.7 1.7 0 0 1-2.4-2.4l.1-.1a1.7 1.7 0 0 0-1.2-2.9H4a1.7 1.7 0 0 1 0-3.4h.2a1.7 1.7 0 0 0 1.2-2.9l-.1-.1a1.7 1.7 0 0 1 2.4-2.4l.1.1a1.7 1.7 0 0 0 2.9-1.2V2a1.7 1.7 0 0 1 3.4 0v.2a1.7 1.7 0 0 0 2.9 1.2l.1-.1a1.7 1.7 0 0 1 2.4 2.4l-.1.1a1.7 1.7 0 0 0 1.2 2.9h.2a1.7 1.7 0 0 1 0 3.4h-.2a1.7 1.7 0 0 0-1.2 2.9Z"/>',
    shield:'<path d="M12 3 20 6v5c0 5-3.3 8.5-8 10-4.7-1.5-8-5-8-10V6Z"/><path d="m8.5 12 2.2 2.2 4.8-4.8"/>',
    menu:'<path d="M4 6h16M4 12h16M4 18h16"/>',
    plus:'<path d="M12 5v14M5 12h14"/>',
    link:'<path d="M10 13a5 5 0 0 0 7.1 0l2-2a5 5 0 0 0-7.1-7.1l-1.1 1.1"/><path d="M14 11a5 5 0 0 0-7.1 0l-2 2a5 5 0 0 0 7.1 7.1l1.1-1.1"/>',
    trophy:'<path d="M8 21h8M12 17v4"/><path d="M7 4h10v6a5 5 0 0 1-10 0Z"/><path d="M7 6H4v2a4 4 0 0 0 4 4M17 6h3v2a4 4 0 0 1-4 4"/>',
    users:'<path d="M16 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="10" cy="7" r="4"/><path d="M20 21v-2a4 4 0 0 0-3-3.9M16 3.1a4 4 0 0 1 0 7.8"/>',
    chart:'<path d="M4 19V5M4 19h17M8 15l3-4 3 2 5-7"/>',
    sparkles:'<path d="m12 3 1.7 5.3L19 10l-5.3 1.7L12 17l-1.7-5.3L5 10l5.3-1.7Z"/><path d="m19 15 .7 2.3L22 18l-2.3.7L19 21l-.7-2.3L16 18l2.3-.7Z"/>',
    search:'<circle cx="10.8" cy="10.8" r="6.8"/><path d="m16 16 5 5"/>',
    refresh:'<path d="M20 7v5h-5M4 17v-5h5"/><path d="M5.5 9A7 7 0 0 1 18 6l2 1M4 17l2 1a7 7 0 0 0 12.5-3"/>',
    radio:'<rect x="3" y="7" width="18" height="13" rx="2"/><path d="m7 7 10-4M7 12h.01M11 12h6M7 16h10"/>',
    close:'<path d="m18 6-12 12M6 6l12 12"/>',
    check:'<path d="m5 12 4 4L19 6"/>',
    calendar:'<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 10h18"/>',
    clock:'<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    award:'<circle cx="12" cy="8" r="6"/><path d="m8.2 13-1.2 8 5-2.5 5 2.5-1.2-8"/>',
    bell:'<path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4"/>',
    arrow:'<path d="M5 12h14M13 6l6 6-6 6"/>',
    external:'<path d="M14 3h7v7M10 14 21 3"/><path d="M19 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h6"/>'
  };

  function icon(name,size=18){
    return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name]||ICONS.grid}</svg>`;
  }
  function escapeHtml(value){
    return String(value??"").replace(/[&<>"']/g,ch=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));
  }
  function number(value){
    const n=Number(value);
    return Number.isFinite(n)?new Intl.NumberFormat().format(n):"—";
  }
  function date(value){
    if(!value)return "Not set";
    const parsed=new Date(value);
    return Number.isNaN(parsed.getTime())?"Not set":new Intl.DateTimeFormat(undefined,{dateStyle:"medium",timeStyle:"short"}).format(parsed);
  }
  function initials(value){
    return String(value||"Z").trim().split(/\s+/).filter(Boolean).slice(0,2).map(x=>x[0]).join("").toUpperCase()||"Z";
  }
  function toast(message,type="info"){
    const node=document.createElement("div");
    node.className=`toast toast-${type}`;
    node.textContent=String(message||"");
    $("toastRegion").appendChild(node);
    requestAnimationFrame(()=>node.classList.add("show"));
    window.setTimeout(()=>{node.classList.remove("show");window.setTimeout(()=>node.remove(),220);},3400);
  }
  function haptic(style="light"){
    try{state.tg?.HapticFeedback?.impactOccurred?.(style);}catch(_){}
  }
  function authHeaders(extra={}){
    return {"X-Telegram-InitData":state.initData,...extra};
  }
  async function api(path,options={},timeout=12000){
    const controller=new AbortController();
    const timer=window.setTimeout(()=>controller.abort(),timeout);
    try{
      const {public:isPublic,...requestOptions}=options;
      const headers=isPublic?(requestOptions.headers||{}):authHeaders(requestOptions.headers||{});
      const response=await fetch(path,{...requestOptions,headers,signal:controller.signal});
      const contentType=response.headers.get("content-type")||"";
      const body=contentType.includes("application/json")?await response.json():await response.text();
      if(!response.ok){
        const detail=Array.isArray(body?.detail)?body.detail.map(x=>x.msg||x.type).join("; "):(body?.detail||body?.message||`Request failed (${response.status})`);
        throw Object.assign(new Error(String(detail)),{status:response.status});
      }
      return body;
    }finally{window.clearTimeout(timer);}
  }
  function jsonOptions(method,body){
    return {method,headers:{"Content-Type":"application/json"},body:JSON.stringify(body)};
  }
  function empty(title,message,iconName="grid"){
    return `<div class="empty-state"><span class="empty-icon">${icon(iconName,20)}</span><strong>${escapeHtml(title)}</strong><p>${escapeHtml(message)}</p></div>`;
  }
  function badge(status){
    const key=String(status||"unknown").toLowerCase().replace(/[^a-z_]/g,"");
    const cls=key==="live"||key==="active"||key==="approved"||key==="connected"?"status-live":
      key==="won"?"status-approved":key==="pending"||key==="manual_review"||key==="in_progress"?"status-pending":
      key==="ended"||key==="not_won"||key==="resolved"?"status-past":
      key==="rejected"||key==="disqualified"?"status-rejected":"";
    return `<span class="status-tag ${cls}">${escapeHtml(String(status||"Unknown").replaceAll("_"," "))}</span>`;
  }
  function setText(id,value){
    const el=$(id);if(el)el.textContent=value===null||value===undefined||value===""?"—":String(value);
  }
  function setAvatar(id,user){
    const target=$(id);if(!target)return;
    target.replaceChildren();
    const photo=user?.profile_photo_url||user?.photo_url;
    if(photo&&/^https:\/\//i.test(photo)){
      const img=document.createElement("img");img.src=photo;img.alt="";img.referrerPolicy="no-referrer";target.appendChild(img);
    }else target.textContent=initials(user?.first_name||user?.name||"Z");
  }
  function openBot(start="home"){
    const username=String(state.config.bot_username||"zevixvote_bot").replace(/^@/,"");
    const url=`https://t.me/${username}?start=${encodeURIComponent(start)}`;
    try{if(state.tg?.openTelegramLink)state.tg.openTelegramLink(url);else window.open(url,"_blank","noopener,noreferrer");}
    catch(_){window.open(url,"_blank","noopener,noreferrer");}
  }
  function openExternalTelegramLink(rawUrl){
    try{
      const url=new URL(String(rawUrl||""));
      if(url.protocol!=="https:"||!["t.me","telegram.me"].includes(url.hostname.toLowerCase()))return;
      if(state.tg?.openTelegramLink)state.tg.openTelegramLink(url.toString());
      else window.open(url.toString(),"_blank","noopener,noreferrer");
    }catch(_){toast("This Telegram link is invalid.","error");}
  }
  function hasIdentity(){return Boolean(state.user?.telegram_user_id&&state.initData);}
  function currentTheme(){
    if(state.theme!=="auto")return state.theme;
    const scheme=state.tg?.colorScheme;
    if(scheme==="dark")return "dark";
    if(scheme==="light")return "light";
    return window.matchMedia?.("(prefers-color-scheme: dark)").matches?"dark":"light";
  }
  function applyTheme(preference){
    if(["dusk","light","dark","auto"].includes(preference))state.theme=preference;
    state.resolvedTheme=currentTheme();
    document.documentElement.dataset.theme=state.resolvedTheme;
    document.querySelectorAll("[data-theme-choice]").forEach(button=>button.classList.toggle("active",button.dataset.themeChoice===state.theme));
    const colour=state.resolvedTheme==="dark"?"#101521":state.resolvedTheme==="light"?"#f4f6fa":"#e8eaf5";
    try{state.tg?.setBackgroundColor?.(colour);state.tg?.setHeaderColor?.(state.resolvedTheme==="dark"?"#192233":"#586782");}catch(_){}
  }
  async function saveTheme(preference){
    applyTheme(preference);
    const message=$("themeMessage");
    if(!hasIdentity()){message.textContent="Open this app from Telegram to save your appearance.";return;}
    message.textContent="Saving…";
    try{
      await api("/api/creator/preferences",jsonOptions("PUT",{theme:preference}));
      message.textContent="Appearance saved.";
      haptic("light");
    }catch(err){message.textContent=err.message||"Could not save appearance.";toast(message.textContent,"error");}
  }
  function showPage(page,options={}){
    const allowed=new Set(["home","giveaways","myvotes","inbox","settings","owner"]);
    if(!allowed.has(page))page="home";
    if(page==="owner"&&!state.owner){toast("Master Owner access required.","error");return;}
    if(options.remember!==false&&state.page!==page)state.history.push(state.page);
    state.page=page;
    document.querySelectorAll(".page").forEach(el=>el.classList.toggle("active",el.id===`page-${page}`));
    document.querySelectorAll("[data-page]").forEach(el=>el.classList.toggle("active",el.dataset.page===page));
    const labels={home:"Home",giveaways:"Giveaways",myvotes:"My votes",inbox:"Inbox",settings:"Settings",owner:"Owner console"};
    setText("pageCrumb",labels[page]||"Home");
    $("sidebar")?.classList.remove("open");
    const back=state.tg?.BackButton;
    try{if(page!=="home"||state.history.length)back?.show();else back?.hide();}catch(_){}
    if(options.push!==false){
      try{window.history.pushState({page},"",`?page=${page}`);}catch(_){}
    }
    if(!hasIdentity())return;
    if(page==="home")loadHome();
    if(page==="giveaways")loadGiveaways();
    if(page==="myvotes")loadMyVotes();
    if(page==="inbox")loadInbox();
    if(page==="settings")loadSettings();
    if(page==="owner"&&state.owner)loadOwner();
    window.scrollTo({top:0,behavior:window.matchMedia?.("(prefers-reduced-motion: reduce)").matches?"auto":"smooth"});
  }
  function goBack(){
    if(state.history.length&&window.history.length>1&&window.history.state?.page){
      window.history.back();
      return;
    }
    if(state.history.length){
      const previous=state.history.pop();
      showPage(previous,{remember:false,push:false});
    }else{
      showPage("home",{remember:false,push:false});
    }
  }
  function setConnection(ok,label){
    const el=$("connectionState");if(!el)return;
    el.classList.toggle("is-online",!!ok);el.classList.toggle("is-offline",!ok);
    el.innerHTML=`<i></i>${escapeHtml(label)}`;
  }
  async function loadIdentity(){
    state.tg=window.Telegram?.WebApp||null;
    state.initData=typeof state.tg?.initData==="string"?state.tg.initData:"";
    if(!state.tg||!state.initData){
      setConnection(false,"Open in Telegram");
      $("identityModal").classList.remove("hidden");
      return false;
    }
    try{
      state.tg.ready?.();state.tg.expand?.();
      state.tg.BackButton?.onClick(goBack);
      const identity=await api("/api/identity",{},12000);
      state.user=identity;state.owner=!!identity.is_master_owner;
      document.querySelectorAll(".owner-nav,.topbar-owner,.owner-entry").forEach(el=>el.classList.toggle("hidden",!state.owner));
      applyTheme(identity.theme_preference||"auto");
      renderIdentity();
      setConnection(true,"Telegram verified");
      $("identityModal").classList.add("hidden");
      return true;
    }catch(err){
      state.user=null;setConnection(false,"Identity unavailable");
      if(err.status===403)toast(err.message,"error");
      else toast(err.message||"Telegram identity could not be verified.","error");
      $("identityModal").classList.remove("hidden");
      return false;
    }
  }
  function renderIdentity(){
    const user=state.user;if(!user)return;
    const name=user.first_name||"Telegram user";
    const handle=user.username?("@"+user.username):"Telegram account";
    setText("welcomeName",name.split(/\s+/)[0]);
    setText("sideName",name);setText("sideHandle",handle);setText("topName",name);
    setText("settingsName",name);setText("settingsUsername",handle);
    setText("settingsTelegramId",user.telegram_user_id);setText("settingsCreatorId",user.creator_id);
    setText("membershipStatus",user.is_premium?"Premium active":"Standard");
    setText("membershipTitle",user.is_premium?"ZEVIX Premium":"Standard account");
    setText("membershipUntil",user.premium_until?date(user.premium_until):"Not active");
    setText("membershipDescription",user.is_premium?"Your Telegram Bot Premium is active and unlocks supported Premium tools across the bot and Mini App.":"Premium is managed by the main Telegram Owner. Payments are currently disabled.");
    setText("settingsPlan",user.is_premium?"Premium":"Standard");
    $("botPremiumLocked")?.classList.toggle("hidden",!!user.is_premium);
    $("botPremiumContent")?.classList.toggle("hidden",!user.is_premium);
    setText("botConnectionStatus",user.is_premium?"Premium access":"Locked");
    ["sideAvatar","topAvatar","settingsAvatar"].forEach(id=>setAvatar(id,user));
    $("ownerShortcut").classList.toggle("hidden",!state.owner);
    $("ownerEntry").classList.toggle("hidden",!state.owner);
  }
  async function loadConfig(){
    try{state.config=await api("/api/config",{public:true});}
    catch(_){state.config={bot_username:"zevixvote_bot"};}
    const link=$("openBotLink");
    if(link)link.href=`https://t.me/${String(state.config.bot_username||"zevixvote_bot").replace(/^@/,"")}`;
  }

  function renderStanding(standing){
    if(!standing)return "";
    const gaps=[
      ["1st",standing.score_gap_to_first],
      ["2nd",standing.score_gap_to_second],
      ["3rd",standing.score_gap_to_third]
    ];
    const winnerSlots=Math.max(1,Number(standing.winner_slots)||1);
    const inside=!!standing.inside_winner_slots;
    const needed=Math.max(0,Number(standing.votes_needed_to_enter_winner_slots)||0);
    const share=Math.max(0,Number(standing.vote_share_percent)||0);
    const outlook=inside
      ? `Currently inside the top ${winnerSlots} winner position`
      : `Needs ${number(needed)} more confirmed vote${needed===1?"":"s"} to enter the top ${winnerSlots}`;
    return `<div class="standing-panel">
      <div class="standing-head"><strong>Live voting position</strong><span class="rank-pill">${escapeHtml(standing.rank_label??("#"+standing.rank))} place</span></div>
      <div class="standing-gaps">${gaps.map(([place,gap])=>{
        const amount=Math.abs(Number(gap)||0);
        const label=gap===null?"Not available":Number(gap)===0?"Level":`${number(amount)} ${Number(gap)>0?"behind":"ahead"}`;
        const small=gap===null?"No position yet":Number(gap)===0?"Same vote count":Number(gap)>0?"Votes to catch up":"Votes ahead";
        return `<div class="gap-item"><span>From ${place}</span><strong>${escapeHtml(label)}</strong><small>${escapeHtml(small)}</small></div>`;
      }).join("")}</div>
      <div class="gap-item"><span>Winner outlook</span><strong>${escapeHtml(outlook)}</strong><small>${number(share)}% of confirmed votes</small></div>
      <p class="body-muted">Calculated from confirmed Bot votes and ${winnerSlots} winner slot${winnerSlots===1?"":"s"}. This is a live standing, not a predicted probability or guarantee; results can change.</p>
    </div>`;
  }
  function giveawayCard(item,mode="hosting"){
    const id=item.giveaway_id||"";
    const name=item.title||id||"Giveaway";
    const channel=item.channel_title||(item.channel_username?"@"+item.channel_username:"Telegram channel");
    const stateLabel=item.is_disqualified?"disqualified":(item.status||item.outcome||item.name_moderation_status||"active");
    const winners=Math.max(1,Number(item.max_winners)||1);
    let details="";
    if(mode==="participating"){
      details=`<div class="giveaway-meta"><span>${number(item.votes_received)} votes received</span><span>Joined ${escapeHtml(date(item.joined_at))}</span><span>${winners} winner slot(s)</span></div>${item.is_disqualified?'<p class="body-muted">This entry is disqualified and no longer appears in live standings.</p>':renderStanding(item.standing)}`;
    }else if(mode==="discover"){
      const endLabel=item.ends_at?date(item.ends_at):"Manual end by host";
      details=`<div class="giveaway-meta"><span>${number(item.participant_count)} participants</span><span>${winners} winner slot(s)</span><span>Ends ${escapeHtml(endLabel)}</span></div>${item.prize_label?`<p class="body-muted">Prize: ${escapeHtml(item.prize_label)}</p>`:""}`;
    }else{
      details=`<div class="giveaway-meta"><span>${number(item.participant_count)} participants</span><span>Ends ${escapeHtml(item.ends_at?date(item.ends_at):"Manual end")}</span><span>${winners} winner slot(s)</span></div>`;
    }
    let actions="";
    if(mode==="discover"){
      actions=`<button class="button button-primary button-small" data-open-url="${escapeHtml(item.join_url||"")}" type="button" ${item.join_url?"":"disabled"}>Join giveaway ↗</button>${item.channel_url?`<button class="button button-secondary button-small" data-open-url="${escapeHtml(item.channel_url)}" type="button">Open channel ↗</button>`:'<span class="body-muted">Private channel link not public</span>'}`;
    }else if(mode==="hosting"){
      const live=String(item.status||"").toLowerCase()==="live";
      actions=`<button class="button button-secondary button-small" data-open-giveaway="${escapeHtml(id)}" type="button">Open in Telegram ↗</button>${live?`<button class="button button-quiet button-small" data-toggle-public="${escapeHtml(id)}" data-current="${item.discoverable?"true":"false"}" type="button">${item.discoverable?"Hide from Public":"List publicly"}</button>`:""}`;
    }else{
      actions=`<button class="button button-secondary button-small" data-open-giveaway="${escapeHtml(id)}" type="button">Open in Telegram ↗</button>`;
    }
    return `<article class="giveaway-card" data-giveaway-id="${escapeHtml(id)}">
      <div class="giveaway-card-top">${badge(stateLabel)}<span class="campaign-code">${escapeHtml(id)}</span></div>
      <h3>${escapeHtml(name)}</h3>
      ${item.description?`<p>${escapeHtml(item.description)}</p>`:""}
      <div class="giveaway-meta"><span>${icon("radio",13)} ${escapeHtml(channel)}</span></div>
      ${details}
      <div class="giveaway-actions">${actions}${mode==="hosting"&&item.discoverable?'<span class="status-tag status-connected">Public</span>':""}</div>
    </article>`;
  }

  async function loadHome(){
    try{
      const [overview,campaigns,participations,inbox]=await Promise.all([
        api("/api/creator/overview"),
        api("/api/creator/giveaways"),
        api("/api/creator/participations?limit=6"),
        api("/api/creator/inbox?limit=1")
      ]);
      state.campaigns=campaigns;state.participations=participations.items||[];
      setText("statHosted",number(overview.giveaways_created));
      setText("statJoined",number(overview.joined_giveaways));
      setText("statReceived",number(overview.votes_received));
      setText("statCast",number(overview.votes_cast));
      setText("settingsHosted",number(overview.giveaways_created));
      setText("settingsJoined",number(overview.joined_giveaways));
      setText("settingsVotes",number(overview.votes_cast));
      updateUnread(inbox.unread_count||0);
      renderHomeActivity();
    }catch(err){$("homeActivity").innerHTML=empty("Your activity could not load",err.message||"Refresh to try again.","refresh");}
  }
  function renderHomeActivity(){
    const list=$("homeActivity");
    const rows=state.participations.slice(0,4);
    if(!rows.length){
      list.innerHTML=empty("Nothing live yet","Create your first giveaway or join one using a valid Telegram giveaway link.","trophy");
      return;
    }
    list.innerHTML=rows.map(item=>`<article class="activity-item"><span class="activity-icon">${icon("trophy",17)}</span><span class="activity-copy"><strong>${escapeHtml(item.title||item.giveaway_id)}</strong><small>${escapeHtml(item.outcome||"Participating")} · ${number(item.votes_received)} votes · ${escapeHtml(date(item.joined_at))}</small></span><button class="text-button" data-open-giveaway="${escapeHtml(item.giveaway_id)}" type="button">Open ↗</button></article>`).join("");
  }

  function visibleByFilter(item,filter){
    const ended=String(item.status||"").toLowerCase()==="ended"||String(item.outcome||"").toLowerCase()==="won"||String(item.outcome||"").toLowerCase()==="not_won"||String(item.name_moderation_status||"").toLowerCase()==="rejected";
    if(filter==="active")return !ended;
    if(filter==="past")return ended;
    return true;
  }
  async function loadGiveaways(){
    const list=$("giveawayList");
    list.innerHTML='<div class="skeleton-card"></div><div class="skeleton-card"></div>';
    try{
      let rows=[];
      if(state.giveawayTab==="hosting"){
        state.campaigns=await api("/api/creator/giveaways");rows=state.campaigns;
      }else if(state.giveawayTab==="participating"){
        const result=await api("/api/creator/participations?limit=100");state.participations=result.items||[];rows=state.participations;
      }else{
        rows=await api(`/api/discovery/giveaways?limit=100&q=${encodeURIComponent(state.giveawayQuery)}`,{public:true});
      }
      const query=state.giveawayQuery.trim().toLowerCase();
      rows=rows.filter(item=>state.giveawayTab==="discover"||visibleByFilter(item,state.statusFilter));
      if(query&&state.giveawayTab!=="discover"){
        rows=rows.filter(item=>[item.title,item.giveaway_id,item.channel_username,item.channel_title].some(v=>String(v||"").toLowerCase().includes(query)));
      }
      list.innerHTML=rows.length?rows.map(item=>giveawayCard(item,state.giveawayTab)).join(""):empty("No giveaways found",state.giveawayTab==="hosting"?"Giveaways you create in Telegram will appear here.":"Try another filter or open a giveaway with a valid code.","grid");
      $("giveawayFilters").classList.toggle("hidden",state.giveawayTab==="discover");
    }catch(err){list.innerHTML=empty("Giveaways unavailable",err.message||"Please refresh and try again.","grid");}
  }
  function updateGiveawayTab(tab){
    state.giveawayTab=tab;
    document.querySelectorAll("[data-giveaway-tab]").forEach(button=>button.classList.toggle("active",button.dataset.giveawayTab===tab));
    loadGiveaways();
  }
  async function loadMyVotes(){
    const list=$("myVotesList");list.innerHTML='<div class="skeleton-line"></div><div class="skeleton-line"></div>';
    try{
      const data=await api("/api/creator/my-votes?limit=100");
      state.myVotes=data.items||[];
      setText("myVotesTotal",number(data.total));
      setText("myVotesGiveaways",number(new Set(state.myVotes.map(x=>x.giveaway_id)).size));
      list.innerHTML=state.myVotes.length?state.myVotes.map(v=>`<article class="vote-entry">
        <div class="vote-entry-head"><div><strong>${escapeHtml(v.title||v.giveaway_id)}</strong><small>${escapeHtml(v.giveaway_id)} · ${escapeHtml(date(v.created_at))}</small></div>${badge(v.giveaway_status)}</div>
        <div class="vote-candidate"><span><strong>${escapeHtml(v.candidate_display_name||"Entry name hidden")}</strong><small>${v.candidate_username?"@"+escapeHtml(v.candidate_username):"Selected entry"}</small></span><span class="status-tag status-approved">Vote saved</span></div>
        <div class="giveaway-actions"><span class="body-muted">Your vote is recorded by the Telegram bot.</span><button class="button button-secondary button-small" data-open-giveaway="${escapeHtml(v.giveaway_id)}" type="button">View giveaway ↗</button></div>
      </article>`).join(""):empty("No votes yet","When you vote through a giveaway in Telegram, the verified record will appear here.","vote");
    }catch(err){list.innerHTML=empty("Vote history unavailable",err.message||"Please try again.","vote");}
  }
  function updateUnread(count){
    const value=Math.max(0,Number(count)||0);
    ["sideUnread","bottomUnread"].forEach(id=>{const el=$(id);el.textContent=String(value);el.classList.toggle("hidden",value===0);});
    setText("inboxUnread",`${number(value)} unread`);
  }
  async function loadInbox(){
    const list=$("inboxList");list.innerHTML='<div class="skeleton-line"></div><div class="skeleton-line"></div>';
    try{
      const data=await api("/api/creator/inbox?limit=100");state.inbox=data.items||[];
      updateUnread(data.unread_count||0);
      list.innerHTML=state.inbox.length?state.inbox.map(item=>`<article class="stack-card" data-notification="${escapeHtml(item.notification_id)}">
        <div class="stack-card-header"><div class="stack-card-title"><strong>${escapeHtml(item.title)}</strong><small>${escapeHtml(date(item.created_at))}</small></div>${Number(item.is_read)===1?'<span class="status-tag status-past">Read</span>':'<span class="status-tag status-live">New</span>'}</div>
        <p>${escapeHtml(item.message)}</p>
        <div class="stack-card-actions">${item.giveaway_id?`<button class="button button-secondary button-small" data-open-giveaway="${escapeHtml(item.giveaway_id)}" type="button">Open giveaway ↗</button>`:""}${Number(item.is_read)===1?"":`<button class="text-button" data-mark-read="${escapeHtml(item.notification_id)}" type="button">Mark read</button>`}</div>
      </article>`).join(""):empty("You’re all caught up","Updates and important giveaway notifications will show up here.","inbox");
    }catch(err){list.innerHTML=empty("Inbox unavailable",err.message||"Refresh to try again.","inbox");}
  }
  async function markRead(id){
    try{await api(`/api/creator/inbox/${encodeURIComponent(id)}/read`,{method:"POST"});haptic("light");await loadInbox();}
    catch(err){toast(err.message||"Could not mark notification as read.","error");}
  }
  async function markAllRead(){
    try{await api("/api/creator/inbox/read-all",{method:"POST"});toast("All notifications marked as read.","success");await loadInbox();}
    catch(err){toast(err.message||"Could not update Inbox.","error");}
  }

  async function loadSettings(){
    try{
      const [overview,channels,support]=await Promise.all([
        api("/api/creator/overview"),api("/api/creator/channels"),api("/api/creator/support")
      ]);
      state.channels=channels;
      setText("settingsHosted",number(overview.giveaways_created));
      setText("settingsJoined",number(overview.joined_giveaways));
      setText("settingsVotes",number(overview.votes_cast));
      $("settingsChannels").innerHTML=channels.length?channels.map(c=>`<div class="channel-row"><span><strong>${escapeHtml(c.title||"Telegram channel")}</strong><small>${escapeHtml(c.username?"@"+c.username:c.chat_id)} · ${escapeHtml(c.chat_type||"channel")}</small></span>${badge(c.status)}</div>`).join(""):empty("No channels synced","Connect your channel through the bot. It must verify administrator access before it appears here.","radio");
      $("supportHistory").innerHTML=support.length?'<div class="eyebrow" style="margin:14px 0 5px">YOUR REQUESTS</div>'+support.slice(0,4).map(t=>`<div class="support-history-row"><span><strong>${escapeHtml(t.subject)}</strong><small>${escapeHtml(date(t.created_at))}</small></span>${badge(t.status)}</div>`).join(""):"";
      const premium=!!state.user?.is_premium;
      $("botPremiumLocked").classList.toggle("hidden",premium);
      $("botPremiumContent").classList.toggle("hidden",!premium);
      if(premium){
        const bot=await api("/api/creator/bot");
        if(bot){
          $("connectedBotStatus").innerHTML=`<div class="channel-row"><span><strong>@${escapeHtml(bot.username)}</strong><small>Telegram bot · ${escapeHtml(bot.status||"active")}</small></span>${badge("connected")}</div>`;
          $("syncBotCommands").classList.remove("hidden");
          $("connectBotForm").querySelector('button[type="submit"]').textContent="Replace connected bot";
        }else{
          $("connectedBotStatus").innerHTML=empty("No bot connected","Connect a Telegram bot you own using its BotFather token.","radio");
          $("syncBotCommands").classList.add("hidden");
          $("connectBotForm").querySelector('button[type="submit"]').textContent="Connect bot";
        }
      }
      applyTheme(state.theme);
    }catch(err){toast(err.message||"Settings could not load.","error");}
  }

  async function submitBotConnection(event){
    event.preventDefault();
    const form=event.currentTarget;
    const button=form.querySelector('button[type="submit"]');
    const data=Object.fromEntries(new FormData(form).entries());
    data.replace_current=$("replaceConnectedBot").checked;
    data.replacement_reason=$("replacementReason").value;
    if(data.replace_current&&!data.replacement_reason){
      toast("Choose a valid reason before replacing the current bot.","error");
      return;
    }
    button.disabled=true;
    $("botConnectionMessage").textContent="Validating bot token with Telegram…";
    try{
      const result=await api("/api/creator/bots/connect",jsonOptions("POST",data));
      $("connectBotToken").value="";
      form.reset();
      $("replacementReasonLabel").classList.add("hidden");
      $("botConnectionMessage").textContent=result.webhook_configured?"Bot connected and webhook configured.":"Bot token verified and encrypted; webhook configuration still needs attention.";
      toast(`Connected @${result.username}.`,"success");
      await loadSettings();
    }catch(err){
      $("botConnectionMessage").textContent=err.message||"Bot connection failed.";
      toast(err.message||"Bot connection failed.","error");
    }finally{
      // Do not retain a BotFather token in the DOM after any server response.
      $("connectBotToken").value="";
      button.disabled=false;
    }
  }

  async function syncConnectedBot(){
    const button=$("syncBotCommands");
    button.disabled=true;
    try{
      const result=await api("/api/creator/bot/sync-commands",{method:"POST"});
      const stateLabel=result.webhook_configured?"Webhook and commands synchronized.":"Commands updated; webhook still needs configuration.";
      $("botConnectionMessage").textContent=stateLabel;
      toast(stateLabel,"success");
    }catch(err){toast(err.message||"Bot sync failed.","error");}
    finally{button.disabled=false;}
  }

  async function togglePublicGiveaway(button){
    const id=button.dataset.togglePublic;
    const next=button.dataset.current!=="true";
    button.disabled=true;
    try{
      await api(`/api/creator/giveaways/${encodeURIComponent(id)}/visibility`,jsonOptions("PATCH",{discoverable:next}));
      toast(next?"Giveaway is now listed publicly.":"Giveaway hidden from Public.","success");
      await loadGiveaways();
    }catch(err){toast(err.message||"Public listing could not be updated.","error");}
    finally{button.disabled=false;}
  }
  async function submitSupport(event){
    event.preventDefault();const form=event.currentTarget,button=form.querySelector('button[type="submit"]');
    const payload=Object.fromEntries(new FormData(form).entries());button.disabled=true;
    try{
      const result=await api("/api/creator/support",jsonOptions("POST",payload));
      toast(`Support request ${result.ticket_id} sent.`,"success");form.reset();await loadSettings();
    }catch(err){toast(err.message||"Support request could not be sent.","error");}
    finally{button.disabled=false;}
  }

  async function openJoinSheet(){
    $("joinModal").classList.remove("hidden");$("joinError").textContent="";$("joinPreview").classList.add("hidden");$("joinCodeInput").value="";$("joinLookupButton").textContent="Check giveaway";
    setTimeout(()=>$("joinCodeInput").focus(),80);
  }
  function parseGiveawayCode(raw){
    const value=String(raw||"").trim();
    if(!value)return null;
    if(/^https?:\/\//i.test(value)){
      try{
        const url=new URL(value);
        const host=url.hostname.toLowerCase().replace(/^www\./,"");
        if(!["t.me","telegram.me"].includes(host))return null;
        const code=url.searchParams.get("start")||url.searchParams.get("startapp")||"";
        if(!code)return null;
        const path=url.pathname.split("/").filter(Boolean);
        const expected=String(state.config.bot_username||"zevixvote_bot").replace(/^@/,"").toLowerCase();
        if(path[0]&&path[0].toLowerCase()!==expected)return null;
        return code;
      }catch(_){return null;}
    }
    if(/^[A-Za-z0-9_-]{3,100}$/.test(value))return value;
    return null;
  }
  async function lookupJoin(event){
    event.preventDefault();
    const button=$("joinLookupButton");const raw=$("joinCodeInput").value;const code=parseGiveawayCode(raw);
    $("joinError").textContent="";$("joinPreview").classList.add("hidden");
    if(!code){$("joinError").textContent="Enter a valid ZEVIX giveaway ID or a t.me giveaway link.";return;}
    button.disabled=true;button.textContent="Checking…";
    try{
      const result=await api(`/api/discovery/giveaways/${encodeURIComponent(code)}`,{public:true});
      $("joinPreview").innerHTML=`<div class="eyebrow">GIVEAWAY FOUND</div><strong>${escapeHtml(result.title)}</strong><p>${escapeHtml(result.description||"No additional description provided.")}</p><div class="giveaway-meta"><span>${escapeHtml(result.channel_username?"@"+result.channel_username:"Telegram channel")}</span><span>${number(result.participant_count)} participants</span><span>${number(result.max_winners||1)} winner(s)</span><span>Ends ${escapeHtml(date(result.ends_at))}</span></div><p>Opening Telegram will take you to the bot. Joining is completed there after the bot checks the giveaway rules.</p><button class="button button-primary button-full" id="confirmOpenJoin" type="button">Open giveaway in Telegram ↗</button>`;
      $("joinPreview").classList.remove("hidden");
      $("confirmOpenJoin").addEventListener("click",()=>{haptic("medium");openBot(code);});
    }catch(err){
      $("joinError").textContent=err.status===404?"This giveaway is not publicly listed, may have ended, or is inaccessible. Ask the host for an active public giveaway link.":(err.message||"The giveaway could not be checked.");
    }finally{button.disabled=false;button.textContent="Check giveaway";}
  }
  function openDetail(id){
    openBot(id);
  }

  async function loadOwner(){
    if(!state.owner)return;
    await Promise.all([loadOwnerOverview(),loadOwnerSupport(),loadOwnerAudit(),loadOwnerChats(),loadOwnerChannels()]);
    activateOwnerTab(state.ownerTab);
  }
  async function loadOwnerOverview(){
    const d=await api("/api/master/overview");
    setText("ownerCreators",number(d.creators));setText("ownerPremium",number(d.premium_accounts));
    setText("ownerGiveaways",number(d.public_live_giveaways));setText("ownerReviews",number(d.pending_name_reviews));
    setText("moderationPending",number(d.pending_name_reviews));setText("ownerTrackedChats",number(d.tracked_chats));
    setText("ownerActiveChats",number(d.active_tracked_chats));setText("ownerAdminChats",number(d.admin_tracked_chats));setText("ownerOpenTickets",number(d.open_support_tickets));
  }
  function activateOwnerTab(tab){
    state.ownerTab=tab;
    document.querySelectorAll("[data-owner-tab]").forEach(button=>button.classList.toggle("active",button.dataset.ownerTab===tab));
    document.querySelectorAll(".owner-pane").forEach(pane=>pane.classList.toggle("active",pane.id===`ownerPane-${tab}`));
  }
  async function searchOwnerUsers(event){
    if(event)event.preventDefault();
    if(!state.owner)return;
    const q=$("ownerSearchInput").value.trim();if(!q)return;
    const list=$("ownerUserResults");list.innerHTML='<div class="skeleton-line"></div>';
    try{
      const rows=await api(`/api/master/users?q=${encodeURIComponent(q)}&limit=50`);
      list.innerHTML=rows.length?rows.map(user=>`<button class="owner-user-row" data-select-user="${escapeHtml(user.telegram_user_id)}" type="button">
        <span class="avatar">${escapeHtml(initials(user.first_name))}</span><span class="owner-user-info"><strong>${escapeHtml(user.first_name||"Telegram user")} ${user.username?"· @"+escapeHtml(user.username):""}</strong><small>ID ${escapeHtml(user.telegram_user_id)} · ${escapeHtml(user.creator_id)}</small></span>
        <span class="selected-status-inline">${user.is_premium?'<span class="status-tag status-connected">Premium</span>':'<span class="status-tag">Standard</span>'}${user.is_suspended?'<span class="status-tag status-rejected">Suspended</span>':""}</span>
      </button>`).join(""):empty("No matching Creator account","Search by Telegram ID, username or Creator ID.","search");
      state.ownerSearchRows=rows;
    }catch(err){list.innerHTML=empty("User search failed",err.message||"Try again.","search");}
  }
  function selectOwnerUser(id){
    const user=(state.ownerSearchRows||[]).find(row=>row.telegram_user_id===String(id));
    if(!user)return;
    state.selectedOwnerUser=user;
    $("ownerSelected").classList.remove("hidden");
    setText("selectedUserName",user.first_name||"Telegram user");
    setText("selectedUserMeta",`Telegram ID ${user.telegram_user_id} · ${user.username?"@"+user.username+" · ":""}Creator ${user.creator_id}`);
    $("selectedUserStatus").innerHTML=`${user.is_premium?'<span class="status-tag status-connected">Premium active</span>':'<span class="status-tag">Standard</span>'}${user.is_suspended?'<span class="status-tag status-rejected">Mini App suspended</span>':'<span class="status-tag status-live">Mini App active</span>'}`;
    $("ownerPane-users").scrollIntoView({behavior:"smooth",block:"start"});
  }
  async function grantSelectedPremium(event){
    event.preventDefault();const user=state.selectedOwnerUser;if(!user)return;
    const days=Number(new FormData(event.currentTarget).get("days"));const button=event.currentTarget.querySelector("button");
    button.disabled=true;
    try{
      await api("/api/master/premium/grant",jsonOptions("POST",{telegram_user_id:user.telegram_user_id,days}));
      toast("Premium entitlement granted / extended.","success");await refreshSelectedUser();
    }catch(err){toast(err.message||"Premium could not be granted.","error");}
    finally{button.disabled=false;}
  }
  async function revokeSelectedPremium(){
    const user=state.selectedOwnerUser;if(!user)return;
    if(!window.confirm(`Revoke Premium for Telegram user ${user.telegram_user_id}?`))return;
    try{
      await api("/api/master/premium/revoke",jsonOptions("POST",{telegram_user_id:user.telegram_user_id}));
      toast("Premium revoked.","success");await refreshSelectedUser();
    }catch(err){toast(err.message||"Premium could not be revoked.","error");}
  }
  async function suspendSelectedUser(event){
    event.preventDefault();const user=state.selectedOwnerUser;if(!user)return;
    const form=event.currentTarget;const data=Object.fromEntries(new FormData(form).entries());data.days=Number(data.days);
    if(!window.confirm(`Suspend ZEVIX Mini App access for ${user.telegram_user_id}?`))return;
    const button=form.querySelector("button");button.disabled=true;
    try{
      const result=await api(`/api/master/users/${encodeURIComponent(user.telegram_user_id)}/suspend`,jsonOptions("POST",data));
      toast(result.scope==="creator_mini_app_only"?"Mini App access suspended. Telegram bot access is unchanged.":"Access suspended.","success");
      await refreshSelectedUser();
    }catch(err){toast(err.message||"Could not suspend Creator access.","error");}
    finally{button.disabled=false;}
  }
  async function restoreSelectedUser(){
    const user=state.selectedOwnerUser;if(!user)return;
    if(!window.confirm(`Restore ZEVIX Mini App access for ${user.telegram_user_id}?`))return;
    try{
      await api(`/api/master/users/${encodeURIComponent(user.telegram_user_id)}/restore`,{method:"POST"});
      toast("Creator access restored.","success");await refreshSelectedUser();
    }catch(err){toast(err.message||"Could not restore access.","error");}
  }
  async function refreshSelectedUser(){
    if(!state.selectedOwnerUser)return;
    const id=state.selectedOwnerUser.telegram_user_id;
    const rows=await api(`/api/master/users?q=${encodeURIComponent(id)}&limit=1`);
    if(rows.length){state.selectedOwnerUser=rows[0];selectOwnerUser(id);}
    await loadOwnerOverview();
  }
  async function loadOwnerSupport(){
    const list=$("ownerSupportList");
    try{
      const rows=await api("/api/master/support?status_filter=all");
      list.innerHTML=rows.length?rows.map(item=>`<article class="stack-card">
        <div class="stack-card-header"><div class="stack-card-title"><strong>${escapeHtml(item.subject)}</strong><small>${escapeHtml(item.ticket_id)} · Telegram ${escapeHtml(item.creator_telegram_user_id)} · ${escapeHtml(date(item.created_at))}</small></div>${badge(item.status)}</div>
        <p>${escapeHtml(item.message)}</p>
        <div class="stack-card-actions"><select data-support-status="${escapeHtml(item.ticket_id)}"><option value="open" ${item.status==="open"?"selected":""}>Open</option><option value="in_progress" ${item.status==="in_progress"?"selected":""}>In progress</option><option value="resolved" ${item.status==="resolved"?"selected":""}>Resolved</option></select><button class="button button-secondary button-small" data-save-support="${escapeHtml(item.ticket_id)}" type="button">Save status</button></div>
      </article>`).join(""):empty("No support requests","New Creator support requests will appear here.","inbox");
    }catch(err){list.innerHTML=empty("Support queue unavailable",err.message||"Try again.","inbox");}
  }
  async function loadOwnerAudit(){
    const list=$("auditList");
    try{
      const rows=await api("/api/master/audit?limit=100");
      list.innerHTML=rows.length?rows.map(item=>`<article class="stack-card"><div class="stack-card-header"><div class="stack-card-title"><strong>${escapeHtml(item.action)}</strong><small>${escapeHtml(date(item.created_at))} · Actor ${escapeHtml(item.actor_tg_id)}</small></div></div><p>${escapeHtml(item.target||"System event")}</p></article>`).join(""):empty("No audit events yet","Owner actions are recorded here.","shield");
    }catch(err){list.innerHTML=empty("Audit history unavailable",err.message||"Try again.","shield");}
  }
  async function loadOwnerChats(){
    const list=$("ownerChatList");
    try{
      const rows=await api("/api/master/chats?limit=100");
      list.innerHTML=rows.length?rows.slice(0,25).map(item=>`<div class="channel-row"><span><strong>${escapeHtml(item.title||"Telegram chat")}</strong><small>${escapeHtml(item.chat_type)} · ${escapeHtml(item.username?"@"+item.username:item.chat_id)} · ${item.bot_is_admin?"Bot admin":item.bot_is_present?"Bot present":"Bot not present"}</small></span>${badge(item.bot_is_admin?"connected":item.bot_is_present?"pending":"removed")}</div>`).join(""):empty("No observed chats","Chats appear after Telegram sends the bot a membership update.","radio");
    }catch(err){list.innerHTML=empty("Chat status unavailable",err.message||"Try again.","radio");}
  }
  async function loadOwnerChannels(){
    const list=$("ownerChannelsList");
    try{
      const rows=await api("/api/master/channels?limit=100");
      list.innerHTML=rows.length?rows.slice(0,30).map(item=>`<div class="channel-row"><span><strong>${escapeHtml(item.title||"Channel")}</strong><small>${escapeHtml(item.username?"@"+item.username:item.chat_id)} · Creator ${escapeHtml(item.creator_telegram_user_id)}</small></span>${badge(item.status)}</div>`).join(""):empty("No channels synced","Verified channel links appear here after the bot reports them.","radio");
    }catch(err){list.innerHTML=empty("Channels unavailable",err.message||"Try again.","radio");}
  }
  async function saveOwnerSupport(event){
    const button=event.target.closest("[data-save-support]");if(!button)return;
    const id=button.dataset.saveSupport;const select=document.querySelector(`[data-support-status="${CSS.escape(id)}"]`);
    button.disabled=true;
    try{
      await api(`/api/master/support/${encodeURIComponent(id)}`,jsonOptions("PATCH",{status:select.value,admin_note:""}));
      toast("Support request updated.","success");await loadOwnerSupport();
    }catch(err){toast(err.message||"Could not update support request.","error");}
    finally{button.disabled=false;}
  }

  function bindEvents(){
    document.addEventListener("click",event=>{
      const statTab=event.target.closest("[data-stat-tab]");
      if(statTab){
        state.giveawayTab=statTab.dataset.statTab;
        document.querySelectorAll("[data-giveaway-tab]").forEach(button=>button.classList.toggle("active",button.dataset.giveawayTab===state.giveawayTab));
        showPage("giveaways");
        return;
      }
      const page=event.target.closest("[data-page]");
      if(page){event.preventDefault();haptic("light");showPage(page.dataset.page);return;}
      const tab=event.target.closest("[data-giveaway-tab]");
      if(tab){updateGiveawayTab(tab.dataset.giveawayTab);return;}
      const filter=event.target.closest("[data-status-filter]");
      if(filter){state.statusFilter=filter.dataset.statusFilter;document.querySelectorAll("[data-status-filter]").forEach(x=>x.classList.toggle("active",x===filter));loadGiveaways();return;}
      const read=event.target.closest("[data-mark-read]");
      if(read){markRead(read.dataset.markRead);return;}
      const open=event.target.closest("[data-open-giveaway]");
      if(open){openDetail(open.dataset.openGiveaway);return;}
      const external=event.target.closest("[data-open-url]");
      if(external){openExternalTelegramLink(external.dataset.openUrl);return;}
      const visibility=event.target.closest("[data-toggle-public]");
      if(visibility){togglePublicGiveaway(visibility);return;}
      const user=event.target.closest("[data-select-user]");
      if(user){selectOwnerUser(user.dataset.selectUser);return;}
      const close=event.target.closest("[data-close]");
      if(close){$(close.dataset.close)?.classList.add("hidden");return;}
      const ownerTab=event.target.closest("[data-owner-tab]");
      if(ownerTab){activateOwnerTab(ownerTab.dataset.ownerTab);return;}
    });
    document.querySelectorAll(".modal-backdrop").forEach(modal=>modal.addEventListener("click",event=>{if(event.target===modal)modal.classList.add("hidden");}));
    document.addEventListener("keydown",event=>{
      if(event.key!=="Escape")return;
      const openModal=document.querySelector(".modal-backdrop:not(.hidden)");
      if(openModal)openModal.classList.add("hidden");
    });
    $("menuButton").addEventListener("click",()=>$("sidebar").classList.toggle("open"));
    $("homeCreate").addEventListener("click",()=>openBot("creategiveaway"));
    $("giveawaysCreate").addEventListener("click",()=>openBot("creategiveaway"));
    $("bottomCreate").addEventListener("click",()=>{haptic("medium");openBot("creategiveaway");});
    $("homeJoin").addEventListener("click",openJoinSheet);
    $("pasteJoinCode").addEventListener("click",async()=>{
      try{$("joinCodeInput").value=await navigator.clipboard.readText();}catch(_){$("joinError").textContent="Clipboard access is unavailable. Paste the link into the field manually.";}
    });
    $("joinLookupForm").addEventListener("submit",lookupJoin);
    $("markAllRead").addEventListener("click",markAllRead);
    $("refreshMyVotes").addEventListener("click",loadMyVotes);
    $("refreshGiveaways").addEventListener("click",loadGiveaways);
    $("refreshChannels").addEventListener("click",loadSettings);
    $("manageChannels").addEventListener("click",()=>openBot("channels"));
    $("supportForm").addEventListener("submit",submitSupport);
    $("connectBotForm").addEventListener("submit",submitBotConnection);
    $("syncBotCommands").addEventListener("click",syncConnectedBot);
    $("replaceConnectedBot").addEventListener("change",()=>$("replacementReasonLabel").classList.toggle("hidden",!$("replaceConnectedBot").checked));
    $("dismissAnnouncement").addEventListener("click",()=>{$("announcementCard").classList.add("hidden");try{localStorage.setItem("zevix_announcement_dismissed","1");}catch(_){}});
    $("giveawaySearch").addEventListener("input",()=>{
      state.giveawayQuery=$("giveawaySearch").value;
      if(window.__giveawaySearchTimer)clearTimeout(window.__giveawaySearchTimer);
      window.__giveawaySearchTimer=window.setTimeout(loadGiveaways,220);
    });
    document.querySelectorAll("[data-theme-choice]").forEach(button=>button.addEventListener("click",()=>saveTheme(button.dataset.themeChoice)));
    $("ownerSearchForm").addEventListener("submit",searchOwnerUsers);
    $("ownerSuspendForm").addEventListener("submit",suspendSelectedUser);
    $("ownerRestoreAccess").addEventListener("click",restoreSelectedUser);
    $("clearSelectedUser").addEventListener("click",()=>{$("ownerSelected").classList.add("hidden");state.selectedOwnerUser=null;});
    $("refreshOwner").addEventListener("click",loadOwner);
    $("refreshOwnerChats").addEventListener("click",loadOwnerChats);
    $("refreshOwnerChannels").addEventListener("click",loadOwnerChannels);
    $("refreshOwnerSupport").addEventListener("click",loadOwnerSupport);
    $("refreshAudit").addEventListener("click",loadOwnerAudit);
    $("ownerSupportList").addEventListener("click",saveOwnerSupport);
    $("openModerationBot").addEventListener("click",()=>{toast("In Telegram, open the private Owner Panel and choose Moderation → Review Queue.","info");openBot("home");});
  }

  document.addEventListener("DOMContentLoaded",async()=>{
    document.querySelectorAll("[data-icon]").forEach(el=>{el.innerHTML=icon(el.dataset.icon,el.classList.contains("nav-item")?18:17);});
    bindEvents();
    try{if(localStorage.getItem("zevix_announcement_dismissed")==="1")$("announcementCard").classList.add("hidden");}catch(_){}
    state.tg=window.Telegram?.WebApp||null;
    if(state.tg){
      try{
        state.tg.ready?.();state.tg.expand?.();
        state.tg.onEvent?.("themeChanged",()=>{if(state.theme==="auto")applyTheme("auto");});
      }catch(_){}
    }
    await loadConfig();
    const ok=await loadIdentity();
    if(ok){
      const requested=new URLSearchParams(window.location.search).get("page");
      const initial=["home","giveaways","myvotes","inbox","settings","owner"].includes(requested)?requested:"home";
      showPage(initial,{remember:false,push:false});
      if(initial==="owner"&&!state.owner)showPage("home",{remember:false,push:false});
      if(state.tg?.initDataUnsafe?.start_param){
        const start=String(state.tg.initDataUnsafe.start_param);
        if(start&&!["home","menu","creator","newgiveaway","creategiveaway"].includes(start)){
          // Giveaway deep-links remain bot-authoritative; opening the bot
          // triggers its own membership, state and eligibility checks.
          state.pendingStartParam=start;
        }
      }
    }
    window.addEventListener("popstate",()=>{
      if(state.history.length)state.history.pop();
      const page=window.history.state?.page||new URLSearchParams(location.search).get("page")||"home";
      showPage(page,{remember:false,push:false});
    });
  });
})();
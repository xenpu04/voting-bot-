(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const state = {
    tg: window.Telegram?.WebApp || null,
    initData: "",
    user: null,
    config: {},
    pagesLoaded: new Set(),
    campaigns: [],
    activities: [],
    activityOffset: 0,
    activityHasMore: false,
    loadingActivity: false,
    owner: false,
    botUsername: "",
    language: "en",
    supportedLanguages: [],
    sourceTexts: null,
    applyingLanguage: false,
    currentPage: "overview",
    pageHistory: []
  };

  const ICONS = {
    grid:'<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    compass:'<circle cx="12" cy="12" r="9"/><path d="m15.5 8.5-2.3 4.7-4.7 2.3 2.3-4.7 4.7-2.3Z"/>',
    layers:'<path d="m12 3 9 5-9 5-9-5 9-5Z"/><path d="m3 12 9 5 9-5M3 16l9 5 9-5"/>',
    radio:'<rect x="3" y="7" width="18" height="13" rx="2"/><path d="m7 7 10-4M7 12h.01M11 12h6M7 16h10"/>',
    activity:'<path d="M3 12h4l3-8 4 16 3-8h4"/>',
    sliders:'<path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1"/><circle cx="15" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="18" r="2"/>',
    spark:'<path d="m12 3 1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8L12 3Z"/><path d="m19 15 .8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8L19 15Z"/>',
    life:'<circle cx="12" cy="12" r="9"/><path d="M9.6 9a2.5 2.5 0 1 1 4.2 1.8c-1 .9-1.8 1.2-1.8 2.7M12 17h.01"/>',
    ticket:'<path d="M4 7a2 2 0 0 0 0 4v2a2 2 0 0 0 0 4h16v-4a2 2 0 0 1 0-4V5H4v2Z"/><path d="M13 5v14" stroke-dasharray="2 2"/>',
    shield:'<path d="M12 3 20 6v5c0 5-3.3 8.5-8 10-4.7-1.5-8-5-8-10V6l8-3Z"/><path d="m8.5 12 2.3 2.3 4.8-5"/>',
    search:'<circle cx="10.8" cy="10.8" r="6.8"/><path d="m16 16 5 5"/>',
    refresh:'<path d="M20 7v5h-5M4 17v-5h5"/><path d="M5.5 9A7 7 0 0 1 18 6l2 1M4 17l2 1a7 7 0 0 0 12.5-3"/>',
    bot:'<rect x="4" y="7" width="16" height="13" rx="3"/><path d="M12 3v4M8 12h.01M16 12h.01M9 16h6"/>',
    menu:'<path d="M4 6h16M4 12h16M4 18h16"/>',
    users:'<path d="M16 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="10" cy="7" r="4"/><path d="M20 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/>',
    crown:'<path d="m3 8 5 4 4-8 4 8 5-4-2 12H5L3 8Z"/>',
    award:'<circle cx="12" cy="8" r="6"/><path d="m8.2 13-1.2 8 5-2.5 5 2.5-1.2-8"/>',
    minus:'<path d="M5 12h14"/>',
    chart:'<path d="M4 19V5M4 19h17M8 15l3-4 3 2 5-7"/>',
    plus:'<path d="M12 5v14M5 12h14"/>',
    close:'<path d="m18 6-12 12M6 6l12 12"/>'
  };

  function icon(name, size=18) {
    return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ICONS.grid}</svg>`;
  }
  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  }
  function formatNumber(n) {
    const value = Number(n);
    return Number.isFinite(value) ? new Intl.NumberFormat().format(value) : "—";
  }
  function dateLabel(value) {
    if (!value) return "Not set";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "Not set" : new Intl.DateTimeFormat(undefined,{dateStyle:"medium",timeStyle:"short"}).format(date);
  }
  function initials(name) {
    const parts = String(name || "Z").trim().split(/\s+/).filter(Boolean);
    return parts.slice(0,2).map(p=>p[0]).join("").toUpperCase() || "Z";
  }
  function toast(message, type="info") {
    const node = document.createElement("div");
    node.className = `toast toast-${type}`;
    node.textContent = String(message || "");
    $("toastRegion").appendChild(node);
    requestAnimationFrame(()=>node.classList.add("show"));
    setTimeout(()=>{node.classList.remove("show");setTimeout(()=>node.remove(),220)},3600);
  }
  function authHeaders(extra={}) {
    return {"X-Telegram-InitData":state.initData,...extra};
  }
  async function api(path, options={}, timeout=10000) {
    const controller = new AbortController();
    const timer = setTimeout(()=>controller.abort(),timeout);
    try {
      const {public: isPublic, ...requestOptions} = options;
      const headers = isPublic ? (requestOptions.headers || {}) : authHeaders(requestOptions.headers || {});
      const response = await fetch(path,{...requestOptions,headers,signal:controller.signal});
      const contentType = response.headers.get("content-type") || "";
      const body = contentType.includes("application/json") ? await response.json() : await response.text();
      if (!response.ok) throw Object.assign(new Error(body?.detail || body?.message || `Request failed (${response.status})`),{status:response.status});
      return body;
    } finally { clearTimeout(timer); }
  }
  function setText(id,value) { const el=$(id); if(el)el.textContent=value==null||value===""?"—":String(value); }
  function setAvatar(id,user) {
    const el=$(id); if(!el)return;
    el.replaceChildren();
    const photo=user?.profile_photo_url || user?.photo_url;
    if(photo && /^https:\/\//i.test(photo)) {
      const img=document.createElement("img"); img.src=photo; img.alt=""; img.referrerPolicy="no-referrer"; el.appendChild(img);
    } else el.textContent=initials(user?.first_name || user?.name || "Z");
  }
  function setConnection(ok,text) {
    const el=$("connectionState"); el.classList.toggle("is-online",!!ok); el.classList.toggle("is-offline",!ok);
    el.innerHTML=`<i></i>${escapeHtml(text)}`;
  }
  function statusPill(status) {
    const normalized=String(status||"unknown").toLowerCase();
    const cls=normalized==="live"||normalized==="active"||normalized==="connected"||normalized==="approved"?"good":
      normalized==="ended"||normalized==="resolved"||normalized==="won"?"muted":
      normalized==="pending"||normalized==="in_progress"||normalized==="manual_review"?"pending":"neutral";
    return `<span class="state-pill ${cls}">${escapeHtml(normalized.replaceAll("_"," "))}</span>`;
  }
  function emptyState(title,body,iconName="layers") {
    return `<div class="empty-state">${icon(iconName,26)}<h3>${escapeHtml(title)}</h3><p>${escapeHtml(body)}</p></div>`;
  }
  function showPage(page, options={}) {
    const allowed = new Set(["overview","discover","campaigns","bot","channels","activity","features","premium","support","promo","owner","profile"]);
    if(!allowed.has(page)) page="overview";
    if(page==="owner"&&!state.owner){toast("Master Owner access required.","error");return;}
    if(options.remember!==false && state.currentPage!==page) state.pageHistory.push(state.currentPage||"overview");
    state.currentPage=page;
    document.querySelectorAll(".page").forEach(el=>el.classList.toggle("active",el.id===`page-${page}`));
    document.querySelectorAll(".nav-item").forEach(el=>el.classList.toggle("active",el.dataset.page===page));
    const labels={overview:"Overview",discover:"Discover",campaigns:"Campaigns",bot:"Bot manager",channels:"Channels",activity:"My activity",features:"Features",premium:"Premium",support:"Support","promo":"Promo code",owner:"Master console",profile:"My profile"};
    setText("pageCrumb",labels[page]||"Overview");
    const backButton=$("backButton");
    const canGoBack=page!=="overview"||state.pageHistory.length>0;
    if(backButton) backButton.classList.toggle("hidden",!canGoBack);
    const telegramBack=state.tg?.BackButton;
    if(telegramBack){
      try{if(canGoBack)telegramBack.show();else telegramBack.hide();}catch(_){}
    }
    $("sidebar").classList.remove("open");
    if(page==="overview")loadOverview();
    if(page==="discover")loadDiscover();
    if(page==="campaigns")loadCampaigns();
    if(page==="bot")loadActiveBot();
    if(page==="channels")loadChannels();
    if(page==="activity")loadActivity(true);
    if(page==="features")loadFeatures();
    if(page==="support")loadSupport();
    if(page==="owner"&&state.owner){loadOwnerOverview();loadOwnerChats();loadOwnerChannels();loadOwnerSupport();loadAudit();}
    if(page==="premium")renderPremium();
    window.scrollTo({top:0,behavior:"smooth"});
  }
  function goBack() {
    const previous=state.pageHistory.pop()||"overview";
    showPage(previous,{remember:false});
  }
  function setupNavigation() {
    document.querySelectorAll("[data-page]").forEach(btn=>btn.addEventListener("click",()=>showPage(btn.dataset.page)));
    $("menuButton").addEventListener("click",()=>$("sidebar").classList.toggle("open"));
    $("profileButton").addEventListener("click",()=>showPage("profile"));
    $("backButton").addEventListener("click",goBack);
    document.querySelectorAll("[data-open-bot]").forEach(btn=>btn.addEventListener("click",openBot));
    document.addEventListener("click",async e=>{
      const visibility=e.target.closest("[data-discover-toggle]");
      if(visibility){
        e.preventDefault();e.stopPropagation();
        const id=visibility.dataset.discoverToggle;
        const next=visibility.dataset.discoverNext==="1";
        visibility.disabled=true;
        try{
          await api(`/api/creator/giveaways/${encodeURIComponent(id)}/visibility`,{method:"PATCH",headers:{"Content-Type":"application/json"},body:JSON.stringify({discoverable:next})});
          toast(next?"Campaign listed in Discover.":"Campaign removed from Discover.","success");
          await loadCampaigns();
        }catch(err){toast(err.message||"Visibility could not be updated.","error");visibility.disabled=false;}
        return;
      }
      const row=e.target.closest("[data-campaign-detail]");
      if(row)openCampaign(row.dataset.campaignDetail);
    });
  }
  function openBot(start="creator") {
    const username=(state.config.bot_username||state.botUsername||"").replace(/^@/,"");
    if(!username){toast("The ZEVIX bot username is not configured.","error");return;}
    const url=`https://t.me/${username}?start=${encodeURIComponent(start)}`;
    if(state.tg?.openTelegramLink)state.tg.openTelegramLink(url);else window.open(url,"_blank","noopener");
  }
  function hasIdentity() { return Boolean(state.user?.telegram_user_id && state.initData); }

  async function loadConfig() {
    try { state.config=await api("/api/config",{public:true}); state.botUsername=state.config.bot_username||""; }
    catch(_) { state.config={}; }
    const link=$("openBotLink"); if(link && state.botUsername)link.href=`https://t.me/${state.botUsername}?start=creator`;
  }
  async function loadIdentity() {
    if(!state.tg || !state.initData) {
      setConnection(false,"Open in Telegram");
      $("identityModal").classList.remove("hidden");
      return false;
    }
    try {
      state.tg.ready(); state.tg.expand();
      const identity=await api("/api/identity",{},10000);
      state.user=identity;
      state.owner=!!identity.is_master_owner;
      document.querySelectorAll(".owner-nav").forEach(n=>n.classList.toggle("hidden",!state.owner));
      renderIdentity();
      setConnection(true,"Connected to Telegram");
      $("identityModal").classList.add("hidden");
      return true;
    } catch(err) {
      state.user=null;
      setConnection(false,"Identity unavailable");
      $("securityTitle").textContent="Telegram verification required";
      $("securityText").textContent=err.status===503?"System bot verification is not configured.":"Reopen this Mini App from its Telegram bot menu.";
      $("securityIndicator").classList.add("offline");
      $("identityModal").classList.remove("hidden");
      return false;
    }
  }
  function renderIdentity() {
    const user=state.user; if(!user)return;
    const name=user.first_name||"Telegram creator";
    const handle=user.username?`@${user.username}`:"Telegram account";
    ["sideName","topName","overviewName","profileName"].forEach(id=>setText(id,name));
    setText("sideHandle",handle); setText("overviewUsername",handle); setText("profileUsername",handle);
    setText("welcomeName",name.split(/\s+/)[0]);
    setText("overviewCreatorId",user.creator_id); setText("overviewTelegramId",user.telegram_user_id);
    setText("overviewPremiumUntil",user.premium_until?dateLabel(user.premium_until):"Not active");
    setText("profileTelegramId",user.telegram_user_id); setText("profileCreatorId",user.creator_id);
    setText("profileCreatedAt",dateLabel(user.created_at)); setText("profilePremiumUntil",user.premium_until?dateLabel(user.premium_until):"Not active");
    setText("profilePlan",user.is_premium?"Premium active":"Standard account");
    setText("securityTitle","Telegram account verified"); setText("securityText","Profile detected from signed Telegram launch data. No separate login session is created.");
    $("securityIndicator").classList.remove("offline");
    ["sideAvatar","topAvatar","overviewAvatar","profileAvatar"].forEach(id=>setAvatar(id,user));
    setText("metricPlan",user.is_premium?"Premium":"Standard");
    setText("metricPlanSub",user.is_premium?`Until ${dateLabel(user.premium_until)}`:"Premium not active");
    setText("premiumPlanStatus",user.is_premium?"Active":"Not active");
    setText("premiumPlanUntil",user.premium_until?dateLabel(user.premium_until):"—");
    setText("premiumStatus",user.is_premium?"Premium access is active":"Premium access is not active");
    setText("premiumPlanTitle",user.is_premium?"ZEVIX Premium":"Standard account");
    setText("premiumPlanText",user.is_premium?"Your Creator account currently has active Premium entitlement.":"Premium can be enabled by the ZEVIX Master Owner. Checkout is disabled in this build.");
  }

  function renderCampaignList(rows,containerId,forOwner=false) {
    const el=$(containerId); if(!el)return;
    if(!rows?.length){el.innerHTML=emptyState("No campaign records yet","When your bot creates or syncs campaigns, they will appear here.","layers");return;}
    el.innerHTML=rows.map(g=>{
      const title=escapeHtml(g.title||g.giveaway_id);
      const channel=escapeHtml(g.channel_title|| (g.channel_username?`@${g.channel_username}`:"Channel not recorded"));
      const rule=Number(g.multi_vote_enabled)===0?"Single vote":"Multi vote";
      const status=statusPill(g.status);
      return `<article class="campaign-row" data-campaign-detail="${escapeHtml(g.giveaway_id)}"><div class="campaign-symbol">${icon("layers",19)}</div><div class="campaign-row-main"><strong>${title}</strong><small>${channel} · ${escapeHtml(g.giveaway_id)}</small></div><span class="campaign-rule">${rule}</span><span class="campaign-count">${formatNumber(g.participant_count)} participants</span>${status}</article>`;
    }).join("");
  }
  async function loadOverview() {
    if(!hasIdentity())return;
    try {
      const data=await api("/api/creator/overview");
      setText("metricGiveaways",formatNumber(data.giveaways_created));
      setText("metricParticipants",formatNumber(data.tracked_participations));
      setText("metricChannels","…");
      const chans=await api("/api/creator/channels");
      setText("metricChannels",formatNumber(chans.length));
      const campaigns=await api("/api/creator/giveaways");
      renderCampaignList(campaigns.slice(0,5),"overviewCampaigns");
      state.campaigns=campaigns;
    } catch(err) { toast(err.message||"Workspace data could not be loaded.","error"); }
  }
  async function loadDiscover() {
    const list=$("discoverList");
    try {
      const rows=await api(`/api/discovery/giveaways?limit=80&q=${encodeURIComponent($("discoverSearch").value||"")}`,{public:true});
      if(!rows.length){list.innerHTML=emptyState("No public campaigns available","Public campaign listings will appear here when creators choose to publish them.","compass");return;}
      list.innerHTML=rows.map(g=>{
        const channel=escapeHtml(g.channel_username?`@${g.channel_username}`:"Telegram channel");
        const bot=(g.bot_username||"").replace(/^@/,"");
        const botLink=bot?`https://t.me/${encodeURIComponent(bot)}?start=${encodeURIComponent(g.giveaway_id)}`:"#";
        return `<article class="discover-card"><div class="discover-card-top"><span class="live-dot"></span><span>PUBLIC CAMPAIGN</span><span class="campaign-id">${escapeHtml(g.giveaway_id)}</span></div><h3>${escapeHtml(g.title)}</h3><p>${escapeHtml(g.description||"")}</p><div class="discover-meta"><span>${channel}</span><span>${formatNumber(g.participant_count)} participants</span><span>Ends ${escapeHtml(dateLabel(g.ends_at))}</span></div><a class="button button-secondary button-full" href="${botLink}" target="_blank" rel="noopener">Open giveaway bot ↗</a></article>`;
      }).join("");
    } catch(err) { list.innerHTML=emptyState("Campaigns could not load","Please refresh or try again later.","compass"); }
  }
  async function loadCampaigns() {
    const tbody=$("campaignTable");
    if(!hasIdentity()){tbody.innerHTML='<tr><td colspan="5" class="table-empty">Open this app inside Telegram to view your campaigns.</td></tr>';return;}
    try {
      const rows=await api("/api/creator/giveaways");
      state.campaigns=rows;
      if(!rows.length){tbody.innerHTML='<tr><td colspan="5" class="table-empty">No campaigns have synced to this Creator account yet.</td></tr>';return;}
      tbody.innerHTML=rows.map(g=>{
        const visible=Number(g.discoverable)===1;
        const canList=g.status==="live" && new Date(g.ends_at).getTime()>Date.now();
        const control=visible?`<button class="button button-quiet button-small" data-discover-toggle="${escapeHtml(g.giveaway_id)}" data-discover-next="0">Listed · Remove</button>`:(canList?`<button class="button button-secondary button-small" data-discover-toggle="${escapeHtml(g.giveaway_id)}" data-discover-next="1">List publicly</button>`:`<span class="subtle-note">Unavailable</span>`);
        return `<tr data-campaign-detail="${escapeHtml(g.giveaway_id)}"><td><strong>${escapeHtml(g.title||g.giveaway_id)}</strong><small>${escapeHtml(g.giveaway_id)}</small></td><td>${escapeHtml(g.channel_title|| (g.channel_username?`@${g.channel_username}`:"—"))}</td><td>${formatNumber(g.participant_count)}</td><td>${Number(g.multi_vote_enabled)===0?"Single vote":"Multi vote"}</td><td>${statusPill(g.status)}</td><td>${control}</td></tr>`;
      }).join("");
    } catch(err) { tbody.innerHTML=`<tr><td colspan="5" class="table-empty">${escapeHtml(err.message||"Campaigns could not load.")}</td></tr>`; }
  }
  async function openCampaign(id) {
    const cached=state.campaigns.find(x=>x.giveaway_id===id);
    if(!cached)return;
    $("detailBody").innerHTML=`<div class="eyebrow">CAMPAIGN RECORD</div><h2>${escapeHtml(cached.title||id)}</h2><p class="body-muted">${escapeHtml(cached.channel_title||cached.channel_username||"Channel not recorded")}</p><div class="info-lines"><div><span>Giveaway ID</span><strong>${escapeHtml(id)}</strong></div><div><span>Participants</span><strong>${formatNumber(cached.participant_count)}</strong></div><div><span>Voting mode</span><strong>${Number(cached.multi_vote_enabled)===0?"Single vote per account":"One vote per contestant per account"}</strong></div><div><span>Status</span><strong>${escapeHtml(cached.status||"Unknown")}</strong></div><div><span>Ends</span><strong>${escapeHtml(dateLabel(cached.ends_at))}</strong></div></div><p class="subtle-note">Voting is handled by the Telegram channel button and the bot's private chat. This page does not cast votes.</p>`;
    $("detailModal").classList.remove("hidden");
  }
  async function loadActiveBot() {
    const box=$("activeBotCard");
    if(!hasIdentity()){box.innerHTML=emptyState("Open in Telegram","Bot connection data is private to your Creator account.","bot");return;}
    if(!state.user?.is_premium){box.innerHTML=emptyState("Premium required","A separate customer-bot connection is available to Premium creators.","bot");return;}
    try {
      const bot=await api("/api/creator/bot");
      if(!bot){box.innerHTML=emptyState("No bot connected","Connect a separate bot token using the form on this page.","bot");return;}
      box.innerHTML=`<div class="bot-connected"><span class="bot-connected-mark">${icon("bot",24)}</span><div><strong>@${escapeHtml(bot.username)}</strong><small>Connected ${escapeHtml(dateLabel(bot.created_at))}</small></div>${statusPill(bot.status)}</div><button class="button button-secondary" id="syncBotCommands">Sync Telegram commands</button>`;
      $("syncBotCommands").addEventListener("click",async()=>{
        try{const result=await api("/api/creator/bot/sync-commands",{method:"POST"});toast(result.webhook_configured?"Bot commands and webhook checked.":"Commands checked; webhook needs public HTTPS configuration.");}
        catch(err){toast(err.message||"Could not sync bot commands.","error");}
      });
    } catch(err) { box.innerHTML=emptyState("Bot details unavailable",err.message||"Could not load the connection.","bot"); }
  }
  async function connectSeparateBot(event) {
    event.preventDefault();
    const form=event.currentTarget;
    const token=new FormData(form).get("bot_token");
    const button=form.querySelector('button[type="submit"]');
    button.disabled=true;
    try {
      const result=await api("/api/creator/bots/connect",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({bot_token:token})},20000);
      form.reset();
      toast(`@${result.username} connected.`, "success");
      await loadActiveBot();
    } catch(err) { toast(err.message||"Bot could not be connected.","error"); }
    finally { button.disabled=false; }
  }
  async function loadChannels() {
    const list=$("channelList");
    if(!hasIdentity()){list.innerHTML=emptyState("Open in Telegram","Your connected channel records are private to your Creator account.","radio");return;}
    try {
      const rows=await api("/api/creator/channels");
      if(!rows.length){list.innerHTML=emptyState("No channels connected","Connect a channel using the ZEVIX bot. Channels are listed here after the bot verifies its admin rights.","radio");return;}
      list.innerHTML=rows.map(c=>`<article class="channel-card"><div class="channel-logo">${icon("radio",22)}</div><div class="channel-info"><strong>${escapeHtml(c.title)}</strong><small>${escapeHtml(c.username?`@${c.username}`:c.chat_id)} · ${escapeHtml(c.chat_type)}</small></div>${statusPill(c.status)}</article>`).join("");
    } catch(err) { list.innerHTML=emptyState("Channels could not load",err.message||"Try again later.","radio"); }
  }
  function outcome(value) { return ({won:"Winner",not_won:"Not selected",disqualified:"Disqualified",pending:"Result pending"})[value]||"Participated"; }
  function renderActivity(data,append=false) {
    const rows=data.items||[];
    if(!append) $("activityList").innerHTML="";
    if(!append&&!rows.length){$("activityList").innerHTML=emptyState("No participation history","Your entries will appear here after the bot syncs your participation.","activity");}
    $("activityEntries").textContent=formatNumber(data.stats?.participated);
    $("activityWins").textContent=formatNumber(data.stats?.wins);
    $("activityNotWon").textContent=formatNumber(data.stats?.not_won);
    $("activityVotes").textContent=formatNumber(data.stats?.votes_received);
    state.activities=append?state.activities.concat(rows):rows;
    state.activityOffset=state.activities.length;
    state.activityHasMore=!!data.has_more;
    if(rows.length) {
      const wrap=document.createElement("div"); wrap.className="activity-items";
      wrap.innerHTML=rows.map(item=>{
        const moderationLabels={approved:"Approved",manual_review:"Manual review",pending:"Pending",rejected:"Rejected"};
        const moderationStatus=moderationLabels[item.name_moderation_status]||"Not recorded";
        return `<article class="activity-row">
          <div><strong>${escapeHtml(item.title||item.giveaway_id)}</strong>
            <small>Submitted name: ${escapeHtml(item.display_name||"Not recorded")}</small>
            <small>Entry reference: ${escapeHtml(item.participant_id||"Unavailable")} · ${escapeHtml(moderationStatus)}</small>
            <small>${escapeHtml(item.channel_username?`@${item.channel_username}`:"Channel not recorded")} · ${escapeHtml(dateLabel(item.joined_at))}</small>
          </div>
          <div class="activity-result">${escapeHtml(outcome(item.outcome))}</div>
          <div class="activity-votes"><strong>${formatNumber(item.votes_received)}</strong><small>votes received</small></div>
          <button class="button button-quiet" data-votes="${escapeHtml(item.giveaway_id)}">View voters</button>
        </article>`;
      }).join("");
      $("activityList").appendChild(wrap);
      wrap.querySelectorAll("[data-votes]").forEach(btn=>btn.addEventListener("click",()=>loadVoteDetails(btn.dataset.votes)));
    }
    $("loadMoreActivity").classList.toggle("hidden",!state.activityHasMore);
  }
  async function loadActivity(reset=false) {
    if(!hasIdentity())return;
    if(state.loadingActivity)return;
    state.loadingActivity=true;
    try {
      const offset=reset?0:state.activityOffset;
      const data=await api(`/api/creator/participations?limit=10&offset=${offset}`);
      renderActivity(data,!reset);
    } catch(err) { toast(err.message||"Could not load activity.","error"); }
    finally { state.loadingActivity=false; }
  }
  async function loadVoteDetails(giveawayId) {
    try {
      const data=await api(`/api/creator/participations/${encodeURIComponent(giveawayId)}/votes`);
      const voters=(data.voters||[]).map(v=>`<div class="voter-detail"><strong>${escapeHtml(v.voter_display_name||"Verified voter")}</strong><small>${escapeHtml(v.voter_username?`@${v.voter_username}`:"Telegram account")} · ${escapeHtml(dateLabel(v.created_at))}</small></div>`).join("");
      $("detailBody").innerHTML=`<div class="eyebrow">VOTING REPORT</div><h2>${escapeHtml(data.giveaway?.title||giveawayId)}</h2><div class="metric-grid metric-grid-compact"><article class="metric-card"><small>Votes received</small><strong>${formatNumber(data.votes_received)}</strong></article><article class="metric-card"><small>Named votes</small><strong>${formatNumber(data.named_votes)}</strong></article><article class="metric-card"><small>Anonymous votes</small><strong>${formatNumber(data.anonymous_votes)}</strong></article><article class="metric-card"><small>Hidden identities</small><strong>${formatNumber(data.hidden_voter_count)}</strong></article></div><h3>Visible voters</h3>${voters||'<p class="body-muted">No identifiable voters are available for display.</p>'}<p class="subtle-note">${escapeHtml(data.privacy_note||"Private voter information is shown only when the applicable privacy rules allow it.")}</p>`;
      $("detailModal").classList.remove("hidden");
    } catch(err) { toast(err.message||"Voter details could not load.","error"); }
  }
  const MODULE_LABELS = {
    channel_checks:"Channel membership verification",name_moderation:"Participant name moderation",
    vote_tracking:"Vote tracking and transparency",winner_reports:"Winner and vote reports",
    multi_channel:"Multi-channel campaign manager",scheduler:"Scheduled start and end times",
    entry_rules:"Custom entry rules",duplicate_protection:"Duplicate-entry protection",
    participant_export:"Participant exports",custom_cards:"Custom announcement cards",
    auto_reminders:"Closing and winner reminders",moderator_roles:"Moderator roles",
    review_queue:"Participant review queue"
  };
  async function loadFeatures() {
    const grid=$("featureGrid");
    if(!hasIdentity()){grid.innerHTML=emptyState("Profile required","Open inside Telegram to load your feature settings.","sliders");return;}
    try {
      const data=await api("/api/creator/modules");
      const mods=data.modules||{};
      grid.innerHTML=Object.entries(mods).map(([key,value])=>`<article class="feature-card"><div><strong>${escapeHtml(MODULE_LABELS[key]||key.replaceAll("_"," "))}</strong><small>${escapeHtml(key.replaceAll("_"," "))}</small></div><label class="toggle"><input type="checkbox" data-module="${escapeHtml(key)}" ${value?"checked":""}><span></span></label></article>`).join("");
      grid.querySelectorAll("[data-module]").forEach(input=>input.addEventListener("change",async()=>{
        const key=input.dataset.module;
        input.disabled=true;
        try { const updated=await api("/api/creator/modules",{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify({modules:{[key]:input.checked}})}); input.checked=!!updated.modules?.[key];toast("Feature setting saved.");}
        catch(err){input.checked=!input.checked;toast(err.message||"Feature setting could not be saved.","error");}
        finally{input.disabled=false;}
      }));
    } catch(err) { grid.innerHTML=emptyState("Feature settings unavailable",err.message||"Could not load feature settings.","sliders"); }
  }
  function renderPremium() {
    if(!state.user)return;
    const active=!!state.user.is_premium;
    setText("premiumStatus",active?"Premium access is active":"Premium access is not active");
    setText("premiumPlanTitle",active?"ZEVIX Premium":"Standard account");
    setText("premiumPlanText",active?"Your account has an active Premium entitlement.":"Premium activation is managed by the ZEVIX Master Owner. Payment processing is disabled.");
  }
  async function loadSupport() {
    const list=$("supportList");
    if(!hasIdentity()){list.innerHTML=emptyState("Open in Telegram","Support requests are linked to your Creator profile.","life");return;}
    try {
      const rows=await api("/api/creator/support");
      list.innerHTML=rows.length?rows.map(t=>`<article class="support-row"><div><strong>${escapeHtml(t.subject)}</strong><small>${escapeHtml(t.ticket_id)} · ${escapeHtml(dateLabel(t.created_at))}</small>${t.admin_note?`<p>${escapeHtml(t.admin_note)}</p>`:""}</div>${statusPill(t.status)}</article>`).join(""):emptyState("No support requests","Requests you send will appear here.","life");
    } catch(err) { list.innerHTML=emptyState("Support history unavailable",err.message||"Try again later.","life"); }
  }
  async function submitSupport(event) {
    event.preventDefault();
    const form=event.currentTarget; const data=Object.fromEntries(new FormData(form).entries());
    const btn=form.querySelector('button[type="submit"]');btn.disabled=true;
    try {
      const result=await api("/api/creator/support",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});
      toast(`Support request ${result.ticket_id} sent.`,"success");form.reset();loadSupport();
    } catch(err) {toast(err.message||"Support request could not be sent.","error");}
    finally {btn.disabled=false;}
  }
  async function redeemPromo(event) {
    event.preventDefault();
    const form=event.currentTarget; const code=new FormData(form).get("code");
    $("promoMessage").textContent="Validating code…";
    try {
      const result=await api("/api/creator/promo/redeem",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({code})});
      $("promoMessage").textContent=`Code redeemed. Premium valid until ${dateLabel(result.premium_until)}.`;
      toast("Promo code redeemed.","success");
      await loadIdentity();
    } catch(err) {$("promoMessage").textContent=err.message||"Promo code could not be redeemed.";}
  }

  async function loadOwnerChats() {
    if(!state.owner)return;
    const list=$("ownerChatsList");
    try {
      const rows=await api("/api/master/chats?limit=400");
      list.innerHTML=rows.length?rows.map(chat=>{
        const permissionNames={
          can_manage_chat:"Manage chat",can_change_info:"Change info",can_post_messages:"Post messages",
          can_edit_messages:"Edit messages",can_delete_messages:"Delete messages",can_invite_users:"Invite users",
          can_restrict_members:"Restrict members",can_pin_messages:"Pin messages",can_manage_topics:"Manage topics",
          can_promote_members:"Promote admins",can_manage_video_chats:"Manage video chats",
          can_send_messages:"Send messages",can_send_photos:"Send photos",can_send_videos:"Send videos",
          can_send_documents:"Send documents"
        };
        const permissions=Object.entries(chat.permissions||{}).filter(([,enabled])=>enabled).map(([key])=>permissionNames[key]||key.replaceAll("_"," "));
        const status=chat.bot_is_present?(chat.bot_is_admin?"Bot admin":"Bot member"):"Bot removed";
        return `<article class="support-row">
          <div><strong>${escapeHtml(chat.title||"Untitled chat")}</strong>
            <small>${escapeHtml(chat.chat_type)} · Chat ID <code>${escapeHtml(chat.chat_id)}</code> · ${escapeHtml(chat.username?`@${chat.username}`:"No public username")}</small>
            <small>Bot status: ${escapeHtml(chat.bot_status)} · Members: ${formatNumber(chat.member_count)}</small>
            <small>Rights: ${escapeHtml(permissions.length?permissions.join(" · "):"No admin permissions recorded")}</small>
            <small>Last observed: ${escapeHtml(dateLabel(chat.last_observed_at))} · Event actor ID: ${escapeHtml(chat.last_actor_telegram_user_id||"Unavailable")}</small>
          </div>${statusPill(chat.bot_is_present?(chat.bot_is_admin?"administrator":"member"):"removed")}
        </article>`;
      }).join(""):emptyState("No chats observed yet","Add the Bot to a group or channel. Telegram membership updates will populate this list after the Bot is started.","users");
    } catch(err) {
      list.innerHTML=emptyState("Observed chat inventory unavailable",err.message||"Try again later.","users");
    }
  }
  async function loadOwnerChannels() {
    if(!state.owner)return;
    const list=$("ownerChannelsList");
    try {
      const rows=await api("/api/master/channels?limit=200");
      list.innerHTML=rows.length?rows.map(c=>`<article class="support-row">
        <div><strong>${escapeHtml(c.title||"Untitled channel")}</strong>
          <small>${escapeHtml(c.username?`@${c.username}`:c.chat_id)} · ${escapeHtml(c.chat_type||"channel")} · Chat ID ${escapeHtml(c.chat_id)}</small>
          <small>Creator: ${escapeHtml(c.creator_name||"Creator")} · Telegram ID ${escapeHtml(c.creator_telegram_user_id)}</small>
          <small>Updated ${escapeHtml(dateLabel(c.updated_at))}</small>
        </div>${statusPill(c.status)}
      </article>`).join(""):emptyState("No synced channels","Channels appear after the Bot verifies and syncs them to Creator.","radio");
    } catch(err) {
      list.innerHTML=emptyState("Channel inventory unavailable",err.message||"Try again later.","radio");
    }
  }
  async function grantPremium(event) {
    event.preventDefault();
    if(!state.owner)return;
    const form=event.currentTarget;
    const payload=Object.fromEntries(new FormData(form).entries());
    payload.days=Number(payload.days);
    const message=$("grantPremiumMessage");
    const button=form.querySelector('button[type="submit"]');
    button.disabled=true;
    message.textContent="Applying Premium entitlement…";
    try {
      const result=await api("/api/master/premium/grant",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
      message.textContent=`Premium enabled until ${dateLabel(result.premium_until)} for Creator ${result.creator_id}.`;
      toast("Premium access granted.","success");
      await loadOwnerOverview();
    } catch(err) {
      message.textContent=err.message||"Premium grant failed.";
    } finally {
      button.disabled=false;
    }
  }
  async function loadOwnerOverview() {
    if(!state.owner)return;
    try {
      const d=await api("/api/master/overview");
      setText("ownerCreators",formatNumber(d.creators));setText("ownerBots",formatNumber(d.active_bots));setText("ownerCampaigns",formatNumber(d.public_live_giveaways));setText("ownerPremium",formatNumber(d.premium_accounts));
      setText("ownerChannels",formatNumber(d.connected_channels));setText("ownerTrackedChats",formatNumber(d.tracked_chats));setText("ownerActiveChats",formatNumber(d.active_tracked_chats));setText("ownerAdminChats",formatNumber(d.admin_tracked_chats));setText("ownerSupportOpen",formatNumber(d.open_support_tickets));setText("ownerPendingReviews",formatNumber(d.pending_name_reviews));
    } catch(err) { toast(err.message||"Owner overview unavailable.","error");}
  }
  async function loadOwnerSupport() {
    if(!state.owner)return;
    try {
      const rows=await api("/api/master/support?status_filter=all");
      $("ownerSupportList").innerHTML=rows.length?rows.map(t=>`<article class="support-row"><div><strong>${escapeHtml(t.subject)}</strong><small>${escapeHtml(t.ticket_id)} · Account ${escapeHtml(t.creator_telegram_user_id)}</small><p>${escapeHtml(t.message)}</p>${t.admin_note?`<small>Note: ${escapeHtml(t.admin_note)}</small>`:""}</div><div class="owner-ticket-actions">${statusPill(t.status)}<select data-ticket-status="${escapeHtml(t.ticket_id)}"><option value="open">Open</option><option value="in_progress">In progress</option><option value="resolved">Resolved</option></select><button class="button button-quiet" data-ticket-save="${escapeHtml(t.ticket_id)}">Save</button></div></article>`).join(""):emptyState("No support tickets","New requests will appear here.","life");
      $("ownerSupportList").querySelectorAll("[data-ticket-save]").forEach(btn=>btn.addEventListener("click",async()=>{
        const id=btn.dataset.ticketSave;const select=$("ownerSupportList").querySelector(`[data-ticket-status="${CSS.escape(id)}"]`);
        try{await api(`/api/master/support/${encodeURIComponent(id)}`,{method:"PATCH",headers:{"Content-Type":"application/json"},body:JSON.stringify({status:select.value,admin_note:""})});toast("Support ticket updated.","success");loadOwnerSupport();}
        catch(err){toast(err.message||"Could not update support ticket.","error");}
      }));
    } catch(err) { $("ownerSupportList").innerHTML=emptyState("Support queue unavailable",err.message||"Try again later.","life"); }
  }
  async function loadAudit() {
    if(!state.owner)return;
    try {
      const rows=await api("/api/master/audit?limit=80");
      $("auditList").innerHTML=rows.length?rows.map(row=>`<article class="audit-row"><strong>${escapeHtml(row.action)}</strong><small>${escapeHtml(row.target||"")} · ${escapeHtml(dateLabel(row.created_at))}</small></article>`).join(""):emptyState("No audit events","Owner actions will be recorded here.","shield");
    } catch(err) {$("auditList").innerHTML=emptyState("Audit unavailable",err.message||"Try again later.","shield");}
  }
  async function createPromo(event) {
    event.preventDefault();const form=event.currentTarget;const data=Object.fromEntries(new FormData(form).entries());
    data.premium_days=Number(data.premium_days);data.max_redemptions=Number(data.max_redemptions);
    try{const result=await api("/api/master/promo-codes",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});toast(`Promo code ${result.code} created.`,"success");form.reset();}
    catch(err){toast(err.message||"Promo code could not be created.","error");}
  }
  function closeButtons() {
    document.querySelectorAll("[data-close]").forEach(btn=>btn.addEventListener("click",()=>$(btn.dataset.close).classList.add("hidden")));
    document.querySelectorAll(".modal-backdrop").forEach(modal=>modal.addEventListener("click",e=>{if(e.target===modal)modal.classList.add("hidden")}));
  }
  function bindForms() {
    $("supportForm").addEventListener("submit",submitSupport);
    $("grantPremiumForm").addEventListener("submit",grantPremium);
    $("refreshOwnerChannels").addEventListener("click",loadOwnerChannels);
    $("refreshOwnerChats").addEventListener("click",loadOwnerChats);
    $("connectBotForm").addEventListener("submit",connectSeparateBot);
    $("refreshBot").addEventListener("click",loadActiveBot);
    $("promoForm").addEventListener("submit",redeemPromo);
    $("createPromoForm").addEventListener("submit",createPromo);
    $("refreshDiscover").addEventListener("click",loadDiscover);
    $("discoverSearch").addEventListener("input",()=>{clearTimeout(window.__discoverTimer);window.__discoverTimer=setTimeout(loadDiscover,280)});
    $("refreshActivity").addEventListener("click",()=>loadActivity(true));
    $("loadMoreActivity").addEventListener("click",()=>loadActivity(false));
    $("refreshSupport").addEventListener("click",loadSupport);
    $("refreshOwnerSupport").addEventListener("click",loadOwnerSupport);
    $("refreshAudit").addEventListener("click",loadAudit);
  }
  const LANGUAGE_SKIP = ".brand,.brand-mark,.nav-icon,.metric-grid,.campaign-list,.discover-grid,.table-wrap,.support-row,.audit-row,.profile-summary,.info-lines,.side-profile,.profile-trigger,.toast-region,.modal-backdrop,.empty-state,.skeleton-row,[data-dynamic]";
  function collectStaticTextNodes() {
    if (state.sourceTexts) return state.sourceTexts;
    const root = $("sidebar").parentElement;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        const value = node.nodeValue || "";
        const parent = node.parentElement;
        if (!parent || value.trim().length < 2) return NodeFilter.FILTER_REJECT;
        if (parent.closest(LANGUAGE_SKIP)) return NodeFilter.FILTER_REJECT;
        if (parent.closest("script,style,option,select,input,textarea,code,pre")) return NodeFilter.FILTER_REJECT;
        if (parent.id || parent.dataset?.noTranslate === "true") return NodeFilter.FILTER_REJECT;
        if (/^[\d\s.,:;#@/+\-]+$/.test(value)) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      }
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push({node:walker.currentNode, source:walker.currentNode.nodeValue});
    state.sourceTexts = nodes;
    return nodes;
  }
  async function fetchSupportedLanguages() {
    const result = await api("/api/translate/languages",{public:true},12000);
    const languages = Array.isArray(result.languages) ? result.languages : [];
    state.supportedLanguages = languages.filter(item=>item&&item.code&&item.name);
    const select = $("languageSelect");
    select.replaceChildren(...state.supportedLanguages.map(item=>{
      const option=document.createElement("option");
      option.value=item.code;option.textContent=item.name;
      return option;
    }));
    const hasTranslations = !!result.available && state.supportedLanguages.some(item=>item.code!=="en");
    select.disabled = !hasTranslations;
    if (!state.supportedLanguages.some(item=>item.code===state.language)) state.language="en";
    select.value=state.language;
    return result;
  }
  async function translateStaticInterface(language) {
    const entries=collectStaticTextNodes();
    if (language==="en") {
      entries.forEach(item=>{if(item.node.isConnected)item.node.nodeValue=item.source;});
      return;
    }
    const translated=[];
    for(let offset=0;offset<entries.length;offset+=25){
      const batch=entries.slice(offset,offset+25);
      const result=await api("/api/translate",{
        method:"POST",
        headers:{"Content-Type":"application/json"},
        body:JSON.stringify({target_language:language,texts:batch.map(item=>item.source.trim())})
      },55000);
      translated.push(...(result.translations||[]));
    }
    entries.forEach((item,index)=>{
      if(!item.node.isConnected||typeof translated[index]!=="string")return;
      const leading=item.source.match(/^\s*/)?.[0]||"";
      const trailing=item.source.match(/\s*$/)?.[0]||"";
      item.node.nodeValue=leading+translated[index]+trailing;
    });
  }
  async function changeLanguage(language) {
    const valid=state.supportedLanguages.some(item=>item.code===language);
    if(!valid)return;
    const select=$("languageSelect");
    select.disabled=true;
    try {
      await translateStaticInterface(language);
      state.language=language;
      try{localStorage.setItem("zevix_creator_language",language);}catch(_){}
      document.documentElement.lang=language;
      if(language!=="en")toast("Interface language updated.","success");
    } catch(err) {
      select.value=state.language;
      toast(err.message||"Translation could not be applied. English remains available.","error");
    } finally {select.disabled=state.supportedLanguages.filter(item=>item.code!=="en").length===0;}
  }
  async function retryLanguageService() {
    const button=$("retryLanguagesButton");
    button.disabled=true;
    try {
      const result=await fetchSupportedLanguages();
      if(result.available){
        toast("Language service connected.","success");
        const saved=(()=>{try{return localStorage.getItem("zevix_creator_language");}catch(_){return null;}})();
        if(saved&&saved!=="en"&&state.supportedLanguages.some(item=>item.code===saved)){
          state.language=saved;$("languageSelect").value=saved;await translateStaticInterface(saved);
        }
      } else {
        state.language="en";$("languageSelect").value="en";
        toast("Only English is available. Configure the translation service to enable other languages.","info");
      }
    } catch(err) {
      toast("Language service unavailable. You can retry later.","error");
    } finally {button.disabled=false;}
  }
  function applyIcons() {
    document.querySelectorAll("[data-icon]").forEach(el=>{el.innerHTML=icon(el.dataset.icon,el.classList.contains("nav-icon")?18:20)});
  }

  document.addEventListener("DOMContentLoaded",async()=>{
    applyIcons();setupNavigation();bindForms();closeButtons();
    $("retryLanguagesButton").addEventListener("click",retryLanguageService);
    $("languageSelect").addEventListener("change",event=>changeLanguage(event.target.value));
    state.tg=window.Telegram?.WebApp||null;
    state.initData=typeof state.tg?.initData==="string"?state.tg.initData:"";
    if(state.tg){
      try{
        state.tg.ready();state.tg.expand();
        state.tg.setHeaderColor?.("#11101a");state.tg.setBackgroundColor?.("#11101a");
        state.tg.BackButton?.onClick(goBack);
      }catch(_){}
    }
    const allowedPages=new Set(["overview","discover","campaigns","bot","channels","activity","features","premium","support","promo","owner","profile"]);
    const requestedPage=new URLSearchParams(window.location.search).get("page");
    const initialPage=allowedPages.has(requestedPage)?requestedPage:"overview";
    await loadConfig();
    // Optional language discovery must never delay the primary interface.
    fetchSupportedLanguages().catch(()=>{$("languageSelect").disabled=true;});
    const ok=await loadIdentity();
    if(ok){
      showPage(initialPage,{remember:false});
    } else {
      ["metricGiveaways","metricParticipants","metricChannels","metricPlan","activityEntries","activityWins","activityNotWon","activityVotes"].forEach(id=>setText(id,"—"));
      $("overviewCampaigns").innerHTML=emptyState("Creator profile not detected","Open ZEVIX Creator from the Telegram bot menu to load your account.","layers");
    }
  });
})();
/* Radio Lab page behavior: incident cards, tabs, follow-a-channel, All-channels history. No external libraries.
   One global Audio object plays every call, so redrawing the page never interrupts sound. */
(function(){
var $ = function(id){ return document.getElementById(id); };
var body = document.body;
var TODAY = body.getAttribute("data-today") || "";
var MINDAY = body.getAttribute("data-minday") || "";
var TABS = ["fire","police","other","notable","all"];

function el(tag, cls, text){
  var n = document.createElement(tag);
  if(cls) n.className = cls;
  if(text != null && text !== "") n.textContent = text;
  return n;
}
function lsGet(k, d){ try{ var v = localStorage.getItem(k); return v === null ? d : v; }catch(e){ return d; } }
function lsSet(k, v){ try{ localStorage.setItem(k, v); }catch(e){} }
function hideOn(){ var n = $("hidefiller"); return n ? !!n.checked : true; }
function qval(){ var n = $("q"); return n ? n.value.trim() : ""; }
function fetchJSON(u){
  return fetch(u, {cache: "no-store"}).then(function(r){
    if(!r.ok) throw new Error("http " + r.status);
    return r.json();
  });
}
// parts = [[text, 0|1], ...]; matched spans (1) are bold. Always textContent, never innerHTML.
function fillText(node, parts, text){
  node.textContent = "";
  if(parts && parts.length){
    parts.forEach(function(p){
      if(p[1]){ var b = el("b", "hl"); b.textContent = p[0]; node.appendChild(b); }
      else node.appendChild(document.createTextNode(p[0]));
    });
  } else node.textContent = text || "";
}

/* ---------- global player ---------- */
var gp = new Audio(); gp.preload = "none"; gp.setAttribute("playsinline", "");
var pq = [], pi = -1, curUrl = "";
function stopLive(){ var lb = $("livebtn"); if(lb && lb.className === "on") lb.click(); }
var livebtn = $("livebtn");
if(livebtn) livebtn.addEventListener("click", function(){ if(livebtn.className === "on"){ gp.pause(); markPlaying(); } });
function markPlaying(){
  document.querySelectorAll(".crow").forEach(function(r){
    var on = (r.getAttribute("data-url") === curUrl);
    r.classList.toggle("playing", on && !gp.paused);
    var b = r.querySelector(".pbtn");
    if(b){
      var pl = on && !gp.paused;
      b.textContent = pl ? "\u275A\u275A" : "\u25B6";
      b.setAttribute("aria-label", pl ? "Pause" : "Play");
    }
  });
}
function startAt(i){
  if(i < 0 || i >= pq.length){ pi = -1; curUrl = ""; gp.pause(); markPlaying(); return; }
  pi = i; curUrl = pq[i]; stopLive();
  gp.src = curUrl;
  var p = gp.play(); if(p && p.catch) p.catch(function(){ markPlaying(); });
  markPlaying();
}
gp.addEventListener("ended", function(){ startAt(pi + 1); });
gp.addEventListener("error", function(){ if(curUrl) setTimeout(function(){ startAt(pi + 1); }, 300); });
gp.addEventListener("play", markPlaying);
gp.addEventListener("pause", markPlaying);
// Play from call number idx in this container to the end of it (so a conversation plays through).
function playFrom(container, idx){
  var rows = container.querySelectorAll(".crow[data-url]");
  pq = []; rows.forEach(function(r){ pq.push(r.getAttribute("data-url")); });
  startAt(idx);
}
function toggleRow(container, row){
  var u = row.getAttribute("data-url");
  if(u === curUrl && gp.src){
    if(gp.paused){ stopLive(); var p = gp.play(); if(p && p.catch) p.catch(function(){}); } else gp.pause();
    return;
  }
  var rows = container.querySelectorAll(".crow[data-url]");
  for(var i = 0; i < rows.length; i++){ if(rows[i] === row){ playFrom(container, i); return; } }
}

/* ---------- call rows ---------- */
function callSig(c){ return (c.text || "") + "|" + (c.pending ? 1 : 0) + "|" + (c.status || ""); }
function crowNode(c, container){
  var r = el("div", "crow");
  r.setAttribute("data-url", c.url || "");
  var b = el("button", "pbtn", "\u25B6");
  b.type = "button"; b.setAttribute("aria-label", "Play");
  b.addEventListener("click", function(ev){ ev.stopPropagation(); toggleRow(r.parentNode, r); });
  var m = el("div", "cmeta", c.time + " \u00b7 " + (c.len != null ? c.len + "s" : ""));
  var t = el("div", "ctext");
  if(c.text) fillText(t, c.parts, c.text);
  else {
    t.className = "ctext none";
    if(c.pending) t.textContent = "transcribing\u2026";
    else t.textContent = "no transcript";
    if(!c.pending && c.status) t.title = "worker status: " + c.status;
  }
  r.appendChild(b); r.appendChild(m); r.appendChild(t);
  return r;
}
// Keyed, in-place sync (oldest first). Existing rows are kept unless their transcript changed, so playing rows and scroll hold.
function syncCalls(container, calls){
  var map = container._map || (container._map = {});
  var seen = {};
  calls.forEach(function(c, i){
    seen[c.url] = 1;
    var n = map[c.url], sig = callSig(c);
    if(!n){ n = crowNode(c); n._sig = sig; map[c.url] = n; }
    else if(n._sig !== sig){
      var n2 = crowNode(c); n2._sig = sig;
      if(n.parentNode === container) container.replaceChild(n2, n);
      map[c.url] = n2; n = n2;
    }
    var ref = container.children[i];
    if(ref !== n) container.insertBefore(n, ref || null);
  });
  Object.keys(map).forEach(function(u){
    if(!seen[u]){ var n = map[u]; if(n.parentNode === container) container.removeChild(n); delete map[u]; }
  });
  markPlaying();
}

/* ---------- tabs and incidents ---------- */
var tab = lsGet("rl_tab", "fire");
if(TABS.indexOf(tab) < 0) tab = "fire";
var openInc = {};     // incident id -> true while expanded (survives refreshes)
var incTimer = null, loadSeq = 0, incNodes = {};
var lastIncJson = "";

function setCounts(c){
  ["fire","police","other","notable"].forEach(function(k){ var n = $("n-" + k); if(n) n.textContent = (c && c[k] != null) ? c[k] : ""; });
}
function selectTab(t, noLoad){
  tab = t; lsSet("rl_tab", t);
  document.querySelectorAll(".tab").forEach(function(b){ b.setAttribute("aria-selected", b.getAttribute("data-tab") === t ? "true" : "false"); });
  var all = (t === "all");
  $("incview").hidden = all;
  $("groups").hidden = !all;
  document.querySelectorAll(".allonly").forEach(function(n){ n.hidden = !all; });
  if(!noLoad){ if(all){ applyFilters(); loadCountsOnly(); } else loadIncidents(); }
}
function loadCountsOnly(){
  fetchJSON("/api/incidents?tab=counts&hide=" + (hideOn() ? 1 : 0) + (qval() ? "&q=" + encodeURIComponent(qval()) : ""))
    .then(function(d){ setCounts(d.counts); }).catch(function(){});
}
function qs(){
  var s = "tab=" + encodeURIComponent(tab) + "&hide=" + (hideOn() ? 1 : 0);
  if(qval()) s += "&q=" + encodeURIComponent(qval());
  return s;
}
function loadIncidents(){
  if(tab === "all") return;
  var seq = ++loadSeq;
  fetchJSON("/api/incidents?" + qs()).then(function(d){
    if(seq !== loadSeq || tab === "all") return;
    setCounts(d.counts);
    renderIncidents(d);
  }).catch(function(){
    var n = $("inote"); if(n && !$("ilist").children.length) n.textContent = "Could not load calls. Will retry.";
  });
}
function sumNode(inc){
  var s = el("div", "isum");
  if(inc.summary){ fillText(s, inc.summary_parts, inc.summary); }
  else { s.className = "isum none"; s.textContent = inc.pending ? "transcribing\u2026" : "no transcript"; }
  return s;
}
function badge(text, cls){ return el("span", "badge" + (cls ? " " + cls : ""), text); }
function groupWord(inc){ return inc.tab === "fire" ? "Fire/EMS" : inc.tab === "police" ? "Police" : "Other"; }

function buildIncident(inc){
  var n = el("div", "inc");
  n.setAttribute("data-id", inc.id);
  var head = el("div", "inchead"); head.setAttribute("data-role", "head");
  var ch = el("button", "chname", inc.name); ch.type = "button";
  ch.setAttribute("data-tg", inc.tg); ch.setAttribute("data-name", inc.name);
  ch.title = "Follow this channel";
  head.appendChild(ch);
  head.appendChild(el("span", "when", inc.label));
  head.appendChild(el("span", "badges"));
  head.appendChild(el("span", "spacer"));
  var pa = el("button", "btn", "\u25B6 Play all"); pa.type = "button"; pa.setAttribute("data-role", "playall");
  head.appendChild(pa);
  n.appendChild(head);
  var sb = el("button", "incsum"); sb.type = "button"; sb.setAttribute("data-role", "sum");
  n.appendChild(sb);
  var bd = el("div", "incbody"); bd.setAttribute("data-role", "body"); bd.hidden = true;
  var more = el("div", "note"); more.hidden = true; more.setAttribute("data-role", "more");
  var calls = el("div", "calls"); calls.setAttribute("data-role", "calls");
  var ft = el("div", "foot-tag", "Rough automatic transcripts \u2014 may contain mistakes.");
  bd.appendChild(more); bd.appendChild(calls); bd.appendChild(ft);
  n.appendChild(bd);
  // events (delegated per node, so updates never need to rebind)
  ch.addEventListener("click", function(ev){ ev.stopPropagation(); openFollow(inc.tg, ch.getAttribute("data-name")); });
  sb.addEventListener("click", function(){ toggleInc(n); });
  pa.addEventListener("click", function(ev){
    ev.stopPropagation();
    setOpen(n, true);
    var cs = n.querySelector('[data-role="calls"]');
    if(cs.querySelector(".crow")) playFrom(cs, 0);
  });
  return n;
}
function q$(n, role){ return n.querySelector('[data-role="' + role + '"]'); }
function setOpen(n, open){
  var id = n.getAttribute("data-id");
  if(open) openInc[id] = true; else delete openInc[id];
  q$(n, "body").hidden = !open;
  var car = q$(n, "sum").querySelector(".car"); if(car) car.textContent = open ? "\u25B4" : "\u25BE";
  q$(n, "sum").setAttribute("aria-expanded", open ? "true" : "false");
}
function toggleInc(n){ setOpen(n, !openInc[n.getAttribute("data-id")]); }
function updateIncident(n, inc){
  n.className = "inc" + (inc.notable ? " notable" : "");
  var head = q$(n, "head");
  head.querySelector(".when").textContent = inc.label;
  var bs = head.querySelector(".badges"); bs.textContent = "";
  bs.appendChild(badge(groupWord(inc)));
  bs.appendChild(badge(inc.count + (inc.count === 1 ? " call" : " calls")));
  if(inc.notable) bs.appendChild(badge("Notable: " + inc.hits.slice(0, 3).join(", "), "nb"));
  if(inc.pending) bs.appendChild(badge(inc.pending + " transcribing", "pn"));
  var sb = q$(n, "sum"); sb.textContent = "";
  sb.appendChild(sumNode(inc));
  sb.appendChild(el("span", "car", "\u25BE"));
  var more = q$(n, "more");
  if(inc.more){ more.hidden = false; more.textContent = inc.more + " earlier call" + (inc.more === 1 ? "" : "s") + " in this incident not shown \u2014 use the channel name to follow the full log."; }
  else more.hidden = true;
  var cs = q$(n, "calls");
  syncCalls(cs, inc.calls || []);
  setOpen(n, !!openInc[inc.id]);
}
function renderIncidents(d){
  var list = $("ilist"), note = $("inote");
  var wasPlaying = !gp.paused;
  var parts = [];
  if(d.q) parts.push("Search \u201c" + d.q + "\u201d, last " + d.days + " days");
  else parts.push(tab === "notable" ? "Notable incidents today" : "Today");
  parts.push(d.total + " incident" + (d.total === 1 ? "" : "s"));
  if(d.total > d.shown) parts.push("showing newest " + d.shown);
  if(d.hidden_calls) parts.push(d.hidden_calls + " silent/filler calls hidden");
  note.textContent = parts.join(" \u00b7 ");
  var seen = {};
  d.incidents.forEach(function(inc, i){
    seen[inc.id] = 1;
    var n = incNodes[inc.id], sig = JSON.stringify(inc);
    if(!n){ n = buildIncident(inc); incNodes[inc.id] = n; n._sig = ""; }
    if(n._sig !== sig){ updateIncident(n, inc); n._sig = sig; }
    var ref = list.children[i];
    if(ref !== n) list.insertBefore(n, ref || null);
  });
  Object.keys(incNodes).forEach(function(id){
    if(!seen[id]){ var n = incNodes[id]; if(n.parentNode === list) list.removeChild(n); delete incNodes[id]; }
  });
  if(!d.incidents.length){
    if(!list.querySelector(".empty")){ /* placeholder lives in the note */ }
    note.textContent += d.q ? " \u2014 nothing matches." : (tab === "notable" ? " \u2014 nothing notable yet." : " \u2014 no calls yet.");
  }
  markPlaying();
}
function resetIncidents(){ $("ilist").textContent = ""; incNodes = {}; }

/* ---------- follow one channel ---------- */
var F = null;   // {tg, name, day, calls:{url:call}, timer, total}
function followClasses(on){
  $("follow").hidden = !on;
  $("tabs").hidden = on;
  $("toolbar").hidden = on;
  if(on){ $("incview").hidden = true; $("groups").hidden = true; }
  else selectTab(tab, true);
}
function openFollow(tg, name, noPush){
  if(F) closeFollow(true);
  F = {tg: tg, name: name, day: TODAY, calls: {}, timer: null, first: true, older: false};
  $("ftitle").textContent = "Following " + name;
  $("fnote").textContent = "Loading\u2026";
  var lg = $("flog"); lg.textContent = ""; lg._map = {};
  followClasses(true);
  window.scrollTo(0, 0);
  if(!noPush){ try{ history.pushState({follow: tg}, ""); }catch(e){} }
  loadFollow();
  F.timer = setInterval(function(){ if(!document.hidden) loadFollow(); }, 15000);
}
function closeFollow(quiet){
  if(F && F.timer) clearInterval(F.timer);
  F = null;
  if(!quiet){ followClasses(false); if(tab === "all"){ applyFilters(); } else loadIncidents(); }
}
function nearBottom(){ return (window.innerHeight + window.scrollY) >= (document.documentElement.scrollHeight - 100); }
function renderFollow(first){
  var arr = Object.keys(F.calls).map(function(u){ return F.calls[u]; }).sort(function(a, b){ return a.t - b.t; });
  var lg = $("flog");
  var stick = first || nearBottom();
  var h0 = document.documentElement.scrollHeight, y0 = window.scrollY;
  syncCalls(lg, arr);
  if(stick) window.scrollTo(0, document.documentElement.scrollHeight);
  else if(F.prepended){ window.scrollTo(0, y0 + (document.documentElement.scrollHeight - h0)); }
  F.prepended = false;
  var eb = $("fearlier");
  eb.hidden = !(F.day > MINDAY);
}
function loadFollow(){
  var f = F; if(!f) return;
  fetchJSON("/api/channel_calls?tg=" + f.tg + "&day=" + TODAY + "&hide=" + (hideOn() ? 1 : 0)).then(function(d){
    if(F !== f) return;
    // newest-first from server; today's list replaces today's entries (so pending rows update)
    Object.keys(f.calls).forEach(function(u){ if(f.calls[u].day === TODAY && !d.calls.some(function(c){ return c.url === u; })) delete f.calls[u]; });
    d.calls.forEach(function(c){ f.calls[c.url] = c; });
    var note = d.calls.length + " call" + (d.calls.length === 1 ? "" : "s") + " today";
    if(d.hidden) note += " \u00b7 " + d.hidden + " silent/filler hidden";
    if(d.shown < d.total && !d.hidden) note += " (newest " + d.shown + " of " + d.total + ")";
    note += " \u00b7 updates every 15 s";
    $("fnote").textContent = note;
    var first = f.first; f.first = false;
    if(!d.calls.length && first){ $("fnote").textContent = "No calls on this channel yet today" + (hideOn() ? " (silent/filler hidden)" : "") + ". Use \u201cLoad earlier calls\u201d for previous days."; }
    renderFollow(first);
  }).catch(function(){ if(F === f) $("fnote").textContent = "Connection problem, retrying\u2026"; });
}
function loadEarlier(){
  var f = F; if(!f) return;
  var p = f.day.split("-"), dt = new Date(Date.UTC(+p[0], +p[1] - 1, +p[2]));
  dt.setUTCDate(dt.getUTCDate() - 1);
  var nd = dt.toISOString().slice(0, 10);
  if(nd < MINDAY) return;
  fetchJSON("/api/channel_calls?tg=" + f.tg + "&day=" + nd + "&hide=" + (hideOn() ? 1 : 0)).then(function(d){
    if(F !== f) return;
    f.day = nd; f.prepended = true;
    d.calls.forEach(function(c){ f.calls[c.url] = c; });
    renderFollow(false);
  }).catch(function(){});
}
$("fback").addEventListener("click", function(){
  if(history.state && history.state.follow){ history.back(); } else closeFollow();
});
window.addEventListener("popstate", function(){ if(F) closeFollow(); });
$("fearlier").addEventListener("click", loadEarlier);

// channel-name clicks anywhere (incident cards bind their own; this is for the All channels table)
document.addEventListener("click", function(ev){
  var a = ev.target.closest && ev.target.closest("a.chname");
  if(!a) return;
  ev.preventDefault(); ev.stopPropagation();
  openFollow(parseInt(a.getAttribute("data-tg"), 10), a.getAttribute("data-name") || ("TG " + a.getAttribute("data-tg")));
}, true);

/* ---------- All channels view: filters + per-channel history ---------- */
function applyFilters(){
  var q = qval().toLowerCase();
  var heard = $("heard") && $("heard").value || "all";
  var sort = $("sort") && $("sort").value || "recent";
  document.querySelectorAll("#groups tr[data-tg]").forEach(function(tr){
    var ok = true;
    if(heard === "heard" && tr.getAttribute("data-heard") !== "1") ok = false;
    if(heard === "not" && tr.getAttribute("data-heard") === "1") ok = false;
    if(q){
      var blob = (tr.getAttribute("data-name") || "") + " " + (tr.getAttribute("data-tg") || "") + " " + (tr.getAttribute("data-desc") || "");
      if(blob.indexOf(q) < 0 && (tr.getAttribute("data-hits") || "").indexOf(q) < 0) ok = false;
    }
    tr.style.display = ok ? "" : "none";
    var hist = tr.nextElementSibling;
    if(hist && hist.classList.contains("hist")) hist.style.display = ok ? "" : "none";
  });
  document.querySelectorAll("#groups details").forEach(function(box){
    var vis = 0;
    box.querySelectorAll("tr[data-tg]").forEach(function(r){ if(r.style.display !== "none") vis++; });
    box.style.display = vis ? "" : "none";
    var tb = box.querySelector("tbody"); if(!tb) return;
    var items = Array.prototype.slice.call(tb.querySelectorAll("tr[data-tg]"));
    items.sort(function(a, b){
      if(sort === "busy") return (parseInt(b.getAttribute("data-today"), 10) || 0) - (parseInt(a.getAttribute("data-today"), 10) || 0);
      return (parseInt(b.getAttribute("data-last"), 10) || 0) - (parseInt(a.getAttribute("data-last"), 10) || 0);
    });
    items.forEach(function(tr){
      var hist = tr.nextElementSibling;
      tb.appendChild(tr);
      if(hist && hist.classList.contains("hist")) tb.appendChild(hist);
    });
  });
}
function searchRowsByText(){
  var q = qval();
  if(!q){ document.querySelectorAll("#groups tr[data-hits]").forEach(function(tr){ tr.removeAttribute("data-hits"); }); applyFilters(); return; }
  fetchJSON("/api/recent?days=3&hide=0&q=" + encodeURIComponent(q)).then(function(d){
    var hit = {};
    (d.calls || []).forEach(function(c){ hit[String(c.tg)] = 1; });
    document.querySelectorAll("#groups tr[data-tg]").forEach(function(tr){
      if(hit[tr.getAttribute("data-tg")]) tr.setAttribute("data-hits", q.toLowerCase()); else tr.removeAttribute("data-hits");
    });
    applyFilters();
  }).catch(function(){});
}
function closeHist(tr){
  var n = tr.nextElementSibling;
  if(n && n.classList.contains("hist")) n.remove();
  tr.setAttribute("aria-expanded", "false");
}
function toggleHist(tr){
  var n = tr.nextElementSibling;
  if(n && n.classList.contains("hist")){ closeHist(tr); return; }
  var td = document.createElement("td"); td.colSpan = 6;
  var h = document.createElement("tr"); h.className = "hist"; h.appendChild(td);
  var bar = el("div", "daybar");
  var prev = el("button", "daybtn", "\u25C0 Previous day"); prev.type = "button";
  var inp = document.createElement("input"); inp.type = "date"; inp.className = "dayinp"; inp.value = TODAY; inp.min = MINDAY; inp.max = TODAY;
  var next = el("button", "daybtn", "Next day \u25B6"); next.type = "button";
  var tdy = el("button", "daybtn", "Today"); tdy.type = "button";
  var hint = el("span", "dayhint", "Last 14 days kept");
  bar.appendChild(prev); bar.appendChild(inp); bar.appendChild(next); bar.appendChild(tdy); bar.appendChild(hint);
  var note = el("div", "daynote", "Loading\u2026");
  var list = el("div", "clist");
  td.appendChild(bar); td.appendChild(note); td.appendChild(list);
  tr.parentNode.insertBefore(h, tr.nextSibling);
  tr.setAttribute("aria-expanded", "true");
  function shift(n){
    var p = (inp.value || TODAY).split("-"), dt = new Date(Date.UTC(+p[0], +p[1] - 1, +p[2]));
    dt.setUTCDate(dt.getUTCDate() + n);
    var s = dt.toISOString().slice(0, 10);
    if(s < MINDAY || s > TODAY) return;
    inp.value = s; loadDay(tr, list, s);
  }
  prev.addEventListener("click", function(ev){ ev.stopPropagation(); shift(-1); });
  next.addEventListener("click", function(ev){ ev.stopPropagation(); shift(1); });
  tdy.addEventListener("click", function(ev){ ev.stopPropagation(); inp.value = TODAY; loadDay(tr, list, TODAY); });
  inp.addEventListener("change", function(){ if(inp.value >= MINDAY && inp.value <= TODAY) loadDay(tr, list, inp.value); });
  h.addEventListener("click", function(ev){ ev.stopPropagation(); });
  loadDay(tr, list, TODAY);
}
function loadDay(tr, list, day){
  var tg = tr.getAttribute("data-tg");
  var note = list.previousElementSibling;
  note.textContent = "Loading\u2026";
  fetchJSON("/api/channel_calls?tg=" + encodeURIComponent(tg) + "&day=" + encodeURIComponent(day) + "&hide=" + (hideOn() ? 1 : 0)).then(function(d){
    var calls = (d.calls || []).slice().sort(function(a, b){ return a.t - b.t; });
    var s = d.total + " call" + (d.total === 1 ? "" : "s") + " on " + day;
    if(d.hidden) s += " \u00b7 " + d.hidden + " silent/filler hidden";
    if(d.shown < d.total - d.hidden) s += " \u00b7 newest " + d.shown + " shown";
    if(!calls.length) s = (d.total ? "Only silent/filler calls on " + day + "." : "No calls on " + day + ".");
    note.textContent = s;
    list._map = {}; list.textContent = "";
    syncCalls(list, calls);
  }).catch(function(){ note.textContent = "Could not load calls."; });
}
function bindRows(){
  document.querySelectorAll("#groups tr[data-tg]").forEach(function(tr){
    if(tr.getAttribute("data-bound")) return;
    tr.setAttribute("data-bound", "1");
    function toggle(ev){
      if(ev.target.closest && ev.target.closest("audio, .hist, a, input, select, label")) return;
      ev.preventDefault();
      toggleHist(tr);
    }
    tr.addEventListener("click", toggle);
    tr.addEventListener("keydown", function(ev){
      if(ev.target !== tr) return;
      if(ev.key === "Enter" || ev.key === " ") toggle(ev);
      if(ev.key === "Escape") closeHist(tr);
    });
    var btn = tr.querySelector(".exp");
    if(btn) btn.addEventListener("click", function(ev){ ev.preventDefault(); ev.stopPropagation(); toggleHist(tr); });
    // "Latest call" cell: same compact play button as incident/channel rows, one call, shared global player.
    var lc = tr.querySelector(".lcall"), lb = lc && lc.querySelector(".pbtn");
    if(lb) lb.addEventListener("click", function(ev){ ev.preventDefault(); ev.stopPropagation(); toggleRow(lc, lc.querySelector(".crow")); });
  });
}
window.rlBind = function(){ bindRows(); applyFilters(); markPlaying(); };

/* ---------- wiring ---------- */
document.querySelectorAll(".tab").forEach(function(b){
  b.addEventListener("click", function(){ selectTab(b.getAttribute("data-tab")); });
});
var qn = $("q");
if(qn) qn.addEventListener("input", function(){
  clearTimeout(qn._t);
  qn._t = setTimeout(function(){
    if(tab === "all"){ searchRowsByText(); loadCountsOnly(); }
    else { resetIncidents(); loadIncidents(); }
  }, 300);
});
["heard", "sort"].forEach(function(id){ var n = $(id); if(n) n.addEventListener("change", applyFilters); });
var hideBox = $("hidefiller");
if(hideBox){
  hideBox.checked = lsGet("rl_hide_filler", "1") !== "0";
  hideBox.addEventListener("change", function(){
    lsSet("rl_hide_filler", hideBox.checked ? "1" : "0");
    if(F){ F.calls = {}; $("flog")._map = {}; $("flog").textContent = ""; F.first = true; F.day = TODAY; loadFollow(); return; }
    if(tab === "all"){
      loadCountsOnly();
      document.querySelectorAll("#groups tr[data-tg][aria-expanded='true']").forEach(function(tr){
        var hist = tr.nextElementSibling; if(!hist || !hist.classList.contains("hist")) return;
        var inp = hist.querySelector(".dayinp"), list = hist.querySelector(".clist");
        if(list) loadDay(tr, list, (inp && inp.value) || TODAY);
      });
    } else { resetIncidents(); loadIncidents(); }
  });
}
// Refresh incidents every 20 s while that view is showing (never replaces nodes that hold state, never touches audio).
incTimer = setInterval(function(){ if(!document.hidden && !F && tab !== "all") loadIncidents(); }, 20000);
document.addEventListener("visibilitychange", function(){ if(!document.hidden && !F && tab !== "all") loadIncidents(); });

bindRows();
markPlaying();
selectTab(tab);
})();

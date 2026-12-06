(function(){
var GROUPS=__GROUPS__;
var $=function(id){return document.getElementById(id)};
var btn=$('livebtn'),np=$('np'),ql=$('ql'),st=$('livestat'),fl=$('flt');
var audio=new Audio(); audio.preload='auto'; audio.setAttribute('playsinline','');
var SILENT='data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=';
var on=false, cursor=null, queue=[], playing=false, timer=null, MAXQ=10, MAXAGE=120;
var off={}; try{ (JSON.parse(localStorage.getItem('rl_off')||'[]')).forEach(function(g){off[g]=1}); }catch(e){}
GROUPS.forEach(function(g){
  var l=document.createElement('label'); var c=document.createElement('input'); c.type='checkbox'; c.checked=!off[g];
  c.onchange=function(){ if(c.checked) delete off[g]; else off[g]=1; localStorage.setItem('rl_off',JSON.stringify(Object.keys(off))); queue=queue.filter(function(q){return !off[q.group]}); show(); };
  l.appendChild(c); l.appendChild(document.createTextNode(' '+g)); fl.appendChild(l);
});
function age(q){ return q.age0+(Date.now()-q.arr)/1000; }
function show(){
  ql.innerHTML=''; queue.slice(0,5).forEach(function(q){var li=document.createElement('li'); li.textContent=q.time+'  TG '+q.tg+' '+q.name+' ('+q.group+')'; ql.appendChild(li)});
  if(queue.length>5){var li=document.createElement('li'); li.textContent='+ '+(queue.length-5)+' more'; ql.appendChild(li)}
  st.textContent= on ? (playing ? 'Live: playing' : 'Live: waiting for the next call...')+(queue.length?' \u00b7 '+queue.length+' queued':'') : 'Off';
}
function next(){
  if(!on){playing=false; show(); return}
  while(queue.length && (age(queue[0])>MAXAGE || off[queue[0].group])) queue.shift();
  if(!queue.length){playing=false; np.textContent='Now playing: (nothing yet)'; show(); return}
  var q=queue.shift(); playing=true;
  np.textContent='Now playing: '+q.time+' TG '+q.tg+' '+q.name+' ('+q.group+')';
  audio.src=q.url; var p=audio.play(); if(p&&p.catch) p.catch(function(){ playing=false; setTimeout(next,500); });
  show();
}
audio.onended=next; audio.onerror=function(){ setTimeout(next,300); };
function poll(){
  var u='/api/calls'+(cursor!==null?'?since='+cursor:'');
  fetch(u,{cache:'no-store'}).then(function(r){return r.json()}).then(function(d){
    cursor=d.cursor;
    d.calls.forEach(function(c){ if(off[c.group]) return; c.age0=d.now-c.ready; c.arr=Date.now(); queue.push(c); });
    while(queue.length>MAXQ) queue.shift();
    if(on && !playing) next(); else show();
  }).catch(function(){ st.textContent='Live: connection problem, retrying'; });
}
btn.onclick=function(){
  if(!on){
    on=true; btn.textContent='\u25A0 Stop Live'; btn.className='on'; cursor=null; queue=[];
    audio.src=SILENT; var p=audio.play(); if(p&&p.catch) p.catch(function(){});   // user gesture unlocks audio (iPhone too)
    np.textContent='Now playing: (nothing yet)'; poll(); timer=setInterval(poll,3000);
  } else {
    on=false; btn.textContent='\u25B6 Play Live'; btn.className=''; clearInterval(timer); queue=[]; audio.pause(); playing=false; np.textContent=''; show();
  }
  show();
};
// Header stats refresh every 30 s from /api/status. The All channels table is only re-fetched while it is showing,
// no list player is going, and no channel history is open. Incident cards and the follow view refresh themselves (page.js).
function refresh(){
  fetch('/api/status',{cache:'no-store'}).then(function(r){return r.json()}).then(function(d){
    var hs=$('hdrstats'); if(hs&&d&&d.html) hs.innerHTML=d.html;
  }).catch(function(){});
  var g=$('groups'); if(!g||g.hidden||document.hidden) return;
  var pl=g.querySelectorAll('audio');
  for(var i=0;i<pl.length;i++){ if(!pl[i].paused) return; }
  if(g.querySelector('.hist')) return;
  fetch('/',{cache:'no-store'}).then(function(r){return r.text()}).then(function(t){
    var d=new DOMParser().parseFromString(t,'text/html');
    var opened={}; g.querySelectorAll('details').forEach(function(x){ opened[x.querySelector('summary b').textContent]=x.open; });
    g.innerHTML=d.getElementById('groups').innerHTML;
    g.querySelectorAll('details').forEach(function(x){ var k=x.querySelector('summary b').textContent; if(k in opened) x.open=opened[k]; });
    if(window.rlBind) window.rlBind();
  }).catch(function(){});
}
setInterval(refresh,30000);
show();
})();

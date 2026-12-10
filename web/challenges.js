"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const params = new URLSearchParams(location.search), selected = params.get("player");
  if (params.get("map")==="micro") $("map").value="micro";
  if (params.get("mode")==="unrated") $("mode").value="unrated";
  let session, version = 0, searchSeq = 0, pollSeq = 0, timer;
  const date = new Intl.DateTimeFormat(undefined,{month:"short",day:"numeric"});
  const el = (tag,text,css) => {const e=document.createElement(tag);e.textContent=text;if(css)e.className=css;return e;};
  async function api(path, body) {
    const token = session?.token;
    const response = await fetch("/api/challenges"+path,{cache:"no-store",method:body===undefined?"GET":"POST",
      headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify(body)});
    if (response.status===401) PlayerAccount.invalidate(token);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not reach the game server.");
    return data;
  }
  const url = id => "play.html?match="+encodeURIComponent(id);
  function row(title,info,actions) {
    const entry=el("div","","challenge-row"), details=el("div",""), controls=el("div","","challenge-actions");
    details.append(title,el("small",info)); controls.append(...actions);entry.append(details,controls);return entry;
  }
  function action(invite,verb) {
    const button=el("button",verb);
    button.onclick=async()=>{
      button.disabled=true;
      try {
        const result=await api("/"+invite.id+"/"+verb.toLowerCase(),{});
        if (result.gameId) {location.assign(url(result.gameId));return;}
        $("notice").textContent=verb==="Cancel"?"Challenge canceled.":"Challenge declined.";
      } catch(e){$("notice").textContent=e.message;}
      finally {button.disabled=false; if(session)refresh();}
    }; return button;
  }
  async function refresh() {
    const v=version,seq=++pollSeq;
    try {
      const {invitations,games}=await api("");
      if(v!==version || seq!==pollSeq)return;
      $("matches").replaceChildren(...games.map(g=>{
        const link=el("a",g.yourTurn?"Play turn":"View game",g.yourTurn?"your-turn":"");link.href=url(g.id);
        return row(el("strong",g.opponent),[g.map,g.rated?"Rated":"Unrated","Round "+g.round,g.yourTurn?"Your turn":"Opponent’s turn"].join(" · "),[link]);
      }));
      $("invites").replaceChildren(...invitations.map(c=>{
        const incoming=c.recipient===session.user.id, player=el("a",(incoming?"From ":"To ")+(incoming?c.senderName:c.recipientName));
        player.href=PlayerAccount.profileUrl(incoming?c.sender:c.recipient);
        return row(player,[c.map==="micro"?"Micro":"Islets",c.rated?"Rated":"Unrated",date.format(c.created_at)].join(" · "),
          incoming?[action(c,"Accept"),action(c,"Decline")]:[action(c,"Cancel")]);
      }));
      if(!games.length)$("matches").append(el("p","No human games in progress.","muted"));
      if(!invitations.length)$("invites").append(el("p","No pending invitations.","muted"));
    } catch(e){if(v===version)$("notice").textContent=e.message;}
  }
  async function players(preselect) {
    const seq=++searchSeq,v=version, select=$("recipient"), previous=select.value;
    try {
      const {players}=await api("/players?q="+encodeURIComponent($("search").value));
      if(preselect && !players.some(p=>p.id===preselect) && preselect!==session?.user.id) {
        const res=await fetch("/api/players/"+encodeURIComponent(preselect));if(res.ok)players.unshift((await res.json()).player);
      }
      if(v!==version || seq!==searchSeq)return;
      const counts=new Map();for(const p of players)counts.set(p.name,(counts.get(p.name)||0)+1);
      select.replaceChildren(new Option(players.length?"Select a player":"No players found",""),...players.map(p=>
        new Option(p.name+(counts.get(p.name)>1?" · "+p.id.slice(0,8):""),p.id)));
      if(players.some(p=>p.id===(preselect||previous)))select.value=preselect||previous;
      else if(players.length===1)select.value=players[0].id;
    } catch(e){if(v===version)$("form-status").textContent=e.message;}
  }
  // A profile's "Challenge player" and a rematch link name the opponent, so
  // the form challenges just that player, first on the page, with no search.
  async function choose(id) {
    const v=version;
    try {
      if(id===session.user.id)return false;
      const res=await fetch("/api/players/"+encodeURIComponent(id),{cache:"no-store"});
      if(!res.ok)return false;
      const {player}=await res.json();
      if(v!==version)return true;
      $("recipient").replaceChildren(new Option(player.name,player.id));$("recipient").value=player.id;
      const link=el("a",player.name);link.href=PlayerAccount.profileUrl(player.id);
      $("challenge-title").replaceChildren("Challenge ",link);
      $("player-field").hidden=true;$("challenge-other").hidden=false;
      $("lobby").prepend($("challenge-section"));
      return true;
    } catch { return false; }
  }
  function pickAnyone() {
    $("player-field").hidden=false;$("challenge-other").hidden=true;$("challenge-title").textContent="Challenge a player";
  }
  $("search").oninput=()=>{clearTimeout(timer);timer=setTimeout(()=>players(),180);};
  $("challenge-form").onsubmit=async event=>{
    event.preventDefault(); const button=event.submitter,v=version;
    button.disabled=true;
    try {
      await api("",{recipient:$("recipient").value,map:$("map").value,rated:$("mode").value==="rated"});
      if(v===version){$("form-status").textContent="Challenge sent.";await refresh();}
    } catch(e){if(v===version)$("form-status").textContent=e.message;}
    finally{button.disabled=false;}
  };
  function load() {
    version++;session=PlayerAccount.session;
    const active=session && !session.local;
    $("lobby").hidden=!active;$("sign-in").hidden=!!active || PlayerAccount.local;
    $("notice").textContent=active?"":PlayerAccount.local?"Human challenges are available on the hosted site.":"Log in to see your games and invitations.";
    $("form-status").textContent="";
    if(active){refresh();if(selected)choose(selected).then(chosen=>{if(!chosen){pickAnyone();players(selected);}});else players();}
  }
  $("sign-in").onclick=()=>PlayerAccount.requireUser().catch(()=>{});
  PlayerAccount.ready.then(()=>{load();window.addEventListener("bitbath-account",load);});
  const poll=()=>{if(session?.token && !document.hidden)refresh();};
  setInterval(poll,10000);window.addEventListener("focus",poll);
})();


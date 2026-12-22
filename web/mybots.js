"use strict";
// The My bots page: upload a bot, and follow its versions as the runner
// builds them, plays them in the arena and rates them (site/uploads.mjs).
(() => {
  const $ = id => document.getElementById(id);
  const form = $("upload-form"), status = $("upload-status"), listing = $("uploads-status");
  const league = form.elements.league;
  const L = BitbathLeagues;
  const number = new Intl.NumberFormat("en-US");
  const pct = new Intl.NumberFormat("en-US", { style: "percent", maximumFractionDigits: 1 });
  const when = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
  const MAX_ZIP = 768 * 1024;
  const words = {
    waiting: "Waiting for the runner",
    building: "Being built and checked",
    playing: "Playing its games",
    rated: "Rated",
    failed: "Failed",
  };
  let version = 0, timer = null;
  function showLeague() {
    const minute = league.value === "minute";
    $("league-help").textContent = minute
      ? "Your bot plays both sides against 10 bots. Its rating updates after each game."
      : "Your bot plays the Fast field and other uploads. Ratings appear after the tournament.";
    $("clock-args").textContent = minute ? " --time1 60 --time2 60" : "";
    $("upload-arg").textContent = league.value;
    const site = location.protocol.startsWith("http") ? location.origin : "https://bitbath-arena.adum.workers.dev";
    $("agent-prompt").textContent = "Read " + site + "/agents.md and follow it to build a bot for Islets and upload it to " +
      L.names[league.value] + ".";
  }
  league.value = L.pageLeague(new URLSearchParams(location.search));
  for (const radio of league) radio.addEventListener("change", showLeague);
  showLeague();

  // A zip that stores its files as they are, for a bot sent as one .py file.
  function crc32(bytes) {
    let crc = 0xffffffff;
    for (const byte of bytes) {
      crc ^= byte;
      for (let k = 0; k < 8; k++) crc = crc & 1 ? (crc >>> 1) ^ 0xedb88320 : crc >>> 1;
    }
    return (crc ^ 0xffffffff) >>> 0;
  }
  function storedZip(files) {
    const utf8 = new TextEncoder(), parts = [], central = [];
    let offset = 0;
    for (const { name, data } of files) {
      const path = utf8.encode(name), crc = crc32(data);
      const local = new DataView(new ArrayBuffer(30));
      local.setUint32(0, 0x04034b50, true); local.setUint16(4, 20, true); local.setUint16(12, 0x21, true);
      local.setUint32(14, crc, true); local.setUint32(18, data.length, true); local.setUint32(22, data.length, true);
      local.setUint16(26, path.length, true);
      parts.push(new Uint8Array(local.buffer), path, data);
      const entry = new DataView(new ArrayBuffer(46));
      entry.setUint32(0, 0x02014b50, true); entry.setUint16(4, 20, true); entry.setUint16(6, 20, true); entry.setUint16(14, 0x21, true);
      entry.setUint32(16, crc, true); entry.setUint32(20, data.length, true); entry.setUint32(24, data.length, true);
      entry.setUint16(28, path.length, true); entry.setUint32(42, offset, true);
      central.push(new Uint8Array(entry.buffer), path);
      offset += 30 + path.length + data.length;
    }
    const size = central.reduce((n, part) => n + part.length, 0);
    const end = new DataView(new ArrayBuffer(22));
    end.setUint32(0, 0x06054b50, true); end.setUint16(8, files.length, true); end.setUint16(10, files.length, true);
    end.setUint32(12, size, true); end.setUint32(16, offset, true);
    return new Blob([...parts, ...central, new Uint8Array(end.buffer)]);
  }
  function base64(bytes) {
    let text = "";
    for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    return btoa(text);
  }

  async function request(session, options = {}) {
    const response = await fetch("/api/uploads", { ...options, cache: "no-store",
      headers: { Authorization: "Bearer " + session.token, ...(options.body ? { "Content-Type": "application/json" } : {}) } });
    if (response.status === 401) PlayerAccount.invalidate(session.token);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || "The site didn't answer. Try again.");
    return data;
  }

  function cell(tr, value, css) {
    const td = tr.insertCell();
    if (css) td.className = css;
    if (value instanceof Node) td.append(value); else td.textContent = value;
    return td;
  }

  function render(uploads) {
    const rows = document.createDocumentFragment();
    for (const u of uploads) {
      const tr = document.createElement("tr");
      const rated = u.rating != null && (u.status === "rated" || u.status === "playing");
      const name = document.createElement(rated ? "a" : "span");
      if (rated) name.href = "bot.html?" + new URLSearchParams({ id: u.guest, league: u.league });
      name.className = "upload-name";
      name.textContent = u.name + " v" + u.version;
      name.title = "Plays in the arena as " + u.guest;
      cell(tr, name);
      cell(tr, L.names[u.league], "upload-league-name");
      const state = document.createElement("div");
      const label = document.createElement("span");
      label.className = "upload-status status-" + u.status;
      label.textContent = words[u.status] || u.status;
      state.append(label);
      if (u.message) {
        const detail = document.createElement(u.status === "failed" ? "details" : "div");
        if (u.status === "failed") {
          const summary = document.createElement("summary");
          summary.textContent = "What went wrong";
          const text = document.createElement("pre");
          text.textContent = u.message;
          detail.append(summary, text);
        } else {
          detail.className = "upload-message";
          detail.textContent = u.message;
        }
        state.append(detail);
      }
      cell(tr, state);
      const elo = cell(tr, u.rating == null ? "—" : String(Math.round(u.rating)), "num");
      if (u.interval) elo.title = (u.league === "minute" ? "90% range " : "95% interval ") + u.interval.map(Math.round).join("–");
      cell(tr, u.games == null ? "—" : number.format(u.games), "num");
      cell(tr, u.games ? pct.format(u.wins / u.games) : "—", "num");
      cell(tr, when.format(new Date(u.uploadedAt)));
      rows.append(tr);
    }
    $("upload-rows").replaceChildren(rows);
    document.querySelector("table.uploads").hidden = !uploads.length;
  }

  async function load() {
    const current = ++version;
    clearTimeout(timer);
    const session = PlayerAccount.session;
    form.hidden = !session?.token;
    $("uploads-heading").parentElement.hidden = !session?.token && !PlayerAccount.local;
    $("sign-in").hidden = Boolean(session?.token) || Boolean(PlayerAccount.local);
    if (!session?.token) {
      document.querySelector("table.uploads").hidden = true;
      listing.textContent = PlayerAccount.local ? "Uploads are on the hosted site." : "Log in to upload bots and see yours.";
      return;
    }
    try {
      const { uploads } = await request(session);
      if (current !== version) return;
      render(uploads);
      listing.textContent = uploads.length ? "" : "You haven't uploaded a bot yet.";
      // Keep up while the runner works on one.
      if (uploads.some(u => ["waiting", "building", "playing"].includes(u.status)) && !document.hidden)
        timer = setTimeout(load, 30000);
    } catch (problem) {
      if (current === version) listing.textContent = problem.message;
    }
  }

  async function filesOf(file) {
    const bytes = new Uint8Array(await file.arrayBuffer());
    if (/\.zip$/i.test(file.name)) return { archive: bytes, run: null };
    if (!/\.py$/i.test(file.name)) throw new Error("Choose a .zip of the bot's folder or a single .py file.");
    const run = "python " + file.name;
    const toml = new TextEncoder().encode('run = "' + run.replace(/\\/g, "\\\\").replace(/"/g, '\\"') + '"\n');
    const zip = new Uint8Array(await storedZip([{ name: file.name, data: bytes }, { name: "bot.toml", data: toml }]).arrayBuffer());
    return { archive: zip, run };
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    const session = PlayerAccount.session;
    if (!session?.token) return PlayerAccount.requireUser().then(load);
    const file = $("bot-file").files[0];
    if (!file) return;
    const selected = league.value;
    $("upload-button").disabled = true;
    status.textContent = "Uploading.";
    try {
      const { archive, run } = await filesOf(file);
      if (archive.length > MAX_ZIP)
        throw new Error("The zip is " + Math.ceil(archive.length / 1024) + " KB, and uploads may be 768 KB. Leave out build output and data the bot doesn't need.");
      const typedRun = $("run-command").value.trim(), typedBuild = $("build-command").value.trim();
      const { upload } = await request(session, { method: "POST", body: JSON.stringify({
        name: $("bot-name").value.trim().toLowerCase(), league: selected, archive: base64(archive),
        run: typedRun || (typedBuild ? null : run) || null, build: typedBuild || null,
      }) });
      status.textContent = "Uploaded " + upload.name + " v" + upload.version + " to " + L.names[upload.league] + ". Waiting for the runner.";
      form.reset();
      league.value = selected;
      showLeague();
      load();
    } catch (problem) {
      status.textContent = problem.message;
    } finally {
      $("upload-button").disabled = false;
    }
  });
  $("sign-in").addEventListener("click", () => PlayerAccount.requireUser().then(load));
  window.addEventListener("bitbath-account", load);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
  PlayerAccount.ready.then(load);
})();

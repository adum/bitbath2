// Keep unacknowledged records on this device. Each turn has a stable key so a
// later snapshot can replace its earlier one, including after a reload or retry.
const GameRecording = (() => {
  const finalSeq = 1000000;
  const pending = new Map();
  const key = r => r.id + "/" + r.seq;
  let timer, sending = false, backoff = 1000, status = "";
  const hosted = location.protocol === "https:" || location.protocol === "http:";
  function report(message) {
    status = message;
    const label = document.getElementById("recording-status");
    if (label) label.textContent = message;
  }

  const database = hosted ? new Promise(resolve => {
    try {
      const request = indexedDB.open("bitbath-game-outbox", 1);
      request.onupgradeneeded = () => request.result.createObjectStore("pending", { keyPath: ["id", "seq"] });
      request.onsuccess = () => resolve(request.result);
      request.onerror = request.onblocked = () => resolve(null);
    } catch { resolve(null); }
  }) : Promise.resolve(null);

  async function hydrate() {
    const db = await database;
    if (!db) return;
    const request = db.transaction("pending").objectStore("pending").getAll();
    const records = await new Promise((resolve, reject) => {
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    for (const r of records) {
      if (r.owner && (pending.get(key(r))?.revision || 0) < r.revision) pending.set(key(r), r);
    }
    schedule();
  }

  async function writeLocal(record, remove) {
    const db = await database;
    if (!db) return;
    const tx = db.transaction("pending", "readwrite");
    const store = tx.objectStore("pending");
    const read = store.get([record.id, record.seq]);
    read.onsuccess = () => {
      if (remove) {
        if (read.result?.revision === record.revision && read.result.writer === record.writer) store.delete([record.id, record.seq]);
      } else if (!read.result || read.result.revision < record.revision) {
        store.put(record);
      }
    };
    return new Promise((resolve, reject) => {
      tx.oncomplete = resolve;
      tx.onabort = tx.onerror = () => reject(tx.error);
    });
  }

  function queue(record) {
    if (!hosted) return;
    pending.set(key(record), record);
    writeLocal(record, false).catch(() => report("Local backup unavailable"));
    schedule();
  }

  function schedule(delay = 200) {
    if (!hosted || timer || sending || !batch().length) return;
    timer = setTimeout(() => { timer = null; flush(); }, delay);
  }

  // Ordered batches keep the header ahead of its turns and the result last.
  function batch() {
    const owner = PlayerAccount.session?.user.id;
    if (!owner) return [];
    const records = [...pending.values()].filter(r => r.owner === owner);
    return records.filter(r => r.id === records[0].id && r.writer === records[0].writer).sort((a, b) => a.seq - b.seq).slice(0, 12);
  }

  async function send(records, session, keepalive = false) {
    const res = await fetch("/api/games/" + records[0].id, {
      method: "POST", keepalive,
      headers: { "Content-Type": "application/json", Authorization: "Bearer " + session.token },
      body: JSON.stringify(records), signal: AbortSignal.timeout(20000),
    });
    if (res.status === 401) PlayerAccount.invalidate(session.token);
    if (res.status !== 204) {
      const detail = await res.json().catch(() => null);
      if (detail?.code === "superseded") {
        window.dispatchEvent(new CustomEvent("bitbath-game-superseded", { detail: records[0] }));
        return;
      }
      throw new Error(detail?.error || (res.status === 401 ? "Sign in to play." : "Could not save the game."));
    }
    if (res.headers.has("X-Rating-After")) window.dispatchEvent(new CustomEvent("bitbath-rating-saved", {
      detail: { id: records[0].id, before: Number(res.headers.get("X-Rating-Before")), after: Number(res.headers.get("X-Rating-After")) },
    }));
  }

  async function flush() {
    const session = PlayerAccount.session;
    const records = batch();
    if (sending || !session || !records.length) return;
    sending = true;
    let delay = 0;
    try {
      await send(records, session);
      // A turn may have changed while the request was in flight.
      for (const r of records) {
        const entry = pending.get(key(r));
        if (entry?.revision === r.revision && entry.writer === r.writer) pending.delete(key(r));
      }
      // A failed local deletion can only replay an already-acknowledged revision.
      await Promise.all(records.map(r => writeLocal(r, true))).catch(() => {});
      backoff = 1000;
      if (status) report("");
      if (!batch().length) window.dispatchEvent(new Event("bitbath-games-saved"));
    } catch {
      report("Game save pending · retrying");
      delay = backoff;
      backoff = Math.min(60000, backoff * 2);
    } finally {
      sending = false;
      schedule(delay);
    }
  }

  function onExit() {
    const records = batch();
    const session = PlayerAccount.session;
    if (session && records.length && new Blob([JSON.stringify(records)]).size <= 60000) {
      send(records, session, true).catch(() => {});
    }
  }
  window.addEventListener("bitbath-account", () => schedule(0));
  window.addEventListener("pagehide", onExit);
  document.addEventListener("visibilitychange", () => { if (document.hidden) onExit(); });
  window.addEventListener("online", () => { clearTimeout(timer); timer = null; schedule(0); });
  const ready = hydrate().catch(() => {});

  async function drain(id) {
    await ready;
    const deadline = Date.now() + 20000;
    while ([...pending.values()].some(r => r.id === id && r.owner === PlayerAccount.session?.user.id)) {
      if (Date.now() >= deadline) throw new Error("Your latest moves are still uploading. Try resuming again.");
      if (sending) await new Promise(resolve => setTimeout(resolve, 80));
      else {
        await flush();
        if (backoff > 1000) throw new Error("Your latest moves are still uploading. Try resuming again.");
      }
    }
  }

  async function start(metadata, session, saved) {
    const id = saved?.id || crypto.randomUUID();
    const owner = session.user.id;
    let revision = saved?.lastRevision || 0;
    const writer = saved?.writer;
    const record = (seq, value) => ({ id, owner, writer, seq, revision: ++revision, at: Date.now(), data: structuredClone(value) });
    if (PlayerAccount.session?.token !== session.token) throw new Error("Sign in to start a game.");
    if (!saved) await send([record(0, metadata)], session);
    if (PlayerAccount.session?.token !== session.token) throw new Error("Your account has changed.");
    const save = (seq, value) => queue(record(seq, value));
    const dirty = new Map();
    let scheduled = false;
    function checkpoint() {
      scheduled = false;
      for (const [seq, turn] of dirty) save(seq, turn);
      dirty.clear();
    }
    return {
      owner, id, writer, map: metadata.map,
      turn(seq, turn) {
        dirty.set(seq, turn);
        if (!scheduled) { scheduled = true; queueMicrotask(checkpoint); }
      },
      finish(result) { checkpoint(); save(finalSeq, result); },
    };
  }
  return { start, drain };
})();

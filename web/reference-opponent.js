"use strict";

// Each game has its own bot and referee mirror.
class ReferenceOpponent {
  static async create(id) {
    if (location.protocol === "file:") {
      throw new Error("Open the hosted Play page or run bitbath serve to play this opponent.");
    }
    const bot = new ReferenceOpponent();
    try {
      await bot.request({ action: "load", id }, 90000);
      return bot;
    } catch (error) {
      await bot.stop();
      throw error;
    }
  }

  constructor() {
    this.worker = new Worker("reference-worker.js");
    this.clock = true;
    this.synced = 0;
    this.stderr = "";
  }

  request(message, timeout = 30000) {
    return new Promise((resolve, reject) => {
      const finish = (error, value) => {
        clearTimeout(timer);
        this.cancel = null;
        if (error) reject(error);
        else resolve(value);
      };
      const timer = setTimeout(() => {
        this.worker.terminate();
        finish(new Error("The opponent took too long to respond."));
      }, timeout);
      this.cancel = () => finish(new Error("Game closed."));
      this.worker.onerror = (event) => finish(new Error(event.message || "Could not load the opponent."));
      this.worker.onmessage = ({ data }) => {
        this.stderr += data.stderr || "";
        finish(data.error && new Error(data.error), data.orders);
      };
      this.worker.postMessage(message);
    });
  }

  init(lines, setup) {
    return this.request({ action: "init", lines, setup });
  }

  // Restore observations to the strategy, including fog-of-war history. Run
  // each past turn in the worker with the same per-turn deadline as live play.
  async restore(turns, human, progress) {
    let from = 0, steps = 0;
    for (let i = 0; i < turns.length; i++) {
      const t = turns[i];
      steps += 1 + t.orders.length;
      if (t.player === human) continue;
      const complete = i + 1 < turns.length || t.ended || t.used_ms > 0 || t.orders.length > 0;
      if (!complete) break;
      progress(t.round);
      await this.request({ action: "history", turns: turns.slice(from, i + 1) });
      this.synced = steps;
      from = i + 1;
    }
  }

  async turn(lines, send, script, timeout) {
    const orders = await this.request({ action: "turn", lines, steps: script.slice(this.synced) }, timeout);
    for (const { line, reply } of orders) {
      const actual = send(line);
      if (actual === null) break;
      if (actual.join("\n") !== reply) throw new Error("The opponent and game engine disagree on an order.");
    }
    this.synced = script.length;
  }

  takeStderr() {
    const log = this.stderr;
    this.stderr = "";
    return log;
  }

  async stop() {
    this.worker.terminate();
    if (this.cancel) this.cancel();
  }
}

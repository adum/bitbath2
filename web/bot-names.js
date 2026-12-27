"use strict";
// Bots' names, descriptions and marks, as the leaderboard (home.js) and the bot pages
// (bot.js) show them.
var BitbathBots = (() => {
  const titleCase = (text) => text.charAt(0).toUpperCase() + text.slice(1);

  /** A bot's id as a name: gpt-6-astra-4h is GPT‑6 Astra 4h, claude-opus-5-5 is Claude Opus 5.5. */
  function name(id) {
    return id.replace(/^gpt-/i, "GPT‑").replace(/(\d)-(\d)(?=-|$)/g, "$1.$2")
      .split("-").map(titleCase).join(" ").replace(/^Deepseek\b/, "DeepSeek");
  }

  // The league's Code builds aren't part of the browser's playable bot index.
  const minuteCode = {
    underflow: "Underflow is Undertow limited to 3 seconds a turn. The same neural network proposes a plan for the " +
      "whole turn, and a shorter search tests variations of it.",
    undertow: "Undertow was built with Claude Opus 5.6. A neural network proposes a plan for the whole turn. " +
      "Undertow tests variations by simulating both sides from different guesses about where enemy units are hiding.",
    ripple: "Ripple is Riptide limited to 3 seconds a turn. It uses the same simulator and tactics, " +
      "with a shorter search and fewer guesses about where enemy units are hiding.",
    riptide: "Riptide was made by Astra 6.3. It uses Fathom’s simulator to play out both sides of a battle, " +
      "trying different positions for enemy units it can’t see.",
    deepwater: "Deepwater was made by Neon. It uses the enemy’s bread supply to estimate which units might be hidden " +
      "in the fog, then tests its moves against those possible armies.",
    fathom: "Fathom was built with Claude Opus 5.5. It starts with a plan based on handwritten rules, then simulates " +
      "changes to individual orders to see which ones improve the result.",
  };

  // Development budgets belong to a submission. Even identical ids can be
  // different programs on Micro and Islets.
  const submissions = {
    "islets-3": {
      "gemini-4-neon-high": ["Gemini 4 Neon", "Antigravity", 1],
      "gemini-4-neon-high-2": ["Gemini 4 Neon", "Antigravity", 4],
      "gemini-4-neon-high-4h": ["Gemini 4 Neon", "Antigravity", 4],
      "gemini-4-neon-high-8h": ["Gemini 4 Neon", "Antigravity", 8],
      "gpt-6-astra": ["GPT 6 Astra", "Codex", 1],
      "gpt-6-astra-4h": ["GPT 6 Astra", "Codex", 4],
      "gpt-6-3-astra-4h": ["GPT 6.3 Astra", "Codex", 4],
      "gpt-6-sol-gpu": ["GPT 6 Sol", "Codex", 12],
      "claude-opus-5-5": ["Claude Opus 5.5", "Claude Code", 1],
      "claude-opus-5-5-4h": ["Claude Opus 5.5", "Claude Code", 4],
      "deepseek-v4-1-flash": ["DeepSeek V4.1 Flash", "OpenCode", 1],
      "deepseek-v4-1-flash-8h": ["DeepSeek V4.1 Flash", "OpenCode", 8],
    },
    "micro-5": {
      "gpt-6-astra": ["GPT 6 Astra", "Codex", 4],
      "gpt-6-sol": ["GPT 6 Sol", "Codex", 1],
      "gemini-4-neon-high": ["Gemini 4 Neon", "Antigravity"],
      "claude-opus-5-5": ["Claude Opus 5.5", "Claude Code"],
    },
  };

  /** A build-specific description, leaving uploads and unknown builds to the page's usual fallback. */
  function description(bot, season, profiles, about) {
    const { id, kind } = bot;
    if (kind === "code" && season === "islets-minute" && Object.hasOwn(minuteCode, id)) return minuteCode[id];
    if (kind === "reference" || kind === "sample") return profiles?.[id] ?? about;
    if (kind !== "entry") return about;
    const entry = submissions[season]?.[id];
    if (!Array.isArray(entry)) return about;
    const [author, tool, hours] = entry;
    const built = hours ? " had " + hours + (hours === 1 ? " hour" : " hours") + " to build" : " built";
    return author + built + " this bot in " + tool + ". " + (about ?? "The finished program plays on its own.");
  }

  /** The programs that a model on an account is reached through, by the by-hand standings' word for each. */
  const PROGRAMS = { codex: "Codex", "claude-code": "Claude Code" };

  /**
   * A model that plays by hand, by its row in the by-hand standings: GPT‑6 Luna · medium, with its reasoning effort.
   * One reached through a program on an account is another player than the model behind the API, and says so.
   */
  function handName(row) {
    const program = PROGRAMS[row.provider];
    return name(row.model.split("/").pop().replace(/[^A-Za-z0-9_-]+/g, "-")) + (row.effort ? " · " + row.effort : "") +
      (program ? " · " + program : "");
  }

  /** Both model categories use the same Elo scale but have separate seasons. */
  function modelPlayers(board, hand, agents) {
    const players = [];
    for (const [kind, table] of [["hand", hand], ["agent", agents]]) {
      if (!table || table.against !== board.season) continue;
      for (const row of table.rows) {
        players.push({ ...row, kind, id: row.player, season: table.season, limits: table.limits,
          name: (kind === "agent" ? name(row.agent) + " · " : "") + handName(row),
          games: row.wins + row.draws + row.losses });
      }
    }
    return players;
  }

  /** Player types and actions shared by the leaderboard and bot pages. */
  const paths = {
    all: "M2 2h6v6H2zM12 2h6v6h-6zM2 12h6v6H2zM12 12h6v6h-6z",
    human: "M14 6a4 4 0 1 1-8 0 4 4 0 1 1 8 0Zm-11 12v-2q7-8 14 0v2",
    code: "M7 5 2 10l5 5m6-10 5 5-5 5M12 2 8 18",
    agent: "M8 3Q8 10 1 11q7 1 7 8 1-7 8-8-7-1-8-8Zm8-2v6m-3-3h6",
    "coding-eval": "M5 2h8l4 4v11q0 1-1 1H4q-1 0-1-1V3q0-1 2-1Zm7 0v5h5M8 10l-2 2 2 2m4-4 2 2-2 2",
    "reasoning-eval": "M8 15c0-4-4-3-4-8a6 6 0 0 1 12 0c0 5-4 4-4 8Zm0 3h4M10 14V9m-2-2 2 2 2-2",
    reference: "M10 5Q6 2 2 3v13q4-1 8 2 4-3 8-2V3q-4-1-8 2v13",
    lock: "M5 8h10q1.5 0 1.5 1.5V16q0 1.5-1.5 1.5H5q-1.5 0-1.5-1.5V9.5Q3.5 8 5 8Zm1 0V6a4 4 0 0 1 8 0v2m-4 4v1.5",
    play: "M5 3v14l11-7Z",
    arrow: "m7 4 6 6-6 6",
  };
  function icon(key) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    const path = document.createElementNS(svg.namespaceURI, "path");
    svg.setAttribute("viewBox", "0 0 20 20");
    svg.setAttribute("class", "glyph " + key);
    svg.setAttribute("aria-hidden", "true");
    path.setAttribute("d", paths[key]);
    svg.append(path);
    return svg;
  }

  /** The mark of the bot's vendor, or a plain one. */
  function badge(id) {
    const vendor = id.split("-")[0];
    const mark = document.createElement("span");
    mark.className = "bot-mark mark-" + vendor;
    mark.setAttribute("aria-hidden", "true");
    if (vendor === "gpt") {
      mark.innerHTML = '<img src="openai-blossom.svg" alt="">';
      return mark;
    }
    const paths = {
      gemini: '<path fill="currentColor" d="M12 1.5C13 8 16 11 22.5 12c-6.5 1-9.5 4-10.5 10.5C11 16 8 13 1.5 12 8 11 11 8 12 1.5Z"/>',
      claude: '<g stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="m12 2 .3 20M2 12l20-.6M5 5l14 14M19.4 5 5 19M8.5 3l7 18M3 8.5l18 7M15.6 3 8.5 21m12-13-17 8"/></g>',
    };
    mark.innerHTML = '<svg viewBox="0 0 24 24">' + (paths[vendor] || '<g fill="none" stroke="currentColor" stroke-width="1.6"><path d="m12 3 8 4.5v9L12 21l-8-4.5v-9Z"/><path d="m8 10 4 2.5 4-2.5m-4 2.5v4"/></g>') + "</svg>";
    return mark;
  }

  /** A bot's page on the site, for a map's leaderboard. */
  function page(id, map, league = "fast") {
    const params = new URLSearchParams({ id });
    if (map === "micro") params.set("map", map);
    else params.set("league", league);
    return "bot.html?" + params;
  }

  return { name, description, handName, modelPlayers, icon, badge, page, PROGRAMS };
})();
if (typeof module !== "undefined") module.exports = BitbathBots;

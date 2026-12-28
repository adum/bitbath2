import { Match, maps } from "./game-runtime.mjs";
import { resultBatch } from "./ratings.mjs";
import ranked from "../web/ranked-maps.js";

const json = (body, status = 200) => Response.json(body, {status, headers: {"Cache-Control": "no-store"}});
const error = (message, status) => json({error: message}, status);
const gone = () => error("This invitation is no longer pending.", 409);
const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;

// A game has one replay and one row, but appears on both humans' records.
// `hosted` marks a game against a bot that the arena's PC plays (site/hosted.mjs).
export const participants = `(SELECT id, account_id, player_name, opponent, map_name, league, human_seat, round,
  outcome, updated_at, started_at, opponent_elo, second_account_id IS NOT NULL AS multiplayer, active_seat, api_revision,
  second_account_id AS opponent_id, hosted_bot IS NOT NULL AS hosted FROM games
  UNION ALL SELECT id, second_account_id, opponent, player_name, map_name, league, 2, round,
  CASE outcome WHEN 'win' THEN 'loss' WHEN 'loss' THEN 'win' ELSE outcome END, updated_at, started_at,
  opponent_elo, 1, active_seat, api_revision, account_id, 0 FROM games WHERE second_account_id IS NOT NULL)`;
const challengeRows = `SELECT c.*, a.name AS senderName, b.name AS recipientName FROM challenges c
  JOIN accounts a ON a.id=c.sender JOIN accounts b ON b.id=c.recipient`;

function visibleBoard(match, seat) {
  const board = match.engine.seek(match.steps);
  const world = match.world;
  board.vis = Array.from(board.vis, v => String(Number(v) & seat)).join("");
  const sees = (q,r) => !!Number(board.vis[world.index([q,r])]);
  board.units = board.units.filter(u => u[1] === seat || sees(u[3],u[4]));
  for (const unit of board.units) if (unit[1] !== seat) { unit[6]=0; unit[7]=0; }
  board.gold[2-seat] = 0;
  if (board.bread) board.bread[2-seat] = 0;
  board.cities = board.cities.map((c,i) => sees(world.cities[i].q,world.cities[i].r) ? c : [c[0],0,0,0,0]);
  if (board.player === seat) board.ownedAtStart = match.state.ownedAtStart;
  if (board.sites) board.sites = board.sites.map((s,i) => sees(world.sites[i].q,world.sites[i].r) ? s : [0,0,0,0]);
  board.reply = [];
  return board;
}

/**
 * Saves a move in a game the site referees: the match's new state, the turns
 * it played, and when it ends, the result and the ratings. A row's outcome is
 * that of the player whose seat is human_seat: the first account's in a match
 * between people, and the person's in a game against a hosted bot. False if
 * another move was saved first.
 */
export async function saveMatch(db, row, header, match) {
  const result = match.result, next = match.snapshot(), write = crypto.randomUUID();
  const outcome = !result ? null : result.winner === 0 ? "draw" : result.winner === row.human_seat ? "win" : "loss";
  const active = result ? null : match.state.turn.player;
  const writes = [db.prepare(`UPDATE games SET api_revision=api_revision+1, api_write_id=?, api_state=?,
    round=?, active_seat=?, outcome=?, result=?, updated_at=? WHERE id=? AND api_revision=? AND outcome IS NULL RETURNING id`)
    .bind(write,next,match.state.turn.round,active,outcome,result ? JSON.stringify(result) : null,Date.now(),row.id,row.api_revision)];
  for (const [seq,turn] of match.turns) writes.push(db.prepare(`INSERT INTO turns(game_id,seq,revision,data)
    SELECT id,?,?,? FROM games WHERE id=? AND api_write_id=? ON CONFLICT(game_id,seq)
    DO UPDATE SET revision=excluded.revision,data=excluded.data`).bind(seq,row.api_revision+2,JSON.stringify(turn),row.id,write));
  if (!(await resultBatch(db, writes, row.id, header.rated ? result?.winner : null))[0].results.length) return false;
  Object.assign(row,{outcome,result:result ? JSON.stringify(result) : null,api_revision:row.api_revision+1,active_seat:active,round:match.state.turn.round});
  return true;
}

/**
 * A game a person plays on the Play page with the site as referee: a match
 * against another person, or a game against a bot the arena's PC hosts. Each
 * seat sees only its own view of the board.
 */
export async function humanGame(env, user, id, params, body, action = "turns", browser = false) {
  const db = env.DB;
  const row = await db.prepare(`SELECT * FROM games WHERE id=? AND (second_account_id IS NOT NULL OR hosted_bot IS NOT NULL)
    AND (account_id=? OR second_account_id=?)`).bind(id,user.id,user.id).first();
  if (!row) return error("Game not found.", 404);
  // The first account plays human_seat: seat 1 against a person, either against a hosted bot.
  const own = row.account_id === user.id, hosted = row.hosted_bot != null;
  const seat = own ? row.human_seat : 2;
  const header = JSON.parse(row.header);
  const state = JSON.parse(row.api_state);
  const describe = () => ({id, source:hosted ? "hosted" : "human", map:row.map_name, league:row.league, seat, opponent:own ? row.opponent : row.player_name,
    ...(hosted ? {bot:row.hosted_bot} : {}),
    round:row.round, rated:!!header.rated, revision:row.api_revision, activeSeat:row.active_seat,
    yourTurn:row.active_seat === seat, drawOffer:row.outcome || hosted ? null : state.drawOffer ?? null, status:row.outcome ? "finished" : "in_progress",
    outcome:own || row.outcome === "draw" || !row.outcome ? row.outcome : row.outcome === "win" ? "loss" : "win",
    result:row.result ? JSON.parse(row.result) : null, replayUrl:row.outcome ? "/api/games/"+id+"/replay" : null});
  if (body === undefined && params?.get("since") === String(row.api_revision)) return new Response(null,{status:204,headers:{"Cache-Control":"no-store"}});
  if (row.outcome) return body === undefined ? json({game:describe()}) : error("This game has finished.",409);
  const match = new Match(env.runtime);
  match.restore(header, state);
  const board = () => {
    // An opponent polling during the turn must not see a tentative attack
    // or movement that the active player can still take back.
    if (state.undo && seat !== row.active_seat) {
      const committed = new Match(env.runtime);
      committed.restore(header, {checkpoint: state.undo.checkpoint});
      return visibleBoard(committed,seat);
    }
    return visibleBoard(match,seat);
  };
  const report = () => match.state.reports?.[seat] ?? null;
  if (body === undefined) return json({game:describe(), header, board:board(), report:report()});
  if (!body || body.revision !== row.api_revision) return error("The game has changed. Refresh the board.",409);
  let replies = [];
  if (action === "draw" && hosted) return error("A hosted bot can't offer or take a draw.",409);
  if (action === "draw") {
    if (body.decision === "offer" && !state.drawOffer) state.drawOffer = seat;
    else if ((body.decision === "withdraw" && state.drawOffer === seat) ||
      (body.decision === "decline" && state.drawOffer === 3-seat)) delete state.drawOffer;
    else if (!(body.decision === "accept" && state.drawOffer === 3-seat))
      return error("This draw offer is no longer available.",409);
  }
  if (action === "resign" || (action === "draw" && body.decision === "accept")) {
    const tip = match.engine.seek(0);
    match.result = {type:"result",winner:action === "resign" ? 3-seat : 0,
      reason:action === "resign" ? "resignation" : "agreement",round:row.round,stderr:["",""],
      cities:[1,2].map(p=>tip.cities.filter(c=>c[0]===p).length),units:[1,2].map(p=>tip.units.filter(u=>u[1]===p).length)};
  } else if (action === "undo") {
    if (!browser || seat !== row.active_seat || !match.undo(body.count)) return error("That action cannot be undone.",409);
  } else if (action === "turns") {
    if (seat !== row.active_seat) return error("It is your opponent's turn.",409);
    const {orders, endTurn=true} = body;
    if (!Array.isArray(orders) || orders.length > 64 || typeof endTurn !== "boolean" || (!endTurn && !orders.length) ||
        orders.some(s => typeof s !== "string" || !s.trim() || s.length > 256 || /[\r\n\x00]/.test(s)))
      return error("Supply up to 64 single-line orders and an optional endTurn flag.",400);
    if (orders.length + match.state.turn.orders.length > 256) return error("End this turn before sending more orders.",400);
    replies = match.play(orders,endTurn,browser && body.manual === true);
  }
  if (!await saveMatch(db,row,header,match)) return error("The game has changed. Refresh the board.",409);
  return json({game:describe(),replies,board:row.outcome ? null : board(),report:report()});
}

async function accept(env, user, id) {
  const db = env.DB;
  const invite = await db.prepare(challengeRows+" WHERE c.id=? AND c.recipient=?").bind(id,user.id).first();
  if (!invite) {
    const accepted = await db.prepare("SELECT id FROM games WHERE id=? AND (account_id=? OR second_account_id=?) AND second_account_id IS NOT NULL").bind(id,user.id,user.id).first();
    return accepted ? json({gameId:id}) : gone();
  }
  const [seed,flip] = crypto.getRandomValues(new Uint32Array(2));
  const [p1,p2] = flip % 2 ? ["sender","recipient"] : ["recipient","sender"];
  const match = new Match(env.runtime);
  const header = match.start(invite.map,null,seed,invite[p1+"Name"],invite[p2+"Name"]);
  header.rated = !!invite.rated;
  header.league = invite.league;
  header.map = maps[invite.map];
  const now = Date.now();
  await db.batch([
    db.prepare(`INSERT INTO games(id,account_id,second_account_id,player_name,opponent,map_name,human_seat,started_at,updated_at,
      round,header,api_revision,api_state,active_seat,opponent_elo,league)
      SELECT id,?,?,?,?,?,1,?,?,1,?,0,?,1,?,league FROM challenges WHERE id=? AND recipient=? ON CONFLICT(id) DO NOTHING`)
      .bind(invite[p1],invite[p2],invite[p1+"Name"],invite[p2+"Name"],maps[invite.map],now,now,JSON.stringify(header),match.snapshot(),
        invite.rated ? ranked.initial : null,id,user.id),
    db.prepare(`INSERT OR IGNORE INTO turns(game_id,seq,revision,data) SELECT id,1,1,? FROM games WHERE id=? AND second_account_id IS NOT NULL`)
      .bind(JSON.stringify(match.state.turn),id),
    db.prepare("DELETE FROM challenges WHERE id=? AND recipient=?").bind(id,user.id),
  ]);
  const game = await db.prepare("SELECT id FROM games WHERE id=? AND second_account_id IS NOT NULL AND (account_id=? OR second_account_id=?)").bind(id,user.id,user.id).first();
  return game ? json({gameId:id}) : gone();
}

/**
 * A player's games in progress, for the page they open from Play: the games
 * against people, with the ones waiting for this player's turn first, then
 * the unfinished games against bots, the most recently played first.
 */
export async function currentGames(db, accountId) {
  const {results} = await db.prepare(`SELECT id,opponent,opponent_id AS opponentId,map_name AS map,league,round,
    updated_at AS updatedAt,opponent_elo IS NOT NULL AS rated,multiplayer,hosted,
    CASE WHEN multiplayer OR hosted THEN active_seat=human_seat END AS yourTurn FROM `+participants+`
    WHERE account_id=? AND outcome IS NULL ORDER BY multiplayer DESC,yourTurn DESC,updated_at DESC,id LIMIT 100`).bind(accountId).all();
  return json({games:results.map(g => ({...g,rated:!!g.rated,multiplayer:!!g.multiplayer,hosted:!!g.hosted,
    yourTurn:g.multiplayer || g.hosted ? !!g.yourTurn : null}))});
}

export async function challengeApi(env,user,request,url,bodyOf) {
  const db = env.DB, parts = url.pathname.replace(/^\/api\/(v1\/)?challenges\/?/,"").split("/");
  const [id,action] = parts;
  if (parts.length > 2) return error("Unknown challenge endpoint.",404);
  // The numbers in the menus: invitations waiting for this player's answer,
  // the games against people in progress, which both players see alike, how
  // many of those wait for this player's turn, and the unfinished games against bots.
  if (request.method === "GET" && id === "count" && !action) {
    const count = await db.prepare(`SELECT (SELECT COUNT(*) FROM challenges WHERE recipient=?) AS awaiting,
      (SELECT COUNT(*) FROM games WHERE outcome IS NULL AND second_account_id IS NOT NULL
        AND (account_id=? OR second_account_id=?)) AS playing,
      (SELECT COUNT(*) FROM games WHERE outcome IS NULL AND second_account_id IS NOT NULL
        AND ((account_id=? AND active_seat=1) OR (second_account_id=? AND active_seat=2))) AS yourTurn,
      (SELECT COUNT(*) FROM games WHERE outcome IS NULL AND second_account_id IS NULL AND account_id=?) AS unfinished`)
      .bind(user.id,user.id,user.id,user.id,user.id,user.id).first();
    return json(count);
  }
  if (request.method === "GET" && id === "players" && !action) {
    const q = (url.searchParams.get("q") || "").trim().slice(0,48);
    const {results} = await db.prepare(`SELECT id,name FROM accounts WHERE id<>? AND instr(lower(name),lower(?))>0
      ORDER BY name COLLATE NOCASE,id LIMIT 50`).bind(user.id,q).all();
    return json({players:results});
  }
  if (!id && request.method === "GET") {
    const [invites,games] = await db.batch([db.prepare(challengeRows+" WHERE c.sender=? OR c.recipient=? ORDER BY c.created_at DESC").bind(user.id,user.id),
      db.prepare(`SELECT id,opponent,map_name AS map,league,round,opponent_elo IS NOT NULL AS rated,
        active_seat=human_seat AS yourTurn FROM `+participants+` WHERE account_id=? AND multiplayer AND outcome IS NULL
        ORDER BY yourTurn DESC,updated_at DESC,id`).bind(user.id)]);
    return json({invitations:invites.results,games:games.results});
  }
  if (request.method !== "POST") return error("Unknown challenge endpoint.",404);
  if (!id) {
    const body = await bodyOf(request);
    if (!body || !uuid.test(body.recipient) || body.recipient === user.id) return error("Choose another player.",400);
    const {map="islets",rated=true,league="fast"} = body;
    if (!Object.hasOwn(maps,map) || !ranked.validLeague(map,league) || typeof rated !== "boolean")
      return error("Choose a supported map, league and rating mode.",400);
    const inviteId = crypto.randomUUID();
    const row = await db.prepare(`INSERT INTO challenges(id,sender,recipient,map,league,rated,created_at)
      SELECT ?,?,id,?,?,?,? FROM accounts WHERE id=? ON CONFLICT DO NOTHING RETURNING id`)
      .bind(inviteId,user.id,map,league,Number(rated),Date.now(),body.recipient).first();
    return row ? json({id:inviteId},201) : error("Player unavailable or an identical challenge is already pending.",409);
  }
  if (!uuid.test(id)) return error("Unknown invitation.",404);
  if (action === "accept") return accept(env,user,id);
  if (action !== "cancel" && action !== "decline") return error("Unknown invitation action.",404);
  const actor = action === "cancel" ? "sender" : "recipient";
  const deleted = await db.prepare("DELETE FROM challenges WHERE id=? AND "+actor+"=? RETURNING id").bind(id,user.id).first();
  return deleted ? json({id}) : gone();
}


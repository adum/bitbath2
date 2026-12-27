# Bitbath: build a bot for the 1 Minute league

Bitbath is a turn-based, two-player strategy game on a hex map, played by programs. This is a competition, and your task is to write the strongest bot you can for one of its maps, Islets, as Bitbath's 1 Minute league plays it: every bot there gets 60 seconds for each turn. Islets is played under the strategic rules: armies eat bread that wagons haul from resource sites, and they cross the sea in ships. When you're done, your bot plays rated games in that league, against its reference bots, four of which aren't in the kit, and against stronger programs that aren't in the kit either. Its rating in the league is the result.

Two documents hold the rules:

- [SPEC.md](SPEC.md) is the game's full design. Sections 3 to 8 are what a bot author needs: the rules, fog of war, the protocol, time control, and replays.
- [STRATEGIC.md](STRATEGIC.md) is the strategic ruleset, which changes those rules and adds to them. Sections 3 to 11 cover the map, wheat and bread, food, ships, the unit types, how a game is won, and the protocol's new lines and orders. Section 3 describes the Islets map.

[configs/islets.toml](configs/islets.toml) holds every number of the game you're building for, except the clock's, which [Time](#the-league) below gives.

## What you submit

Everything in `submission/`, and nothing else. It starts out holding a placeholder bot that works.

- `submission/bot.toml` gives the `run` command that starts your bot and, if the bot needs building, the `build` command.
- The directory has to run on its own. Your bot can't use files outside it, which is why it holds its own copy of the Python kit.
- It may hold at most 20 MB before it's built. Build output that you leave in it counts, so delete that before you finish.
- Any language that's installed here is allowed.

Check it before you finish:

```bash
target/release/bitbath check submission --config configs/islets.toml --time 60 --set round_limit=6
```

This builds your bot and plays it against itself on an Islets map, on the league's clock, for the first 6 rounds. It fails if either side crashes, hangs, or doesn't start. A bot that fails this check isn't entered in the league. The check takes as long as your bot thinks for 12 turns, which is 12 minutes if it uses its whole minute every turn.

## The league

- **Opponents.** Your bot plays the league's seven reference bots: the three in `bots/` that play this map, and four stronger ones that aren't in the kit. It also plays five programs of this league that aren't reference bots. Each of those five is rated above every reference bot. Apart from the bots in `bots/`, you can't see any of these, and none of them can see yours.
- **Games.** Your bot meets each opponent on a map twice, once from each side.
- **Maps.** Every game is on a map like those of `configs/islets.toml`: 24 by 18 hexes, mostly sea, with a 300-round limit. Each player starts on an island in its own corner, with a resource site near its home city and a neutral port on its coast. Only a port builds ships. A third island in the middle has no city and the two richest sites. The map seeds are ones you haven't seen.
- **Rules.** The rules are those of `configs/islets.toml`, except for the clock. The engine sends the rules at the start of each game, so read them from that message instead of writing them into your bot.
- **Time.** Your bot gets 60 seconds for every turn, and so does its opponent. There is no bank: time that a turn doesn't use is gone. This takes the place of the clock in SPEC §7, in the way the end of that section describes under "A seat off the clock".
  - The `TIME` line of each turn gives 60000 and a bank of 0. Go by that line.
  - The rules sent at the start of a game still hold the preset's numbers for the clock (`time_bank_ms`, `time_increment_ms`, `time_bank_cap_ms`). They don't apply.
  - A turn that runs past its 60 seconds is a missed deadline, which SPEC §7 covers: orders that arrive late aren't applied, and a bot that ends three turns in a row without its `END` forfeits.
  - A bot that crashes, hangs, or runs out of memory forfeits the game.
- **What your bot runs on.** In a league game your bot runs in a container of its own, made from this image: 2 CPUs, at most 2 GB of memory, no GPU, and no network. It starts each game in an empty working directory, so nothing it writes carries over from one game to the next.
- **Scoring.** Your bot's rating is an Elo estimate from the results of its games, on the league's scale. A draw counts as half a win. The reference bots' ratings are fixed on that scale: supply's is 138, forager's 605, and naval's 1000, and the four you can't see have 1277, 1582, 1668, and 1735. The five other programs were rated between about 1750 and 2400 when this was written.

## Working here

Build the runner once, if `target/release/bitbath` isn't there already:

```bash
cargo build --release
```

Play a game on the league's clock, and read how it went:

```bash
target/release/bitbath play --p1 submission --p2 "python bots/naval_bot.py" --config configs/islets.toml --map seed:7 --time 60
target/release/bitbath replay runs/<game>/replay.bbr --text
```

Each game gets a directory under `runs/`, with its replay and a working directory for each bot. The replay holds what your bot wrote to stderr, turn by turn.

Run a tournament of your own, to compare versions of your bot against each other and the kit's bots:

```bash
target/release/bitbath tournament --bot mine=submission --bot naval="python bots/naval_bot.py" --bot supply="python bots/supply_bot.py" --bot forager=target/release/forager_bot --config configs/islets.toml --seeds 1-10 --jobs 4 --time 60
```

- **`--time 60`** gives every bot the league's clock, in `play`, `tournament`, and `check` alike. Without it, a game is played on the preset's own clock, which gives 1 second a turn and a bank of at most 20 seconds. A bot that takes its minute loses its turns there.
- **`--config configs/islets.toml`** is needed too. Without it, these commands play the default game, which has other rules and another map.
- **A game lasts as long as its bots think.** The kit's bots move at once, so a game against one of them takes about as long as your bot's own turns: up to 300 of them, which is five hours if it uses its whole minute every time.
- **Games played at once share this container's CPUs.** In the league, your bot has 2 CPUs to itself.

`target/release/forager_bot` is built from `bots/forager_bot.rs`. Should you need to build it again:

```bash
rustc -O bots/forager_bot.rs -o target/release/forager_bot
```

`target/release/bitbath help` lists every command and option.

## What's in the kit

```
submission/     Your bot. This is the only directory that is submitted.
SPEC.md         The game's design: rules, protocol, time control.
STRATEGIC.md    The strategic ruleset: supply, ships, and the Islets map.
engine/         The game engine, in Rust. It is the final word on the rules.
runner/         The bitbath command: games, tournaments, ratings, replays.
kits/python/    The Python kit: protocol, game state, hex math, pathfinding,
                and a combat predictor that matches the engine. It knows the
                strategic rules.
bots/           Three bots that play this map, and a file they build on:
                  naval_bot.py     hauls wheat with wagons, ships its army to
                                   other islands, and raids with galleys.
                  supply_bot.py    hauls wheat and feeds its army, and builds
                                   no ships. Naval is built on it.
                  forager_bot.rs   a bot in one Rust file that doesn't use the
                                   kit. It is built already, as
                                   target/release/forager_bot.
                  vanguard_bot.py  fights on land. Supply is built on it. It
                                   doesn't know the strategic rules, and isn't
                                   in the league.
configs/        Rule presets. islets.toml is the one every game is played
                with. STRATEGIC.md and SPEC.md describe it by the others.
tests/vectors/  Test vectors for hex math, damage, vision, orders, supply, and
                ships, for checking a bot written without the kit.
```

## How strong the opposition is

Naval, supply, and forager all play in the league, and so do the four reference bots that aren't in the kit. These are their results against each other, in 40 games a pair: 20 maps, each played from both sides.

| Pair | Games won |
|---|---|
| the strongest three hidden reference bots against naval | 40 to 0 each |
| the fourth hidden reference bot against naval | 38 to 2 |
| the strongest three hidden reference bots against the fourth | 105 to 15 |
| naval against supply | 40 to 0 |
| naval against forager | 38 to 2 |
| forager against supply | 39 to 1 |

- **Results on this map are lopsided.** In 12 of the 21 pairs among these seven bots, one bot won all 40 games.
- **The reference bots don't use the clock.** All seven are hand-written heuristics. In 720 games each, none took a tenth of a second over any turn, so more time changes nothing about how they play.
- **The bots in `bots/` are for practice.** Beating them is where the work starts: a bot that beats only them is rated below its other nine opponents.
- **Beating naval in every game is the first real milestone.** Three of the hidden reference bots do that, and the fourth loses 2 games in 40.
- **A copy of naval scores what naval scores:** 2 wins in 160 games against the four hidden reference bots.
- **The hidden reference bots can be beaten.** None is close to perfect play.
- **The five other programs do use the clock.** On average four of them think for 14 to 41 seconds a turn. The fifth takes at most about 3. Each of the five is rated above every reference bot.

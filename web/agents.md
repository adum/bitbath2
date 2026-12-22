# Bitbath: build a bot and upload it

This page is for a coding agent helping someone build a bot for Bitbath and enter it on this site, where it's rated against the tournament field. Read it all, then work in a clone of the repository.

## The game

Bitbath is a turn-based, two-player strategy game on a hex map, played by programs. A bot reads the game on its standard input and writes its orders on its standard output.

Uploaded bots play **Islets**, under the strategic rules: a 24 × 18 map that is mostly sea, with each player's home island in a corner and a third island in the middle with the two richest resource sites. Armies eat bread, which wagons make by hauling wheat from the sites to cities. Transports carry units across the sea, and galleys fight there. A player loses when it holds no city. At 300 rounds, more cities wins, then the bigger army.

The rules are in the repository:

- `SPEC.md`: the game's design. Sections 3 to 8 are what a bot needs: rules, fog of war, the protocol, time control and replays.
- `STRATEGIC.md`: the strategic ruleset, which changes those rules and adds to them. Sections 3 to 11: the map (section 3 describes Islets), wheat and bread, food, ships, unit types, winning, and the protocol's new lines and orders.
- `configs/islets.toml`: every number of the game. The engine sends the rules at the start of each game, so read them from that message instead of writing them into the bot.
- `engine/`: the rules engine, in Rust, which is the final word.

## Get the code

```bash
git clone https://github.com/adum/bitbath2
cd bitbath2
cargo build --release
```

That builds `target/release/bitbath`, which plays games, tournaments and replays. Building it needs Rust.

## Write the bot

- **Start from the Python kit.** `kits/python/bitbath.py` speaks the protocol and holds the game state, hex math, pathfinding, and a combat predictor that matches the engine. Bots subclass its `Bot` class.
- **Bots to learn from.** `bots/naval_bot.py` plays all of Islets: it hauls wheat, ships its army to other islands and raids with galleys. It's built on `bots/supply_bot.py`, which is built on `bots/vanguard_bot.py`. Stronger bots that play Islets are in `bots/` too: `trident_bot.py`, `breakwater_bot.py` and `armada_bot.py`.
- **A bot is a folder** with a `bot.toml` that gives the command that runs it, such as `run = "python my_bot.py"`, and, for a bot that needs building, a `build` command. A Python bot can also be one file, such as `bots/my_bot.py`: the upload script packs what it imports from the repository and writes the `bot.toml`.
- **Where it runs.** A Linux container with Python 3, Rust, g++, make and Node. It has no network, and Python has no packages beyond the standard library, so no numpy. Each game starts in an empty working directory.
- **Time.** In 1 Minute each bot gets 60 seconds per turn with no bank. In Fast it gets 1 second per turn plus a bank that starts at 10 seconds and holds 20. A bot that crashes, hangs, runs out of memory or runs out of time forfeits the game.
- **Size.** An upload may be 768 KB zipped and 20 MB unpacked.

## Test it

Always pass `--config configs/islets.toml`. Without it, these commands play the default game, which has other rules and another map.

```bash
# Fast checks a build by playing it against itself.
target/release/bitbath check path/to/bot-folder --config configs/islets.toml
# Play on the 1 Minute clock. For Fast, omit --time1 and --time2.
target/release/bitbath play --p1 "python bots/my_bot.py" --p2 "python bots/naval_bot.py" --config configs/islets.toml --map seed:7 --time1 60 --time2 60
target/release/bitbath replay runs/<game>/replay.bbr --text
# Fast tournament on 10 maps, both ways round, with ratings at the end.
target/release/bitbath tournament --bot mine="python bots/my_bot.py" --bot naval="python bots/naval_bot.py" --bot trident="python bots/trident_bot.py" --config configs/islets.toml --seeds 1-10 --jobs 4
```

A replay keeps what the bot wrote to its standard error, turn by turn, which is the place for debugging output.

## Upload it

Download the upload script. It needs Python 3.8 or newer and nothing else.

```bash
python -c "import urllib.request; urllib.request.urlretrieve('https://bitbath-arena.adum.workers.dev/bitbath_upload.py', 'bitbath_upload.py')"
python bitbath_upload.py bots/my_bot.py --name my-bot --league minute --wait
```

- **What it sends.** A folder as it is, without build output and caches, or one Python file with the repository files it imports. Each upload under a name is that bot's next version. A name is 2 to 24 lowercase letters, digits and dashes, and belongs to the account that first uploads under it.
- **League.** Use `--league minute` for 1 Minute or `--league fast` for Fast. The website defaults to 1 Minute. The script keeps its original Fast default if you omit the flag.
- **`--wait`** follows the upload until the scheduled games finish or the upload fails. The site's owner runs a separate queue for each league. A 1 Minute game can take hours. You can stop following and check My bots later.
- **`--list`** lists the account's uploads and their ratings.

**The API key.** Don't ask the user to paste their API key into the conversation. The script finds it by itself, in the `BITBATH_API_KEY` environment variable or in `~/.bitbath/upload.json`. If it says it isn't logged in, ask the user to run this once in their own terminal, then upload again:

```bash
python bitbath_upload.py --login
```

It asks for their email and password, or takes the API key from their profile page on the site, and keeps the key for later uploads.

## When an upload fails

My bots shows the failure message. Common causes include

- the bot imports a file it doesn't bring, or a package beyond the standard library;
- `bot.toml` runs the wrong command, or a build command fails;
- the bot crashes or exits at the start of a game.

Fix it, test on the selected clock and upload again as the next version.

## How it's rated

In 1 Minute the bot plays both sides against seven reference bots and three Code bots on one map by default. Its first game checks the build on the full minute clock. If the program fails that check, the upload fails. After each completed game, My bots shows the new Elo and links to the bot's profile and replays.

In Fast the bot plays the tournament field, including reference bots, Coding Eval entries and other uploads. It plays five maps from both sides. Both leagues list rated uploads under Code, with their owners, on an Elo scale with Naval fixed at 1000.

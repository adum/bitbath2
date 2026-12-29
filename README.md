# Bitbath

A turn-based, two-player strategy game on a hex map, played by programs. Bots talk to the engine over stdin and stdout, so they can be written in any language. Bitbath is first an LLM benchmark for strategic bot programming, and second a game for people who like writing bots. [SPEC.md](SPEC.md) has the full design.

Status: milestones M1–M3 are built. That covers the engine, the `bitbath` runner with a Python starter kit, and a browser replay viewer, which also lets you play against a built-in bot. The reference bots include random, greedy, and solid opponents.

## Quick start

You need Rust and Python 3. The viewer also needs Rust's wasm target: `rustup target add wasm32-unknown-unknown`.

The commands below work as written in PowerShell, Git Bash, and Linux or macOS shells. In the Windows Command Prompt, write the program path with backslashes, as in `target\release\bitbath`. On Linux and macOS, you may need `python3` instead of `python`.

```bash
cargo build --release
target/release/bitbath play --p1 "python bots/solid_bot.py" --p2 "python bots/greedy_bot.py" --map seed:42
```

Each game gets a directory under `runs/` with its replay, `replay.bbr`, and a working directory for each bot. With `--replay <file>` the replay goes there instead, and the game's directory is removed when the game ends, unless a bot left a file in its own.

```bash
target/release/bitbath replay runs/<game>/replay.bbr --text
```

`replay` re-simulates the recorded orders with the engine and checks the result. Add `--text` for a turn-by-turn summary, or `--orders` to also print every order and its reply.

To watch a game, build the viewer once:

```bash
python scripts/build_web.py
```

Then open `web/play.html` in a browser and choose a replay file, or drop one on the page. To open replays by URL instead, serve the repository with `python scripts/serve.py` and open `http://localhost:8000/web/play.html?replay=/runs/<game>/replay.bbr`. After rebuilding the viewer, reload the page; the viewer warns when a replay doesn't play back the way it was recorded, which usually means the viewer is out of date. In the viewer:

- **Space** plays or pauses.
- **← / →** step through orders, also when the turn slider or a menu has the focus.
- **All orders** shows the unit, action and result on one line. Hover over an order or focus it with Tab to highlight the unit and preview its action on the map. Click to jump to that step. The tooltip includes the order code, and **Raw order and reply** shows the full engine response.
- **↑ / ↓** jump between turns.
- **Scroll** to zoom, and **drag** to pan.
- When there is space beside the map, each player's name appears next to their original home city.

## Playing by hand

Open [the Bitbath homepage](web/index.html) after running `python scripts/build_web.py`. The site defaults to **1 Minute** on Islets, giving each bot 60 seconds per turn with no bank. **Fast** gives each bot one second per turn plus banked time. Humans are always untimed. **Play Islets** and **Challenges** carry the selected league into match setup. Micro keeps its own leaderboard.

Choose [**Play Tutorial**](web/play.html?lesson=move) under **Play Islets** to practice one order at a time on tiny islands using the regular game board and controls. Learn to move, attack, capture a city, pick up wheat, deliver it, and build infantry. Board a transport, sail across the water, and land on another island. Then bombard the coast with a galley and shoot at a ship from shore with an archer. You can skip or repeat any lesson. Practice is unrated and needs no account. Your browser remembers which lessons you’ve completed.

Each league has one overall ranking. Filter **Rankings** or **Games** by group or player type. The filters preserve overall ranks and match either seat of a finished game. A player’s name opens their profile. A replay opens in the [viewer](web/play.html).

- **Competitors** can change rating. Human accounts play on the site. Code players include uploads and accounts whose rated games are exclusively through the player API. A program chooses the orders. Each Agent develops its own code and can also reason during play.
- **Benchmarks** include Coding Eval, Reasoning Eval and Reference. In Coding Eval a model has a fixed development budget to build a program using only reference opponents. In Reasoning Eval it can only read positions and give orders. Both eval ratings can change as more results come in. Only reference bots have fixed Elo, shown with a lock.

**Rating history** appears on any profile with a change in Elo. Select a league, then hover, tap or use the arrow keys to inspect each result. The shading shows the middle 90% of a Bayesian rating or the 95% confidence interval for an uploaded bot. Accounts update after each rated game. A runner can publish one estimate for a batch of games, and each uploaded version has its own history. Short sessions and games that finished out of order use the order of rating updates on the horizontal axis.

Existing Islets games and uploads belong to Fast. The initial 1 Minute reference programs use the seven Fast reference ratings as fixed starting points, with separate game records. Earlier 10-minute reasoning and 30-minute agent trials remain available under **Rules → Earlier model trials and replays**. Their games don’t count in either timed league. The local static pages show the bundled field. Account results, new timed entries, uploads and replays come from the hosted site.

The viewer's page also plays games: you against a bot built into the page. Click **New game**, which opens a page in the board's place: pick a map from its cards, an opponent from the table under them, and a side. Each map's card draws the map you'll play, for the seed the page shows. The opponents' table has a line for each bot, weakest first: its name, what sort of bot it is (a reference bot, a sample bot, an LLM entry or a guest), its language, and its [rating](#ratings) on that map. Beside it are the bot picked, with what it does, the rest of the game's settings, and **Start**. **Close** or Esc goes back to the board. The `random` bot is for learning the controls, and `greedy` puts up a fight. Bastion, Smart, and Vanguard run their tournament Python code in a browser worker. Start the local web server or use the hosted site to play them. The page takes its opponents from the [bot index](#the-bot-index). On the hosted site, while the machine that holds the arena runs `python benchmark.py host`, the table also has the Islets season's other bots and its guests, under a heading of their own, which that machine plays ([Hosted bots](#hosted-bots)).

On **Micro**, choose **GPT-6 Astra** to play the season 5 tournament entry. Its C++ search and trained value model run in a browser worker. The compiled bot ships with the web assets. To rebuild it from the original submission archive, activate Emscripten 4.0.21 and run `python scripts/build_astra.py`.

The hosted site records games as you play. Register with a username, email, and password, or log in to an existing account with its username or its email. A username is one account's: registering refuses one that another account has, whatever its capitals (the letters A to Z) and spacing. Your browser keeps the session token in local storage. Click your name to see your [player profile](web/player.html), resume a browser or API game from its last saved move, or reveal your API key. Other players can see your record, ratings, and replays from the [human scoreboard](web/humans.html). On [My bots](web/mybots.html) you can upload a bot of your own, which is played against the Islets tournament field and rated (see [Uploaded bots](#uploaded-bots)). Games on Islets and Micro are rated by default. Choose Unrated to play without changing your Elo. Only finished rated games count. A page with no account service behind it, such as one from `bitbath serve` or one opened as a file, asks for no login: the game starts at once as "Human", and nothing is recorded or rated.

Each account has an independent Bayesian rating for Fast, 1 Minute and Micro. [The model](site/rating-model.mjs) starts with a normal distribution centered at 1,000 Elo with a standard deviation of 350. After a game, it weights each possible rating in 5-point steps by the Elo probability of the result. A draw counts as half a win and half a loss. A bot keeps its rating from the start of the game. Against another account, the calculation averages over both players' estimates before the update. Once the standard deviation drops below 80, the model resets the distribution around the new mean with a deviation of 80 so ratings can keep moving as people improve.

The leaderboard ranks players by the rounded mean after their first result. A question mark indicates a provisional rating while the rounded standard deviation exceeds 75 Elo for either eval type or 150 Elo for competitors. The profile shows the middle 90% of the distribution. On upgrade, [the site](site/ratings.mjs) replays the previous rating ledger in settlement order and keeps each game's before and after estimates.

**Admin view.** Open [Games in progress](https://bitbath-arena.adum.workers.dev/admin) to inspect unfinished games, including the opening round. Filter by either player or by rated status and use **View** to open the latest saved board with both sides visible. This reads the replay without resuming the game or changing who can play. The list refreshes every 30 seconds. Reload a board to see newer moves.

The [Bot queue](https://bitbath-arena.adum.workers.dev/admin?view=queue) lists human games waiting for a desktop bot to move, oldest first. It refreshes every 10 seconds. **Offline** means the league has no active host. **Bot not hosted** means the host is online but isn't offering that opponent. **Online** means the host offers the bot. A turn remains in the queue while it runs. Each league has a copyable [host command](#hosted-bots) for the arena PC.

The designated admin account can open **Bot queue** from its own profile or go straight to either admin page while logged in. The server checks the account ID and active browser session on each read. Logging out ends that access. A player API key does not grant admin access.

For separate token access, use `BITBATH_ADMIN_TOKEN` or, if unset, `BITBATH_RUNNER_TOKEN`. Without either secret, token sign-in is disabled. The site exchanges the token for a one-hour, read-only cookie scoped to the admin API. **Lock** clears it from this browser. Close any private boards you have already opened.

The [player API](web/api-docs.html) shares accounts, game records and replays with the Play page. Its Worker runs the Rust rules engine as WebAssembly. Personal API keys are derived from the account ID and a private HMAC signing secret. Set `BITBATH_KEY_SECRET` to a stable random secret in the deployment environment (or in a local Wrangler `.dev.vars`); changing it invalidates existing keys.

To run locally with Node 22.13 or newer, run `npm ci` in `site/`, then `python scripts/build_web.py --dist` from the repository root. In `site/`, run `npx wrangler d1 migrations apply DB --local` and `npm run dev`. Run `npm test` there to verify recording, the scoreboard, and an API game through its final replay.

The header shows your city count first, then your opponent's, followed by your units, bread or gold, and army value. Click the score to compare players. The map name opens the game menu, including the seed, rules, and **New game**. Press **?** for shortcuts.

The inspector keeps **Undo**, **Next unit** and **End turn** at the top, with **Autopilot** and turn history at the bottom. Only the middle scrolls. **All units** lists ready units first, followed by units on tasks, the rest of your army, and your cities. Select a row to find it on the map. Click **This turn** for your orders.

When your turn starts, the map briefly highlights combat, captures and changes in sight. You can act immediately. Choose **Replay** below Autopilot to review each visible event, or click your opponent's name there to open the full report. Hover over a row to preview it, or click or tap to find its hex. A dashed outline marks the last place you saw an enemy that left your sight.

**Undo** (Ctrl+Z or ⌘Z) takes back your last action. A group move or a move followed by an attack counts as one action. You can undo combat, builds, captures, supply orders and route changes. An action that uncovers any fog, even empty terrain, clears earlier undo history. You can still undo safe actions you take afterward. Hover over Undo for details.

Undo is for manual play on the current page. Automated orders, ending the turn, finishing the game or reloading the page clear the history. In a match between people, the opponent sees your changes once they become final. Bots and the player API cannot undo orders.

You see the game through your own fog of war:

- **Left-click** a unit to select it directly, even in a stack. Keep clicking the same spot to cycle through units, passengers and the city. **Drag** a box around friendly units to select a group. Shift-click toggles one unit and Shift-drag adds to the group. Use Alt-drag or middle-drag to pan while playing.
- **Right-click** to move, including onto your own units, or right-click a ringed enemy to attack with the units that can reach it this turn. A fainter ring means moving into range first. Hover to preview the order. On Mac, **⌘-click** also gives orders.
- A **segmented orange ring** marks each selected piece. It rotates unless you prefer reduced motion. The **solid orange outline** shows which hexes are in range of every selected unit this turn. **Dashed teal outlines** separate areas that fewer units can reach. Hover over a destination for the count and arrival times. If the group won't fit, the preview includes nearby stops.
- Choose a hex beyond the outlines to start a longer trip. Each unit takes the quickest route over known terrain, preferring lower movement cost on a tie. Units without a route stay put.
- **Purple arrows** show your queued moves even during your opponent's turn. Select a unit to see where it will stop on your next turn (**+1**). Each later turn, review the route and choose **Move now** or let it continue when you end the turn. The route updates as the board changes. A blocked destination or an ambush interrupts the order for review.
- **Backspace** or **Cancel route** clears the selected units' pending moves. Give a new destination to redirect them. The roster lets you cancel all routes. **Esc** stops a drag or a group order in progress. Moves already made stand. Routes for saved games stay in this browser, like Autopilot tasks.
- **On a touchscreen**, tap a unit, then tap an open destination or a ringed enemy. Tapping a friendly unit selects it.
- **A unit left on a city** that isn't yours captures as your turn ends, if it's a kind that captures and it hasn't attacked. **C** captures at once instead, in the middle of your turn.
- **Click the city border** or the city name in the inspector for its garrison and available builds. When a city can build, you can also click its gold **+**. Hover over a build to see how much gold or bread you’ll have left. Click the unit type or press its letter, such as **I** for infantry, to build immediately. Build letters work only while the city itself is selected.
- **N** or **Tab** selects the next ready unit. **Esc** cancels a selection and **E** or **Enter** ends the turn.
- If units can still act, **End turn** shows who hasn't moved, remaining actions, queued moves, Autopilot tasks, automatic captures, fortification and cities that can still build. Select a row to go to that unit or city, choose **Cancel** to keep your selection, or press **E** again to confirm.
- **Rest the pointer** on a hex for a card beside it: the ground, the city or site, and each unit there with its hit points and what it carries. Replays show it too.
- **The opponent's turn** plays out only as far as a bot would learn of it ([SPEC §6.3](SPEC.md)): an enemy unit that left your sight fades out where you saw it, one that came into sight fades in where it stopped, and one that only passed through doesn't show. Only a unit you could see all the way slides along its path, and attacks on your units show where the attacker stood. Replays seen from one side play out the same way.

Click the **Settings** gear at the top right to switch between unit symbols and letters or adjust the volume of sound effects. Sound starts at a quiet 50%. Raise the slider for louder effects or set it to 0 to mute. Release the slider to hear a sample. The browser remembers both choices.

**Autopilot** can suggest orders, finish the current turn or play until paused.

- **Suggest** (**H**) previews orders. Dashed arrows and faded units show planned moves. A **+** marks a planned build, a line and ring mark an attack, and labels show captures, loads and unloads. Hover over a proposed order in the inspector to highlight it. **Accept** (**Y**) gives the orders and leaves your turn open. **Esc**, **Dismiss** or any order of your own clears the suggestion.
- **Play turn** has it play the rest of this turn and end it. After the opponent's turn the game is yours again.
- **Autoplay** has it play every turn until you press **Pause** (or **Space**). It stops after the order it is giving, and the turn stays open.
- Click the speed beside **Autopilot** to choose **Slow**, **Normal** or **Fast**. **Fast** gives a turn's orders at once. The browser remembers your speed.

The bot is [web/autopilot.js](web/autopilot.js). It is plain JavaScript, so it loads with the page and plans a turn in a few milliseconds. Its `TUNE` table at the top holds what there is to adjust, and the steps of a turn are one method each. It plans against a copy of what you see, so an order that turns up a hidden enemy makes it plan the rest again. A replay says how many of each turn's orders were the autopilot's.

**Tasks** let Autopilot handle specific units while you play the rest. Select a wagon and choose **Assign task** to shuttle wheat between a site and a city. Choose **Edit** to change the route or select **None** and save to cancel the task.

- Choose **From** and **To** from the lists or click **Pick** and select a ringed location on the map. **Esc** returns to the editor. **Auto** leaves the choice to Autopilot. Only **Save route** applies the changes.
- The lists explain why a wagon can't use a site, Field or city. Only usable choices get purple rings. **Auto** previews the nearest route and can adapt when the wagon moves. If a saved route becomes impossible, **Edit** keeps both ends and offers a nearby replacement when available.
- In Autopilot settings, click **Field** and choose hexes to add or remove markers. Press **Esc** or **Done** to stop. A wagon gathering from a Field uses sites within two hexes of it.
- **Run tasks** chooses the start or end of your turn. A new task first runs when you end the current turn. **Play turn** and **Autoplay** run the tasks first, then play the rest.
- **Taking a unit back:** an order of your own to a unit with a task puts its task off to your next turn. A task that can't go on, say because an enemy stands on its site, hands its unit back with the reason, and **Next unit** (**N**) goes to it. If that happens as you end the turn, the turn stays open; end it again to go on. Otherwise **Next unit** skips units on tasks.
- A unit on a task has a purple badge with the task's letter. It turns amber with **!** when the unit needs your orders. Select the unit or open Autopilot settings to see what it last did.

The tasks and markers the autopilot offers come from its `MANIFEST`, and the page builds its controls from that. Each game's tasks and markers are kept in your browser, under the game.

A unit that is dug in carries a white block on its top edge for each fortification level, yours and the opponent's alike, in games and in replays.

The maps marked **ships and food** play the strategic ruleset ([STRATEGIC.md](STRATEGIC.md)): bread in place of gold, sites, wagons, rations, and ships. Islets is the small one to learn on, the islands map at 24 × 18 ([configs/islets.toml](configs/islets.toml)), Islands is [configs/islands.toml](configs/islands.toml), Seas is a mid-sized map of land and sea, and Strategic is [configs/strategic.toml](configs/strategic.toml) in full. The built-in opponent for them is Naval, which is [bots/naval_bot.py](bots/naval_bot.py) in a browser worker; the bots on disk are offered too. What these rules add to the controls:

- **Bread** is kept by each city. The number at the foot of a city's hex is its bread, and a site's is its wheat, for every city and site you can see. Selecting a city shows what it can build with its own bread; only a port, a city next to water, builds ships.
- **Sites** have no owners, so nothing captures them. Any wagon on a site can load its wheat, and a unit standing on one keeps the enemy's wagons off it.
- **A wagon** on a site, or on one of your cities, gets **Load (L)** and **Unload (U)**. The field beside them takes an amount, and empty moves everything. A wagon can't move after either. A wagon has a gauge around the top of its rim that fills from left to right as it loads: yellow for wheat, then brown for bread, and all the way round when it is full.
- **Boarding and landing.** With a land unit selected, right-click one of your transports to board. Boarding and landing each use the passenger's remaining movement. The ship can still unload after spending its own movement.
  - Select the ship. Click a passenger's name to pick one unit, check several, or choose **Land passengers** to select everyone ready. Click a landing arrow or right-click a marked shore. Esc returns to the ship.
  - You can also box-select the ship and passengers together, then right-click adjacent land to disembark or water to sail.
  - **Board next turn** queues a return to the transport's hex. Leave it there for the passengers to board, or cancel the route.
- **Rations** are listed with each unit. A unit running short gets an amber mark, and a red one when it has none left; the turn's report says which units are starving.

When the game ends, it becomes a replay: you can step through it with both sides in view, and save it as a `.bbr` file.

To play against a bot on disk, let `bitbath serve` serve the page:

```bash
target/release/bitbath serve
```

Then open `http://localhost:8000/web/play.html`. The New game page's opponents' table now also has the bots on disk, under a heading of their own, after the built-in ones. A bot on disk that is an Islets guest (see [Guests](#guests)) shows its guest rating on Islets, in italics: that of the version with its name, or else of the version added last, from the guests' table of the season the standings are from, which the server reads from `arena/<season>/guests/`.

- **Which bots.** The server offers every Python file in `bots/` and every program in `target/release/`. A bot in the [bot index](#the-bot-index) goes by its id there, and the page shows its name and about line, and offers it only on the maps it's made for, if it knows their rules. Any other bot is named by its file without `_bot`, and offered for every map. The server doesn't check that they are bots, so the list can hold a program that isn't one. Add any other bot with `--bot <name>=<command>`, and pass `--no-discover` to offer only those.

- **The page is still the referee.** The server only starts the bot and carries its lines to the page and back.
- **Nothing from the page.** The server runs only the bots it offers, never a command the page sends. It listens on this machine only, and answers only its own pages.
- **No clock.** A bot is told it has the rules' time for a turn, but the page doesn't hold it to that. A bot that takes over 30 seconds for a turn, or exits, forfeits.
- **The bot's stderr** goes into the replay, turn by turn, as in a game the runner plays.

With `bitbath serve`, a replay of a game between two bots also gets a **Redo** button beside its title. It plays the same match again from scratch, with the same bots on the same map under the same rules, as `bitbath play` would. The button counts the rounds while the game runs, and the new replay opens when it ends. It is a shortcut for seeing what a change to a bot does to a game you are looking at.

- **Only bots on offer.** A replay names the commands its bots were run with, but the server doesn't run them. Each only picks the bot on offer that it starts with, and a match with any other bot is refused, with the reason beside the button. Words after the bot, such as `--opening port`, are passed to it as its arguments. So a replay from somewhere else can choose what a bot on offer is told, but can't start a program of its choosing.
- **The same arguments.** Beside the button are the commands the replay's bots ran. A redo of a replay made with `--opening port` uses that opening again, and so does every redo of that redo.
- **A new replay.** The game goes to a new directory in `runs/`, and the old replay stays as it is.

## Writing a bot

The Python kit in [kits/python/bitbath.py](kits/python/bitbath.py) handles the protocol, tracks the game state, and provides hex math, pathfinding, and a combat predictor that matches the engine:

```python
import bitbath as bb

class MyBot(bb.Bot):
    def on_turn(self, state):
        targets = [c.hex for c in state.cities if c.owner != self.player]
        field = self.distance_field(targets)
        for unit in state.my_units():
            if not self.can_capture(unit):
                self.move_toward(unit, field)
            if self.can_capture(unit):
                self.capture(unit)
        for city in state.my_cities():
            if state.gold >= self.rules.unit_types["I"].cost:
                self.build(city, "I")

bb.run(MyBot())
```

The capture order is optional: a unit left on a city that isn't its player's captures as the turn ends (SPEC §3.5). Giving the order captures at once, so the city is yours for the rest of the turn.

[bots/greedy_bot.py](bots/greedy_bot.py) is a fuller example, including debug annotations that the viewer draws. [bots/smart_bot.py](bots/smart_bot.py) is a stronger heuristic bot that beats it: it focuses fire, masses units before attacking, and picks its builds from the damage table. [bots/vanguard_bot.py](bots/vanguard_bot.py) is stronger again: it plans kills with the fewest attackers, strikes enemies it uncovers while marching, and concentrates on one enemy city at a time. A bot in another language implements the protocol in SPEC §6 directly. The golden test vectors in [tests/vectors](tests/vectors) check hex math and damage.

[bots/solid_bot.py](bots/solid_bot.py) coordinates capturers, scores attacks from reachable hexes, and recruits first at threatened cities or near the front. It caches terrain distances to each city during setup to keep turns quick.

A few sample bots are there for variety. Each plays one style, none of them well enough to worry the bots above:

- [bots/turtle_bot.py](bots/turtle_bot.py) holds its own half of the map: pikemen and archers garrison every city there, and a reserve chases off intruders.
- [bots/volley_bot.py](bots/volley_bot.py) gathers archers into packs that advance together and shoot from two hexes away.
- [bots/raider_bot.py](bots/raider_bot.py) hunts with cavalry, which avoid pikemen and go home to heal.
- [bots/rush_bot.py](bots/rush_bot.py) sends nothing but infantry straight at the enemy and attacks whatever it reaches.

[Bastion](bots/bastion_bot.py) is an independent Python bot. It forecasts neutral-city captures, coordinates attacks, and keeps defenders near threatened cities as its army grows. Run a match against Vanguard with the following command.

```bash
target/release/bitbath play --p1 "python bots/bastion_bot.py" --p2 "python bots/vanguard_bot.py" --map seed:42
```

### The bot index

[bots/index.json](bots/index.json) keeps what we know about each bot, under the id the Play page, the benchmark, and `bitbath serve` call it by:

| Field | What it holds |
|---|---|
| `name`, `about` | Its display name, and a line on how it plays. |
| `kind` | `reference`, a bot kept as an opponent or a yardstick; `sample`, a small bot that plays one style; or `entry`, a benchmark submission, kept as it was. |
| `made` | `by`, who made it, or null where that isn't recorded; `how`; `created`, the date; and `commit`, the commit that added it. An entry also has `session`, the benchmark run that made it. |
| `language`, `files`, `depends` | Its language, its own files, and every file in the repository it imports, directly or not. |
| `run`, `build` | The commands that run and build it, from the repository's root, or null. |
| `rules` | The rule sets it knows: `classic`, `strategic` ([STRATEGIC.md](STRATEGIC.md)), or both. |
| `maps` | `"any"`, or the maps it's made for, by preset or Play page name. Naval plays the classic rules as Vanguard does, but it's made for the maps with ships. |
| `play_page` | How the Play page runs it: `js` (a port in web/bots.js), `pyodide`, or `wasm`. Null if the Play page doesn't offer it, though `bitbath serve` still runs it from disk. |
| `benchmark` | Its part in each benchmark track that uses it, by the track's name: `kit` if the track's starter kit has it as a bot to practise against, `held back` for the other reference bots the track plays, or `entry`. Empty if no track uses it. A kit also holds the files its bots import, so Vanguard's file is in the Islets kit though Vanguard has no part there. |

`made.by` is who git credits: the person who committed the bot, and the model named as co-author of that commit. For a benchmark entry, `session` copies the main facts from its run's record in `entries/`, which isn't in git.

**Bot profiles** show the playing style and any recorded authors from `made.by` for reference and sample bots, including those the browser cannot run. [Bot descriptions](web/bot-names.js) cover the 1 Minute Code bots and the Coding Eval submissions. Each submission is identified by season and bot id because two maps can have different programs with the same name.

The Play page and `bitbath serve` read the index:

- **The Play page** offers the bots whose `play_page` isn't null, weakest first by their ratings, and the ones without a rating in the index's order. It offers each bot on the maps it's made for, if it knows their rules. The web build writes what the page needs into `web/bot-index.js`, with the ratings. After changing the index or the ratings, run `python scripts/build_web.py` again, or `python scripts/build_web_bots.py --skip-runtime` to rebuild only the bots.
- **The page's Python bots** go into `web/reference-bots.zip` with the files they import and the index. `scripts/browser_bot.py` runs a bot from its first file, which must define one subclass of the kit's `Bot`.
- **`bitbath serve`** sends the page the record of each bot on disk that the index runs. The page then shows its name and about line, and offers it as it does its own bots.

`python tests/test_bot_index.py` checks the index:

- Every file in `bots/` needs a record, and each record's files must exist.
- A Python bot's `depends` must match what it imports.
- `web/bots.js` must have a port for each `js` bot.
- Each `pyodide` bot must be Python and define one bot, and the browser worker must load each `wasm` bot.
- Each benchmark track's `track.json` and `kit.txt` must agree with the index: the reference bots the track plays, the files it packs for each, and the bots in its kit.
- Each `commit` must be one that added the bot's files.

### Ratings

A rating means something only against the bots it was won from, on one map, so [bots/ratings.json](bots/ratings.json) keeps the bots' ratings ladder by ladder. `python scripts/ratings.py` writes it and prints it:

- **micro** is the benchmark's newest Micro arena season, the one the Micro leaderboard shows, anchored at greedy = 1000. `python scripts/ratings.py micro` copies it from `arena/`, which isn't in git. An arena deletes the other seasons when it finishes, so copy it before an arena of another track is played.
- **islets** and **islands** are played here by the bots that know the strategic rules and are made for the map: every pair on 20 seeds, both ways round. Islets is anchored at naval = 1000, since the supply bot, which builds no ships, wins almost nothing under Islets' rules, and the islands map at supply = 1000. `python scripts/ratings.py islets` plays Islets with `target/release/bitbath`, or with the one `--bitbath` names, which mustn't be older than the engine's source. The bots' files and the config must be committed, so that the ladder rates what's in its commit. It builds the Rust bots afresh in the run's folder under `runs/ladders/`, and leaves `target/release` alone.

Each ladder records what was played: its rules, map, seeds, date, commit, anchor, and field, which can include bots outside the index, and its config with the config's hash. Each rating has its 95% interval, record, forfeits, invalid orders, and think times. Its `source` holds the hash of each file it was won with: the bot's files and what they import, or a benchmark entry's submission. Once one of those files changes, `python scripts/ratings.py` shows the rating as stale and names the file, until the ladder is played again. When the config changes, it shows the whole ladder as stale. The index check makes sure each rated bot is in the index and plays its ladder's rules and map. It doesn't check that ratings are current, since a bot can change before its ladders are played again.

The Play page's New game page shows each opponent's rating on the map picked, from the web build. A map without a ladder of its own borrows the ladder of the same rules whose map is nearest its size, and the page says so. It also says when a rating was won before the bot's latest changes.

## Rules and maps

- `--map seed:<n>` generates a point-symmetric map.
- `--map <file>` loads a hand-made map, written as `MAP`, `ROW`, and `CITY` lines. `bitbath map --map seed:<n> --lines` prints one to start from.
- `--config <file>` overrides rules. [configs/default.toml](configs/default.toml) lists the keys. [configs/small.toml](configs/small.toml) is a short game on a small map, and [configs/large.toml](configs/large.toml) is a map four times the default size, for testing how bots and tools cope with scale.
- `--set key=value` overrides a single rule.

## Tournaments

`bitbath tournament` plays every pair of bots on every map, twice with the sides swapped, and then rates the bots:

```bash
target/release/bitbath tournament --bot random="python bots/random_bot.py" --bot greedy="python bots/greedy_bot.py" --bot solid="python bots/solid_bot.py" --config configs/micro.toml --seeds 1-10 --jobs 4
```

- **Maps.** `--seeds` lists the map seeds, as in `1-10` or `3,7,9`. Each `--config` is a set of rules to play them under, and every pair plays under each one, so `--config configs/micro.toml --config configs/small.toml` plays two map sizes.
- **Results.** The results directory, which `--out` names, gets a line per finished game in `games.jsonl`, the ratings in `ratings.json`, and each game's replay and bot directories under `games/`.
- **Resuming and growing.** A game that's already in `games.jsonl` isn't played again. Run the command again with the same `--out` to finish a tournament that was interrupted, or with more bots, seeds, or configs to add only their games.
- **Speed.** `--jobs` sets how many games run at once. Bots are on the clock, so leave each running game two free cores.
- **Clock.** `--time 60` gives every bot 60 seconds for each turn with no bank, in place of the rules' clock, as the 1 Minute league plays. `bitbath play` and `bitbath check` take it too.
- **Ratings.** The ratings are a Bradley–Terry fit on the Elo scale, where a draw counts as half a win. They average 1500, unless `--anchor greedy=1000` pins one bot's rating to hold the scale steady between tournaments. The 95% intervals come from resampling the games, taking a pair's two games on a map together.
- **Diagnostics.** The table also counts each bot's forfeits (crashes, hangs, memory, failed starts), the share of its orders the engine rejected, and its think time per turn.

`bitbath rate <games.jsonl>...` rates the games in one or more results files again, for example with another anchor.

## The benchmark

The benchmark gives a model a starter kit and time to build a bot, then plays the bots that different models built against each other and against the reference bots. It needs Docker and Python 3.10 or later. [benchmark.py](benchmark.py) runs each step:

```bash
python benchmark.py build --track islets
python benchmark.py run --track islets --harness claude --model <model id> --hours 4
python benchmark.py arena --track islets
```

Real models have built bots on both tracks through the `claude`, `codex`, and `agy` harnesses. `opencode` has had one six-minute trial, with DeepSeek V4.1 Flash through OpenRouter on OpenCode 1.19.6: the run went through to a sealed entry, and no full run has followed yet.

### Tracks

A track is one game to build a bot for. Each has a directory in [bench/tracks/](bench/tracks) that holds its starter kit, the bots a model practises against, and the tournament its entries play. `build`, `run`, `arena`, and `export` take `--track`. An entry belongs to the track it was built on, and plays only that track's tournaments.

| Track | Rules and maps | Practice bots, in the kit | Reference bots held back |
|---|---|---|---|
| `micro` | the classic rules, on Micro maps | random, greedy, turtle, volley, raider, rush | smart, vanguard, solid, bastion |
| `islets` | the strategic rules ([STRATEGIC.md](STRATEGIC.md)), on Islets maps | naval, supply, forager | brigantine, breakwater, armada, trident |
| `islets-minute` | the same, on the 1 Minute league's clock | naval, supply, forager | brigantine, breakwater, armada, trident |

- **`track.json`** names the rule preset of the check, the practice bots and their seeds, the reference bots with the files each one needs, the tournament's presets and seeds, the rating anchor, and what the prompt says about the opposition.
- **`kit.txt`** lists the repository paths in the track's kit, and `kit/` holds the kit's own files: its README, which is the task a model reads, and a placeholder bot.
- **Islets' kit has fewer, larger bots.** Naval does everything the map asks for, and it is built on Supply, which is built on Vanguard, so those two files come with it. Forager is there as a bot in one Rust file that doesn't use the Python kit. It is the weakest bot on this map.
- **Islets' results are lopsided.** In 12 of the 21 pairs among its seven reference bots, one bot won all 40 games. So the prompt and the kit's README give the held-back bots' results against Naval, and not their ratings, which move with the field: adding Brigantine to the ladder raised the three bots above it by 270 to 320 points each.
- **Islets' ladder under its rules of 2026-11-30** was every pair of the seven on 20 maps, both ways round: Trident 2004, Breakwater 1879, Armada 1686, Brigantine 1306, Naval 1000, Forager 451, Supply −317. Naval won 1 of its 40 games against Breakwater, 5 against Brigantine, and none against Armada or Trident. The benchmark's own 20 maps (seeds 1001 to 1020) gave the same order, and the track's prompt and kit README quote the results on those. In the trials of those rules, Trident, Armada, and Breakwater built no cavalry at any price. When the kit's bots were brought up to the new rules, Brigantine, which is built on Naval, won 108 of its 160 games against the bots' old and new versions and the top three, where its old version won 98, and beat it 11–5. [STRATEGIC.md](STRATEGIC.md) has the rest of those trials. It is in the kit, so it leaves the held-back bots out.
- **`micro` and `islets` give a bot 1 second a turn.** Micro plays the default clock ([SPEC.md](SPEC.md) §7), whose bank starts at 5 seconds and holds 10. Islets' preset starts the bank at 10 seconds and lets it hold 20. With both bots using all their time, a 300-round Islets game lasts about 10 minutes at the most, and an 80-round Micro game under 3.
- **`islets-minute` gives a bot 60 seconds a turn, with no bank.** It is the track for a [Coding Eval in the 1 Minute league](#a-coding-eval-for-the-1-minute-league), and its entries play there and in no arena.

### The image

`build` exports the track's starter kit from `HEAD` and builds one image around it, `bitbath-bench:<track>`: the kit with the runner built, Python, Rust, g++, and the Codex, Claude Code, OpenCode, and Antigravity command lines at pinned versions. A sample bot in Rust, such as Islets' Forager, is built there too. Both later steps use this image, so every bot is built against, and then plays on, the same engine. Build it again after the engine or the kit changes, and start a new season with it. An image built before there were tracks, as `bitbath-bench:local`, holds the micro kit: `docker tag bitbath-bench:local bitbath-bench:micro` gives it its track's name.

The command lines' versions are pinned in [containers/benchmark.Dockerfile](containers/benchmark.Dockerfile), and each entry records the version it was built with. A new model can need a newer one. OpenAI offers Codex its models by Codex's version, and refuses the others: on an account, with "model is not supported when using Codex with a ChatGPT account", which is also its answer to a model id it doesn't know. In a container made as a run's is, `codex debug models` lists what that Codex is offered, and asks no model anything. To move a pin, change it in the Dockerfile, or pass `--build-arg CODEX_VERSION=<version>` for one build, and build around the kit the image has: `build --track <track> --rev <commit>`, with the commit that `run` prints as the kit. The kit is then the same, byte for byte, so a season carries on with the new image and a paused entry can go on.

### Building a bot

`run` starts a container from the image and lets one model work in it, through `--harness claude`, `codex`, `opencode`, or `agy`. It needs the provider's key, such as `ANTHROPIC_API_KEY` or `OPENAI_API_KEY`, in the environment or in `~/.bitbath/keys.env`, which holds a line of `NAME=value` for each key. The environment wins where both have one.

`claude` runs on `ANTHROPIC_API_KEY`, or on a Claude account's plan with the sign-in that `python benchmark.py login --track <track> --claude` makes and keeps in `keys.env` as `CLAUDE_CODE_OAUTH_TOKEN` (see [below](#a-claude-model-on-a-claude-account)). Claude Code uses the key if it has both.

`codex` runs on `OPENAI_API_KEY`, which is billed as API use, or on a ChatGPT account's plan, through the sign-in that `codex login` keeps in `~/.codex/auth.json` (`--auth-file` names another file). A run uses the key if one is set and the sign-in if not, and `--account` takes the sign-in either way. `resume` chooses the same way each time, so give it `--account` again. Of Codex's own files only `auth.json` goes into the container, and on a sign-in the key doesn't go in. Each sitting prints which of the two it runs on.

`opencode` takes its model as `provider/model`, such as `openrouter/deepseek/deepseek-v4-pro`, for the providers that `bench/harnesses.py` lists hosts for. OpenCode only takes models from a list that is as old as it is, so the harness names the model in its settings, which adds one that is newer.

`agy` is Google's Antigravity CLI. It takes a model slug such as `gemini-4-carbon-high`, where the last word is the reasoning effort, and it runs on `GEMINI_API_KEY` or on a Google account's sign-in. A hook that the model can't change limits it to reading and writing files and running commands, which keeps out its web search and browser tools.

To run `agy` on your account's plan and not on a key, sign in once with `python benchmark.py login --track <track>`. It prints a Google sign-in link: open it in your browser and paste back the code the page shows, within the 60 seconds Antigravity allows. `--interactive` opens Antigravity's own screen for this, which has no time limit. In a container Antigravity keeps a sign-in in one file under its home directory, not in the system keyring as on a desktop, and `login` saves that file as `~/.bitbath/agy-signin.tar`. It then asks Antigravity one question from a container made as a run's is, and `login --check` does only that. From then on `run --harness agy` uses the key if `GEMINI_API_KEY` is set and the saved sign-in if it isn't, and `--account` takes the sign-in either way.

Weigh that sign-in against a key. It is a Google token with the `cloud-platform` scope, so it is good for the account's Google Cloud access and not only for Antigravity, and it has no spending limit. The model's commands run as the same user as Antigravity and can read its files, as they can read `GEMINI_API_KEY`. Tokens in Google's two formats are replaced in the saved output. Keep the saved file to yourself.

On an account the container reaches three hosts: `daily-cloudcode-pa.googleapis.com`, which is Antigravity's own service, `oauth2.googleapis.com`, where it renews the sign-in, and `www.googleapis.com`, where it reads the account's profile before it starts. The third serves much more of Google than a profile, and the proxy, which sees only a host's name, can't let the profile through alone. So a model's commands can reach what that host offers anyone, such as public Cloud Storage buckets, and with the token, the account's own Cloud Storage, BigQuery and Compute. Nothing of the game, the other entries or the held-back bots is there.

- **What the model has.** The kit in `/workspace`, and the kit's README as its task. It can build, play games against the sample bots and its own earlier versions, and read the replays.
- **What it can't reach.** The container's network goes through a proxy that connects only to the model provider's hosts. The harness's web search and fetch tools are off, and none of your own settings, memory, or history are copied in. Other entries and the held-back reference bots are not in the container at all.
- **Time.** `--hours` is the working time, counted over the model's sessions. A model that ends a session early gets another, starting where the files were left, until the time is used. The run also ends once three sessions in a row have each stopped within two minutes without changing the bot. Creating a `FINISHED` file ends the work for good and gives up the time that is left.
- **Sittings.** The time needn't be used in one go. `--at-a-time 2` pauses the entry after two hours of working time, and `python benchmark.py resume <entry id>` goes on with it, with `--at-a-time` again or until the time is used. Between sittings the entry's `/workspace` waits in a Docker volume named `bitbath-<entry id>`, so the model finds its notes, tools and saved versions as it left them, in a new container. Each sitting starts a new session, and the prompt tells the model about the sittings and how much of this one is left. A run that is interrupted is paused the same way, and an interrupted session's time still counts. So is a run that the provider refuses: on a bad key, a model the account isn't offered, a sign-in that has lapsed, or an account that has reached its plan's limit. `resume` goes on with it once that is put right. With sittings, three idle sessions end the sitting and not the entry. `resume <entry id> --seal` gives up the time that is left and seals the bot as it stands. `resume` refuses an image that holds another kit. A paused entry isn't sealed, so it plays no tournament, and the volume is removed once the entry is sealed. `python benchmark.py list` shows every sealed and paused entry with its status, the time it has used and has left, and when it was last worked on; `--all` adds the entries that failed. To drop a paused entry, delete its directory and run `docker volume rm bitbath-<entry id>`.
- **Feedback.** Between sessions the benchmark plays the submission against the track's practice bots, which are the kit's, and puts the ratings table in the next session's prompt, with a reminder that the hidden bots are stronger, with how long the last session ran and whether it changed the bot. The model could run those games itself, so this tells it nothing the kit doesn't hold.
- **The check.** What the model leaves in `submission/` is checked with `bitbath check` in a fresh container that has no network. If that fails, the model gets one short session with the check's output to fix it (`--fix-minutes`), and it is checked again.
- **The entry.** A run leaves `entries/<time>-<name>/`: the submission as `submission.tar` and unpacked beside it, `entry.json` with the model, the kit, each session, and the submission's hash, and every session's prompt and output under `rounds/`. An entry that passed its check is sealed. `entries/` isn't committed, since it holds bots that shouldn't be public while a season runs.

The credential has to be inside the container for the harness to work, so use a key made for this, with a spending limit. It is scrubbed from the saved output.

On a Claude account's sign-in, a run draws on the account's plan, which your own use of Claude draws on too. Each sitting says that it runs on the sign-in, and every five minutes the progress lines say how much of the plan's limits is used. The run is paused, with its working time kept, when a limit of the plan is reached, and also as soon as Claude Code starts to pay for replies with the account's usage credits, so it costs nothing beyond the plan. `resume` goes on with it once the plan has room again. What Claude Code said of the plan is read as the session runs and isn't kept with the entry. A session also names any model that answered in place of the one it was asked for.

### A Coding Eval for the 1 Minute league

In the 1 Minute league every bot gets 60 seconds for each turn, with no bank. A Coding Eval there is a model that had a set working time to build a bot for that clock, practising only against reference bots. The `islets-minute` track is for building one:

```bash
python benchmark.py build --track islets-minute
python benchmark.py run --track islets-minute --harness claude --model claude-opus-5-6 --effort xhigh --hours 1
python benchmark.py league <entry id>
```

- **The kit is Islets' kit with another task.** The two kits hold the same files but for the README, which describes the league: its clock, the opponents, and what a bot runs on there. The practice bots and the held-back reference bots are the same. The league's other programs are held back as well.
- **The clock.** The league gives a seat its time with the runner's `--time1` and `--time2`. `bitbath play`, `tournament`, and `check` take `--time 60`, which gives it to every bot, so a model practises on the league's own clock. A bot is told its time in each turn's `TIME` line. The rules it is sent at the start still hold the preset's clock, which doesn't apply.
- **The check** plays the bot against itself on that clock for the first 6 rounds: `bitbath check submission --config configs/islets.toml --time 60 --set round_limit=6`. A whole game can take ten hours when both sides use their minute, and 12 turns take 12 minutes at the most.
- **Feedback.** The practice games between sessions are on the league's clock too, on two seeds, eight at a time, since a league game has 2 CPUs. They get 15 minutes. If they aren't all over by then, the next session gets the table of those that were and is told how many weren't. If none of the submission's games was over, it is told that.
- **The entry** records its league and clock in `entry.json`. `arena` refuses the track, so the entry joins no Fast season.
- **Rating.** `league` plays a sealed entry in the league as the uploads runner plays an uploaded program: once from each side against the seven reference bots and the six Code builds, on seed 8411, which is 26 games. The entry runs in a container of its own track's image, made for one game, with 2 CPUs and no network. Its rating is the league's own estimate from those results, against each opponent's rating on the site when the games began.
  - **The games are kept** in the entry's `league/` directory, each with its replay, so the command can be stopped and run again: it plays only the games that are missing. `--standings` plays nothing and shows the rating so far.
  - **The quickest opponents first.** A game lasts as long as its two bots think, so the games are ordered by the time each opponent takes for a turn on the site. The reference bots answer at once and come first. The Code builds follow in order of average turn time. Ripple and Underflow each have a three-second limit. They use the same strategies as Riptide and Undertow, respectively.
  - **The Code builds** are taken from a results checkout, at the commits they are pinned to: the linked checkout, or the one that `--results` names, which needn't be linked. Without either, `league` plays the reference bots and says which opponents the rating leaves out.
  - **Options.** `--jobs` plays several games at once, where the uploads runner plays one. Each bot that thinks takes 2 CPUs. `--against` names the opponents, and `--seeds` adds maps.
  - **How firm it is.** The estimate starts where the site starts a person, at 1000, so the 26 games of one map read a little low. The site marks an evaluation provisional until its deviation is 75 or less. One map leaves it above 100, and a bot in the middle of the field needs about three (`--seeds 3`).
  - **Publishing.** `league <entry id> --publish` lists the entry on the site as a Coding Eval of the league. It plays nothing: it sends the entry's standing and the games the site hasn't, with the uploads runner's token. Without `--publish`, `league` sends the site nothing and only reads its standings.
    - **Whole maps only.** The standing that goes is the one from all the entry's games, so they must be the league's whole field, from both sides, on every map the entry began.
    - **One name, one entry.** An entry is listed by its name, such as `claude-opus-5-6-1h`. The command refuses if the site has another kind of player by that name, or another entry's games under it.
    - **Checked first.** Before anything goes, each game is checked: that it is the entry's, and that its replay is of that game and ends as recorded.
    - **Again later.** After more maps, the same command sends the new games with the new standing.

### Training on a GPU

`run --gpu` gives the model the host's NVIDIA card to train with, and PyTorch to use it. It needs the training image, which is built once:

```bash
python benchmark.py build --gpu
python benchmark.py run --track islets --harness codex --model <model id> --hours 8 --gpu
```

- **The training image.** `build --gpu` builds `bitbath-train`: PyTorch and NumPy in a Python environment of their own, `/opt/train`. It holds no kit, so one image serves every track, and a new kit leaves it as it is. The build downloads about 3 GB, and the image takes 5.8 GB. `--build-arg TORCH_VERSION=<version>` pins another PyTorch. Once built, it works out a small product on the card and prints the card it found.
- **What the model gets.** Its container is the track's image, as in any run. The run hands that container the card, mounts the training image's `/opt/train` into it read-only, makes `/dev/shm` as large as the container's memory, since PyTorch's worker processes pass tensors through it, and allows 4,096 processes and threads in place of 512, since PyTorch and NumPy size their thread pools by the host's CPUs in every process that loads them. The prompt names the card, PyTorch's version, and `/opt/train/bin/python`, which runs it.
- **What a bot gets.** Nothing new. `python`, which a bot is run with, has no PyTorch in the model's container either. The check that seals a bot, the practice games between sessions, and the arena all run in the track's image with no GPU and no `/opt/train`. So a bot plays with what its submission holds: the weights the model trained, within the 20 MB limit, and inference of its own on a CPU. The prompt says so, and warns that a bot which starts `/opt/train/bin/python` passes the check in the model's container and fails the one that seals it. Entries built with and without a GPU play in the same seasons.
- **Each sitting tries the card first.** Before any model call it runs PyTorch on the card from where the model's commands run, and stops if that fails. `entry.json` has `"gpu": true` in the run's conditions, and for each sitting the card, its memory and how much was in use, the versions of PyTorch, CUDA and NumPy, and the training image's id. `resume` gives a paused entry its GPU again.
- **Claude Code** runs a model's commands in a sandbox of its own. Its `/dev` is new and has no GPU in it, and it sees the container's `/proc`, where CUDA looks for its own process under another process's number and doesn't start. In a container that has a GPU, the image's wrapper for that sandbox ([bench/bwrap.py](bench/bwrap.py)) binds the card's devices into it and gives it a `/proc` of its own. An image built before the wrapper did this fails the sitting's first step, which prints the command that builds the image again around the kit it has: `build --track <track> --rev <kit commit>`. Its season goes on, since the kit is the same.
- **Claude Code's sandbox refuses new Unix sockets**, and PyTorch's data loaders pass tensors from their worker processes through those. With workers they hang there, so the prompt tells a model on Claude Code to use them with `num_workers=0`. Pools of processes work.
- **Memory.** A process that uses PyTorch on the card takes about 1.3 GB of the container's memory before it holds any data. A run that trains while it plays games may want more than the default, as with `--memory 16g`.
- **The card is shared.** A run shares the card's memory with every program on the host that uses it, and two GPU runs at once share it with each other. The first line a sitting prints says how much is in use.
- **What it opens.** The card's device is a way from the model's commands to the host's graphics driver, which a run without `--gpu` doesn't have.
- **Hosts.** It needs Docker 28 or later, which can mount one image into another's container, and an NVIDIA card that `docker run --gpus all` reaches. It has run under Docker Desktop on Windows, where the card is one device, `/dev/dxg`. On a Linux host the card is the NVIDIA driver's own devices. The wrapper hands those on too, and nothing here has tried it.
- **What has been tried.** One model has had a GPU run, a 20-minute trial: DeepSeek V4.1 Flash through OpenCode. The run went through to a sealed entry, and the model's own commands reached the card with `nvidia-smi`. It trained nothing, so no model has used PyTorch on the card yet. A script in a model's place has gone through `run`, a pause, `resume`, the check, and the seal, training a small network on the card on the way. The same training has run in the container as it is, which is where Codex, OpenCode and Antigravity run a model's commands, and in Claude Code's sandbox, started by hand from its own arguments and with new Unix sockets refused.

### The arena

`arena` plays a track's sealed entries and reference bots in one container that has no network at all.

- **Bots can't see each other.** Each bot's files belong to a user of its own, and its programs run as that user. A bot can't read another bot's code or working directory, the replay being written, or the results. It can't write to its own directory either, and gets an empty working directory each game, so it keeps nothing from one game to the next.
- **What is played.** The track's `track.json` names the reference bots, which are the kit's practice bots and the ones that are held back, the rule presets with the seeds to play under each, and the rating anchor. Each track plays one preset for now, and the practice games between a model's sessions use it too. The seeds there are the held-out ones, so change them before a season that counts if the repository is public.
- **Results.** `arena/<season>/` gets `games.jsonl`, `ratings.json`, and every replay. `--season` names it, and without one it is the track's name. Run `arena` again to continue a season that was interrupted, or to add new entries: only the missing games are played. A season refuses a bot whose name it knows with different contents, an image with another kit, and another track.
- **A rebuilt image.** `--new-kit` takes a season on to the kit of an image that was built again, for a change to the rules too small to start a season over. The season's games stay as they were played, the games played from then on are the new engine's, and its reference bots are the new kit's. `arena.json` keeps which kit the earlier games were played with, and how many they were, under `earlier_kits`. The season's entries were built from the earlier kit, so it needs `--allow-other-kits` as well, then and after. Later runs need no `--new-kit`.
- **Old seasons.** Only the season just played is kept. An arena that finishes deletes every other season in `arena/`, whatever its track, and names them when it starts. `--keep-seasons` leaves them, as for a trial in a season of its own. An arena that fails or is interrupted deletes nothing. No entry is deleted, so a deleted season's bots can still be played.
- **Names.** A bot plays under its entry's name. `run` makes it from the model id and the working time, so four hours of `gpt-6-astra` is `gpt-6-astra-4h`, or takes it from `--name`. Two entries with one name, such as two runs of one model for the same time, can't both play under it: `arena --name <entry id>=<name>` gives one of them another name for the tournament. A season remembers the names it has games under, so the option is needed once.
- **Failed checks.** Every bot is built and checked in the arena first. An entry that fails sits the tournament out, and `arena.json` in the season says why.

### Guests

A guest is a bot that plays a season's whole field without being part of the benchmark. It is neither a model's entry nor one of a track's reference bots: it comes from somewhere else, most often a repository of its own, and none of its files are in this repository or in a kit.

```bash
python benchmark.py guest add otter-2 ../otter --track islets
python benchmark.py arena --track islets --guest otter-2
```

- **Adding one.** `guest add <name> <directory>` copies a bot directory into `guests/<name>/`. If the directory is in a git repository, the files come from a commit, `HEAD` unless `--rev` names another, and not from the disk, so work in progress and build output stay out. `--as-is` takes the files on disk, for a bot that isn't committed anywhere. A bot without a `bot.toml` gets one from `--run` and `--build`.
- **What is kept.** `guests/<name>/` holds the files as `submission.tar`, which is what plays, the same files unpacked beside it, and `guest.json`: the repository, the commit, the files' hash, and what `--by` and `--how` say about who built the bot and how. `guests/` isn't committed. A season can play a kept version again whatever has happened to its repository since. `guest list` lists them, and deleting a guest's directory drops it.
- **Versions.** A season knows a bot by its name, so each version of a guest is added under a name of its own, and several can play in one season.
- **The check.** `guest add` builds the bot and plays it against itself in the track's image, in a container with no network, as the arena does before a tournament. A bot that fails isn't added, and `--no-check` skips this. The image has Rust, g++, make, Node, and Python with no added packages. A bot that needs anything else, or that downloads what it is built from, has to arrive already built for Linux: `--as-is` on a directory that holds the built program and a `bot.toml` that runs it.
- **Cargo.** The arena keeps bot directories under `/workspace`, which is the kit's own cargo workspace, and a crate there that isn't one of its members doesn't build. So a guest's `Cargo.toml` gets an empty `[workspace]` table if it has none, and `guest.json` says so.
- **Playing.** `arena --guest <name>`, which can be given several times, plays the season's tournament as always and then a second one for the guests: each guest against every bot of the season, and against the other guests named with it. A game that was already played isn't played again. `--guest-seeds <n>` plays the guests on only the first n seeds of each map size, and a later run with a higher n plays the games they're missing.
- **Results.** The guests' games go to `arena/<season>/guests/`: a `games.jsonl` with the season's own games and every guest's, the ratings of all of them in `ratings.json` and `ratings.txt`, the replays of the guests' games, and `guests.json`, which names the guests. The season's own `games.jsonl`, `ratings.json`, and `arena.json` have no guest in them, and neither have the standings that `bench/leaderboard.py` exports from those. A season's date is that of its own last game, so a run that only plays guests leaves those standings as they are. An arena without `--guest` leaves the season's `guests/` as it is, so after a season grows, name the guests again to have them play its new bots. A season's guests are deleted with it.
- **What a guest's rating means.** How strong the bot is on that field, and no more. A guest wasn't built under the benchmark's conditions: nothing limits the time, the tools, or the opponents and seeds it was tried on. So its rating doesn't stand beside the entries' as a result for whoever built it.

### Automatic rated games

Run this from the repository to keep playing **Islets · 1 Minute** on the live leaderboard. The runner chooses both players, their seats and the map for each game. Each side has 60 seconds per turn with no bank.

```bash
python benchmark.py autoplay
```

**Prefer one player.** Run `python benchmark.py autoplay --prefer neon` to include Neon whenever possible. The usual ranking picks the opponent and the usual seat and map rules apply. If Neon is busy, disabled or unavailable on this machine, the run can play other matches. If a plan check fails, it tries Neon again after a completed game. Add `--dry-run` to preview the choice. This preference applies only to the run you start.

**Play several games at once.** Run the same command in another terminal using the same results checkout. Each run prints its number and viewer link. Autoplay reserves both bots, including Code bots and references, from preparation through publication and any postgame reviews. Other runs pick from the remaining players. If no free pair is available, the new run exits. Use `--dry-run` to see who's reserved and preview the available matchups.

**Watch in a browser.** Open the viewer link printed at startup, normally [http://127.0.0.1:8791/](http://127.0.0.1:8791/). The tab checks for completed turns every two seconds, keeps your zoom and follows the next game automatically. The viewer and terminal show each bot’s type in parentheses. The highlighted player is the bot currently thinking. **Last turn** names the bot whose moves the summary describes.

The header shows how long the current bot has spent on its turn. The **Elapsed** clock tracks the whole game and stops at the result. Rewind or choose **Pause live** to inspect the board while both clocks and the highlight follow the live game. Choose **Go live** to catch up. Closing the viewer has no effect on the game.

A **Timed out** badge marks the round beside the bot’s type until that bot finishes its next turn. The turn summary also shows the warning under **Issues**. Hover over the badge to see which clock expired. A model’s own clock can stop it about half a second before the referee’s deadline.

The viewer runs only on this computer. It shows the board and orders without exposing commands, agent notes or logs. Build it once with `python scripts/build_web.py`. If the port is busy, the viewer picks a free port. Use `--status` to find each link. To watch run 2 if it started without a viewer, run `python benchmark.py autoplay --watch --run 2` in another terminal. Ctrl+C in that terminal stops just the viewer.

The terminal shows the matchup, the round and armies during play, then the result, rating changes and public replay link. A running table tracks wins, draws, losses, Elo changes and pace. In a second terminal in the same checkout, check progress or request a stop.

```bash
python benchmark.py autoplay --status
python benchmark.py autoplay --status --run 2
python benchmark.py autoplay --stop --run 2
```

`--status` lists every active run. When just one is running, `--stop` and `--watch` work without a number. With several running, choose one with `--run NUMBER`. Ctrl+C in a playing terminal requests a stop for that run only. Leave it open while the current game, publication and any [agent reviews](COMBO.md#postgame-reflection) finish. Numbers can be reused after exit. A new run starts with a fresh stop flag.

| Option | Effect |
| --- | --- |
| `--dry-run` | Show the leading pairings without model calls, games or publication. |
| `--max-games 4` | Stop after four new rated games. |
| `--prefer PLAYER` | Prioritize a player by exact name or ID, ignoring case. Fall back to normal matchmaking when unavailable. |
| `--code-only` | Use only pinned Code bots and references. |
| `--port 8792` | Choose the local viewer port. Use `--port 0` for a free port. |
| `--no-viewer` | Play without starting a local server. |
| `--max-plan 80` | Skip a model when any reported plan window is at least 80% used (the default). Games already underway finish. |
| `--sync` | Retry pending autoplay reports, skip players held by active runs and exit. |

**Setup.** Use Node.js 22.13 or newer, the release referee (`cargo build --release -p bitbath-runner`), Docker and the Islets image (`python benchmark.py build --track islets`). The runner uses `BITBATH_RUNNER_TOKEN` or the token saved by `python benchmark.py uploads` in `~/.bitbath/runner.json`. [Link the private results checkout](COMBO.md#private-storage) to use the pinned Code revisions and saved agent workspaces.

**Selection.** The runner checks the current leaderboard and recent games before every pairing. It favors close contests near the top, uncertain ratings and opponents who have rarely met. The pool includes published agents with local workspaces, previously played Reasoning Eval profiles on signed-in accounts, pinned Code bots and references other than Supply. It skips unavailable players and never pairs two fixed references. No metered API keys, human players or user uploads are used.

**Maps.** Autoplay draws a random seed outside the known 1 Minute game history and balances who plays first. The next time those two players meet, they swap seats on the same map. Once they have played both ways on every previous map, they get a fresh random seed. A preview does not reserve a seed.

**Autoplay settings.** Sign in with the admin player account and open a 1 Minute Reasoning Eval’s bot page. Under **Autoplay settings**, change **Include in matchmaking** or select a reasoning effort for an Antigravity model, then save. Autoplay reads the site before each pairing. Existing matches can finish. A disabled player keeps its rank, game history and replays. The separate admin token grants read-only access.

**Reporting.** The runner verifies the replay with the engine, removes private commands, diagnostics and notes, then sends the game and both unlocked ratings together. References keep their Elo. It checks the public replay and standings before scheduling another game. If delivery fails, it saves the report and retries on the next start. Records live under `plays/.autoplay/` or `.local/plays/.autoplay/` in the linked results checkout.

Autoplay runs sharing a local results checkout publish one result at a time. A pending report keeps its players out of matchmaking until confirmed. Separate machines, independent checkouts and other publishing tools don't share this coordination, so avoid publishing games for the same players there at the same time. Different bots using the same account still share its usage limits.

The site API accepts ratings calculated by the runner. Autoplay uses the [site's rating model](site/rating-model.mjs) starting from each player's published rating and uncertainty. It keeps the full distribution locally while the published rating, uncertainty and game count still agree. Earlier games and other modes keep their existing publication rules.

### A model playing by hand

`play` runs a Reasoning Eval. The model reads the rules, map and its own view of the board, then gives orders through the game's tools. It has no code execution, workspace or postgame review. Use `--against` for a trial or `--rated` for games that count toward a local rating.

#### 1 Minute Reasoning Eval

For a first timing check, run five rounds against Naval. This uses the [Codex sign-in and Islets Docker image](#an-openai-model-on-a-chatgpt-account). In 1 Minute, the Python command defaults to high effort for Luna, Carbon and OpenRouter and medium for other models. Use `--model scripted` without `--account` for a dry run with no model calls.

```bash
python benchmark.py play --league minute --model gpt-6-luna --effort high --account --against naval --seed 8411 --rounds 5
```

The referee gives **both players 60 seconds per turn with no bank**. Thinking, retries and tools use that time. Luna sees the remaining time after each reply. The player ends the turn just before the deadline, keeps completed orders and discards late replies. The summary shows average and peak turn times, refused orders and token usage. A shortened game tests the opening only and earns no rating.

For one full game, start with Naval. It can cross the water to capture an idle opponent's cities on seed 8411. Repeat the first command to play the other seat. The second command shows local results.

```bash
python benchmark.py play --league minute --rated --model gpt-6-luna --effort high --account --against naval --max-games 1 --max-plan 50
python benchmark.py play --league minute --standings
```

- The example starts one game if every account usage window is below 50%, including prior use. A game in progress finishes by default. Add `--stop-at-max-plan` to interrupt it at the next usage check. For API play, replace `--account --max-plan 50` with a dollar budget such as `--max-cost 5`.
- Rated games keep the standard Reasoning Eval limits of eight replies, 32,000 output tokens including reasoning and 2,000 characters of next-turn notes. Each model, effort and provider normally has its own rating in `islets-minute-hand`. Earlier trials and agent results stay separate.
- **Luna** through Codex shares a single 1 Minute rating and schedule across all reasoning efforts. For example, `--effort xhigh` changes how Luna plays its next game. The game record and replay keep the effort used. Standings and publication combine all completed rated games for this player, counting each opponent, seat and seed once.
- Choose opponents with `--against supply,forager,naval`, or omit `--against` for the staged schedule. The first three stages cover the seven reference bots in [the usual order](#rated-games). The last uses the [league builds of Fathom, Deepwater, Riptide, Undertow, Underflow and Ripple](COMBO.md#play-in-1-minute). Half the points in a stage advances the player. The runner starts at seed 8411 and records each opponent's live league Elo. Use `--maps N` for more maps and `--at-once 1` to run games sequentially. Each pairing, seat and seed counts once.
- The Python command keeps results local by default. Add `--publish-each` to a rated 1 Minute run to publish automatically. To publish saved results for one player without starting a game, use `python benchmark.py play --league minute --publish --model gpt-6-luna --effort high --account` with a configured runner token. The runner verifies the replays and removes private commands, notes and diagnostics.

#### Run a 1 Minute Reasoning Eval in PowerShell

Start Docker with the Islets image and build the release runner as described above. For Claude, complete the [one-time Claude sign-in](#a-claude-model-on-a-claude-account). From the repository root, give one model and the number of **new games** to play.

```powershell
.\runeval.ps1 -Model 'opus-5.6' 4
```

This runs up to four rated games with `claude-opus-5-6` on Claude Code at **high** effort, one game at a time. You can also give a full model ID or `luna` for `gpt-6-luna` on Codex. Use `-Effort medium` to change effort. Add `-WhatIf` to preview the command without making any requests.

For **Carbon or Neon through Antigravity** (`agy`), choose one of these commands.

```powershell
.\runeval.ps1 -Model 'carbon' 2
.\runeval.ps1 -Model 'neon' 4
```

These select `gemini-4-carbon` and `gemini-4-neon` on the same Google sign-in. **Neon** defaults to `medium`. **Carbon** defaults to `high` and starts disabled for matchmaking. Rated runs check the site for disabled players. You can still run local unrated trials. Both models support `low`, `medium` and `high`. Only Neon supports `xhigh`. Each model has one 1 Minute rating across its reasoning efforts. Individual games retain the effort used. The Islets Docker image includes `agy`. Using `google/gemini-4-carbon` instead selects the paid OpenRouter route below.

On first use in a terminal, the runner opens Antigravity's Google sign-in if `~/.bitbath/agy-signin.tar` is missing. Follow the link, paste the Google code into Antigravity and enter `/exit` when its prompt appears. The runner saves the sign-in and continues. Keep that archive private because it grants Google Cloud access. To sign in separately or replace an expired sign-in, run `python benchmark.py login --track islets --interactive --model gemini-4-neon-high`.

The runner checks the installed CLI against a local stand-in before giving the game container the sign-in. Each turn uses a fresh conversation. When the turn ends or times out, the runner removes that conversation's database and files to keep long games from filling the container. The runner reads Gemini quota from `/usage` before each game and refreshes it about once a minute during play.

The model submits game actions through `finish`, and a hook blocks other Antigravity tools. The instructions show how to write one string per order and recommend sending `orders` and `end_turn` together in the first reply. The model can still ask questions and send another batch while time remains. To try five rounds without rating or publishing, run `python benchmark.py play --league minute --model gemini-4-carbon --account --against naval --rounds 5`.

For **OpenCode through OpenRouter**, use the model's [OpenRouter ID](https://openrouter.ai/models). For example, to run four games with a shared $5 budget, use

```powershell
.\runeval.ps1 -Model 'deepseek/deepseek-v4.1-flash' 4 -MaxCost 5
```

`openrouter/deepseek/deepseek-v4.1-flash` selects the same player. Both forms run the OpenCode CLI in the Islets Docker image. Before every game a local stand-in checks the model ID, effort, tool restrictions and token accounting. OpenCode has no shell or file tools. Each turn gets a fresh conversation, and the model submits game actions in JSON. Use `-Effort default` to leave reasoning to a model that has no adjustable effort. Each model, variant and effort has its own rating.

Set `OPENROUTER_API_KEY` in the environment, or enter it at the private terminal prompt on first use. The runner verifies a prompted key before saving it in `~/.bitbath/keys.env`. The key is used for OpenRouter only. Publishing still uses the Bitbath token.

**OpenRouter spending** defaults to `-MaxCost 5` in US dollars for the entire PowerShell run. The runner uses the greater of its token estimate from the [model catalog](https://openrouter.ai/docs/api_reference/models) and the increase in [reported key usage](https://openrouter.ai/docs/api/reference/limits). It checks key usage about every 30 seconds during rated games and between games. This includes other requests on that key. In-flight requests and reporting delays can push charges past the budget. For a firm spending limit, set a separate credit limit on the OpenRouter key. An interrupted game earns no rating.

To try five rounds against Naval locally with the same provider, run

```powershell
python benchmark.py play --league minute --model openrouter/deepseek/deepseek-v4.1-flash --against naval --rounds 5 --max-cost 1
```

This trial makes paid model requests and uses the local token estimate. It earns no rating. To preview a rated command without contacting any service, use `-WhatIf` with `runeval.ps1`.

The once-a-minute status and game result show the model's average thinking time, such as `avg think time 17.9 s/turn`. This includes tool calls, counts only the model's completed turns and resets each game.

**Publishing is on by default.** The first run prompts privately for the site's existing `BITBATH_RUNNER_TOKEN`, checks it before contacting the model and saves it in `~/.bitbath/runner.json`. Use `-NewToken` to replace it or set the environment variable for a temporary override. Each run sends this player's missing verified games at startup and publishes each new result and rating to the site. Use `-NoPublish` to skip publishing for this run. A later publishing run includes any saved games that count.

Each publication with new games uses all counted results. The question mark disappears when the rounded standard deviation reaches 75 Elo or less. Later games continue to refine the estimate. If a publish fails, the run stops with results saved. To retry just the upload for the example above, use `python benchmark.py play --league minute --publish --model claude-opus-5-6 --effort high --account`.

**Matchmaking** uses live opponent ratings at startup and recalculates the model's local Elo before every game, starting a new player at 1000. It draws randomly within 400 Elo, favors closer opponents and falls back to the nearest available bot. It balances seats and skips previously counted combinations of opponent, seat and map. Supply is excluded by default because it can take all 300 rounds against an idle player. Use `-Against naval,brigantine` to choose the pool. The Python equivalent is `--matchmake --max-games 4` on a rated 1 Minute run.

Fathom, Deepwater, Riptide, Undertow, Underflow and Ripple use specific Git revisions in the [private results checkout](COMBO.md#private-storage). If the runner cannot read a selected revision, it reports why and draws another opponent from your pool without using a game slot. If none remain, it stops before starting that game.

**Plan limits** for Codex, Claude Code and Antigravity default to `-MaxPlan 50`. No new game starts once any reported usage window reaches 50%, including earlier usage. Games in progress can take usage higher. Add `-StopAtMaxPlan` to interrupt at the next check. A void game uses one of the requested attempts and earns no rating. Claude Code needs a small model reply to check the plan.

#### Earlier long-clock trials

Omit `--league` to use the historical settings. The `--turn-seconds` flag changes only the model's soft budget for these trials.

```bash
python benchmark.py play --model gpt-6-luna --against naval
python benchmark.py play --model gpt-6-luna --effort high --against naval --account
python benchmark.py play --model claude-opus-5-5 --effort high --against naval --account
python benchmark.py play --model gpt-6-luna --effort high --against claude-opus-5-5-4h --account
python benchmark.py play --model scripted --against naval --rounds 30
python benchmark.py play --list
python benchmark.py play --rated --model gpt-6-luna --effort high --max-cost 10
python benchmark.py play --rated --model gpt-6-luna --effort high --account --max-plan 40
python benchmark.py play --rated --model claude-opus-5-5 --effort high --account --max-plan 40
python benchmark.py play --standings
python benchmark.py play --publish
```

- **Where it runs.** The built runner plays the game on this machine. The model writes no code and runs none, and it sees only its own side of the game, so there is nothing of its to sandbox. `play` refuses a runner that is older than its source. Two sorts of game need Docker: one on an account's sign-in, for the model's side of it (see below), and one against an LLM entry or a guest.
- **The opponent.** `--against` takes any bot of the season that the homepage shows, by its name in the arena's ratings. The track's reference bots run on this machine, from `bots/`. One that has to be built, as Forager does, is built in `target/hand/` when its source is newer than its program there. An LLM entry or a guest runs in the track's image, in a container of its own with no network, as in the arena ([bench/entrant.py](bench/entrant.py)). It is built there from the files the arena played, by the arena's record of the season, so such a game is played on the machine that holds the arena, and the container is removed after it. Without `--rated`, a game with `--against` is a trial and doesn't count toward a player's rating.
- **What the model is told.** Once, the rules with this game's numbers and the whole map. Each turn, a report: what the enemy did, its cities and units, the enemy units in view, the notes it left itself last turn, the orders it gave then, and what that turn's end captured for it. It remembers nothing else from one turn to the next.
- **Its tools.** `orders` gives orders in words: `move 3 to 5,2`, `attack 3 17`, `capture 3`, `build 0 infantry`, `load 4`, `unload 4`. A move to a hex more than a turn away goes as far toward it as the unit can. `reach`, `route`, `forecast`, and `look` answer what the Play page shows a person: where a unit can go, how far off a hex is, what an attack would do, and what stands where. They show nothing the player can't see. A player is told what a city or a site holds as a turn begins. When one comes into view during the turn, `look` says that it isn't known until the next turn, because the protocol doesn't tell a bot either. The Play page shows a person at once. `end_turn` ends the turn and takes the notes for the next one.
- **Time.** The model's seat is off the rules' clock, and the opponent keeps it. In the clock's place a turn has a budget: 8 replies, 32,000 tokens of output with the reasoning counted, and 600 seconds. `--turn-replies`, `--turn-tokens`, and `--turn-seconds` change them. When one runs out the turn ends, and the orders given so far stand. A model can take a minute or more over a turn, so a bot that goes on thinking while its opponent moves has far longer for that than in the arena.
- **The model.** An OpenAI model over the Responses API, with `OPENAI_API_KEY` from the environment or from `~/.bitbath/keys.env`. Two small requests check that the model answers before a game starts. `--effort` sets its reasoning effort. `--account` reaches the model on a ChatGPT account's plan instead, through Codex: see below. A Claude model is always played with `--account`, on a Claude account's plan, through Claude Code: there is no way here to play one on an API key. `--model scripted` plays by a few fixed rules with no model, to try the harness out.
- **Cost.** `play` counts the tokens and prices them from the list in [bench/models.py](bench/models.py), or from `--prices`. `--max-cost` gives a game up once it has cost that much. `--rounds` cuts a game short, which is cheaper, though it is no longer the track's game.
- **What it prints.** Once a minute, `play` says how each game it is playing stands. A line has the round, the army, cities, and units of the model and then of the bot, and the tokens the model has used. Below the games are how long they may go on at this pace, and what has been used: dollars on a key, or how much of the plan on an account. These are both sides' true numbers, from the replay so far, and the model isn't told them. With `--against`, each of the model's turns has a line too, and `--verbose` adds the turn's orders and notes.
- **The record.** By default, the ignored `plays/<game>/` directory holds `play.json`, the replay, briefing, turns and model calls. You can also [keep these records in a separate private checkout](COMBO.md#private-storage). `play --list` lists the games.
- **Games that don't count.** A game is void unless it ended by the rules with the player keeping up. It is void if the model's API failed for more than 15 minutes, if the game reached its cost limit, if either side crashed, or if the model's seat ran out of time. `play.json` says why.

#### An OpenAI model on a ChatGPT account

`--account` plays the model on a ChatGPT account's plan, where a game is otherwise billed to the key as API use. OpenAI takes an account's sign-in from its Codex client alone, so the model is reached by running Codex:

- **A container for the model.** The game is played on this machine as before, and the model's turns go through a container made from the track's image, so this needs Docker and the image built. The container holds Codex and the sign-in that `codex login` keeps in `~/.codex/auth.json` (`--auth-file` names another file). It holds none of the kit: `/workspace` is empty and read-only. It reaches `api.openai.com`, `chatgpt.com`, and `auth.openai.com` and nothing else, as a Codex run does, and it is removed when the game ends.
- **Codex without its own tools.** Codex is a coding agent. As it comes, it gives a model a shell, and it has the GPT-6 models call every tool from JavaScript that they write. [bench/codex.py](bench/codex.py) writes it settings that take all of that away, puts the game's briefing in the place of Codex's own instructions, and gives it the game's tools as an MCP server, which is [bench/seat.py](bench/seat.py). The model is then told what it is told over the API, the briefing and each turn's report, and it calls the game's tools itself. Four tools of Codex's own can't be switched off: three that list an MCP server's resources, of which the game's server has none, and one that asks the user a question, with no user there. A game's record counts any use of them. Such a use counts toward a turn's tokens, and not toward its replies.
- **Checked before every game.** In the container, that Codex with those settings first plays a turn against a stand-in for OpenAI's service. The game starts only if the request Codex sent offers the game's tools and those four alone, and says nothing but the briefing and the prompt. In the game, a model that uses anything else stops it, and the game is void.
- **A session a turn.** Each turn is a new Codex session, ended with the turn, so the model keeps nothing from one turn to the next but its notes, as over the API. A reply is one response of the model's with all of its calls, and a turn's budget counts the same things. Codex can't cap a reply as it is made, so a reply that takes a turn past its tokens is dropped whole and ends the turn.
- **When Codex fails or goes quiet.** Codex 0.177.4 reconnects by itself when a reply breaks off, or stops for 5 minutes part-way, but it goes on waiting for a reply that never begins. So a session is stopped when Codex gives up on a reply, or when none has come in 10 minutes, the time a whole turn may take. A turn that has had no reply yet then begins again in a new session, with its whole budget. A turn that has had one ends there, with the orders given so far, and the next turn's report tells the model that it was cut off. Such a game still counts. It is void if the trouble goes on for more than 15 minutes with no turn going by whole, or if Codex says that the plan has run out or the sign-in is no longer good. `player.log` in the game's record says what went wrong and when.
- **What it uses.** Nothing is priced, so `--max-cost` and `--prices` are refused. A game draws on the plan's limits, and its record keeps how much of each the plan showed as used at the game's first reply and at its last.
- **A recent sign-in.** Codex renews a sign-in that is more than about 8 days old before it goes on. A game's container has a copy of the sign-in, so a renewal there can leave this machine's copy, and the copies in other games' containers, with a sign-in that no longer works. So no game starts on a sign-in that was last renewed 7 or more days ago: `codex login` signs in again.
- **Not the same player.** A model at an effort needn't play through Codex as it does over the API. Against Naval at medium effort, `gpt-6-luna` reasoned in one reply in five through Codex 0.177.4, about 150 tokens a turn, and had 27% of its orders refused. Over the API it reasoned in every reply, about 4,300 tokens a turn, and had 6% refused. So the two are rated apart, as two players.

#### A Claude model on a Claude account

With a Claude model, `--account` goes through Claude Code to a Claude account's plan, in the same way: a container for each game with no kit in it, Claude Code with the game's tools in the place of its own, a check on a stand-in before every game, and a session a turn. What differs:

- **Signing in, once.** `python benchmark.py login --track islets --claude` runs Claude Code's own `claude setup-token` in a container that reaches only `platform.claude.com` and `api.anthropic.com`. It opens the sign-in page in your browser and asks for the code that the page then shows. The token this makes is good for a year and for asking the models on the plan. It is saved in `~/.bitbath/keys.env` as `CLAUDE_CODE_OAUTH_TOKEN` and tried with one small question. `--check` only tries the one that is saved. A game's container gets the token, and reaches `api.anthropic.com` alone.
- **The model's own id.** `--model claude-opus-5-5`, not `opus`, which is whichever Opus is the newest. Claude Code's efforts are `low`, `medium`, `high`, `xhigh`, and `max`. An older model may have fewer, and then the check refuses the game.
- **The plan is the one you use.** Games draw on the same limits as your own use of Claude and of Claude Code: one for 5 hours, one for the week, and for some models a weekly one of their own. `--max-plan` goes by the most used of those that Claude Code reports for the model.
- **A small question before each game.** Claude Code hears how much of the plan is used only with a reply of the model's. So once the check has passed, each game's container asks the model for one small reply, which takes a sliver of the plan.
- **Never on usage credits.** An account can have usage credits, which pay for what the plan doesn't cover, and Claude Code goes over to them without asking when nobody is at its keyboard. A game stops as soon as Claude Code says that it has, so one reply of it at most is paid for that way. For a model that the plan doesn't cover at all, that is the small question. `run --harness claude` has no such stop.
- **What the model is told.** The briefing and each turn's report, as ever, and a few lines of Claude Code's own that can't be left out: that the model is a Claude agent, which model it is, the date, and a few words on the container. The check lets nothing else through. Claude Code leaves the model none of its own tools, where Codex leaves four.
- **Replies.** Claude Code can hold a reply to the tokens the turn began with, though not to what is left of them, so a later reply that goes past those is dropped whole, as with Codex. A reply that the model's safeguards stop counts as one without a call, which ends the turn, after Claude Code has had the model go on once.
- **When Claude Code fails or goes quiet.** It asks again by itself for a reply that never begins, or that breaks off before any call. If one breaks off after a call, or Claude Code gives up, the turn begins again or ends as it does with Codex.

#### Rated games

Rated games give a model a rating on the bots' scale:

- **Players.** A player is a model at one reasoning effort, named for both: `gpt-6-luna` at high effort is `gpt-6-luna-high-hand`. Another effort is another player. So is the same model on the account, whose name says so: `gpt-6-luna-high-codex-hand`, or `claude-opus-5-5-high-cc-hand` through Claude Code. The site calls the first "GPT‑6 Luna · high · Codex", and its page says which version of Codex it played through.
- **The games.** `--rated` plays the games a player hasn't played yet, six at a time (`--at-once`). They come in four stages, the weakest bots first: Supply, Forager, and Naval; then Brigantine and Armada; then Breakwater and Trident; then Gemini 4 Neon High 8h and bitbath-mcts-v1, the season's best LLM entry and its best [guest](#guests), which are both rated above all the reference bots. Those two stay if a better bot joins the season, so that every player meets the same bots. A stage is each of its bots on the tournament's first map, once from each side. A player goes on to the next stage if it took at least half of the stage's points, with a draw as half a point. `--maps N` plays each bot on the tournament's first N maps. `--max-games N` is the most games that one run plays, in that order, and the next run goes on from there. A game that doesn't count is one of the N.
- **The same for every player.** A rated game is a whole game by the track's rules, with the budget for a turn that `play` has by default, so `--rated` refuses `--rounds`, `--turn-tokens`, and the other options that would make one player's games differ from another's. A game counts if it was played that way and isn't void. One that doesn't count is played again, up to twice in a run. A run that is stopped can be started again, and plays only what is missing.
- **The same bots.** The bots' ratings are of the bots as the arena played them. A rated game is begun only against a bot that is still that bot, file for file, by the arena's record of the season in `arena/<season>/arena.json`, and the game's record keeps the bot's sha256. On a machine without that record the run says that it can't check the reference bots. The last stage can't be played there, since its two bots' files aren't in the repository. They run in containers, one for each game, as they do with `--against`.
- **What a run costs.** `--max-cost` is the most the whole run may cost, and `--rated` needs it. Once the run has cost more, its unfinished games are stopped and don't count, so it is a backstop to set well above what the run should cost. At medium effort `gpt-6-luna` used about 5,000 tokens of output a turn, and a 300-round game cost about $1.20.
- **What a run takes of the plan.** With `--account`, `--rated` needs `--max-plan` in the place of `--max-cost`: how much of the plan may be used, in percent, before the run begins no more games. What was used before the run counts. Each game has a container of its own, made as the game begins and removed as it ends, and the program in it is first asked how much of each of the plan's limits is used. That takes nothing of a ChatGPT plan, and the small question of a Claude one. If one is at `--max-plan`, that game isn't begun, nor any after it. The games in progress play to their ends, and they count. So a run goes past `--max-plan` by what they still use, which can be six games' worth with the default `--at-once`: all of stage 1. A lower `--at-once` or `--max-games` keeps that down. With `--at-max-plan stop` the games in progress are stopped there too, and don't count. If the plan itself runs out, the games in progress are refused, and those don't count either. Run again with a higher `--max-plan`, or after the limit has reset, `--rated` plays the games that are missing.
- **The rating.** A player is rated as the site rates a person ([site/rating-model.mjs](site/rating-model.mjs)): a distribution over Elo that starts wide around 1000, weighed by each result against the bot's rating on the Islets leaderboard, which for bitbath-mcts-v1 is the one in the guests' own table. So it is on the scale of the bots and of the people who play them, and a player that has lost every game still has a rating. The site's rule that keeps a person's rating moving is left out, since a model's play doesn't change. The table gives the mean and the range that holds 90% of the distribution, and marks a rating as provisional while its deviation is over 75 Elo. Six lost games leave a range of about 300 points either way, and the 18 games of all four stages about 190, or 250 for a player that wins them all.
- **The table.** `--rated` and `--standings` write [web/islets-hand-standings.js](web/islets-hand-standings.js), and the arena writes it again when the bots' ratings change. Like the bots' table it is committed, and a clone without the games keeps it as it came. It holds no row for `scripted`. Its games belong to the bots' season: they are kept under `<season>-hand`, and a new season of bots starts a new table. The site links these results from **Rules → Earlier model trials and replays**. A player's page has its rating, its record against each bot, what its turns took, and the season's bots that the same model built.
- **Publishing.** `--publish` sends the site the rated games it doesn't have, as the season `<season>-hand`, with the runner's token from `~/.bitbath/runner.json`. A replay is sent without the command lines that started its players and without what they wrote to stderr. The table reaches the site when the file is committed and pushed.

### Offline agents

An [Islets agent](COMBO.md) can plan and give orders, write and run programs, study completed matches and keep its strategy and code between games. For [1 Minute rated play](COMBO.md#play-in-1-minute), both players have 60 seconds per turn with no bank. Earlier long-clock results remain under **Rules → Earlier model trials and replays**.

```bash
python benchmark.py combo create astra --model gpt-6.3-astra --effort xhigh --account
python benchmark.py combo play astra --rated --league minute --against trident --max-plan 40
python benchmark.py combo standings --league minute
```

After a completed game the agent [reviews the replay](COMBO.md#postgame-reflection), tests code on past positions and saves lessons for the next game. Use `--no-reflect` to skip this step. See [Offline agents](COMBO.md) for setup, trials, the full rated schedule and publishing replays.

### Publishing league results

The site needs D1 migration `0011_leagues.sql`. The Worker serves `GET /api/arena/standings?league=minute` and `GET /api/arena/games?league=minute&filter=agent&offset=0&limit=20`. Both default to Islets and Fast. A game links to its own replay. Only completed account games that reached round 2 appear in the public game feed.

A trusted runner can publish timed Islets games and players together via `POST /api/runner/games` with the existing bearer token. Set `league` to `fast` or `minute` and omit `season`. Use the usual `games` array (up to 50 games with gzipped, base64 replays) and optionally a `players` array. For example, a runner can register an agent with a measured rating and mean turn time before sending games.

```json
{
  "league": "minute",
  "players": [{"id":"example-agent","name":"Example","type":"agent","rating":1120,"seconds":42.1}],
  "games": []
}
```

Each ID belongs to one player type in that league. The runner enforces the evaluation conditions and clock and can update ratings for `code`, `agent`, `coding-eval` and `reasoning-eval`. Only `reference` Elo stays fixed. In both leagues, the site uses the reported deviation to mark eval ratings above 75 Elo of uncertainty as provisional. Once an eval has a deviation and 90% interval, include both in every update. A Fast Coding Eval keeps its original tournament record when the runner publishes a new estimate.

Refer to an existing entry such as `naval` directly in `p1` or `p2`. Reposting a game by name replaces it without counting it twice. `GET /api/runner/games?league=minute` lists published names. The existing upload and archived trial publishers keep their original storage keys.

### Uploaded bots

Players can enter each bot version in one Islets league. [My bots](web/mybots.html) defaults to 1 Minute and follows the league selected on the leaderboard. The CLI and API default to Fast for compatibility. Existing uploads stay in Fast. Both leagues show rated versions and their owners under **Code**.

```bash
python bitbath_upload.py bots/my_bot.py --league minute
python bitbath_upload.py bots/my_bot.py --league fast
# On the arena PC with Docker running, use a separate terminal for each queue.
python benchmark.py uploads --league minute
python benchmark.py uploads --league fast
```

- **Uploading.** The site's [My bots](web/mybots.html) page takes a zip of a bot's folder, with its `bot.toml`, or one `.py` file. [web/bitbath_upload.py](web/bitbath_upload.py), which the page links to, uploads a folder or one Python file from the command line. The first time, it asks for an account's email and password, or makes the account, and keeps its API key in `~/.bitbath/upload.json`, so every later upload is one command. Given one Python file, it packs the files that file imports from its own folder and from the repository (`kits/python/bitbath.py`, the bots it builds on), and writes a `bot.toml` that runs it. `--list` lists your uploads, and `--wait` follows one until it's rated. `--login` logs in again, with an email and password or with the API key from the profile page. With `--key` or `BITBATH_API_KEY` it asks nothing, and without a key or a terminal it stops and says so.
- **Coding agents.** The site serves [web/agents.md](web/agents.md) at `/agents.md`: the game, where its rules are, how to write, test, and upload a bot, and what a failed upload means. A player logs in once in their own terminal with `--login`, and then tells an agent to read that page and follow it. The page tells the agent not to ask for the API key, which the script finds by itself.
- **Names and versions.** A name belongs to the account that first uploads under it, and the season's own bots keep theirs. Each upload is the name's next version, plays as the guest `<name>-v<version>`, and is rated on its own. A zip may hold 768 KB, and an account may have three versions waiting at once.
- **Runners.** Each league has an independent queue and runner lock. The runner polls every ten seconds (`--every`) or processes pending uploads once (`--once`). The runner adds missing Python dependencies from the kit and reference bots. Uploaded code builds and plays in a Linux container without network access.
- **1 Minute.** The runner needs the release build of `bitbath`, the Islets benchmark image and a linked results checkout for the six pinned Code builds. It uses 60 seconds per turn with no bank for both seats. The first game checks the upload under that clock. A program that forfeits this check fails the upload. By default it plays both seats against the seven references and six Code builds on seed 8411 (26 games). `--seeds N` schedules N consecutive seeds. Each verified replay updates the upload's Elo, 90% credible interval, record and average turn time. Opponent ratings stay unchanged. After an interruption the runner skips published games and retries any saved result.
- **Fast.** The runner checks each guest as `guest add --as-is` does, then plays it against the current Islets tournament field and other uploads with `arena --guest`. It uses the season's first five seeds from both seats, with eight jobs by default. Use `--season`, `--seeds` and `--jobs` to change these settings. A higher seed count also fills in missing games for prior versions. The runner reports progress every five minutes, posts the fitted guest table and publishes missing replays. A failed check appears in My bots.
- **Setting it up.** The site needs migrations through 0017 and a `BITBATH_RUNNER_TOKEN` secret, a random string. The runner asks for the same string the first time and keeps it in `~/.bitbath/runner.json`, and `--new-token` replaces it. On Cloudflare the secret goes in the Worker's Settings, under Variables and Secrets, or in from `site/` with `node node_modules/wrangler/bin/wrangler.js secret put BITBATH_RUNNER_TOKEN`. Until the site has it, the runner's endpoints answer 503, the runner says what to do and keeps trying, and uploads wait.
- **API.** [site/uploads.mjs](site/uploads.mjs) accepts `GET` and `POST /api/uploads` with a session token or a player API key. Include `"league": "minute"` in the POST body for 1 Minute. Use `?league=minute` on `GET /api/uploads/standings`, `GET /api/arena/bots/<bot>` and the authenticated `GET /api/runner/uploads`. The minute runner posts one result at a time to `/api/runner/uploads/<id>/game`. The Fast runner uses `/api/runner/ratings`. [site/arena.mjs](site/arena.mjs) serves replays at `/api/arena/replays/<season>/<game>`.

### Hosted bots

Players can choose the league's Code bots on [Islets · 1 Minute](https://bitbath-arena.adum.workers.dev/play.html?map=islets&league=minute) or from their profiles. The Play page lists offline opponents with their ratings and lets you select them once they come online. Run this command from the repository with Docker running, the Islets image installed, Node.js on the path and the [private results checkout linked](COMBO.md#private-storage).

```bash
python benchmark.py host --league minute --jobs 2 --cpus 4
```

By default the host builds all [pinned Code bots](bench/minute-builds.json) in an offline container. To run a subset, add one `--bot` per opponent, for example `--bot riptide --bot fathom`. Only successful builds go online. The site checks each bot's revision and reads its current 1 Minute Elo when the game starts. Each bot uses its rated two-thread settings and gets 60 fresh seconds per turn with no bank. The human is untimed. A rated result changes only the human’s 1 Minute rating.

Check [1 Minute availability](https://bitbath-arena.adum.workers.dev/api/hosted?league=minute). The host checks in every minute. After three minutes without a check-in, the site marks the bots offline and stops accepting new games against them. Use Ctrl+C or `python benchmark.py host --league minute --stop` on the host machine to finish active turns and stop serving. After a restart, repeat the start command. Each bot keeps its memory across long human pauses while its process lives. A restart preserves the game on the site but loses the bot’s private estimates of unseen units.

**Fast hosting** runs separately and uses the arena’s own season and guests. Each league has its own host, queue and limit of three games per player. The authenticated runner uses `/api/runner/host/minute` for 1 Minute and `/api/runner/host` for Fast.

```bash
python benchmark.py host      # here, with Docker running
```

- **What it hosts.** The bots of the season the homepage shows (`--season`): its reference bots and LLM entries, and its guests, each with its rating. `--bot` hosts only the ones it names. Every minute it tells the site which bots it has, and the Play page lists them after its own bots, marked "on the arena's PC", for as long as it keeps saying so. Ctrl+C tells the site at once that it hosts nothing, after finishing the turns being played. A bot the page runs itself, such as Naval, isn't listed twice.
- **A game.** A person picks one of them and starts a game, rated or not. A rated game counts against the bot's arena rating, as against a reference bot, and only the person's rating moves. A bot without a rating plays only unrated games. A person may have three hosted games going at once per league. The site keeps and referees the game as a match: the page shows only what the person's side sees, there are no draws, and Your games and the person's profile list it until it ends. While the PC is off, the page says so, and the game waits for it.
- **A turn.** Every 2 seconds while games are going (5 while none are), it asks the site for them, and plays the bots' turns as they come, 4 at a time (`--jobs`). Each bot is built in the Islets image the first time a game needs it, as the arena builds it, in one container with no network (`--cpus`, `--memory`). Each game's program runs as a user of its own, in a working directory of its own, and lives from turn to turn. A Fast program that has waited ten minutes for its turn is stopped, and one that has stopped starts again on its next turn, with nothing kept from before. The bot plays against the PC's own copy of the engine the site's server runs, which the site serves at `/bitbath_server.wasm`, so each order's reply comes at once ([bench/referee.mjs](bench/referee.mjs)). Then it sends the turn's orders, and the site plays them again and keeps what it gets. The site's engine changes when the site is deployed, so the PC fetches it when it starts and again as each game starts. An engine can't always read a game that a later one started: a game's copy that can't read its game starts again from the site's engine as it is then.
- **Time and faults.** A Fast bot has the arena's clock (SPEC §7), and 2 seconds more for the trips through Docker. Orders after that are answered `ERR late`, and a bot that hasn't ended its turn 5 seconds later has hung. A bot that crashes or hangs three turns in a row, or doesn't start three times in a row, gives the game up, and so does one that doesn't build, which the site stops offering.
- **What it prints.** A line when a game starts, one for each turn a bot plays (its orders and the seconds it took), one when a bot is built, restarts, or crashes, and one when a game ends. A problem on the PC's side, such as the site not answering, is printed once and tried again every 30 seconds.
- **Setting it up.** The site needs migration 0008, which the deploy applies. The command uses the runner token that `python benchmark.py uploads` keeps, and asks for it if there's none, and it needs Node.js for its copy of the engine. It can run beside the uploads runner. The API is in [site/hosted.mjs](site/hosted.mjs): `GET /api/hosted` lists the bots while the PC is on, `POST /api/hosted/games` starts a game, and the PC's calls are under `/api/runner/host`.

### The starter kit

`python benchmark.py export --track <track> <directory>` writes a track's kit on its own, to read what a model is given.

- **Contents.** A kit holds only what its track's `kit.txt` lists. Micro's has the engine and runner, the Python kit, six sample bots (random, greedy, turtle, volley, raider, and rush), three rule presets, and SPEC.md. Islets' has STRATEGIC.md as well, and its bots are Naval, with Supply and Vanguard, and Forager. The other bots in `bots/` are left out, so that they can serve as opponents no model has seen. The prompt and the kit's README tell the model how strong they are, so that it knows what it is up against without seeing their code: micro's by how they rate against greedy, and Islets' by their results against Naval. Two micro runs with a held-back bot in the kit both submitted that bot with a number or two changed. Each track's `kit/` adds the kit's own README, which is the task a model reads, and a placeholder bot.
- **Source.** The files come from a commit, `HEAD` unless `--rev` names another, and not from the files on disk. Changes that aren't committed don't reach the kit, and `export` warns about them.
- **Identity.** `export` prints the commit and a hash over every file in the kit. The image carries both, and every entry records them.
- **What a kit doesn't say.** No file in a kit names a reference bot that its track holds back, or gives a seed that its tournament plays. `bench.test_bench` checks the kits for both as the files here would make them, and `export` warns about a kit that has either. The Islets image built on 2026-12-01, from commit `bd5d697`, holds a kit that has both: its STRATEGIC.md names the four held-back bots with their ratings, and gives the tournament's seeds. One entry was built from that kit, `20261203-090946-claude-opus-5-5`. It quoted the top rating as the mark to reach, and its commands played none of those seeds.

### Bot directories

A bot directory is the form a bot is submitted in: a directory with a `bot.toml` beside the bot's files.

```toml
run = "python bot.py"
# build = "cargo build --release --offline"
```

- **Running.** A bot directory works wherever a bot command does, as in `--p1 <dir>` or `--bot <name>=<dir>`. The `run` command starts in the game's working directory, like any bot, and whatever it names in the bot directory is found there.
- **Checking.** `bitbath check <dir>` makes sure the directory holds at most 20 MB, runs its `build` command in it, and plays the bot against itself. It fails if either side crashes, hangs, or doesn't start.
- **Building.** Only `check` builds. `play` and `tournament` run a bot directory as it is.
- **Users.** When the runner is root on Linux or macOS, a bot directory's programs run as the user who owns the directory, or, if root owns it, as the user numbered like its group. The runner then also keeps replays and results to itself. This is what the arena's isolation rests on.

## Repository layout

```
engine/         Rust: rules, map generation, vision, order processing. No I/O.
runner/         Rust: the bitbath command (bot processes, clocks, replays, tournaments, ratings).
wasm/           The engine compiled to wasm for the viewer.
web/            The replay viewer and play UI, with its built-in bots.
kits/python/    Python starter kit and its tests.
bots/           Reference and sample bots, index.json, what's known about each, and ratings.json, how they rate.
tests/vectors/  Golden test vectors shared by the engine and kits.
configs/        Rule presets.
scripts/        Viewer build and server, the bots' ratings, and the test vector generator.
bench/          The benchmark: its tracks and their starter kits, the containers, model runs, the arena, the uploads runner and bot host, and a model playing by hand.
benchmark.py    The benchmark's command line.
containers/     The benchmark image, the training image for runs with a GPU, and the seccomp profile for Claude Code's sandbox.
```

## Tests

```bash
cargo test --workspace
python kits/python/test_bitbath.py
python -m unittest bench.test_bench
python -m unittest bench.test_play
python -m unittest bench.test_rated
python -m unittest bench.test_combo
python -m unittest bench.test_codex
python -m unittest bench.test_claude
python tests/test_bot_index.py
node --test tests/bot-names.test.cjs
node --test tests/autopilot.test.cjs
```

The last plays the Play page's autopilot through whole games, and needs the web engine built (`python scripts/build_web.py`). Node 16 needs `--experimental-wasm-reftypes` as well.

To test city build shortcuts in a browser, open [the build shortcut test](http://localhost:8000/tests/build-shortcuts.html) with `python scripts/serve.py` running. It checks immediate purchases by click and keyboard, city limits and refunding gold or bread with Undo.

The [board selection test](http://localhost:8000/tests/board-selection.html) checks clicks, taps, cycling, city access, zoom and group selection on Micro and Islets. It compares movement ranges with the route planner and checks passenger selection, cancellation, individual landings and group landings.

The [home city lettering test](http://localhost:8000/tests/home-labels.html) checks both map edges, panning, zooming, long names, and the switch from live play to a replay.

The [undo test](http://localhost:8000/tests/undo.html) checks the button and keyboard shortcuts, replay and recording consistency, combat, group moves, supply and routes, and the limits at new visibility and turn changes.

The [end-turn test](http://localhost:8000/tests/end-turn.html) checks remaining actions, automatic orders, capture progress, optional builds, row selection, cancellation and keyboard confirmation.
The [opponent turn test](http://localhost:8000/tests/turn-recap.html) checks the automatic recap, immediate input, combat, replay, report previews, phone layout and quiet turns.

The [wagon route test](http://localhost:8000/tests/wagon-routes.html) checks Gather wheat on Islets seed 77905, including the lists, map picker, Auto, saving, repairs and later interruptions.

The [sound test](http://localhost:8000/tests/sound-volume.html) renders every effect at 50% and 100% in the browser. It checks mute and overlapping sounds without playing through your speakers or changing your saved volume.

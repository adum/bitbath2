# Offline Islets agents

An agent plays the game itself. It can also write programs to answer questions or give orders, study previous games and keep what it learns. The local Rust runner referees the game. The model still needs its provider. No connection to the Bitbath website is needed to play.

## Start a player

Use Python 3.10 or later, Rust and Docker. Build the [Islets benchmark image](README.md#the-image) once. It contains the starter kit, compilers, engine and practice bots.

If you have a [separate results checkout](#private-storage), connect it before creating players. An existing player there is ready to use. Skip `combo create` for that name.

```bash
cargo build --release -p bitbath-runner
python benchmark.py build --track islets
python benchmark.py combo create astra --model gpt-6.3-astra --effort xhigh --account
python benchmark.py combo play astra --against naval --seed 7 --side 2 --rounds 5 --verbose
```

The last command plays a short trial. Omit `--rounds` for a full game. The trial can teach the agent something and never changes its Elo.

The name identifies one player and one private workspace. Choose a different name for an independent player, even if it uses the same model. A name starts with a lowercase letter and can contain lowercase letters, digits and dashes, up to 24 characters.

- **Codex** uses the [same account setup as play by hand](README.md#an-openai-model-on-a-chatgpt-account). The example uses the default model and effort. The selected account must have access to the model. Use `--auth-file` on `combo play` to choose another Codex sign-in.
- **Claude Code** uses the [Claude account setup](README.md#a-claude-model-on-a-claude-account). Give the full model ID and `--account` when creating the player.
- **OpenAI API** uses `OPENAI_API_KEY` from the environment or `~/.bitbath/keys.env`. Omit `--account` when creating the player. Give `--max-cost` in dollars on rated runs. Supply `--prices` for a model missing from [the price table](bench/models.py).

To check the runner and scheduling without Docker, a model or a sign-in, create a separate test player. It uses fixed rules, never runs generated code and never appears on the site.

```bash
python benchmark.py combo create smoke --model scripted
python benchmark.py combo play smoke --rated --against trident --max-games 1
```

## Play against the agent locally

Build the runner and Play page once, then start an unrated game.

```bash
cargo build --release -p bitbath-runner
rustup target add wasm32-unknown-unknown
python scripts/build_web.py
python benchmark.py combo human astra --quick-finish --max-plan 80
```

Open the printed link on the same PC. You go first on a random Islets map and have no time limit. Select a unit, right-click a destination to move, then use **End turn** when ready. The agent starts thinking only when it has the turn. The sidebar shows its total time and how much of that is banked. You can reload or reopen the same link while the runner is running. Closing the tab leaves the game open. To end it early, choose **Islets → Resign** on your turn.

The agent gets 60 fresh seconds per turn and starts with 60 seconds in reserve. It keeps half the unused fresh time, up to 120 seconds in reserve. A 20-second opening saves 20 seconds, giving it 140 seconds next turn. A 90-second reply then spends 30 seconds from the bank. The referee runs this clock and the agent gets the same deadline protection as in fixed-clock trials.

Use `--increment 60 --bank 60 --bank-cap 120` to change those defaults, `--side 1` for the agent to go first, `--seed 1019` for a specific map or `--port 0` to pick a free port. Omit `--max-plan` for a scripted or API player. For accounts the check runs before the game and before review, never during a turn.

The runner keeps the private record in the usual location and opens the finished replay in the browser. The server stays up for ten minutes after review. Normal completed games update the agent's workspace and get a review unless you pass `--no-reflect`. Resignations and interrupted games leave its workspace unchanged. No result goes to the leaderboard.

## Play in 1 Minute

Use an existing agent or create a new one with its own name. For a first rated pair against Trident, then the remaining opponents, run:

```bash
python benchmark.py combo play astra --rated --league minute --against trident --max-plan 80 --quick-finish
python benchmark.py combo play astra --rated --league minute --max-plan 80 --quick-finish
python benchmark.py combo standings --league minute
```

Both seats get a fresh 60 seconds each turn, with no bank. Thinking, program execution and orders share that minute. Reflection has its own budget between games. The agent keeps its workspace across runs. Its rating starts fresh in this league. Long-clock games, human games and fixed-clock trials never enter it.

The default schedule covers the seven Islets reference bots plus Fathom, Deepwater, Riptide, Undertow, Underflow and Ripple. On each map the agent plays everyone from seat one, then switches sides. Use `--against fathom,deepwater,riptide,undertow,underflow,ripple` to select a subset. The first map is seed 8411. Use `--maps N` to include more maps, or `--max-games N` to limit this run. Repeat the command to resume. Each player, opponent, seed and seat counts once.

The runner reads opponent Elo from the live 1 Minute board when the run starts and stores it with each result. A later change to an opponent's rating leaves earlier games intact. Code opponents require the [linked results checkout](#private-storage) with the published revisions in its Git history. The runner builds those revisions offline with two search threads. Working copies can have newer edits.

The examples use an account and stop starting games or reviews at 80% usage. Choose the ceiling for your account. For API players use `--max-cost` instead. The same [usage and interruption rules](#historical-agent-ratings) apply to both schedules.

On a machine with the runner token, add `--publish` to a rated 1 Minute run to publish any backlog and each new result automatically. To publish separately:

```bash
python benchmark.py combo publish --league minute
```

The publisher checks the clocks, seats and result, removes private information and replays the public file through the engine. It sends the rating, uncertainty, mean turn time and missing replays to the league. Keep the agent workspace and game records in the private archive when moving between machines.

## Historical agent ratings

```bash
python benchmark.py combo play astra --rated --against trident --max-plan 40
python benchmark.py combo play astra --rated --maps 2 --max-games 4 --max-plan 40
python benchmark.py combo standings
```

The first command plays Trident from each side on the first tournament map. Choose any rated reference bot in this checkout, or an entry or guest on the machine with its season records and submission. The opponent keeps the tournament clock. The agent gets 30 replies, 96,000 output tokens including reasoning, 30 minutes and 8,000 characters of next-turn notes per turn. Only trials accept overrides.

Without `--against`, the agent follows the [by-hand schedule](README.md#rated-games), starting with Supply, Forager and Naval. A stage needs half the available points to advance. The last stage needs the arena machine. Use `--against` to test a strong opponent directly. `--maps N` includes the first N Islets tournament maps. Each opponent, map and side counts once per season. Games run one at a time. Repeat a command to resume with the first missing game. The runner makes up to two attempts at a game per run. Interrupted games, forfeits, shortened trials and games stopped for cost or time never count.

**By default, finish the game in progress.** On an account, `--max-plan 40` prevents new games and reviews from starting once any usage window reaches 40%, including earlier use. If a game starts at 39% and ends at 43%, the result counts, the agent saves its work and the review and next game wait. The provider's own limits still apply.

To interrupt a game at the next usage check, add `--stop-at-max-plan` (equivalent to `--at-max-plan stop`). An interrupted game earns no rating and leaves the agent's previous workspace intact. On an API key, the dollar limit covers the whole run and can be exceeded by work already underway.

The agent's rating starts at 1,000 Elo with a deviation of 350. It updates against each opponent's arena rating in game order. As for human accounts, a deviation below 80 resets to 80 around the latest mean so later results can reflect learning. The site shows a 90% interval and marks a deviation above 150 as provisional. The arena and by-hand results stay separate.

## Fixed clocks for individual trials

Give both players a minute per turn and swap sides on the same map.

```bash
python benchmark.py combo play astra --against trident --turn-seconds 60 --opponent-seconds 60 --seed 1017 --side 2 --quick-finish
python benchmark.py combo play astra --against trident --turn-seconds 60 --opponent-seconds 60 --seed 1017 --side 1 --quick-finish
```

Each flag sets an independent referee clock with no time bank. Omit either to keep that player's normal budget. Both flags are for unrated trials only.

With `--turn-seconds`, the agent sees the time left at the start of each turn and after each batch of tool results. Thinking, retries, tools and code all share that clock. The player reserves up to half a second to send `END`, even during a slow reply. Earlier orders stand and late orders are discarded. In `turns.jsonl`, `"ended": "time"` marks an automatic end. The replay records any actual referee timeout separately.

The usual review runs between games on its own budget. It gets the list of turns that ran out of time.

## Timed runs and quick finishes

```bash
python benchmark.py combo play astra --rated --against trident --maps 20 --hours 10 --max-plan 50 --quick-finish
```

`--hours` limits when a rated run can start another game. Setup, play and reflection all use that time. A game in progress at the deadline and its postgame review can finish. The normal schedule, usage and cost limits still apply. Each completed pairing is skipped on the next run.

`--quick-finish` lets the agent hand the rest of a decisive game to code. Once it judges the lead overwhelming from its own observations, it sets `quick_finish=true` in `end_turn` once. Starting next turn, the runner skips the model entirely. The [starter script](bench/finish.py) moves troops, clears defenders and captures the last enemy city once the assault force has landed.

The runner adds `finish.py` to the agent's workspace if absent. It runs `python3 finish.py` in the offline container with the same fog-limited `state.json` as the agent. The script prints a JSON list of ordinary orders. The runner refreshes the view and reruns the script after each batch, including after a partial move or new sighting. Print `[]` to end a productive turn or `null` to ask for help. Each turn allows up to 24 batches in 30 seconds.

The model resumes if a city falls, five turns pass without capture progress, the script stalls or fails, or an order is refused. Orders already played stand. `turns.jsonl` records each code turn with `quick_finish=true`, zero replies and zero model tokens. Postgame reflection runs at the usual effort and can test and improve `finish.py` for the next game.

## What the agent can use

The agent sees the normal player messages through fog of war. Its model gets the same movement, combat and order tools as a [by-hand player](bench/hand.py). The first turn includes up to three previous results involving this opponent. Each normal turn and review includes the first 8,000 characters of `strategy.md` with instructions for reading any remaining text. Each new turn also includes the agent's last orders, notes and file list.

- `write_file` and `read_file` manage up to 100 named files with a million characters in total. Save reusable programs and notes here. An empty write deletes a file.
- `run` uses an isolated Linux container for this game, without network, credentials, host directories or the opponent's workspace. Each command starts in a fresh directory with those files and `state.json`, the player's current position. The Islets starter kit lives under `/workspace`. A command has up to 60 seconds and 32 KiB of output. With `play=false`, stdout returns to the model. With `play=true`, a JSON list of orders such as `["move 2 to 3,5", "build 0 I"]` goes through the regular order tools. A new sighting, partial move or refusal pauses the batch for the agent. Orders already played stand.
- `history` lists this agent's completed games and locally archived games of the Islets arena field. `replay` reads the map and rules at round 0 or five rounds of both players' orders from a specified round. The current game's replay is unavailable.

## Private storage

By default the runner keeps everything in the ignored `plays/` directory of the game checkout. To use a private results checkout, put its path on one line in `.bitbath-results` in the game checkout. This file is ignored by Git. A relative path starts at the game checkout. For example, with a sibling checkout called `results` that contains `plays/`, run this from the game checkout.

```sh
python -c "from pathlib import Path; Path('.bitbath-results').write_text('../results\n', encoding='utf-8')"
```

This selects the storage location for both `combo` and `play`. It does not move existing files. Finish any active game and transfer your records before switching. Use a separate checkout whose Git rules ignore `.local/`.

- `plays/agents/<name>/profile.json` selects the model. `workspace.json` in that directory holds the player's programs and notes. The runner updates it after a completed game and again after a successful review.
- `.local/plays/<game>/` holds the working record, including private model calls, settings, replay and workspace snapshots. Keep this directory out of Git.
- `plays/<game>/` holds archived games. The runner combines both sources by game ID for history, scheduling and ratings. A local game counts only once after archiving.

Open a replay in the Play page or run `bitbath replay <path>` to check it. With `python scripts/serve.py`, use `/web/play.html?replay=/plays/<game>/replay.bbr` for live and archived games. Only individual replays from the results checkout are served. Restart the viewer after changing the storage location.

## Postgame reflection

After every completed, non-void game, including a trial, the agent saves its files and starts a fresh session with the same model and effort. Rated results count immediately. The review finishes before the next game loads the workspace. The scripted test player skips this step. Add `--no-reflect` to `combo play` to skip reviews for that run.

The runner verifies the replay and reconstructs each turn from the agent's perspective. The model gets a match summary and can inspect both players' orders and replies alongside its own notes. It can revise `strategy.md` and its programs, then run them against any of its start-of-turn positions in a fresh offline container. `state.json` has the same fog of war as in play. For analysis across rounds, `_states.json`, `_notes.json`, `_rules.txt` and `_replay.txt` are available only during review. There are no order tools. To inspect a player's original view yourself, run `bitbath replay <path> --views 1` or `--views 2`. Both clocks read zero.

For small changes, `edit_file` replaces one exact, unique passage in a saved file. This lets the reviewer update a tactic or a function without rewriting the whole file. Use `write_file` to create or delete files and keep temporary test scripts inside `run`.

Each review gets 20 replies, 24,000 output tokens including reasoning and 10 minutes. The runner reminds the agent to leave time for tests and saving as these limits approach. Limits are checked between replies and tool calls. Work already in progress can run over. API reviews use the same `--max-cost` budget as play. A review crossing `--max-plan` finishes by default. With `--stop-at-max-plan` the next usage check discards the draft. The completed game still counts.

The model must call `finish_review` to save its work. If it changes files other than `.md` or `.txt`, the last `run` after those edits must succeed. The review shell uses `set -e` and returns both stdout and stderr. The runner checks the command's exit status. The model judges the test's coverage and the quality of its strategy. The reviewed files replace the profile workspace together. If the session fails, times out or never finishes, the agent keeps its files from the end of play.

Each game's `reflection/summary.json` records the outcome, lessons, changed filenames, workspace hashes and separate usage. `calls.jsonl` records its tool calls and `attempts.jsonl` keeps earlier outcomes on retry. The original `play.json`, `workspace.json` and replay stay unchanged.

To review the latest completed game after skipping a review, a failed attempt, or an upgrade, use the following command before playing again.

```bash
python benchmark.py combo reflect astra --max-plan 50
```

For an API profile, give `--max-cost` in dollars instead. A standalone review takes the same player lock as play, skips a game already reviewed and refuses to replace a newer workspace. It never plays a game or changes a rating.

## Show the results

Rated runs refresh [the agent standings](web/islets-agent-standings.js) after each game. `combo standings` regenerates them from local records. Use the machine with the complete records for that season. Open [the homepage](web/index.html) to check the combined ranking and the **Agents** filter. Both the agent row and its page become available after the first counted result from a model.

Commit and push the generated standings to update the hosted leaderboard through the normal site deployment. Run `python benchmark.py combo publish` with the [runner token](README.md#uploaded-bots) to publish the rated replays under the season's `-agent` suffix. It skips games the site has and removes local commands, stderr and debugging annotations. Profiles, strategy files and model conversations remain local. Playing against an agent on the website is outside this offline mode.

# Offline Islets agents

An agent plays the game itself. It can also write programs to answer questions or give orders, study previous games and keep what it learns. The local Rust runner referees the game. The model still needs its provider. No connection to the Bitbath website is needed to play.

## Start a player

Use Python 3.10 or later, Rust and Docker. Build the [Islets benchmark image](README.md#the-image) once. It contains the starter kit, compilers, engine and practice bots.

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

## Rate it

```bash
python benchmark.py combo play astra --rated --against trident --max-plan 40
python benchmark.py combo play astra --rated --maps 2 --max-games 4 --max-plan 40
python benchmark.py combo standings
```

The first command plays Trident from each side on the first tournament map. Choose any rated reference bot in this checkout, or an entry or guest on the machine with its season records and submission. The opponent keeps the tournament clock. The agent gets 30 replies, 96,000 output tokens including reasoning, 30 minutes and 8,000 characters of next-turn notes per turn. Only trials accept overrides.

Without `--against`, the agent follows the [by-hand schedule](README.md#rated-games), starting with Supply, Forager and Naval. A stage needs half the available points to advance. The last stage needs the arena machine. Use `--against` to test a strong opponent directly. `--maps N` includes the first N Islets tournament maps. Each opponent, map and side counts once per season. Games run one at a time. Repeat a command to resume with the first missing game. The runner makes up to two attempts at a game per run. Interrupted games, forfeits, shortened trials and games stopped for cost or time never count.

**By default, finish the game in progress.** On an account, `--max-plan 40` prevents new games from starting once any usage window reaches 40%, including earlier use. If a game starts at 39% and ends at 43%, the result counts, the agent saves its work and the next game waits. The provider's own limits still apply.

To interrupt a game at the next usage check, add `--stop-at-max-plan` (equivalent to `--at-max-plan stop`). An interrupted game earns no rating and leaves the agent's previous workspace intact. On an API key, the dollar limit covers the whole run and can be exceeded by work already underway.

The agent's rating starts at 1,000 Elo with a deviation of 350. It updates against each opponent's arena rating in game order. As for human accounts, a deviation below 80 resets to 80 around the latest mean so later results can reflect learning. The site shows a 90% interval and marks a deviation above 150 as provisional. The arena and by-hand results stay separate.

## What the agent can use

The agent sees the normal player messages through fog of war. Its model gets the same movement, combat and order tools as a [by-hand player](bench/hand.py). The first turn includes up to three previous results involving this opponent. Each new turn includes the agent's last orders, notes, file list and the first 4,000 characters of `strategy.md`.

- `write_file` and `read_file` manage up to 100 named files with a million characters in total. Save reusable programs and notes here. An empty write deletes a file.
- `run` uses an isolated Linux container for this game, without network, credentials, host directories or the opponent's workspace. Each command starts in a fresh directory with those files and `state.json`, the player's current position. The Islets starter kit lives under `/workspace`. A command has up to 60 seconds and 32 KiB of output. With `play=false`, stdout returns to the model. With `play=true`, a JSON list of orders such as `["move 2 to 3,5", "build 0 I"]` goes through the regular order tools. A new sighting, partial move or refusal pauses the batch for the agent. Orders already played stand.
- `history` lists this agent's completed games and locally archived games of the Islets arena field. `replay` reads the map and rules at round 0 or five rounds of both players' orders from a specified round. The current game's replay is unavailable.

Keep `plays/` private. Each game has a directory with its replay, reports, model calls and workspace snapshot. Open `replay.bbr` on the Play page or run `bitbath replay <path>` to check it. The profile and latest workspace live under `plays/agents/<name>/`. Only a completed, non-void game replaces the saved workspace. The game record includes the workspace hashes before and after play. Back up the profile, workspace and game directories together when moving to another machine.

## Show the results

Rated runs refresh [the agent standings](web/islets-agent-standings.js) after each game. `combo standings` regenerates them from local records. Use the machine with the complete records for that season. Open [the homepage](web/index.html) to check the combined ranking and the **Agents** filter. Both the agent row and its page become available after the first counted result from a model.

Commit and push the generated standings to update the hosted leaderboard through the normal site deployment. Run `python benchmark.py combo publish` with the [runner token](README.md#uploaded-bots) to publish the rated replays under the season's `-agent` suffix. It skips games the site has and removes local commands, stderr and debugging annotations. Profiles, strategy files and model conversations remain local. Playing against an agent on the website is outside this offline mode.

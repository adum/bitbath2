"""Offline Islets agents. One profile, one workspace, one game at a time."""

import math
import re
import time

from . import agent, minute, play, rated, reflection
from .run import write_json
from .sandbox import BenchmarkError, ROOT


def commands(parser):
    actions = parser.add_subparsers(dest="action", required=True)
    create = actions.add_parser("create", help="create an Islets agent with a permanent name and model")
    create.add_argument("agent", metavar="NAME")
    create.add_argument("--model", default="gpt-6.3-astra", help="model id (default gpt-6.3-astra), or scripted to test")
    create.add_argument("--effort", default="xhigh", help="reasoning effort (default xhigh)")
    create.add_argument("--account", action="store_true", help="use Codex or Claude Code on an account instead of an API key")
    create.set_defaults(provider="openai", auth_file=None)

    game = actions.add_parser("play", help="play one trial or resume a rated schedule")
    game.add_argument("agent", metavar="NAME")
    game.add_argument("--against", metavar="BOT", help="one opponent, or a comma-separated list for 1 Minute")
    game.add_argument("--rated", action="store_true", help="play both seats on tournament maps, defaulting to the by-hand schedule")
    game.add_argument("--publish", dest="publish_each", action="store_true",
                      help="publish completed rated 1 Minute games after each review")
    game.add_argument("--maps", type=int, default=1, help="first N tournament maps for rated games (default 1)")
    game.add_argument("--max-games", type=int, help="stop this rated run after N games")
    game.add_argument("--hours", type=float, help="stop starting rated games after this many hours, including reviews")
    game.add_argument("--no-reflect", action="store_true", help="skip postgame review and keep the files as played")
    human = actions.add_parser("human", help="play an agent yourself in a local browser, without a human clock")
    human.add_argument("agent", metavar="NAME")
    human.add_argument("--port", type=int, default=8767, help="loopback port (default 8767, 0 picks a free one)")
    human.add_argument("--side", type=int, choices=(1, 2), default=2, help="agent seat (default 2, you go first)")
    human.add_argument("--seed", type=int, help="Islets map seed (random by default)")
    human.add_argument("--increment", type=int, default=60, help="fresh seconds per agent turn (default 60)")
    human.add_argument("--bank", type=int, default=60, help="initial reserve in seconds (default 60)")
    human.add_argument("--bank-cap", type=int, default=120, help="maximum reserve in seconds (default 120)")
    human.add_argument("--max-plan", type=float, metavar="PERCENT", help="check account use before starting and reviewing")
    human.add_argument("--no-reflect", action="store_true", help="skip postgame review")
    human.set_defaults(track="islets", rounds=None, rated=False, no_check=False, at_max_plan="finish")
    review = actions.add_parser("reflect", help="review the latest completed game without playing again")
    review.add_argument("agent", metavar="NAME")
    review.set_defaults(track="islets", rounds=None, rated=False, no_check=True)
    for action in (game, review, human):
        action.add_argument("--quick-finish", action="store_true", help="let the agent hand a decisive lead to an offline script with no model calls")
        action.add_argument("--max-cost", type=float, help="API dollar limit including reviews, required for "
                            "rated runs and standalone reviews")
        action.add_argument("--prices", help="API prices per million tokens, input,output or input,cached,written,output")
        action.add_argument("--auth-file", help="optional alternative Codex auth.json")
        if action is not human:
            play.add_plan_arguments(action, review=action is review)
    trial = game.add_argument_group("single trial")
    trial.add_argument("--side", type=int, choices=(1, 2), default=1)
    trial.add_argument("--seed", type=int, default=1)
    trial.add_argument("--rounds", type=int, help="use a shorter game")
    trial.add_argument("--verbose", action="store_true", help="show orders and notes")
    trial.add_argument("--turn-seconds", type=int, help="fixed referee clock for the agent, in seconds per turn")
    trial.add_argument("--opponent-seconds", type=int, help="fixed referee clock for the bot, in seconds per turn")
    for name, value in agent.LIMITS.items():
        if name == "seconds":
            continue
        trial.add_argument("--" + ("" if name == "notes" else "turn-") + name, type=int, default=value,
                           help=f"default {value}")
    game.set_defaults(track="islets", at_once=1, no_check=False, list=False, standings=False, publish=False)
    standings = actions.add_parser("standings", help="recalculate the agent leaderboard from local games")
    publish = actions.add_parser("publish", help="send public rated replays to the site with the runner token")
    for action in (game, standings, publish):
        action.add_argument("--league", choices=[minute.LEAGUE],
                            help="use the 1 Minute league instead of historical agent trials")
    parser.set_defaults(run=command)


def command(args):
    if args.action == "standings":
        table = rated.standings(ROOT, "islets", agents=True, timed=True) if args.league else rated.refresh(ROOT, agents=True)
        print(rated.shown(table))
        return
    if args.action == "publish":
        if args.league:
            minute.publish(ROOT)
        else:
            rated.publish(ROOT, "islets", agents=True)
        return
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,23}", args.agent):
        raise BenchmarkError("agent names start with a lowercase letter and use up to 24 letters, digits or dashes")
    profile = play.PLAYS / "agents" / args.agent / "profile.json"
    player = agent.player_id(args.agent)
    if args.action == "create":
        if not args.model or not args.effort or (args.model == "scripted" and args.account):
            raise BenchmarkError("give a model and effort, or use scripted without --account")
        provider = play.provider_of(args)
        if profile.parent.exists():
            raise BenchmarkError(f"agent {args.agent} already exists")
        profile.parent.mkdir(parents=True)
        write_json(profile, dict(model=args.model, effort=args.effort, provider=provider, account=args.account))
        print(f"Created {player} ({args.model}, {provider}). Its private files are in {profile.parent}.")
        return
    saved = play.read_json(profile)
    if not saved:
        raise BenchmarkError(f"create the agent first with python benchmark.py combo create {args.agent}")
    args.model, args.effort = saved["model"], saved["effort"]
    args.account, args.provider = saved["account"], saved["provider"]
    if args.max_cost is not None and (not math.isfinite(args.max_cost) or args.max_cost <= 0):
        raise BenchmarkError("--max-cost must be a finite positive amount")
    if args.action == "reflect":
        with rated.hold(player):
            return reflection.latest(args)
    if args.action == "human":
        from . import manual
        return manual.serve(args)
    args.turn_clock = args.turn_seconds is not None
    if args.publish_each and not args.league:
        raise BenchmarkError("--publish needs --rated --league minute")
    if args.rated and (args.turn_clock or args.opponent_seconds is not None):
        raise BenchmarkError("--turn-seconds and --opponent-seconds are for trials only")
    if not args.turn_clock:
        args.turn_seconds = agent.LIMITS["seconds"]
    if args.league:
        if not args.rated:
            raise BenchmarkError("--league minute needs --rated")
        args.turn_clock = True
        args.turn_seconds = args.opponent_seconds = minute.LIMITS["seconds"]
    if args.opponent_seconds is not None and args.opponent_seconds < 1:
        raise BenchmarkError("--opponent-seconds must be at least 1")
    if args.hours is not None:
        if not args.rated or not math.isfinite(args.hours) or args.hours <= 0:
            raise BenchmarkError("--hours needs --rated and a finite positive number of hours")
        args.start_before = time.monotonic() + args.hours * 3600
    if args.rated:
        # The rated scheduler holds the same lock for the entire run.
        return play.play(args)
    if not args.against:
        raise BenchmarkError("give --against BOT for a trial, or --rated for rated games")
    if args.maps != 1:
        raise BenchmarkError("--maps is for --rated, use --seed for a trial")
    with rated.hold(player):
        return play.play(args)

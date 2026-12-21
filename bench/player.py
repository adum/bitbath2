"""Plays one side with a model. It sees only the player's view and gives
orders through tools. A by-hand player gets only hand.py. An offline
agent also gets agent.py's memory, history and isolated code execution.

The runner starts this as it starts any bot, and gives its seat a time of
its own for a turn with --time1 or --time2:

    python bench/player.py <settings.json>

`play.py` writes the settings. The game's record goes into the directory
they name: the briefing, every turn, every reply with its tool calls, and a
summary that is rewritten after each turn.
"""

if __name__ == "__main__" and not __package__:
    # Run as a script, as the runner runs a bot: become the package's module.
    import sys
    from pathlib import Path
    sys.path[0] = str(Path(__file__).resolve().parents[1])
    from bench.player import main
    raise SystemExit(main())

import json
import sys
import time
import traceback
from dataclasses import asdict
from pathlib import Path

from .hand import Hand, bb
from .models import ModelError, Usage, cost, make
from .turn_clock import TurnClock, TurnExpired

# What a turn may use, unless the settings say otherwise: the model's
# replies, their tokens of output with the reasoning counted, seconds, and
# the characters of notes kept for the next turn. This is the player's
# clock, in place of the rules' (SPEC §7).
LIMITS = {"replies": 8, "tokens": 32000, "seconds": 600, "notes": 2000}
# A turn with fewer tokens left than this is over: a reply cut off before
# its first order is no use.
FLOOR = 600
# How many of a turn's orders the next turn's report repeats.
LAST_ORDERS = 20


class Stop(Exception):
    """The player gives the game up, for a reason that isn't the game's."""


class Journal:
    """The files a game leaves in its directory."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def write(self, name, text):
        (self.directory / name).write_text(text, encoding="utf-8", newline="\n")

    def append(self, name, record):
        with open(self.directory / name, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(record) + "\n")

    def summary(self, value):
        temporary = self.directory / "summary.json.tmp"
        temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8", newline="\n")
        # The command that plays the game looks at the summary while the game goes on, and Windows won't replace a
        # file that another program has open. It is open for an instant, so this is tried again, for up to 10 seconds.
        for left in range(200, -1, -1):
            try:
                temporary.replace(self.directory / "summary.json")
                break
            except PermissionError:
                if not left:
                    raise
                time.sleep(0.05)

    def log(self, text):
        with open(self.directory / "player.log", "a", encoding="utf-8", newline="\n") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")


class Player:
    def __init__(self, settings, read, write, model=None, journal=None):
        self.settings = settings
        self.limits = {**LIMITS, **(settings.get("limits") or {})}
        self.journal = journal or Journal(settings["directory"])
        self.model = model or make(settings, self.journal.log)
        self.read = read
        if settings.get("agent"):
            from .agent import AgentHand
            self.hand = AgentHand(read, write, settings)
        else:
            self.hand = Hand(read, write)
            if settings.get("turn_clock"):
                self.hand.memory += f"""
== Turn clock ==
You have {self.limits['seconds']} seconds per turn with no time bank. Thinking and tool calls count.
The countdown includes a small safety margin. Give your most important orders early, in batches.
Leave time for end_turn with short notes. When time runs out, orders already played stand and
late replies are discarded.
"""
        # What the player remembers from its last turn.
        self.notes, self.cut_short, self.last_orders = "", False, []
        self.usage = Usage()
        self.totals = {"turns": 0, "replies": 0, "orders": 0, "refused": 0, "ended": {}, "seconds": 0.0}
        self.seconds = 0.0
        self.stopped = None

    def summary(self):
        hand, state = self.hand, self.hand.state
        return {
            "id": self.settings.get("id"),
            "model": self.settings.get("model"),
            "provider": self.settings.get("provider"),
            "effort": self.settings.get("effort"),
            "limits": self.limits,
            "player": getattr(hand, "player", None),
            "round": state.round if state else 0,
            "result": {"winner": hand.over[0], "reason": hand.over[1]} if hand.over else None,
            "stopped": self.stopped,
            "totals": {**self.totals, "sent": hand.sent, "usage": asdict(self.usage)},
            # What a model reached through a program of its own, as Codex is, has to say of it.
            **({"through": self.model.record()} if hasattr(self.model, "record") else {}),
        }

    def play(self):
        """Plays the game to its end. Afterward `stopped` says why, if the
        player gave it up."""
        hand, limits = self.hand, self.limits
        try:
            hand.start()
            if not hand.rules.supply:
                raise Stop("play by hand is set up for the strategic rules, with supply on, and this game is "
                           "played without them")
            briefing = hand.briefing(limits["replies"], limits["tokens"], limits["notes"])
            self.journal.write("briefing.txt", briefing)
            if hasattr(self.model, "watch"):
                self.model.watch(hand)
            self.model.begin(briefing, hand.tools(limits["notes"]))
            hand.write("READY")
            while hand.over is None:
                first = self.read()
                word = first.split(None, 1)[0] if first.strip() else ""
                if word == "TURN":
                    hand.begin_turn(first)
                    self.turn()
                elif word == "GAMEOVER":
                    hand.finish(first)
        except bb.GameOver:
            pass    # the referee ended the game, or went away
        except (Stop, ModelError) as e:
            self.stopped = str(e)
        except Exception as e:
            self.stopped = f"an error in the player: {type(e).__name__}: {e}"
            self.journal.log(traceback.format_exc())
        finally:
            self.journal.summary(self.summary())
            if hasattr(self.model, "close"):
                self.model.close()

    def turn(self):
        hand, limits = self.hand, self.limits
        clock = None
        started = time.monotonic()
        if self.settings.get("turn_clock"):
            started = hand._turn_start
            clock = TurnClock(hand, limits["seconds"])
            hand.clock = self.model.clock = clock
        quick = getattr(hand, "quick", False)
        replies, spent, used = 0, 0, Usage()
        notes, refused, report, ended, resume = None, hand.refused, "", None, None
        try:
            if quick:
                report = "Quick finish by finish.py."
                hand.finish_turn()
                if hand.resume:
                    report += " " + hand.resume
                    # Only defer recovery to next turn if an order actually took effect.
                    quick = len(hand.given) > hand.refused - refused
            if quick:
                ended, notes = "won" if hand.won else "code", self.notes
            else:
                resume = getattr(hand, "resume", None)
                report = hand.report(self.notes, self.cut_short, self.last_orders, limits["replies"], limits["tokens"])
                if self.settings.get("bank"):
                    report += f"\n\nBank at turn start: {hand.state.bank_ms / 1000:.1f} seconds."
                if clock:
                    report += "\n\n" + self.remaining(limits["replies"], limits["tokens"], clock)
                self.model.turn(report)
                ended = self.out_of(0, 0, started)
            while ended is None:
                if clock and not clock.left():
                    raise TurnExpired
                reply = self.model.ask(limits["tokens"] - spent)
                if reply is None:
                    ended = "unanswered"    # none is coming: the orders given so far stand
                    break
                if not clock:
                    started += reply.lost   # Only an untimed seat can refund retries.
                replies += 1
                spent += reply.usage.output
                used += reply.usage
                self.usage += reply.usage
                results, done = [], []
                try:
                    for call in reply.calls:
                        if (clock or self.settings.get("agent")) and time.monotonic() >= (
                                clock.deadline if clock else started + limits["seconds"]):
                            ended = "time"
                        if ended is not None or hand.won:
                            text = "Not done: your turn was already over."
                        elif call.arguments is None:
                            text = f"{call.name}: its arguments couldn't be read, so nothing was done"
                        elif call.name == "end_turn":
                            if self.settings.get("quick_finish"):
                                hand.finish_next(call.arguments)
                            notes = str(call.arguments.get("notes") or "")[:limits["notes"]]
                            ended, text = "player", "Your turn is over."
                        else:
                            text = hand.tool(call.name, call.arguments)
                        results.append((call.id, text))
                        done.append({"tool": call.name, "arguments": call.arguments, "result": text})
                finally:
                    self.journal.append("calls.jsonl", {
                        "round": hand.state.round, "reply": replies, "seconds": round(reply.seconds, 2),
                        "usage": asdict(reply.usage), "complete": reply.complete, "text": reply.text[:2000],
                        "calls": done})
                self.afford()
                if hand.won:
                    ended = "won"
                elif clock and not clock.left():
                    ended = "time"
                elif ended is None and not reply.complete:
                    ended = "tokens"
                elif ended is None and not reply.calls:
                    ended = "silent"
                ended = ended or self.out_of(replies, spent, started)
                if ended is None:
                    self.model.tell(results, self.remaining(limits["replies"] - replies, limits["tokens"] - spent, clock))
        except TurnExpired:
            ended = "time"
        finally:
            if clock:
                # Send END before disk writes and provider teardown. If the
                # timer already sent it, this is a no-op.
                clock.end()
                if clock.ended >= clock.deadline and not hand.won:
                    ended = "time"
            # A turn is recorded whatever cut it short: the game ending, or the model going away.
            how = ended or ("over" if hand.over else "stopped")
            seconds = (clock.ended if clock else time.monotonic()) - started
            self.journal.append("turns.jsonl", {
                "round": hand.state.round, "at": round(time.time(), 3), "ended": how, "replies": replies,
                **({"bank_ms": hand.state.bank_ms, "time_ms": hand.state.time_ms} if self.settings.get("bank") else {}),
                **({"quick_finish": quick} if self.settings.get("quick_finish") else {}),
                **({"resume": resume} if resume else {}),
                "orders": hand.given, "refused": hand.refused - refused, "usage": asdict(used),
                "seconds": round(seconds, 1), "notes": notes, "report": report})
            totals = self.totals
            totals["turns"] += 1
            totals["replies"] += replies
            totals["orders"] += len(hand.given)
            totals["refused"] += hand.refused - refused
            self.seconds += seconds
            totals["seconds"] = round(self.seconds, 1)
            totals["ended"][how] = totals["ended"].get(how, 0) + 1
            self.journal.summary(self.summary())
            print(f"round {hand.state.round}: {replies} replies, {len(hand.given)} orders, "
                  f"{hand.refused - refused} refused, {used.output} tokens out; ended: {how}", file=sys.stderr)
        if not quick and hasattr(self.model, "rest"):
            # A model that goes on by itself is told the turn is over. A turn that
            # something cut short ends the game, and the model is closed there.
            self.model.rest()
        if notes is not None:
            self.notes, self.cut_short = notes, False
        else:
            self.cut_short = ended
        self.last_orders = hand.given[-LAST_ORDERS:]
        hand.end_turn()

    def out_of(self, replies, spent, started):
        """What of its budget a turn has used up, if anything."""
        limits = self.limits
        if replies >= limits["replies"]:
            return "replies"
        if limits["tokens"] - spent < FLOOR:
            return "tokens"
        if time.monotonic() - started > limits["seconds"]:
            return "time"
        return None

    @staticmethod
    def remaining(replies, tokens, clock=None):
        left = clock.left() if clock else None
        text = f"[{left:.1f} seconds remaining. " if clock else "["
        text += f"This turn you have {replies} repl{'y' if replies == 1 else 'ies'} and about {tokens:,} tokens left."
        if replies == 1 or (clock and left <= 12):
            text += " Give any orders you still have, and call end_turn, in that reply."
        elif clock and left <= 25:
            text += " Play the remaining moves now. Avoid further analysis."
        return text + "]"

    def afford(self):
        prices, most = self.settings.get("prices"), self.settings.get("max_cost")
        if prices and most is not None and cost(self.usage, prices) > most:
            raise Stop(f"the game has cost more than ${most:g}, the most it was allowed")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: python bench/player.py <settings.json>", file=sys.stderr)
        return 2
    settings = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    played = Path(settings["directory"]) / "summary.json"
    if played.exists():
        # A game is played once. Started again, as a replay's Redo would start
        # it, the player would ask the model again and write over the record.
        print(f"player: this game has been played already: its record is in {played.parent}", file=sys.stderr)
        return 2
    # Standard output is the referee's: nothing but the protocol may go there.
    out, sys.stdout = sys.stdout, sys.stderr

    def read():
        line = sys.stdin.readline()
        if not line:
            raise bb.GameOver()
        return line.rstrip("\r\n")

    def write(line):
        try:
            out.write(line + "\n")
            out.flush()
        except OSError:
            raise bb.GameOver() from None    # the referee has gone

    try:
        player = Player(settings, read, write)
    except ModelError as e:
        print(f"player: {e}", file=sys.stderr)
        return 2
    player.play()
    if player.stopped:
        print(f"player stopped: {player.stopped}", file=sys.stderr)
        return 2
    return 0

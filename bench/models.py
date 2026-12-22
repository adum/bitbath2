"""The models that can sit in a player's place (`player.py`): one behind
OpenAI's Responses API, and a scripted stand-in that needs no model, for
trying the harness out. Accounts use the provider's own program, Codex,
Claude Code or Antigravity. OpenCode runs on an OpenRouter API key.

A model is used a turn at a time. `begin` gives it the game's briefing and
its tools, once. Each turn, `turn` starts it afresh on that turn's report,
`ask` gets its next reply, which is tool calls, and `tell` hands it their
results before the next `ask`. It keeps nothing from one turn to the next:
what a player remembers is in the report.
"""

import json
import os
import re
import time
from dataclasses import asdict, dataclass, field

OPENAI = "https://api.openai.com/v1/responses"

# Dollars per million tokens, for a game's cost. From OpenAI's price list on
# 2026-12-14, for requests of up to 272,000 tokens of input, which a turn's
# are far under; `play --prices` gives others. "written" is input that went
# into the prompt cache, where it is kept for 30 minutes, and "cached" input
# that came out of it.
PRICES = {
    "gpt-6-luna": {"input": 0.10, "cached": 0.01, "written": 0.125, "output": 0.50},
    "gpt-6.1-terra": {"input": 1.00, "cached": 0.05, "written": 1.25, "output": 5.00},
    "gpt-6-sol": {"input": 2.00, "cached": 0.20, "written": 2.50, "output": 10.00},
    "gpt-6.1-sol": {"input": 2.00, "cached": 0.10, "written": 2.50, "output": 10.00},
    "gpt-6.2-sol": {"input": 2.00, "cached": 0.10, "written": 2.50, "output": 10.00},
    "gpt-6-astra": {"input": 10.00, "cached": 1.00, "written": 12.50, "output": 50.00},
    "gpt-6.2-astra": {"input": 8.00, "cached": 0.40, "written": 10.00, "output": 40.00},
    "gpt-6.3-astra": {"input": 8.00, "cached": 0.40, "written": 10.00, "output": 40.00},
}


class ModelError(Exception):
    """The model can't be asked, so the game can't go on."""


@dataclass
class Usage:
    input: int = 0        # all input tokens, the next two kinds among them
    cached: int = 0       # read from the provider's prompt cache
    written: int = 0      # written to it
    output: int = 0       # all output tokens, reasoning among them
    reasoning: int = 0

    def __add__(self, other):
        return Usage(*(a + b for a, b in zip(asdict(self).values(), asdict(other).values())))


@dataclass
class Call:
    id: str
    name: str
    arguments: dict       # None if they couldn't be read


@dataclass
class Reply:
    calls: list
    usage: Usage = field(default_factory=Usage)
    complete: bool = True     # False: it was cut off at the token limit
    seconds: float = 0.0
    text: str = ""
    lost: float = 0.0         # seconds before those, if the turn had to begin again


def cost(usage, prices):
    """What some usage costs, in dollars, at prices per million tokens."""
    usage = usage if isinstance(usage, dict) else asdict(usage)
    fresh = max(0, usage["input"] - usage["cached"] - usage["written"])
    total = (fresh * prices["input"] + usage["cached"] * prices.get("cached", prices["input"])
             + usage["written"] * prices.get("written", prices["input"]) + usage["output"] * prices["output"])
    return total / 1_000_000


def opener():
    """What sends the requests. A request carries the key, so it goes to the
    address given and nowhere a response would send it on to. The network
    modules are loaded here, when a model is first used, since they are slow
    to load and most of the benchmark's commands never need them."""
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    return urllib.request.build_opener(NoRedirect)


def scrubber(key):
    """A function that takes a key out of text: the key itself, and
    anything shaped like one, since an API's errors can quote part of it."""
    def scrub(text):
        text = str(text)
        if key:
            text = text.replace(key, "[key]")
        return re.sub(r"\bsk-[A-Za-z0-9_*.-]{6,}", "[key]", text)
    return scrub


class OpenAI:
    """A model behind OpenAI's Responses API. Nothing is kept on OpenAI's
    side between requests: each one carries the turn so far, with the
    model's own reasoning passed back to it as it came, encrypted."""

    provider = "openai"

    def __init__(self, model, key, *, effort=None, url=OPENAI, timeout=300, patience=900, cache_key=None,
                 log=None, sleep=time.sleep):
        self.model, self.key, self.effort, self.url = model, key, effort, url
        self.timeout, self.patience, self.cache_key = timeout, patience, cache_key
        self.clock = None
        self.log = log or (lambda text: None)
        self.sleep = sleep
        self.scrub = scrubber(key)
        self.opener = opener()
        self.instructions, self.tools, self.items = "", [], []

    def begin(self, instructions, tools):
        self.instructions = instructions
        self.tools = [{"type": "function", "name": t["name"], "description": t["description"],
                       "parameters": t["parameters"], "strict": True} for t in tools]

    def turn(self, report):
        self.items = [{"role": "user", "content": report}]

    def tell(self, results, note=""):
        """Hands back the results of the last reply's calls, in order. The
        note, which is about the turn and not about any one call, goes after
        the last."""
        for i, (call_id, text) in enumerate(results):
            if note and i == len(results) - 1:
                text = f"{text}\n\n{note}"
            self.items.append({"type": "function_call_output", "call_id": call_id, "output": text})

    def ask(self, max_tokens):
        body = {
            "model": self.model,
            "instructions": self.instructions,
            "input": self.items,
            "tools": self.tools,
            "tool_choice": "required",
            "parallel_tool_calls": True,
            "max_output_tokens": max(16, int(max_tokens)),
            "store": False,
            "include": ["reasoning.encrypted_content"],
        }
        if self.effort:
            body["reasoning"] = {"effort": self.effort}
        if self.cache_key:
            body["prompt_cache_key"] = self.cache_key
        started = time.monotonic()
        response = self.post(body)
        if response.get("status") == "failed" or response.get("error"):
            problem = response.get("error")
            message = problem.get("message") if isinstance(problem, dict) else None
            raise ModelError(self.scrub(f"the model's reply failed: {message or problem or 'no reason given'}"))
        output = response.get("output") or []
        complete = response.get("status") == "completed"
        calls, text = [], []
        for item in output:
            if item.get("type") == "function_call":
                if item.get("status") not in (None, "completed"):
                    continue    # cut off part-way: there's nothing whole to carry out
                try:
                    arguments = json.loads(item.get("arguments") or "{}")
                    arguments = arguments if isinstance(arguments, dict) else None
                except ValueError:
                    arguments = None
                calls.append(Call(item.get("call_id") or "", item.get("name") or "", arguments))
            elif item.get("type") == "message":
                text += [part.get("text", "") for part in item.get("content") or [] if part.get("type") == "output_text"]
        # The model's own output goes back to it as it came, reasoning included.
        self.items += output
        usage = response.get("usage") or {}
        details = usage.get("input_tokens_details") or {}
        used = Usage(input=usage.get("input_tokens") or 0, cached=details.get("cached_tokens") or 0,
                     written=details.get("cache_write_tokens") or 0, output=usage.get("output_tokens") or 0,
                     reasoning=(usage.get("output_tokens_details") or {}).get("reasoning_tokens") or 0)
        return Reply(calls, used, complete, time.monotonic() - started, "".join(text))

    def post(self, body):
        """Sends a request, and tries again while the trouble looks like it
        will pass: rate limits, the server's own errors, and the network.
        Gives up when it has lasted longer than `patience` seconds, and at
        once when trying again can't help."""
        import http.client
        import urllib.error
        import urllib.request
        data = json.dumps(body).encode("utf-8")
        failing_since, delay = None, 2.0
        while True:
            wait = None
            try:
                request = urllib.request.Request(self.url, data=data, method="POST", headers={
                    "Authorization": f"Bearer {self.key}", "Content-Type": "application/json"})
                timeout = self.clock.bound(self.timeout) if self.clock else self.timeout
                with self.opener.open(request, timeout=timeout) as response:
                    answer = json.loads(response.read().decode("utf-8"))
                if not isinstance(answer, dict):
                    raise ValueError("the answer isn't a JSON object")
                return answer
            except urllib.error.HTTPError as e:
                message, code = self.problem(e.read().decode("utf-8", "replace"))
                trouble = self.scrub(f"HTTP {e.code}: {message}")
                if code == "insufficient_quota":
                    raise ModelError(f"the account has no credit for this model ({trouble})") from None
                if e.code not in (408, 409, 429) and e.code < 500:
                    raise ModelError(f"the model's API refused the request ({trouble})") from None
                wait = self.retry_after(e.headers)
            except (OSError, http.client.HTTPException, ValueError) as e:
                trouble = self.scrub(f"{type(e).__name__}: {e}")
            now = time.monotonic()
            failing_since = now if failing_since is None else failing_since
            if now - failing_since > self.patience:
                raise ModelError(f"the model's API has been failing for {round(now - failing_since)} seconds "
                                 f"({trouble})") from None
            pause = min(120.0, wait if wait is not None else delay)
            delay = min(60.0, delay * 2)
            self.log(f"the model's API: {trouble}; trying again in {round(pause)} s")
            self.sleep(self.clock.bound(pause) if self.clock else pause)

    @staticmethod
    def problem(text):
        """An error response's message and code."""
        try:
            error = json.loads(text).get("error") or {}
            if isinstance(error, dict):
                return str(error.get("message") or text)[:500], error.get("code") or error.get("type")
        except (ValueError, AttributeError):
            pass
        return text[:500], None

    @staticmethod
    def retry_after(headers):
        try:
            return max(0.0, float(headers.get("retry-after")))
        except (TypeError, ValueError):
            return None

    def check(self):
        """Makes the two requests of a turn in miniature, and returns what
        they used. A wrong key, a wrong model name, or an option the model
        doesn't take fails here and not ten rounds into a game."""
        self.begin("You are being tested. Call the tool you are given.", [{
            "name": "ping", "description": "Answers pong.",
            "parameters": {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"],
                           "additionalProperties": False}}])
        self.turn("Call ping with the word ready.")
        first = self.ask(4000)
        if not first.calls:
            raise ModelError("the model answered without calling its tool, which a player has to do every reply")
        self.tell([(call.id, "pong") for call in first.calls])
        return first.usage + self.ask(4000).usage


class Scripted:
    """No model: a few fixed rules, played through the tools a model has. It
    is for trying the harness out, and plays badly: it hauls wheat home,
    builds infantry, walks them to the cities it can reach by land, and
    fights what comes next to them."""

    provider = "scripted"

    def __init__(self):
        self.hand, self.step = None, 0

    def watch(self, hand):
        """It reads the game from the player's side of it, which a model can't."""
        self.hand = hand

    def begin(self, instructions, tools):
        pass

    def turn(self, report):
        self.step = 0

    def tell(self, results, note=""):
        pass

    def ask(self, max_tokens):
        self.step += 1
        if self.step > 1:
            return Reply([Call("end", "end_turn", {"notes": f"round {self.hand.state.round} played by rule"})])
        calls = []
        units = sorted(self.hand.state.my_units(), key=lambda u: u.id)
        if units:
            calls.append(Call("reach", "reach", {"unit": units[0].id}))
        orders = self.orders()
        if orders:
            calls.append(Call("orders", "orders", {"orders": orders}))
        return Reply(calls or [Call("end", "end_turn", {"notes": ""})])

    def orders(self):
        hand = self.hand
        state, out = hand.state, []
        mine = {c.hex for c in state.my_cities()}

        def nearest(unit, goals):
            """The goal that is the least movement away over land, or None."""
            goals = [g for g in goals if hand.land_of.get(g) == hand.land_of.get(unit.hex)]
            if not goals:
                return None
            far = hand.distance_field(goals)
            if unit.hex not in far:
                return None
            return min(goals, key=lambda g: hand.distance_field([g]).get(unit.hex, 10 ** 6))

        for unit in sorted(state.my_units(), key=lambda u: u.id):
            kind = hand.unit_type(unit)
            if unit.carrier or kind.naval:
                continue
            if kind.carry:
                site = state.site_at(unit.hex)
                if unit.hex in mine and unit.wheat:
                    out.append(f"unload {unit.id}")
                elif site is not None and site.wheat and not unit.wheat:
                    out.append(f"load {unit.id}")
                else:
                    goal = nearest(unit, mine if unit.wheat else [s.hex for s in state.sites])
                    if goal is not None and goal != unit.hex:
                        out.append(f"move {unit.id} to {goal[0]},{goal[1]}")
                continue
            if hand.can_capture(unit):
                out.append(f"capture {unit.id}")
                continue
            targets = hand.targets_in_range(unit) if hand.fights(unit.type) else []
            if targets:
                out.append(f"attack {unit.id} {min(targets, key=lambda e: (e.hp, e.id)).id}")
            elif kind.capture:
                goal = nearest(unit, [c.hex for c in state.cities if c.owner != hand.player])
                if goal is not None:
                    out.append(f"move {unit.id} to {goal[0]},{goal[1]}")
        infantry = hand.rules.unit_types.get("I")
        for city in state.my_cities():
            # It leaves a place on the city free, for the wagon to come in.
            room = state.friends_at(city.hex) < hand.rules.stack_limit - 1
            if infantry and room and city.bread >= infantry.cost + 60:
                out.append(f"build {city.id} I")
        return out


def make(settings, log=None, *, key=None):
    """The key comes from the supervisor or the player's environment.
    No setting changes the provider's address."""
    provider = settings.get("provider")
    if provider == "scripted":
        return Scripted()
    if provider == "openai":
        key = key or os.environ.get("OPENAI_API_KEY")
        if not key:
            raise ModelError("OPENAI_API_KEY isn't set")
        return OpenAI(settings["model"], key, effort=settings.get("effort"),
                      timeout=settings.get("timeout", 300), patience=settings.get("patience", 900),
                      cache_key=settings.get("id"), log=log)
    if provider in ("codex", "claude-code", "agy", "opencode"):
        # Only the game's container gets the program's credentials.
        from .through import serving
        if provider == "codex":
            from .codex import Codex as through
            command = serving(settings["container"])
        elif provider == "agy":
            from .agy import Antigravity as through
            command = serving(settings["container"], "agy_seat.py")
        elif provider == "opencode":
            from .opencode import OpenCode as through
            command = serving(settings["container"], "opencode_seat.py")
        else:
            from .claude import Claude as through
            command = serving(settings["container"], "claude_seat.py")
        return through(settings["model"], command, effort=settings.get("effort"),
                       timeout=settings.get("timeout", 300), patience=settings.get("patience", 900), log=log,
                       errors=os.path.join(settings["directory"], "seat.log"))
    raise ModelError(f"there's no provider '{provider}'")

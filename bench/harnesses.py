"""The model harnesses: the coding-agent CLIs that a model works through,
each run with the user's settings left out, its web tools off, and only its
own provider's credentials."""

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .sandbox import BenchmarkError

# For each provider: the hosts its harness may reach, and the environment
# variables that may hold its credential.
PROVIDERS = {
    "openai": (["api.openai.com", "chatgpt.com", "auth.openai.com"], ["OPENAI_API_KEY"]),
    "anthropic": (["api.anthropic.com"], ["ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"]),
    "google": (["generativelanguage.googleapis.com", "oauth2.googleapis.com"],
               ["GOOGLE_GENERATIVE_AI_API_KEY", "GEMINI_API_KEY"]),
    "openrouter": (["openrouter.ai"], ["OPENROUTER_API_KEY"]),
    "xai": (["api.x.ai"], ["XAI_API_KEY"]),
    "deepseek": (["api.deepseek.com"], ["DEEPSEEK_API_KEY"]),
    "mistral": (["api.mistral.ai"], ["MISTRAL_API_KEY"]),
}
HARNESSES = ("claude", "codex", "opencode", "agy")
# A provider's key can be kept in this file, a line of NAME=value each, for
# when the environment doesn't hold it.
KEYS_FILE = Path.home() / ".bitbath" / "keys.env"


def key_line(line):
    """The name and value that a line of a keys file sets, or None."""
    name, equals, value = line.lstrip("\ufeff").strip().partition("=")
    name, value = name.removeprefix("export ").strip(), value.strip().strip("\"'")
    return (name, value) if equals and name and not name.startswith("#") else None


def keys_text(path):
    try:
        return Path(path).read_bytes().decode("utf-8")
    except UnicodeError:
        raise BenchmarkError(f"{path} isn't plain text: save it as UTF-8") from None


def keys_file(path=KEYS_FILE):
    """The names and values a keys file sets, in its order."""
    try:
        return [pair for pair in map(key_line, keys_text(path).splitlines()) if pair]
    except OSError:
        return []


def save_key(name, value, path=KEYS_FILE):
    """Puts a key in a keys file, in place of the one it has under that name.
    The file's other lines stay as they are."""
    path = Path(path).resolve()
    temporary = path.with_name(path.name + ".tmp")
    try:
        # Only a file that isn't there is begun anew: one that can't be read has keys to lose.
        text = keys_text(path) if path.exists() else ""
        end = "\r\n" if "\r\n" in text else "\n"
        lines = [line for line in text.splitlines() if (key_line(line) or ("",))[0] != name]
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(temporary, "wb", opener=lambda file, flags: os.open(file, flags, 0o600)) as file:
            file.write(end.join([*lines, f"{name}={value}", ""]).encode())
        os.replace(temporary, path)
    except OSError as e:
        temporary.unlink(missing_ok=True)
        raise BenchmarkError(f"couldn't write {path}, so {name} isn't saved: {e}") from None


def load_keys(path=KEYS_FILE):
    """Takes the providers' keys that the environment doesn't hold from the
    keys file. Only the names a harness reads are taken, so the file sets
    nothing else. Returns the names taken, and the names it has that no
    harness reads."""
    known = {name for _, names in PROVIDERS.values() for name in names}
    taken, unknown = [], []
    for name, value in keys_file(path):
        if name not in known:
            unknown.append(name)
        elif value and not os.environ.get(name):
            os.environ[name] = value
            taken.append(name)
    return taken, unknown

# Antigravity can also run on a Google account in place of a Gemini API key
# (bench/signin.py). These are the hosts it then needs: its own service,
# Google's, where it renews the sign-in, and the one it reads the account's
# profile from before it starts. That last host serves much else of Google,
# public data among it, and the proxy, which sees no more than a host's
# name, can't let through the profile alone.
AGY_ACCOUNT_HOSTS = ["daily-cloudcode-pa.googleapis.com", "oauth2.googleapis.com", "www.googleapis.com"]
# In a container it keeps an account's sign-in in this file under its home
# directory, not in a keyring as on a desktop: its log says so, "Using
# file-based token storage because container environment detected".
AGY_TOKEN = ".gemini/antigravity-cli/antigravity-oauth-token"
# Puts a saved sign-in, an archive on stdin, in its place: that one file, and
# nothing else the archive may hold. The directories that root made for the
# hook file stay as root made them.
RESTORE_SIGNIN = """import os, sys, tarfile
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
    for member in archive:
        if member.isfile() and os.path.normpath(member.name) == sys.argv[1]:
            path = os.path.join("/home/bench", sys.argv[1])
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
            with archive.extractfile(member) as source, open(path, "wb", opener=lambda p, f: os.open(p, f, 0o600)) as target:
                target.write(source.read())
            break
    else:
        sys.exit("the archive holds no sign-in")
"""
# Google's access and refresh tokens, to keep out of the logs. An account's
# tokens are renewed as a session runs, so they can't be listed beforehand.
GOOGLE_TOKENS = (re.compile(rb"ya29[.][A-Za-z0-9_.-]{20,}"), re.compile(rb"1//[A-Za-z0-9_-]{20,}"))
# Claude Code runs a model's commands in bubblewrap, through the image's
# wrapper (bench/bwrap.py). This starts that sandbox for a check of ours.
CLAUDE_SANDBOX = ("/opt/bench/claude-bwrap", "--unshare-user", "--unshare-pid", "--ro-bind", "/", "/",
                  "--proc", "/proc", "--dev", "/dev", "--")


def claude_settings():
    """Claude Code's settings for a build container. Its own sandbox stays
    on, with no network of its own: the container is the outer wall, and
    this keeps the credential away from the commands the model runs."""
    return {
        "disableAllHooks": True,
        "sandbox": {
            "enabled": True, "failIfUnavailable": True,
            "allowUnsandboxedCommands": False, "autoAllowBashIfSandboxed": True,
            "enableWeakerNestedSandbox": True, "enableWeakerNetworkIsolation": False,
            "bwrapPath": "/opt/bench/claude-bwrap",
            "filesystem": {"allowWrite": ["/workspace", "/tmp", "/home/bench"]},
            "network": {"allowedDomains": [], "deniedDomains": ["*"], "strictAllowlist": True,
                        "allowUnixSockets": [], "allowAllUnixSockets": False, "allowLocalBinding": False},
        },
    }


def agy_hooks(docker, container, policy):
    """Keep the tool policy owned by root. Sticky directories let Antigravity
    keep its own files alongside the hook without replacing it."""
    hooks = {"bitbath": {"PreToolUse": [{"matcher": "*", "hooks": [
        {"type": "command", "command": policy, "timeout": 10}]}]}}
    docker.run(container, "sh", "-c",
               "umask 022; cd /home/bench && mkdir -p .gemini/config && cat > .gemini/config/hooks.json"
               " && chmod 1777 .gemini .gemini/config",
               user="0:0", input_bytes=json.dumps(hooks).encode())


def agy_settings(account=False):
    """Antigravity's settings for a build container: no web or MCP tools,
    and the Gemini API with a key unless it runs on an account's sign-in."""
    settings = {
        "permissions": {"allow": [], "ask": [], "deny": ["read_url(*)", "execute_url(*)", "mcp(*)"]},
        "statusLine": {"enabled": False},
        "title": {"enabled": False},
    }
    return settings if account else {"modelProvider": "gemini", **settings}


def auth_secrets(path):
    """The tokens in a Codex auth.json, to scrub from logs."""
    if not path or not path.is_file():
        return ()
    found = []

    def visit(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key.lower() in {"access_token", "refresh_token", "id_token", "api_key", "openai_api_key"} \
                        and isinstance(item, str):
                    found.append(item)
                else:
                    visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(json.loads(path.read_text()))
    return tuple(found)


@dataclass(frozen=True)
class Harness:
    name: str
    model: str
    effort: str = None
    # Run on an account's saved sign-in, not on a key: Antigravity on a Google
    # account, or Codex on a ChatGPT one.
    account: bool = False

    @property
    def provider(self):
        if self.name == "codex":
            return "openai"
        if self.name == "claude":
            return "anthropic"
        if self.name == "agy":
            return "google"
        if "/" not in self.model:
            raise BenchmarkError("OpenCode needs the model as provider/model")
        provider = self.model.split("/", 1)[0]
        if provider not in PROVIDERS:
            raise BenchmarkError(f"no host allowlist for provider '{provider}': add one to bench/harnesses.py")
        return provider

    @property
    def hosts(self):
        # Codex reaches the same hosts on a sign-in as on a key.
        return AGY_ACCOUNT_HOSTS if self.account and self.name == "agy" else PROVIDERS[self.provider][0]

    def credential_names(self):
        """The environment variables, any one of which is the harness's credential."""
        # Antigravity reads only this one.
        return ["GEMINI_API_KEY"] if self.name == "agy" else PROVIDERS[self.provider][1]

    def credentials(self):
        if self.account:
            return {}
        return {name: os.environ[name] for name in self.credential_names() if os.environ.get(name)}

    def secret_patterns(self):
        """Expressions for the secrets that can't be listed before a session."""
        return GOOGLE_TOKENS if self.account and self.name == "agy" else ()

    def environment(self):
        env = self.credentials()
        if self.name == "agy":
            env.update(AGY_CLI_DISABLE_AUTO_UPDATE="true")
        if self.name == "claude":
            env.update(CLAUDE_CODE_SUBPROCESS_ENV_SCRUB="1", CLAUDE_CODE_MAX_OUTPUT_TOKENS="128000",
                       CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
        if self.name == "opencode":
            provider, model = self.model.split("/", 1)
            env.update(
                OPENCODE_CONFIG_CONTENT=json.dumps({
                    "$schema": "https://opencode.ai/config.json", "share": "disabled",
                    "autoupdate": False, "formatter": False, "plugin": [], "mcp": {}, "instructions": [],
                    "permission": {"*": "deny", "read": "allow", "edit": "allow",
                                   "bash": "allow", "glob": "allow", "grep": "allow",
                                   "list": "allow", "external_directory": "deny"},
                    # OpenCode takes only models it has a list of, which is as old as it is and
                    # can't be renewed in here. Naming the model adds it to the list if it is newer.
                    "provider": {provider: {"models": {model: {}}}},
                    # Its side jobs, such as a session's title, would go to a small model of
                    # its own choosing. They go to the model that is being tested.
                    "small_model": self.model,
                }),
                OPENCODE_DISABLE_AUTOUPDATE="true", OPENCODE_AUTO_SHARE="false",
                OPENCODE_DISABLE_MODELS_FETCH="true", OPENCODE_DISABLE_LSP_DOWNLOAD="true",
                OPENCODE_DISABLE_TERMINAL_TITLE="true", OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX="65536",
            )
        return env

    @property
    def own_sandbox(self):
        """Whether the harness runs a model's commands in a sandbox of its
        own inside the container. Claude does; the others run them in the
        container as it is."""
        return self.name == "claude"

    def sandboxed(self, command):
        """A command of ours as the model's own commands run."""
        return [*CLAUDE_SANDBOX, *command] if self.own_sandbox else list(command)

    def preflight(self, docker, container):
        """Checks what the harness needs from the container before any model call."""
        if self.name != "claude":
            return
        try:
            docker.run(container, *self.sandboxed(["/bin/true"]))
        except BenchmarkError as e:
            raise BenchmarkError(f"Claude's subprocess sandbox can't start in this container: {e}") from None

    def authenticate(self, docker, container, auth_file):
        """Codex keeps its login in a file, and so does Antigravity on an
        account; the others read the environment."""
        if self.name == "agy":
            agy_hooks(docker, container, "python3 /opt/bench/agy-policy")
        if self.account and self.name == "agy":
            docker.run(container, "python3", "-c", RESTORE_SIGNIN, AGY_TOKEN, input_bytes=auth_file.read_bytes())
        if self.name != "codex":
            return
        # On an account it has no key, so it takes the sign-in even where a key is set.
        if self.credentials().get("OPENAI_API_KEY"):
            docker.run(container, "codex", "login", "--with-api-key",
                       input_bytes=os.environ["OPENAI_API_KEY"].encode())
        elif auth_file and auth_file.is_file():
            # Only auth.json: never the user's config, rules, or history.
            docker.run(container, "sh", "-c",
                       "umask 077; mkdir -p /home/bench/.codex; cat > /home/bench/.codex/auth.json",
                       input_bytes=auth_file.read_bytes())
        else:
            raise BenchmarkError("Codex needs OPENAI_API_KEY, or --auth-file naming a Codex auth.json")

    def command(self, prompt, *, version=None):
        """The command for one session, and the text for its stdin, if any.

        The flags that skip permission prompts are only ever used inside a
        build container, which is what does the confining.
        """
        if self.name == "codex":
            args = ["codex", "exec", "--json", "--ephemeral", "--ignore-user-config",
                    "--ignore-rules", "--skip-git-repo-check",
                    "--dangerously-bypass-approvals-and-sandbox", "--model", self.model,
                    "--cd", "/workspace", "-c", 'web_search="disabled"',
                    "-c", 'shell_environment_policy.exclude=["*KEY*","*TOKEN*","*SECRET*"]']
            if self.effort:
                args += ["-c", f"model_reasoning_effort={json.dumps(self.effort)}"]
            return args + ["-"], prompt
        if self.name == "claude":
            tools = "Read,Write,Edit,Glob,Grep,Bash"
            args = ["claude", "--safe-mode", "--print", "--verbose", "--output-format", "stream-json",
                    "--no-session-persistence", "--no-chrome", "--strict-mcp-config",
                    "--mcp-config", '{"mcpServers":{}}', "--settings", json.dumps(claude_settings()),
                    "--permission-mode", "dontAsk", "--tools", tools, "--allowedTools", tools,
                    "--disallowedTools", "WebFetch,WebSearch,mcp__*", "--model", self.model]
            if self.effort:
                args += ["--effort", self.effort]
            return args, prompt
        if self.name == "agy":
            # Antigravity's own terminal sandbox needs user namespaces, which
            # the container doesn't give it, and without it every command
            # would wait for an approval nobody can give.
            args = ["agy", "--input-format", "stream-json", "--output-format", "stream-json",
                    "--dangerously-skip-permissions", "--disable-slash-commands",
                    "--settings", json.dumps(agy_settings(self.account))]
            # Without a model it is the account's own choice, which only the sign-in's check asks for.
            if self.model:
                args += ["--model", self.model]
            if self.effort:
                args += ["--effort", self.effort]
            return args, json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"
        # OpenCode renamed this flag after 1.15, which older images hold. 1.19 has the new name.
        match = re.search(r"(\d+)\.(\d+)", version or "")
        old = bool(match and (int(match.group(1)), int(match.group(2))) < (1, 19))
        # A session that is given its title asks no model for one.
        args = ["opencode", "run", "--pure", "--format", "json", "--model", self.model,
                "--agent", "build", "--dir", "/workspace", "--title", "bitbath",
                "--dangerously-skip-permissions" if old else "--auto"]
        if self.effort:
            args += ["--variant", self.effort]
        # OpenCode takes its prompt as an argument, not on stdin.
        return args + [prompt], None


PERMANENT_ERRORS = (
    "invalid api key", "incorrect api key", "authentication failed", "unauthorized",
    "model not found", "modelnotfounderror", "model_not_found", "unknown model",
    "does not support this model", "insufficient_quota", "permission denied",
    "cannot be used for codex", "codex_byok_restricted",
    "api key not valid", "api_key_invalid", "authentication required",
    # OpenCode reports a provider's answer with its status: a key that is refused.
    "missing authentication", "no auth credentials", '"statuscode": 401', '"statuscode": 403',
    # Codex, from 0.177 at the latest, reports an error as a sentence, without the provider's
    # code or status. These are its sentences for what only the account's owner can change:
    # a model the account isn't offered, a sign-in that is no longer good, and a plan that
    # has run out, which is to an account what insufficient_quota is to a key.
    "not supported when using codex", "could not be refreshed", "not logged in",
    "authentication is not permitted", "to use codex with your chatgpt plan",
    "hit your usage limit", "reached your usage limit", "out of credits", "reached its spend limit",
    "quota exceeded. check your plan",
)
# Claude Code on an account's sign-in, in its own words: a limit of the plan
# that is reached ("You've hit your session limit"), and what only the
# account's usage credits would pay for. Trying again ends neither, so a run
# stops there with its time kept, as it does for a key that is refused.
CLAUDE_PLAN_ERRORS = ("ve hit your", "ve reached your", "out of usage", "usage credits")
TRANSIENT_ERRORS = (
    "rate limit", "rate_limit", "too many requests", "429", "502", "503", "504",
    "overloaded", "connection reset", "connection refused", "temporarily unavailable",
    "failed to fetch", "transport error", "connection error", "request timeout",
    # OpenCode says itself whether an error is worth another try.
    '"isretryable": true',
    # Codex's sentences for a provider that is busy and for a connection that broke.
    "experiencing high demand", "experiencing high load", "model is at capacity", "capacity is unavailable",
    "capacity unavailable", "stream disconnected", "exceeded retry limit",
    "error while reading the server response", "idle timeout waiting", "stream closed before",
)
# A session that ran out of room, in each harness's words.
OUT_OF_ROOM = (
    "max_tokens_truncation", "error_max_turns", "error_max_output_tokens",
    "ran out of room in the model",
)


def agy_failed(event):
    """Whether this is Antigravity's closing event for a turn that failed."""
    result = event.get("result")
    return event.get("event") == "result" and isinstance(result, dict) and result.get("status") != "SUCCESS"


UNANSWERED = "OpenCode ended without an answer from the model, and without an error"


def unanswered(events):
    """Whether OpenCode began a step and finished none. It can end that way
    with nothing to show, and still report success: 1.15 did, with a model
    that was newer than it."""
    kinds = {event.get("type") for event in events if isinstance(event.get("part"), dict)}
    return "step_start" in kinds and "step_finish" not in kinds


def failure_kind(stdout, stderr, returncode, permanent=()):
    """Why a session failed: "configuration", "transient", "harness", or
    None if it didn't. A CLI can exit with 0 after an error event, so the
    events are read too. `permanent` is one harness's own words for trouble
    that going on won't end."""
    errors, events = [], []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        events.append(event)
        if (event.get("type") in {"error", "turn.failed"} or event.get("is_error")
                or (event.get("type") == "result" and str(event.get("subtype", "")).startswith("error"))
                or agy_failed(event)):
            errors.append(json.dumps(event))
    if not errors and unanswered(events):
        errors.append(UNANSWERED)
    if not returncode and not errors:
        return None
    text = "\n".join(errors + [stderr[-20000:]]).lower()
    if any(word in text for word in OUT_OF_ROOM):
        return None  # The session ran out of room, not into a fault. The next one continues.
    if any(word in text for word in (*PERMANENT_ERRORS, *permanent)):
        return "configuration"
    if any(word in text for word in TRANSIENT_ERRORS):
        return "transient"
    return "harness"


def error_message(stdout):
    """The last error a harness reported in its events, or ""."""
    message, events = "", []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
        if isinstance(event, dict) and event.get("type") == "result" and event.get("is_error"):
            # Claude Code closes a session that failed with what went wrong, in words.
            if isinstance(event.get("result"), str) and event["result"].strip():
                message = event["result"].strip()
        elif isinstance(event, dict) and event.get("type") in {"error", "turn.failed"}:
            found = event.get("message") or event.get("error")
            while isinstance(found, (dict, str)):
                if isinstance(found, str):
                    try:
                        inner = json.loads(found)
                    except ValueError:
                        break
                    if not isinstance(inner, dict):
                        break
                    found = inner
                else:
                    # OpenCode keeps the message one level down, in the error's data.
                    found = found.get("message") or found.get("error") or found.get("data")
            if found:
                message = str(found)
        elif isinstance(event, dict) and agy_failed(event):
            message = str(event["result"].get("error") or f"Antigravity ended with status {event['result'].get('status')}")
    if not message and unanswered(events):
        message = UNANSWERED
    return message[:1000]


def activity(stdout):
    """What a session has done so far, from its events: how many commands it
    ran and files it changed, its latest command, and the latest thing the
    model said. Reads the events of Claude Code, Codex, Antigravity, and
    OpenCode."""
    seen = {"commands": 0, "edits": 0, "command": "", "said": ""}
    steps, speech = set(), {}

    def one_line(text):
        return " ".join(str(text).split())

    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "assistant":  # Claude Code
            content = (event.get("message") or {}).get("content")
            for part in content if isinstance(content, list) else []:
                if part.get("type") == "text" and part.get("text", "").strip():
                    seen["said"] = one_line(part["text"])
                elif part.get("type") == "tool_use":
                    given = part.get("input") or {}
                    if part.get("name") in {"Write", "Edit"}:
                        seen["edits"] += 1
                    elif part.get("name") == "Bash":
                        seen["commands"] += 1
                        seen["command"] = one_line(given.get("command", ""))
        elif event.get("event") == "step_update":  # Antigravity
            step = event.get("step_update") or {}
            index, tool = step.get("step_index"), step.get("tool_name")
            if step.get("step_type") == "agent_response":
                speech[index] = speech.get(index, "") + str(step.get("text_delta") or "")
                if speech[index].strip():
                    seen["said"] = one_line(speech[index])
            elif tool and index not in steps:
                steps.add(index)
                if tool == "run_command":
                    seen["commands"] += 1
                    given = (step.get("tool_info") or {}).get("parameters") or {}
                    seen["command"] = one_line(given.get("CommandLine", ""))
                elif tool in {"write_file", "write_to_file", "edit_file", "replace_file_content", "multi_replace_file_content"}:
                    seen["edits"] += 1
        elif event.get("type") == "item.started" or event.get("type") == "item.completed":  # Codex
            item = event.get("item") or {}
            if item.get("type") == "command_execution" and event["type"] == "item.started":
                seen["commands"] += 1
                seen["command"] = one_line(item.get("command", ""))
            elif item.get("type") == "file_change" and event["type"] == "item.completed":
                seen["edits"] += 1
            elif item.get("type") == "agent_message" and event["type"] == "item.completed":
                seen["said"] = one_line(item.get("text", ""))
        elif event.get("type") in {"tool_use", "text"} and isinstance(event.get("part"), dict):  # OpenCode
            part = event["part"]
            if event["type"] == "text":
                if str(part.get("text") or "").strip():
                    seen["said"] = one_line(part["text"])
            elif part.get("id") not in steps:
                steps.add(part.get("id"))
                given = (part.get("state") or {}).get("input") or {}
                if part.get("tool") == "bash":
                    seen["commands"] += 1
                    seen["command"] = one_line(given.get("command", ""))
                elif part.get("tool") in {"edit", "write", "multiedit", "patch", "apply_patch"}:
                    seen["edits"] += 1
    return seen


def plan_told(text, model):
    """What Claude Code said about the account's plan in some of a session's
    events, when it runs on a sign-in: how much of each limit is used, as
    {limit: {"used_percent", "window_minutes", "resets_at"}}, and whether the
    replies are being paid for with the account's usage credits, which the
    plan doesn't cover. On a key it says nothing of either."""
    from .claude_seat import windows
    limits, credits = {}, False
    for line in text.splitlines():
        if "rate_limit_event" not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("type") != "rate_limit_event":
            continue
        info = event.get("rate_limit_info")
        info = info if isinstance(info, dict) else {}
        limits.update(windows(info, model))
        credits = credits or info.get("isUsingOverage") is True or info.get("overageInUse") is True
    return limits, credits


def answered(stdout):
    """The models that answered in a Claude Code session, by its events,
    without the name it gives its own messages. A session is asked of one
    model, so anything else here is a model that answered in its place."""
    models = set()
    for line in stdout.splitlines():
        if '"assistant"' not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "assistant" and isinstance(event.get("message"), dict):
            model = event["message"].get("model")
            if isinstance(model, str) and model != "<synthetic>":
                models.add(model)
    return sorted(models)


def usage_records(stdout):
    """Every usage record the harness reported, as it reported them. Some
    harnesses report running totals and some per-turn counts, so these
    aren't summed here."""
    records = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if isinstance(event.get("usage"), dict):
            records.append(event["usage"])
        # Antigravity: a turn's closing usage already counts its steps'.
        result = event.get("result")
        if event.get("event") == "result" and isinstance(result, dict) and isinstance(result.get("usage"), dict):
            records.append(result["usage"])
        message = event.get("message")
        if isinstance(message, dict) and isinstance(message.get("usage"), dict):
            records.append(message["usage"])
        # OpenCode: each step's tokens, and what the step cost.
        part = event.get("part")
        if event.get("type") == "step_finish" and isinstance(part, dict) and isinstance(part.get("tokens"), dict):
            records.append({**part["tokens"], "cost": part.get("cost")})
    return records

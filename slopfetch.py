"""One-shot AI subscription usage report. No model requests or third-party deps."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from itertools import zip_longest
import json
import math
import os
from pathlib import Path
import re
import selectors
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
from textwrap import wrap
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

LIMIT = 1024 * 1024
TIMEOUT = 5
CLAUDE_REFRESH_AFTER = 60
CLAUDE_STALE_AFTER = 15 * 60
CLAUDE_LABELS = {"five_hour": "5-hour", "seven_day": "Weekly", "seven_day_opus": "Opus weekly",
                 "seven_day_sonnet": "Sonnet weekly", "seven_day_cowork": "Cowork weekly"}
ENTRY_POINT = Path(__file__).resolve().with_name("slopfetch")
BUTTHOLE = r"""     .' \           / '.
   .'    '._______.'    '.
  /       .-------.       \
 |      .' .-----. '.      |
  \   _/  /       \  \_   /
 __\_/ _) /       \ (_ \_/__
/   /___)|         |(___\   \
|    ___)|         |(___    |
|    _==)|         |(___    |
\____\__) \       / (__/____/
  \     \ '.___.' /     /
   '._   '-------'   _.'
      '---._______.---'""".splitlines()
ANSI = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[()][A-Za-z0-9]|\x1b[78]|[\x00-\x08\x0e-\x1f]")
CLAUDE_PROMPT = re.compile(r"(?m)^[ \t]*\$\$?[ \t]*\r?$")
CLAUDE_USAGE = re.compile(r"(?m)(?:^|\$\$?)[ \t\xa0]*/usage[ \t]+Show session cost, plan usage")


class Unavailable(Exception):
    """A safe, user-facing provider error."""


def obj(value):
    return value if isinstance(value, dict) else {}


def number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def timestamp(value):
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                return parsed.timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return number(value)


def duration(seconds):
    minutes = max(1, math.ceil(seconds / 60))
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    parts = [f"{n}{unit}" for n, unit in ((days, "d"), (hours, "h"), (minutes, "m")) if n]
    return " ".join(parts[:2])


def with_reset(text, reset, now):
    if reset is None:
        return text
    if reset <= now:
        return f"{text} · reset time passed"
    try:
        local = datetime.fromtimestamp(reset).astimezone().strftime("%b %d %H:%M %Z")
    except (ValueError, OverflowError, OSError):
        return text
    return f"{text} · resets in {duration(reset - now)} ({local})"


def quota(remaining, reset, now):
    if remaining is None:
        return None
    remaining = min(100, max(0, remaining))
    filled = int(remaining / 10 + 0.5)
    return with_reset(f"[{'█' * filled}{'░' * (10 - filled)}] {remaining:5.1f}% left", reset, now)


def clean_label(value):
    return "".join(c for c in str(value) if c.isprintable())[:50]


@contextmanager
def cli(args, **kwargs):
    process = subprocess.Popen(args, start_new_session=True, **kwargs)
    try:
        yield process
    finally:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                stream.close()


@contextmanager
def pty_cli(args, cwd, env=None):
    import fcntl
    import pty
    import termios

    master, slave = pty.openpty()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 42, 120, 0, 0))
        with cli(args, cwd=cwd, stdin=slave, stdout=slave, stderr=slave,
                 env=os.environ | {"TERM": "xterm-256color"} | (env or {})) as process:
            os.close(slave)
            slave = None
            yield process, master
    finally:
        if slave is not None:
            os.close(slave)
        os.close(master)


def codex_snapshot():
    if not shutil.which("codex"):
        raise Unavailable("Install Codex CLI and sign in with ChatGPT")
    deadline = time.monotonic() + TIMEOUT
    with cli(["codex", "app-server", "--stdio"], stdin=subprocess.PIPE,
             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process, selectors.DefaultSelector() as wait:
        wait.register(process.stdout, selectors.EVENT_READ)
        pending = b""

        def send(method, **fields):
            process.stdin.write(json.dumps({"method": method, **fields}).encode() + b"\n")
            process.stdin.flush()

        def receive(request_id):
            nonlocal pending
            while True:
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    message = obj(json.loads(line))
                    if message.get("id") == request_id:
                        if "result" not in message:
                            raise Unavailable("Codex could not read plan usage; check `codex login status`")
                        return obj(message["result"])
                left = deadline - time.monotonic()
                if left <= 0 or not wait.select(left):
                    raise Unavailable("Codex app-server timed out")
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk or len(pending) + len(chunk) > LIMIT:
                    raise Unavailable("Incomplete response from Codex app-server")
                pending += chunk

        send("initialize", id=1, params={"clientInfo": {"name": "slopfetch", "version": "0.2.0"}})
        receive(1)
        send("initialized")
        send("account/rateLimits/read", id=2)
        return receive(2)


def codex_rows(snapshot, now):
    fallback = obj(snapshot.get("rateLimits"))
    buckets = obj(snapshot.get("rateLimitsByLimitId")) or {"codex": fallback}
    rows = []
    for bucket, limits in buckets.items():
        limits = obj(limits)
        for key in ("primary", "secondary"):
            window = obj(limits.get(key))
            used = number(window.get("usedPercent"))
            minutes = number(window.get("windowDurationMins"))
            label = {300: "5-hour", 10080: "Weekly"}.get(minutes)
            label = label or (f"{duration(minutes * 60)} window" if minutes and 0 < minutes < 1e9 else key.title())
            if used is not None:
                if bucket != "codex":
                    label = f"{clean_label(bucket)} {label}"
                rows.append((label, quota(100 - used, timestamp(window.get("resetsAt")), now)))
    # Credits are account-wide. Don't repeat them for each metering bucket.
    credits = obj(fallback.get("credits")) or obj(obj(buckets.get("codex")).get("credits"))
    balance = number(credits.get("balance"))
    if credits.get("unlimited") is True:
        rows.append(("Credit balance", "Unlimited"))
    elif balance is not None:
        rows.append(("Credit balance", f"{balance:,.2f} credits"))
    resets = number(obj(snapshot.get("rateLimitResetCredits")).get("availableCount"))
    if resets is not None:
        rows.append(("Reset credits", f"{resets:g} available"))
    return rows or [("", "No plan usage reported; check `codex login status`")]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def get_json(url, headers, provider, auth_hint=None):
    request = Request(url, headers={"Accept": "application/json", **headers})
    try:
        with build_opener(NoRedirect()).open(request, timeout=TIMEOUT) as response:
            data = json.loads(response.read(LIMIT))
    except HTTPError as exc:
        hint = f" · {auth_hint}" if auth_hint and exc.code in (401, 403) else ""
        raise Unavailable(f"{provider} refused the request (HTTP {exc.code}){hint}") from None
    except (URLError, TimeoutError):
        raise Unavailable(f"Could not reach {provider}") from None
    if not isinstance(data, dict):
        raise Unavailable(f"Missing data in {provider} response")
    return data


def quiet_run(args, env=None, timeout=3):
    return subprocess.run(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, timeout=timeout, check=False)


def pi_credential(provider, *commands):
    if shutil.which("pi"):
        for command in commands:
            reply = quiet_run(["pi", "auth", command, "--provider", provider],
                              env=os.environ | {"PI_OFFLINE": "1"}, timeout=2)
            lines = reply.stdout.strip().splitlines()
            if reply.returncode == 0 and len(lines) == 1 and lines[0] and not any(c.isspace() for c in lines[0]):
                return lines[0]
    return None


def openrouter_key():
    key = os.environ.get("OPENROUTER_API_KEY", "").strip() or pi_credential("openrouter", "print-bearer-token", "print-api-key")
    if not key:
        raise Unavailable("Set OPENROUTER_API_KEY or sign in to OpenRouter with Pi")
    return key


def dollars(value):
    return f"${value:,.2f}" if value >= 0 else f"-${abs(value):,.2f}"


def openrouter_rows(_now):
    management = os.environ.get("OPENROUTER_MANAGEMENT_KEY", "").strip()
    key = management or openrouter_key()
    hint = "check OPENROUTER_MANAGEMENT_KEY" if management else "set OPENROUTER_MANAGEMENT_KEY for account credits"
    response = get_json("https://openrouter.ai/api/v1/credits", {"Authorization": f"Bearer {key}"},
                        "OpenRouter", hint)
    data = obj(response.get("data"))
    total, used = number(data.get("total_credits")), number(data.get("total_usage"))
    if total is None or used is None:
        raise Unavailable("Account credit balance not reported")
    return [("Account balance", dollars(total - used))]


def grok_rows(now):
    token = pi_credential("xai", "print-bearer-token")
    if not token:
        raise Unavailable("No usable Grok subscription login in Pi · run `pi auth login xai`")
    data = get_json("https://cli-chat-proxy.grok.com/v1/billing?format=credits",
                    {"Authorization": f"Bearer {token}", "X-XAI-Token-Auth": "xai-grok-cli"},
                    "Grok billing", "renew the Pi login with `pi auth login xai`")
    config = obj(data.get("config"))
    rows = []
    used = number(config.get("creditUsagePercent"))
    if used is not None:
        reset = timestamp(obj(config.get("currentPeriod")).get("end"))
        if reset is None:
            reset = timestamp(config.get("billingPeriodEnd"))
        rows.append(("Included quota", quota(100 - used, reset, now)))
    prepaid = config.get("prepaidBalance")
    if isinstance(prepaid, dict):
        # The Grok proxy uses USD cents; protobuf JSON omits a zero scalar.
        cents = 0 if not prepaid else number(prepaid.get("val"))
        if cents is not None and cents >= 0:
            rows.append(("Prepaid credits", dollars(cents / 100)))
    if not rows:
        raise Unavailable("Grok did not report a subscription quota or prepaid balance")
    return rows


def opencode_ollama_key():
    if not shutil.which("opencode"):
        return None
    try:
        reply = quiet_run(["opencode", "auth", "export", "ollama-cloud"])
        entries = json.loads(reply.stdout) if reply.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    if isinstance(entries, list):
        for entry in entries:
            entry = obj(entry)
            value = obj(entry.get("value"))
            if (entry.get("integrationID") == "ollama-cloud" and entry.get("active") is True
                    and value.get("type") == "key"):
                key = value.get("key")
                if isinstance(key, str) and key and not any(c.isspace() for c in key):
                    return key
    return None


def ollama_cloud_key():
    key = os.environ.get("OLLAMA_API_KEY", "").strip()
    if key:
        return key
    configured = os.environ.get("SLOPFETCH_OLLAMA_PI_PROVIDER", "").strip()
    providers = (configured,) if configured else ("ollama-cloud", "ollamacloud")
    for provider in providers:
        try:
            key = pi_credential(provider, "print-api-key")
        except (OSError, subprocess.TimeoutExpired):
            continue
        if key:
            return key
    key = opencode_ollama_key()
    if key:
        return key
    raise Unavailable("No Ollama Cloud key in Pi or OpenCode · set OLLAMA_API_KEY")


def ollama_cloud_rows(now):
    key = ollama_cloud_key()
    data = get_json("https://ollama.com/api/balance", {"Authorization": f"Bearer {key}"},
                    "Ollama Cloud", "check your Ollama Cloud API key and account status")
    included = obj(data.get("included"))
    rows = []
    balance = number(included.get("balance_usd"))
    if balance is not None:
        allowance = number(included.get("allowance_usd"))
        text = f"{dollars(balance)} left"
        if allowance is not None:
            text += f" of {dollars(allowance)}"
        rows.append(("Included credits", with_reset(text, timestamp(obj(included.get("period")).get("until")), now)))
    else:
        # Older Ollama plans report percentages rather than a dollar allowance.
        for field, label in (("session", "Session quota"), ("weekly", "Weekly quota")):
            window = obj(included.get(field))
            remaining = number(window.get("remaining_percent"))
            if remaining is not None:
                rows.append((label, quota(remaining, timestamp(window.get("resets_at")), now)))
    purchased = number(obj(data.get("purchased")).get("balance_usd"))
    if purchased is not None:
        rows.append(("Purchased credits", dollars(purchased)))
    if not rows:
        raise Unavailable("Ollama Cloud did not report a credit balance or quota")
    return rows


def mistral_snapshot():
    key = (os.environ.get("MISTRAL_BILLING_API_KEY", "").strip()
           or os.environ.get("MISTRAL_API_KEY", "").strip()
           or pi_credential("mistral", "print-api-key"))
    if not key:
        raise Unavailable("Set MISTRAL_API_KEY or configure Mistral in Pi")
    headers = {"Authorization": f"Bearer {key}"}
    context = os.environ.get("MISTRAL_DASHBOARD_CONTEXT_AUTH", "").strip()
    if context:
        headers["DashboardContextAuth"] = context
    return get_json("https://api.mistral.ai/v1/billing/budget", headers, "Mistral billing",
                    "check the key and its organization billing permissions")


def mistral_rows(snapshot, now):
    rows = []
    for field, label in (("vibe_budget", "Vibe monthly"), ("api_budget", "API monthly")):
        budget = obj(snapshot.get(field))
        used = number(budget.get("usage_percentage"))
        initial = number(budget.get("initial_budget"))
        if used is None or (initial is not None and initial <= 0):
            rows.append((label, "No included budget reported"))
            continue
        remaining = min(100, max(0, 100 - used))
        text = quota(remaining, None, now)
        currency = budget.get("currency")
        if initial is not None and isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency):
            text += f" ({initial * (remaining / 100):,.2f} {currency})"
        rows.append((label, with_reset(text, timestamp(budget.get("reset_at")), now)))
    return rows


def claude_cache_path(directory="slopfetch"):
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / directory / "claude.json"


def claude_windows(payload):
    fields = obj(payload.get("rate_limits"))
    windows = {}
    for k in ("five_hour", "seven_day"):
        window = obj(fields.get(k))
        used = number(window.get("used_percentage"))
        if used is not None:
            windows[k] = {"used_percentage": used, "resets_at": timestamp(window.get("resets_at"))}
    return windows


def save_snapshot(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        try:
            json.dump(value, file)
            file.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def read_snapshot(path):
    try:
        return obj(json.loads(path.read_text()))
    except (OSError, ValueError):
        return {}


def claude_config_file():
    directory = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(directory).expanduser() if directory else Path.home()) / ".claude.json"


def claude_native_snapshot(path):
    # Claude's own /usage cache, not an OAuth token or a provider API call.
    config = read_snapshot(path)
    account = obj(config.get("oauthAccount")).get("accountUuid")
    saved = obj(config.get("cachedUsageUtilization"))
    if not account or saved.get("accountUuid") != account:
        return {}
    fetched = number(saved.get("fetchedAtMs"))
    if fetched is None or fetched <= 0:
        return {}
    utilization = obj(saved.get("utilization"))
    windows = {}
    for key in CLAUDE_LABELS:
        window = obj(utilization.get(key))
        used = number(window.get("utilization"))
        if used is not None:
            windows[key] = {"used_percentage": used, "resets_at": timestamp(window.get("resets_at"))}
    return {"captured_at": fetched / 1000, "rate_limits": windows} if windows else {}


def claude_refresh(path, since):
    # Only launch in the requested directory, and never approve Claude's trust dialog.
    cwd = Path(os.environ.get("SLOPFETCH_CLAUDE_CWD") or ENTRY_POINT.parent).expanduser()
    args = ["claude", "--safe-mode", "--ax-screen-reader", "--no-chrome", "--tools", "", "--permission-mode", "plan"]
    env = {"DISABLE_TELEMETRY": "1", "DISABLE_ERROR_REPORTING": "1"}
    with pty_cli(args, cwd, env) as (process, terminal):
        with selectors.DefaultSelector() as wait:
            wait.register(terminal, selectors.EVENT_READ)
            deadline = time.monotonic() + 10
            screen = b""
            command_typed = submitted = False
            while process.poll() is None and time.monotonic() < deadline:
                if submitted:
                    latest = claude_native_snapshot(path)
                    if latest.get("captured_at", 0) > since:
                        return latest
                if not wait.select(0.2):
                    continue
                chunk = os.read(terminal, 65536)
                if not chunk:
                    break
                screen = (screen + chunk)[-65536:]
                text = ANSI.sub("", screen.decode(errors="replace"))
                if not submitted and "Permission Required: Accessing workspace:" in text:
                    raise Unavailable("Claude needs a trusted workspace; set SLOPFETCH_CLAUDE_CWD to one")
                if submitted and "Showing last-known usage" in text:
                    raise Unavailable("Claude could not refresh usage")
                if not command_typed and "Safe mode:" in text and CLAUDE_PROMPT.search(text):
                    os.write(terminal, b"/usage")
                    command_typed = True
                elif command_typed and not submitted and CLAUDE_USAGE.search(text):
                    # Enter only after autocomplete recognizes the built-in slash command.
                    os.write(terminal, b"\r")
                    submitted = True
    raise Unavailable("Claude did not refresh usage; check `/usage` in Claude Code")


def claude_snapshot_rows(saved, now):
    captured = timestamp(saved.get("captured_at"))
    if captured is None:
        return []
    rows = []
    for key, label in CLAUDE_LABELS.items():
        window = obj(obj(saved.get("rate_limits")).get(key))
        used = number(window.get("used_percentage"))
        reset = timestamp(window.get("resets_at"))
        if used is not None:
            value = quota(100 - used, reset, now)
            if now - captured > CLAUDE_STALE_AFTER or (reset is not None and reset <= now):
                value += " · stale"
            rows.append((label, value))
    if rows:
        age = "just now" if now - captured < 60 else f"{duration(now - captured)} ago"
        rows.append(("Snapshot", f"Captured {age} from Claude Code"))
    return rows


def claude_rows(now):
    path = claude_config_file()
    saved = claude_native_snapshot(path)
    since = saved.get("captured_at", 0)
    note = None
    if now - since > CLAUDE_REFRESH_AFTER:
        if shutil.which("claude"):
            try:
                saved = claude_refresh(path, since)
            except Unavailable as exc:
                note = str(exc)
            except OSError:
                note = "Could not open Claude Code; check `/usage` in Claude Code"
        else:
            note = "Claude Code not installed · https://claude.ai/settings/usage"
    if not saved:
        saved = read_snapshot(claude_cache_path()) or read_snapshot(claude_cache_path("ai-usage"))
    rows = claude_snapshot_rows(saved, time.time())
    return rows + ([("", note)] if note else []) or [("", "No Claude usage reported")]


def agy_quota(payload):
    buckets = {}
    for key, raw in obj(payload.get("quota")).items():
        bucket = obj(raw)
        if bucket.get("disabled") is True:
            continue
        fraction = number(bucket.get("remaining_fraction"))
        amount = number(bucket.get("remaining_amount"))
        if fraction is not None or amount is not None:
            buckets[key] = {"remaining_fraction": fraction, "remaining_amount": amount,
                            "reset_time": timestamp(bucket.get("reset_time")),
                            "reset_in_seconds": number(bucket.get("reset_in_seconds"))}
    return buckets


def agy_snapshot():
    if not shutil.which("agy"):
        raise Unavailable("Antigravity CLI not installed")
    # Keep the startup probe isolated from working-directory projects and settings.
    with tempfile.TemporaryDirectory(prefix="slopfetch-") as directory:
        path = Path(directory) / "quota.json"
        command = shlex.join([sys.executable, str(ENTRY_POINT), "--capture-agy", str(path)])
        settings = json.dumps({"statusLine": {"type": "command", "command": command}})
        with pty_cli(["agy", "--settings", settings], directory) as (process, terminal):
            with selectors.DefaultSelector() as wait:
                wait.register(terminal, selectors.EVENT_READ)
                deadline = time.monotonic() + TIMEOUT
                while not path.exists() and process.poll() is None and time.monotonic() < deadline:
                    if wait.select(0.1):
                        os.read(terminal, 65536)  # Drain the hidden terminal. Never send it input.
            snapshot = read_snapshot(path)
            if obj(snapshot.get("quota")):
                return snapshot
    raise Unavailable("No quota returned at startup; check `/usage` in Antigravity")


def agy_rows(snapshot, now):
    labels = {"gemini-5h": "Gemini 5-hour", "gemini-weekly": "Gemini weekly",
              "3p-5h": "Third-party 5-hour", "3p-weekly": "Third-party weekly"}
    buckets = agy_quota(snapshot)
    captured = timestamp(snapshot.get("captured_at")) or now
    rows = []
    preferred = [key for key in labels if key in buckets]
    for key in preferred + sorted(buckets.keys() - labels.keys()):
        bucket = buckets[key]
        reset = bucket["reset_time"]
        if reset is None and bucket["reset_in_seconds"] is not None:
            reset = captured + bucket["reset_in_seconds"]
        fraction = bucket["remaining_fraction"]
        text = (quota(100 * fraction, reset, now) if fraction is not None else
                with_reset(f"{bucket['remaining_amount']:g} left", reset, now))
        rows.append((labels.get(key, clean_label(key)), text))
    return rows + [("AI credits", "See `/credits` in Antigravity")]


def capture(kind, path=None):
    try:
        data = obj(json.loads(sys.stdin.buffer.read(LIMIT)))
        if kind == "claude":
            windows = claude_windows(data)
            if windows:
                save_snapshot(claude_cache_path(), {"captured_at": time.time(), "rate_limits": windows})
        else:
            buckets = agy_quota(data)
            if buckets:
                save_snapshot(path, {"captured_at": time.time(), "quota": buckets})
    except (OSError, ValueError):
        return 1
    return 0


def fetch(provider, now, error_label=""):
    try:
        return provider(now)
    except Unavailable as exc:
        return [(error_label, str(exc))]
    except subprocess.TimeoutExpired:
        return [(error_label, "Local CLI timed out")]
    except (OSError, ValueError):
        return [(error_label, "Unable to read provider data")]


def report_lines(jobs, color):
    yield "slopfetch"
    yield "─────────"
    for name, sources in jobs:
        yield ""
        yield f"\033[1;36m{name}\033[0m" if color else name
        for source in sources:
            for label, value in source.result():
                yield f"  {label:<19} {value}" if label else f"  {value}"


def with_logo(lines, columns=None, color=False):
    gutter = max(map(len, BUTTHOLE)) + 3
    width = columns - gutter if columns is not None else None
    if width is not None and width < 48:
        yield from lines
        return

    def fit_lines():
        for line in lines:
            # Only detail rows can overflow; headings are short and may carry ANSI codes.
            if width is not None and line.startswith("  ") and len(line) > width:
                yield from wrap(line, width, subsequent_indent="    ", break_on_hyphens=False)
            else:
                yield line

    for logo, line in zip_longest(BUTTHOLE, fit_lines(), fillvalue=""):
        left = f"\033[35m{logo}\033[0m" if color and logo else logo
        yield left + " " * (gutter - len(logo)) + line if line else left


def main():
    parser = argparse.ArgumentParser(description="Print AI subscription usage and exit.")
    parser.add_argument("--no-art", action="store_true", help="Show the text-only report")
    parser.add_argument("--capture-claude", action="store_true", help="Read a Claude status-line payload from stdin")
    parser.add_argument("--capture-agy", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.capture_claude:
        return capture("claude")
    if args.capture_agy:
        return capture("agy", args.capture_agy)

    groups = [
        ("OpenAI / Codex", [(lambda now: codex_rows(codex_snapshot(), now), "")]),
        ("OpenRouter", [(openrouter_rows, "")]),
        ("Google / Antigravity", [(lambda now: agy_rows(agy_snapshot(), now), "")]),
        ("Claude Code", [(claude_rows, "")]),
        ("Mistral / Vibe", [(lambda now: mistral_rows(mistral_snapshot(), now), "")]),
        ("Grok", [(grok_rows, "")]),
        ("Ollama Cloud", [(ollama_cloud_rows, "")]),
    ]
    tty = sys.stdout.isatty()
    color = tty and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"
    now = time.time()
    with ThreadPoolExecutor() as pool:
        jobs = [(name, [pool.submit(fetch, provider, now, label) for provider, label in sources])
                for name, sources in groups]
        lines = report_lines(jobs, color)
        if not args.no_art:
            columns = shutil.get_terminal_size().columns if tty else None
            lines = with_logo(lines, columns, color)
        for line in lines:
            print(line)
    return 0

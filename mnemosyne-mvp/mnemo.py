#!/usr/bin/env python3
"""Mnemosyne MVP - Forecast file watcher and notifier."""

import argparse
import datetime
import os
import re
import subprocess
import sys
import time


# ---------------------------------------------------------------------------
# Minimal YAML-like front matter parser (stdlib only)
# ---------------------------------------------------------------------------

def parse_front_matter(text):
    """Parse YAML front matter delimited by '---' lines.

    Supports:
      - scalar key: value
      - nested one-level maps (detected by 2-space indent)
      - quoted and unquoted string values
      - boolean true/false

    Returns (metadata_dict, body_string).
    """
    lines = text.split("\n")

    # Find front matter boundaries
    fence_indices = []
    for i, line in enumerate(lines):
        if line.strip() == "---":
            fence_indices.append(i)
            if len(fence_indices) == 2:
                break

    if len(fence_indices) < 2:
        # No valid front matter
        return {}, text

    fm_lines = lines[fence_indices[0] + 1 : fence_indices[1]]
    body = "\n".join(lines[fence_indices[1] + 1 :]).strip()
    meta = _parse_yaml_lines(fm_lines)
    return meta, body


def _parse_yaml_lines(lines):
    """Parse simple YAML lines into a dict (one level of nesting)."""
    result = {}
    current_key = None

    for line in lines:
        # Skip blank lines and comments
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        indent = len(line) - len(line.lstrip())

        m = re.match(r"^(\w[\w.]*):\s*(.*)", stripped)
        if m:
            key = m.group(1)
            value = m.group(2).strip()

            if indent >= 2 and current_key is not None:
                # Nested key under current_key
                if not isinstance(result.get(current_key), dict):
                    result[current_key] = {}
                result[current_key][key] = _cast_value(value)
            elif value == "" or value is None:
                # Possibly a parent key for nested values
                current_key = key
                result[key] = {}
            else:
                current_key = key
                result[key] = _cast_value(value)
        else:
            # Continuation or unrecognised line – skip
            continue

    # Collapse empty dicts to None
    for k, v in list(result.items()):
        if isinstance(v, dict) and not v:
            result[k] = None

    return result


def _cast_value(raw):
    """Strip quotes and cast booleans."""
    if raw is None:
        return None
    raw = raw.strip()
    # Remove surrounding quotes
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
        return raw[1:-1]
    low = raw.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    return raw


# ---------------------------------------------------------------------------
# Config loader
# ---------------------------------------------------------------------------

def load_config(base_dir):
    """Load config.yaml from *base_dir* using the minimal parser."""
    config_path = os.path.join(base_dir, "config.yaml")
    if not os.path.isfile(config_path):
        print(f"[error] config.yaml not found at {config_path}", file=sys.stderr)
        sys.exit(1)
    with open(config_path, encoding="utf-8") as f:
        text = f.read()
    # config.yaml has no front matter fences, parse lines directly
    cfg = _parse_yaml_lines(text.split("\n"))
    # Ensure sensible defaults
    cfg.setdefault("timezone", "Asia/Tokyo")
    cfg.setdefault("forecast_dir", "forecast")
    cfg.setdefault("daily_dir", "daily")
    cfg.setdefault("plans_dir", "plans")
    cfg.setdefault("max_plan_lines_in_notification", "12")
    cfg.setdefault("notify_title", "Mnemosyne")
    cfg.setdefault("poll_seconds", "60")
    cfg.setdefault("delete_after_run", True)
    # Coerce types
    cfg["max_plan_lines_in_notification"] = int(cfg["max_plan_lines_in_notification"])
    cfg["poll_seconds"] = int(cfg["poll_seconds"])
    if isinstance(cfg["delete_after_run"], str):
        cfg["delete_after_run"] = cfg["delete_after_run"].lower() == "true"
    return cfg


# ---------------------------------------------------------------------------
# Timezone helpers (stdlib, no pytz)
# ---------------------------------------------------------------------------

_TZ_OFFSET_RE = re.compile(r"([+-])(\d{2}):(\d{2})$")


def parse_iso_datetime(s):
    """Parse an ISO-8601 datetime string with timezone offset.

    Returns a datetime.datetime with tzinfo set.
    """
    s = s.strip()
    m = _TZ_OFFSET_RE.search(s)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        hours = int(m.group(2))
        minutes = int(m.group(3))
        offset = datetime.timedelta(hours=hours, minutes=minutes) * sign
        tz = datetime.timezone(offset)
        dt_str = s[: m.start()]
        # Handle 'T' separator or space
        dt_str = dt_str.replace("T", " ").strip()
        dt = datetime.datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S")
        return dt.replace(tzinfo=tz)
    # Try without offset (assume UTC)
    dt_str = s.replace("T", " ").strip()
    try:
        dt = datetime.datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        dt = datetime.datetime.strptime(dt_str, "%Y-%m-%d %H:%M")
    return dt.replace(tzinfo=datetime.timezone.utc)


def now_in_tz(tz_name):
    """Return current time as an aware datetime in the named timezone.

    Only 'Asia/Tokyo' (+09:00) and 'UTC' are supported without pytz.
    For other zones, falls back to UTC.
    """
    offsets = {
        "Asia/Tokyo": datetime.timedelta(hours=9),
        "UTC": datetime.timedelta(0),
    }
    offset = offsets.get(tz_name, datetime.timedelta(0))
    tz = datetime.timezone(offset)
    return datetime.datetime.now(tz)


# ---------------------------------------------------------------------------
# Forecast scanning
# ---------------------------------------------------------------------------

_FORECAST_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{2}-\d{2}\.md$")


def scan_forecasts(forecast_dir):
    """Yield (filepath, metadata, body) for each valid forecast file."""
    if not os.path.isdir(forecast_dir):
        return
    for fname in sorted(os.listdir(forecast_dir)):
        if not _FORECAST_RE.match(fname):
            continue
        fpath = os.path.join(forecast_dir, fname)
        try:
            with open(fpath, encoding="utf-8") as f:
                content = f.read()
            meta, body = parse_front_matter(content)
            yield fpath, meta, body
        except Exception as exc:
            yield fpath, {"_error": str(exc)}, ""


def is_due(meta, current_time):
    """Return True if the forecast's 'at' time is <= current_time."""
    at_raw = meta.get("at")
    if not at_raw:
        return False
    try:
        scheduled = parse_iso_datetime(str(at_raw))
        return scheduled <= current_time
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Notification
# ---------------------------------------------------------------------------

def build_message(body, meta, cfg, base_dir):
    """Build the notification message string.

    Includes the markdown body and optionally appends plan lines.
    """
    parts = [body]
    ref = meta.get("ref")
    plan_path = None
    if isinstance(ref, dict):
        plan_path = ref.get("plan")
    if plan_path:
        abs_plan = os.path.join(base_dir, plan_path)
        if os.path.isfile(abs_plan):
            max_lines = cfg["max_plan_lines_in_notification"]
            try:
                with open(abs_plan, encoding="utf-8") as f:
                    plan_lines = f.readlines()
                excerpt = "".join(plan_lines[:max_lines])
                parts.append(f"\n--- plan ({os.path.basename(plan_path)}) ---\n{excerpt}")
            except Exception as exc:
                parts.append(f"\n[plan read error: {exc}]")
        else:
            parts.append(f"\n[plan not found: {plan_path}]")
    return "\n".join(parts)


def send_notification(title, message):
    """Send a macOS notification via osascript.

    Returns True on success, error string on failure.
    """
    # Escape double quotes and backslashes for AppleScript
    safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
    safe_msg = message.replace("\\", "\\\\").replace('"', '\\"')
    # Truncate long messages (macOS notification centre has limits)
    if len(safe_msg) > 500:
        safe_msg = safe_msg[:497] + "..."
    script = f'display notification "{safe_msg}" with title "{safe_title}"'
    try:
        subprocess.run(
            ["osascript", "-e", script],
            check=True,
            capture_output=True,
            timeout=10,
        )
        return True
    except FileNotFoundError:
        # osascript not available (non-macOS)
        print("[warn] osascript not found – notification skipped", file=sys.stderr)
        return "osascript not available"
    except subprocess.CalledProcessError as exc:
        return f"osascript error: {exc.stderr.decode(errors='replace')}"
    except Exception as exc:
        return f"notification error: {exc}"


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def append_daily_log(entry_time, source_path, message, cfg, base_dir, log_to=None):
    """Append a log block to the daily file."""
    if log_to:
        log_path = os.path.join(base_dir, log_to)
    else:
        date_str = entry_time.strftime("%Y-%m-%d")
        log_path = os.path.join(base_dir, cfg["daily_dir"], f"{date_str}.md")

    os.makedirs(os.path.dirname(log_path), exist_ok=True)

    hhmm = entry_time.strftime("%H:%M")
    # Truncate very long messages in the log
    log_msg = message if len(message) <= 2000 else message[:2000] + "..."
    block = (
        f"\n## {hhmm} notify\n"
        f"- source: {source_path}\n"
        f"- message: {log_msg}\n"
        f"---\n"
    )
    try:
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(block)
    except Exception as exc:
        print(f"[error] failed to write log to {log_path}: {exc}", file=sys.stderr)


def log_error(entry_time, error_msg, cfg, base_dir):
    """Log an error entry into the daily file."""
    date_str = entry_time.strftime("%Y-%m-%d")
    log_path = os.path.join(base_dir, cfg["daily_dir"], f"{date_str}.md")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    hhmm = entry_time.strftime("%H:%M")
    block = (
        f"\n## {hhmm} error\n"
        f"- {error_msg}\n"
        f"---\n"
    )
    try:
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(block)
    except Exception:
        pass  # Last resort – nothing more we can do


# ---------------------------------------------------------------------------
# Core processing
# ---------------------------------------------------------------------------

def process_forecasts(cfg, base_dir):
    """Single iteration: scan, notify, log, clean up."""
    current_time = now_in_tz(cfg["timezone"])
    forecast_dir = os.path.join(base_dir, cfg["forecast_dir"])
    processed = 0

    for fpath, meta, body in scan_forecasts(forecast_dir):
        rel_path = os.path.relpath(fpath, base_dir)

        # Handle parse errors
        if "_error" in meta:
            log_error(current_time, f"malformed forecast {rel_path}: {meta['_error']}", cfg, base_dir)
            continue

        if not is_due(meta, current_time):
            continue

        kind = meta.get("kind", "notify")
        if kind != "notify":
            log_error(current_time, f"unknown kind '{kind}' in {rel_path}", cfg, base_dir)
            continue

        # Build message
        message = build_message(body, meta, cfg, base_dir)

        # Send notification
        result = send_notification(cfg["notify_title"], message)
        if result is not True:
            log_error(current_time, f"notification failed for {rel_path}: {result}", cfg, base_dir)

        # Log to daily
        log_to = meta.get("log_to")
        append_daily_log(current_time, rel_path, message, cfg, base_dir, log_to=log_to)

        # Delete if configured
        if cfg["delete_after_run"]:
            try:
                os.remove(fpath)
            except Exception as exc:
                log_error(current_time, f"failed to delete {rel_path}: {exc}", cfg, base_dir)

        processed += 1

    return processed


# ---------------------------------------------------------------------------
# CLI: add command
# ---------------------------------------------------------------------------

def cmd_add(args, cfg, base_dir):
    """Create a forecast file from CLI arguments."""
    # Parse the --at value
    at_str = args.at.strip()
    try:
        # Accept "YYYY-MM-DD HH:MM" and build an ISO string with tz offset
        dt = datetime.datetime.strptime(at_str, "%Y-%m-%d %H:%M")
    except ValueError:
        print(f"[error] invalid --at format: {at_str!r} (expected YYYY-MM-DD HH:MM)", file=sys.stderr)
        sys.exit(1)

    # Determine timezone offset string
    tz_offsets = {"Asia/Tokyo": "+09:00", "UTC": "+00:00"}
    tz_suffix = tz_offsets.get(cfg["timezone"], "+00:00")

    iso_at = dt.strftime(f"%Y-%m-%dT%H:%M:%S{tz_suffix}")
    fname = dt.strftime("%Y-%m-%d-%H-%M.md")

    forecast_dir = os.path.join(base_dir, cfg["forecast_dir"])
    os.makedirs(forecast_dir, exist_ok=True)
    fpath = os.path.join(forecast_dir, fname)

    content = (
        f"---\n"
        f"at: {iso_at}\n"
        f"kind: notify\n"
        f"---\n\n"
        f"{args.text}\n"
    )

    with open(fpath, "w", encoding="utf-8") as f:
        f.write(content)

    print(f"Created {os.path.relpath(fpath, base_dir)}")


# ---------------------------------------------------------------------------
# CLI: run / run-once
# ---------------------------------------------------------------------------

def cmd_run_once(cfg, base_dir):
    """Single iteration."""
    n = process_forecasts(cfg, base_dir)
    print(f"Processed {n} forecast(s).")


def cmd_run(cfg, base_dir):
    """Infinite polling loop."""
    poll = cfg["poll_seconds"]
    print(f"Mnemosyne running (poll every {poll}s). Press Ctrl-C to stop.")
    try:
        while True:
            n = process_forecasts(cfg, base_dir)
            if n:
                print(f"  [{datetime.datetime.now().strftime('%H:%M:%S')}] processed {n}")
            time.sleep(poll)
    except KeyboardInterrupt:
        print("\nStopped.")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Mnemosyne MVP – forecast-based notification system"
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("run", help="Start the polling loop")
    sub.add_parser("run-once", help="Run a single iteration then exit")

    add_p = sub.add_parser("add", help="Create a new forecast file")
    add_p.add_argument("--at", required=True, help="Scheduled time: YYYY-MM-DD HH:MM")
    add_p.add_argument("--text", required=True, help="Notification message text")

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(0)

    # Resolve base directory (directory containing this script)
    base_dir = os.path.dirname(os.path.abspath(__file__))
    cfg = load_config(base_dir)

    if args.command == "run":
        cmd_run(cfg, base_dir)
    elif args.command == "run-once":
        cmd_run_once(cfg, base_dir)
    elif args.command == "add":
        cmd_add(args, cfg, base_dir)


if __name__ == "__main__":
    main()

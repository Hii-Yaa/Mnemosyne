# Mnemosyne MVP

A forecast-file watcher that sends macOS notifications on schedule.

## How it works

1. You place markdown files in `forecast/` named `YYYY-MM-DD-HH-mm.md`.
2. Each file has YAML front matter with a scheduled time (`at`) and optional metadata.
3. `mnemo.py` polls the forecast directory. When a file's `at` time is reached, it:
   - Sends a macOS notification (via `osascript`)
   - Appends a log entry to the daily file in `daily/`
   - Optionally deletes the processed forecast file

## Requirements

- **macOS** (for `osascript` notifications)
- **Python 3.7+** (standard library only, no pip dependencies)

## Directory structure

```
mnemosyne-mvp/
  forecast/     # Drop forecast .md files here
  daily/        # Daily log files (auto-created)
  plans/        # Plan files referenced by forecasts
  state/        # Reserved for future state tracking
  templates/    # Reserved for future templates
  config.yaml   # Configuration
  mnemo.py      # Main script
```

## Configuration

Edit `config.yaml`:

```yaml
timezone: Asia/Tokyo
forecast_dir: forecast
daily_dir: daily
plans_dir: plans
max_plan_lines_in_notification: 12
notify_title: Mnemosyne
poll_seconds: 60
delete_after_run: true
```

## Forecast file format

Filename: `YYYY-MM-DD-HH-mm.md` (e.g., `2026-02-11-07-00.md`)

```markdown
---
at: 2026-02-11T07:00:00+09:00
kind: notify
ref:
  plan: "plans/yotei2026-02-11.md"
log_to: "daily/2026-02-11.md"
---

Your notification message body here.
```

### Front matter keys

| Key       | Required | Description                                    |
|-----------|----------|------------------------------------------------|
| `at`      | yes      | ISO-8601 datetime with timezone offset         |
| `kind`    | no       | Type of action (currently only `notify`)       |
| `ref.plan`| no       | Path to a plan file to append to the message   |
| `log_to`  | no       | Override the default daily log file path        |

## Usage

### Start the polling loop

```bash
cd mnemosyne-mvp
python3 mnemo.py run
```

This polls every `poll_seconds` (default: 60s). Press `Ctrl-C` to stop.

### Run a single check

```bash
python3 mnemo.py run-once
```

Processes any due forecasts and exits.

### Add a forecast from the command line

```bash
python3 mnemo.py add --at "2026-02-11 07:00" --text "Good morning! Check your schedule."
```

This creates `forecast/2026-02-11-07-00.md` with minimal front matter.

## Daily log format

Processed forecasts are logged to `daily/YYYY-MM-DD.md`:

```markdown
## HH:MM notify
- source: forecast/2026-02-11-07-00.md
- message: ...
---
```

## Notes

- Only `Asia/Tokyo` and `UTC` timezones are supported without external dependencies.
- Malformed forecast files are skipped and errors are logged to the daily file.
- On non-macOS systems, notifications are skipped with a warning; logging still works.

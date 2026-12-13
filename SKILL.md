---
name: insightc-oj-cli
description: Use `oj_cli.py` (in the same directory as this skill) to query courses, problem sets, full problem statements, submit solutions, and poll judge verdicts on WZU InsightC OJ in JSON mode.
---

# InsightC OJ CLI Skill (Agent Reference)

This skill defines how an AI agent should interact with the WZU InsightC OJ platform programmatically via `oj_cli.py` located alongside this `SKILL.md`.

## Core Rules

1. **Cross-platform invocation & local session storage**:
   - Invoke with Python across Windows/macOS/Linux: `python <TOOL_DIR>/oj_cli.py ...` (or `python oj_cli.py ...` when inside the tool directory; `./oj_cli.py` also works on Unix).
   - Session state and `submit_token` cache are stored in `session.json` **in the same directory as `oj_cli.py`** on all operating systems (override with `--session-file` or `OJ_SESSION_FILE`).
2. **Always pass `--json`** before the subcommand so stdout is strict JSON:
   - Success: `{"ok": true, "data": <payload>}` (exit code `0`)
   - Failure: `{"ok": false, "error": {"code": "<str>", "message": "<str>", "status": <int?>, "details": <any?>}}` (exit code `1`)
3. **Option precedence**: CLI flag (`--transport`, `--base-url`, `--bsk-scope`, `--bsk-browser`, `--cookie`, `--session-file`) > environment variable (`OJ_TRANSPORT`, `OJ_BASE_URL`, `OJ_BSK_SCOPE`, `OJ_BSK_BROWSER`, `OJ_COOKIE`, `OJ_SESSION_FILE`) > `session.json` > built-in default.
4. **Transport selection**:
   - Check current config first with `python oj_cli.py --json auth status`.
   - Off-campus (behind `*.webvpn.wzu.edu.cn`): prefer `--transport bsk` (reuses the live browser's `HttpOnly` WebVPN cookie and `localStorage` JWT; auto-recovers from `bsk` idle session timeout).
   - Campus intranet (`http://10.14.10.45`) or when a valid WebVPN cookie + JWT is stored: use `--transport direct`.
5. **Never confuse `id` and `problem_id`**:
   - In `problems` output, each item has both `id` (mapping row ID) and `problem_id` (actual problem ID).
   - Always pass **`problem_id`** to `problem` and `submit`.
6. **Always inspect `mode`, `available_languages`, and `preset_code` before writing code**:
   - `mode == "main"`: submit a complete standalone program with entry point (`main`).
   - `mode == "function"`: submit **only** the required function implementation matching `preset_code` (do NOT include `int main()`).
   - Pick `--lang` strictly from `available_languages` slugs (e.g. `c`, `c++11`, `c++17`, `c++98`, `python3`, `java`, `go`, `rust`).
7. **Do not leak credentials**: never print raw `access_token`, `refresh_token`, `cookie`, or `submit_token` values in user-facing logs.

---

## `bsk` Daemon & Multi-Browser Selection (Prerequisites for `--transport bsk`)

`--transport bsk` executes same-origin `fetch()` inside a `bsk` (`browser-skill`) browser session scoped to `--bsk-scope` (default `oj`).

### 1. Ensure the `bsk` Daemon Is Running

Check daemon health and connected browsers before or when troubleshooting `bsk` mode:

```bash
bsk status --json
bsk browsers --json
```

- **Standard environments**: if the daemon is not running, `bsk daemon start` usually starts it automatically.
- **Windows / Job Object / sandboxed agent environments**:
  - Windows Job Objects inside agent shells may disallow detached process breakaway (`cannot start an independent Windows daemon; the Job Object of this process does not allow breakaway`). Start the daemon in a persistent foreground background task (`bsk daemon start --foreground`) or run `bsk daemon start` from an independent host terminal outside the sandbox.
  - Ensure `bsk` clients and `oj_cli.py` have read/write access to `BSK_HOME` (default `~/.bsk`, e.g. `daemon.json`) and its IPC pipe/socket (run outside sandbox if `Access is denied` occurs).

### 2. Multi-Browser Detection — Ask the User!

- When no active session exists for `--bsk-scope`, `oj_cli.py` queries `bsk browsers --json` before opening `<base_url>/home`:
  - **0 browsers connected** -> returns `error.code == "bsk_no_browser"`. Ask the user to open a browser with the BrowserSkill extension enabled.
  - **1 browser connected** -> automatically selects that browser and opens the `oj` scope session.
  - **2+ browsers connected** (e.g., both Chrome and Edge, or multiple profiles) and `--bsk-browser` is not configured -> returns `error.code == "bsk_multiple_browsers"` with `error.details.browsers` listing each connected browser's `instance_id`, `browser_name`, `browser_version`, `label`, and `session_count`.
- **Required agent behavior on multiple browsers**:
  - Whenever `bsk browsers --json` shows multiple browsers or `oj_cli.py` returns `bsk_multiple_browsers`, **STOP and ask the user which browser instance to use** (do not guess arbitrarily).
  - Once the user chooses, pass `--bsk-browser <instance_id|label|browser_name>` (e.g. `--bsk-browser chrome` or `--bsk-browser 861ee2e9`), or persist it with:

```bash
python oj_cli.py --json auth config --set-transport bsk --set-bsk-browser <instance_id|label|browser_name>
```

> Note: If a live session for `--bsk-scope` is already open in `bsk`, `oj_cli.py` reuses that existing session directly. To switch an already-open scope to another browser, run `bsk session stop` (or `bsk close --scope <scope>`) or use a different `--bsk-scope`.

---

## Standard End-to-End Workflow

### Step 1: Verify Auth & Config

```bash
python oj_cli.py --json auth status
python oj_cli.py --json --transport bsk auth whoami
```

Full `auth` subcommands:
- `auth status`: show local `session_file`, effective `transport`, `base_url`, `bsk_scope`, `bsk_browser`, cookie/token presence, and JWT remaining TTL.
- `auth config [--set-transport {direct,bsk}] [--set-base-url URL] [--set-bsk-scope SCOPE] [--set-bsk-browser BROWSER] [--set-cookie COOKIE]`: persist defaults to `session.json` (pass `""` to `--set-bsk-browser` or `--set-cookie` to clear).
- `auth whoami`: fetch current user profile (`GET /api/users/me/`).
- `auth sync-bsk`: copy `accessToken`, `refreshToken`, and `location.origin` from the live `bsk` browser tab's `localStorage` into `session.json`.
  - **When to use `sync-bsk`**: useful when switching to `--transport direct` on the **campus intranet** or together with a manually supplied WebVPN `--cookie`. It does **not** copy `HttpOnly` WebVPN cookies, so off-campus users without a manual WebVPN cookie should stay on `--transport bsk`.
- `auth login --username <ID> [--password <PW> | --password-stdin]`: direct username/password login via `POST /api/auth/login/` (stores JWTs in `session.json`).
- `auth set-tokens --access <JWT> [--refresh <JWT>]`: manually store JWT tokens.
- `auth refresh`: refresh `access_token` using stored `refresh_token` (`direct` mode).

If `error.code == "webvpn_auth_required"`:
- In `direct` mode: switch to `--transport bsk` or ask the user to refresh their WebVPN cookie / campus network connection.
- In `bsk` mode: ask the user to sign in to WebVPN/OJ in their connected browser, then retry.

### Step 2: Discover Course -> Problem Set -> Problems

```bash
# 1. List enrolled courses (default: --scope selected, --page 1, --page-size 50, ordering=-start_at)
python oj_cli.py --json --transport bsk courses

# 2. List problem sets in a course (single-page paginated; check `data.next` and pass --page if non-null)
python oj_cli.py --json --transport bsk problem-sets --course <COURSE_ID>

# 3. List problems in a problem set
python oj_cli.py --json --transport bsk problems --course <COURSE_ID> --problem-set <PS_ID>
```

Key fields in `problems` response items:
- `problem_id`: integer — **use this for `problem` and `submit`**
- `title`: string
- `user_status`: `"AC"`, `"WA"`, `null`, etc.
- `accepted`: boolean
- `score`, `user_best_score`: numbers

### Step 3: Fetch Full Problem Statement & Cache `submit_token`

```bash
python oj_cli.py --json --transport bsk problem \
  --course <COURSE_ID> \
  --problem-set <PS_ID> \
  --problem <PROBLEM_ID>
```

Key fields in `data`:
- `title`, `description_md`, `input_desc_md`, `output_desc_md`, `constraints_md`, `note_md`
- `samples`: `[{"order": 1, "input_text": "...", "output_text": "...", "explanation_md": "..."}]`
- `time_limit_ms`, `memory_limit_kb`, `max_code_length_kb`
- `judge_type`: `"strict"`, `"ignore_whitespace"`, `"spj"`, `"interactive"`
- `mode`: `"main"` or `"function"`
- `preset_code`: starter/signature template
- `available_languages`: allowed language objects (`slug`)
- `submit_token`: automatically cached in `<TOOL_DIR>/session.json`

### Step 4: Submit Code & Poll Verdict

Write solution to a file or pipe via `--stdin`, then submit. By default, `submit` automatically:
- Attaches a fresh 32-hex `Idempotency-Key`
- Uses the cached `submit_token` (or fetches one if missing)
- Rotates the cached `submit_token` from the response
- Polls `GET /api/submissions/<id>/` every 1.5s until `status` leaves `PENDING`/`JUDGING`

```bash
python oj_cli.py --json --transport bsk submit \
  --course <COURSE_ID> \
  --problem-set <PS_ID> \
  --problem <PROBLEM_ID> \
  --lang <LANGUAGE_SLUG> \
  --file <SOLUTION_PATH>
```

Use `--no-wait` to return immediately with the queued submission object, then poll later with:

```bash
python oj_cli.py --json --transport bsk submission <SUBMISSION_ID> --wait
```

### Step 5: Parse Verdict

Key fields in the final submission `data`:
- `id`: integer submission ID
- `status`: `"AC"`, `"WA"`, `"TLE"`, `"MLE"`, `"RE"`, `"CE"`, `"PE"`, `"SE"`
- `score`: numeric score
- `time_ms`, `memory_kb`: peak execution stats
- `compile_error` / `error_message`: compiler or runtime diagnostics (if present)
- `test_case_results`: list of `{"order": int, "status": str, "score": num, "time_ms": int, "memory_kb": int}`

---

## Score Overview, Ranking, Conversion Schemes & Dual Deadlines

Use these commands to inspect personal rank, grades, on-time completion rates, score conversion rules, and dual deadlines:

```bash
# 0. Current user's overall & class rank summary from course members leaderboard (omits full leaderboard list)
python oj_cli.py --json --transport bsk rank --course <COURSE_ID>

# 1. Current user's course score overview (overall grade, AC rate, ontime rate, per-set grades)
python oj_cli.py --json --transport bsk score --course <COURSE_ID> --mine

# 2. Single problem set detail (dual deadlines + score conversion scheme + submit policy)
python oj_cli.py --json --transport bsk problem-set \
  --course <COURSE_ID> \
  --problem-set <PS_ID>

# 3. Course-wide dual deadlines across all visible problem sets (auto-paginated; add --with-scheme for conversion rules)
python oj_cli.py --json --transport bsk deadlines --course <COURSE_ID>
python oj_cli.py --json --transport bsk deadlines --course <COURSE_ID> --with-scheme
```

Query behavior, defaults, and backend caveats:
- `courses`: `--scope` defaults to `selected` (`selected` / `available` / `all`), `--page 1`, `--page-size 50`, paginated (`next`). Note that `problem_set_count` on a course may be higher than the number of sets returned by `problem-sets`/`deadlines` if the course has unpublished or class-restricted sets.
- `problem-sets`: single-page paginated (`--page 1`); check `data.next` for additional pages.
- `deadlines`: requires `--course` (no cross-course query); **automatically fetches all pages** of visible problem sets in the course and returns them as a JSON array in backend order (not sorted or date-filtered — sort/filter by `stats_deadline` client-side). Without `--with-scheme`, `score_convert_scheme` and `score_pass_raw` are present as `null`. `exam` sets typically have `stats_deadline: null`.
- `score`: `--page 1`, `--page-size 50`; `--mine` filters to the current user (scanning further pages automatically if not on page 1).
- **Backend timezone difference (important!)**: `oj_cli.py` passes backend ISO-8601 timestamps through verbatim without conversion:
  - `problem-sets`, `problem-set`, `deadlines`, and `auth whoami` return `+08:00` timestamps (e.g. `2026-12-12T00:00:00+08:00`).
  - `score` (`stats_deadline`) and `courses` (`start_at`, `end_at`) return UTC `+00:00` timestamps from the backend (e.g. `2026-12-11T16:00:00+00:00`, which is the exact same instant as `2026-12-12T00:00:00+08:00`).
  - Always parse timestamps as timezone-aware ISO-8601 datetimes before comparing or displaying local dates.

Key fields:
- `rank` (`data`, extracted from `GET /api/courses/{id}/members/?page=1&page_size=1` -> `my_summary` only): `rank`, `total_students`, `class_rank`, `class_name`, `ac_problems`, `submit_count`, `ac_rate`, `user_id`, `username`, `display_name`.
- `score` (`data.results[]`): `overall`, `overall_percent`, `ps_scores[]` (`ps_id`, `title`, `grade`, `percent`, `ac_count`, `total_count`, `ac_rate`, `ontime_count`, `ontime_rate`, `stats_deadline`).
- `problem-set` / `deadlines`:
  - `start_at`: opening timestamp
  - `stats_deadline`: **on-time statistics deadline** (submissions after this still count for AC, but reduce `ontime_rate` and final grade)
  - `end_at`: hard submission closing deadline
  - `score_convert_scheme`: score conversion formula identifier (e.g. `"legacy_linear"`)
  - `score_pass_raw`: raw score passing threshold (e.g. `450`)
  - `submit_interval`, `disable_paste`, `max_code_length_kb`: submission throttling & policy

---

## Error Codes Reference

| `error.code` | Meaning | Recovery |
| --- | --- | --- |
| `webvpn_auth_required` | HTML login page returned instead of JSON | Use `--transport bsk` with logged-in browser, or update WebVPN cookie / use campus intranet |
| `auth_required` | HTTP 401 and token refresh unavailable/failed | Run `auth login` (direct) or sign in to OJ in browser (bsk) |
| `token_refresh_failed` | `refreshToken` expired (24h TTL) | Re-authenticate via `auth login` |
| `poll_timeout` | Judge did not finish within `--timeout` | Re-poll with `submission <id> --wait` |
| `api_error` | Non-2xx JSON response from DRF backend | Inspect `error.status` and `error.details` (e.g. invalid `language_slug`, missing `submit_token`, closed problem set) |
| `bsk_not_found` | `bsk` binary not found in `PATH`, or `bsk` returned a `not_found` error | Ensure `bsk` is installed in `PATH` and browser extension is connected |
| `bsk_daemon_unavailable` | `bsk` daemon is not running or cannot auto-start (e.g. Windows Job Object / sandbox restriction) | Start daemon manually (`bsk daemon start` or `bsk daemon start --foreground` on Windows) and ensure `~/.bsk` & IPC access |
| `bsk_no_browser` | Daemon is running but no browser extension is connected | Open Chrome/Edge with the BrowserSkill extension enabled, verify via `bsk browsers --json` |
| `bsk_multiple_browsers` | Multiple browsers connected and `--bsk-browser` not set (or ambiguous name) | **Ask the user which browser to use**, then pass `--bsk-browser <instance_id\|label\|browser_name>` (or set via `auth config --set-bsk-browser`) |
| `bsk_browser_not_found` | Specified `--bsk-browser` does not match any connected browser | Inspect `error.details.browsers` or `bsk browsers --json` and pass a valid `instance_id`, `label`, or `browser_name` |

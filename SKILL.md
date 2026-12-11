---
name: insightc-oj-cli
description: Use `/home/tian/OJ_update/oj_cli.py` to query courses, problem sets, full problem statements, submit solutions, and poll judge verdicts on WZU InsightC OJ in JSON mode.
---

# InsightC OJ CLI Skill (Agent Reference)

This skill defines how an AI agent should interact with the WZU InsightC OJ platform programmatically via `/home/tian/OJ_update/oj_cli.py`.

## Core Rules

1. **Always pass `--json`** before the subcommand so stdout is strict JSON:
   - Success: `{"ok": true, "data": <payload>}` (exit code `0`)
   - Failure: `{"ok": false, "error": {"code": "<str>", "message": "<str>", "status": <int?>, "details": <any?>}}` (exit code `1`)
2. **Transport selection**:
   - Check current config first with `oj_cli.py --json auth status`.
   - Off-campus (behind `*.webvpn.wzu.edu.cn`): prefer `--transport bsk` (reuses the live browser's `HttpOnly` WebVPN cookie and `localStorage` JWT; auto-recovers from `bsk` idle session timeout).
   - Campus intranet (`http://10.14.10.45`) or when a valid WebVPN cookie + JWT is stored: use `--transport direct`.
3. **Never confuse `id` and `problem_id`**:
   - In `problems` output, each item has both `id` (mapping row ID) and `problem_id` (actual problem ID).
   - Always pass **`problem_id`** to `problem` and `submit`.
4. **Always inspect `mode`, `available_languages`, and `preset_code` before writing code**:
   - `mode == "main"`: submit a complete standalone program with entry point (`main`).
   - `mode == "function"`: submit **only** the required function implementation matching `preset_code` (do NOT include `int main()`).
   - Pick `--lang` strictly from `available_languages` slugs (e.g. `c`, `c++11`, `c++17`, `c++98`, `python3`, `java`, `go`, `rust`).
5. **Do not leak credentials**: never print raw `access_token`, `refresh_token`, `cookie`, or `submit_token` values in user-facing logs.

---

## Standard End-to-End Workflow

### Step 1: Verify Auth & Session

```bash
/home/tian/OJ_update/oj_cli.py --json auth status
/home/tian/OJ_update/oj_cli.py --json --transport bsk auth whoami
```

If `error.code == "webvpn_auth_required"`:
- In `direct` mode: switch to `--transport bsk` or ask the user to refresh their WebVPN cookie / campus network connection.
- In `bsk` mode: ask the user to sign in to WebVPN/OJ in their connected browser, then retry.

### Step 2: Discover Course -> Problem Set -> Problems

```bash
# 1. List enrolled courses
/home/tian/OJ_update/oj_cli.py --json --transport bsk courses

# 2. List problem sets in a course
/home/tian/OJ_update/oj_cli.py --json --transport bsk problem-sets --course <COURSE_ID>

# 3. List problems in a problem set
/home/tian/OJ_update/oj_cli.py --json --transport bsk problems --course <COURSE_ID> --problem-set <PS_ID>
```

Key fields in `problems` response items:
- `problem_id`: integer — **use this for `problem` and `submit`**
- `title`: string
- `user_status`: `"AC"`, `"WA"`, `null`, etc.
- `accepted`: boolean
- `score`, `user_best_score`: numbers

### Step 3: Fetch Full Problem Statement & Cache `submit_token`

```bash
/home/tian/OJ_update/oj_cli.py --json --transport bsk problem \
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
- `submit_token`: automatically cached in `~/.config/insightc-oj/session.json`

### Step 4: Submit Code & Poll Verdict

Write solution to a file or pipe via `--stdin`, then submit. By default, `submit` automatically:
- Attaches a fresh 32-hex `Idempotency-Key`
- Uses the cached `submit_token` (or fetches one if missing)
- Rotates the cached `submit_token` from the response
- Polls `GET /api/submissions/<id>/` every 1.5s until `status` leaves `PENDING`/`JUDGING`

```bash
/home/tian/OJ_update/oj_cli.py --json --transport bsk submit \
  --course <COURSE_ID> \
  --problem-set <PS_ID> \
  --problem <PROBLEM_ID> \
  --lang <LANGUAGE_SLUG> \
  --file <SOLUTION_PATH>
```

Use `--no-wait` to return immediately with the queued submission object, then poll later with:

```bash
/home/tian/OJ_update/oj_cli.py --json --transport bsk submission <SUBMISSION_ID> --wait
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
/home/tian/OJ_update/oj_cli.py --json --transport bsk rank --course <COURSE_ID>

# 1. Current user's course score overview (overall grade, AC rate, ontime rate, per-set grades)
/home/tian/OJ_update/oj_cli.py --json --transport bsk score --course <COURSE_ID> --mine

# 2. Single problem set detail (dual deadlines + score conversion scheme + submit policy)
/home/tian/OJ_update/oj_cli.py --json --transport bsk problem-set \
  --course <COURSE_ID> \
  --problem-set <PS_ID>

# 3. Course-wide dual deadlines across all problem sets (add --with-scheme for per-set conversion rules)
/home/tian/OJ_update/oj_cli.py --json --transport bsk deadlines --course <COURSE_ID>
/home/tian/OJ_update/oj_cli.py --json --transport bsk deadlines --course <COURSE_ID> --with-scheme
```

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
| `bsk_not_found` | `bsk` binary missing or session unavailable | Ensure `bsk` is installed and daemon/browser extension is connected |

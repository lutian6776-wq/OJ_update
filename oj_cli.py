#!/usr/bin/env python3
"""InsightC OJ CLI — headless client for WZU InsightC OJ.

Supports two transports:
  - direct: pure Python stdlib HTTP client (campus intranet or WebVPN cookie + JWT)
  - bsk:    executes same-origin fetch() through a live `bsk` browser session
            (automatically inherits HttpOnly WebVPN cookies and localStorage JWT)
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import secrets
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_BASE_URL = "https://10-14-10-45.webvpn.wzu.edu.cn"
TOOL_DIR = Path(__file__).resolve().parent
DEFAULT_SESSION_PATH = TOOL_DIR / "session.json"
DEFAULT_BSK_SCOPE = "oj"
PENDING_STATUSES = {"PENDING", "JUDGING", "QUEUED", "COMPILING"}


class OJError(Exception):
    """Structured error raised by OJ CLI operations."""

    def __init__(
        self,
        message: str,
        code: str = "error",
        status: Optional[int] = None,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.details = details

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "ok": False,
            "error": {
                "code": self.code,
                "message": self.message,
            },
        }
        if self.status is not None:
            payload["error"]["status"] = self.status
        if self.details is not None:
            payload["error"]["details"] = self.details
        return payload


def decode_jwt_payload(token: Optional[str]) -> Optional[Dict[str, Any]]:
    """Decode a JWT payload without signature verification (for TTL/claim inspection)."""
    if not token or token.count(".") != 2:
        return None
    try:
        part = token.split(".")[1]
        padding = "=" * (-len(part) % 4)
        raw = base64.urlsafe_b64decode(part + padding)
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return None


def jwt_remaining_seconds(token: Optional[str]) -> Optional[int]:
    payload = decode_jwt_payload(token)
    if not payload or "exp" not in payload:
        return None
    return int(payload["exp"] - time.time())


class SessionStore:
    """Manages local JSON session state (tokens, transport config, submit_token cache)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        if not self.path.exists():
            return {
                "base_url": DEFAULT_BASE_URL,
                "transport": "direct",
                "bsk_scope": DEFAULT_BSK_SCOPE,
                "bsk_browser": None,
                "access_token": None,
                "refresh_token": None,
                "cookie": None,
                "submit_tokens": {},
            }
        try:
            with self.path.open("r", encoding="utf-8") as f:
                loaded = json.load(f)
            if not isinstance(loaded, dict):
                return {}
            loaded.setdefault("base_url", DEFAULT_BASE_URL)
            loaded.setdefault("transport", "direct")
            loaded.setdefault("bsk_scope", DEFAULT_BSK_SCOPE)
            loaded.setdefault("bsk_browser", None)
            loaded.setdefault("submit_tokens", {})
            return loaded
        except Exception as exc:
            raise OJError(f"Failed to read session file {self.path}: {exc}", code="session_error")

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        tmp.replace(self.path)

    def get_submit_token(self, course_id: int, problem_set_id: int, problem_id: int) -> Optional[str]:
        key = f"{course_id}:{problem_set_id}:{problem_id}"
        return self.data.get("submit_tokens", {}).get(key)

    def set_submit_token(self, course_id: int, problem_set_id: int, problem_id: int, token: Optional[str]) -> None:
        if not token:
            return
        key = f"{course_id}:{problem_set_id}:{problem_id}"
        self.data.setdefault("submit_tokens", {})[key] = token
        self.save()


class OJClient:
    """Unified API client supporting `direct` HTTP and `bsk` browser-backed transport."""

    def __init__(
        self,
        store: SessionStore,
        transport: Optional[str] = None,
        base_url: Optional[str] = None,
        bsk_scope: Optional[str] = None,
        bsk_browser: Optional[str] = None,
        cookie: Optional[str] = None,
        timeout: float = 15.0,
    ) -> None:
        self.store = store
        self.transport = transport or os.environ.get("OJ_TRANSPORT") or store.data.get("transport") or "direct"
        self.base_url = (
            base_url or os.environ.get("OJ_BASE_URL") or store.data.get("base_url") or DEFAULT_BASE_URL
        ).rstrip("/")
        self.bsk_scope = bsk_scope or os.environ.get("OJ_BSK_SCOPE") or store.data.get("bsk_scope") or DEFAULT_BSK_SCOPE
        self.bsk_browser = bsk_browser or os.environ.get("OJ_BSK_BROWSER") or store.data.get("bsk_browser") or None
        self.cookie = cookie if cookie is not None else (os.environ.get("OJ_COOKIE") or store.data.get("cookie"))
        self.timeout = timeout
        self._bsk_context: Optional[str] = None

    def _build_url(self, path: str, params: Optional[Dict[str, Any]] = None) -> str:
        if not path.startswith("/"):
            path = "/" + path
        api_path = path if path.startswith("/api/") else "/api" + path
        if params:
            clean_params = {k: v for k, v in params.items() if v is not None}
            if clean_params:
                api_path += "?" + urllib.parse.urlencode(clean_params)
        return api_path

    # ---- Direct HTTP transport ----

    def _direct_raw(
        self,
        method: str,
        api_path: str,
        body: Optional[Dict[str, Any]] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        use_auth: bool = True,
    ) -> Tuple[int, Any]:
        url = self.base_url + api_path
        headers: Dict[str, str] = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-hans",
            "User-Agent": "insightc-oj-cli/1.0",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        else:
            data = None

        if use_auth and self.store.data.get("access_token"):
            headers["Authorization"] = f"Bearer {self.store.data['access_token']}"
        if self.cookie:
            headers["Cookie"] = self.cookie
        if extra_headers:
            headers.update(extra_headers)

        req = urllib.request.Request(url=url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status = resp.status
                ctype = resp.headers.get("Content-Type", "")
                raw = resp.read().decode("utf-8", errors="replace")
                if "text/html" in ctype.lower():
                    raise OJError(
                        "Received HTML instead of JSON (likely WebVPN login redirect). "
                        "Provide a valid WebVPN cookie, connect on campus intranet, or use --transport bsk.",
                        code="webvpn_auth_required",
                        status=status,
                    )
                if not raw.strip():
                    return status, None
                try:
                    return status, json.loads(raw)
                except json.JSONDecodeError:
                    return status, raw
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            ctype = exc.headers.get("Content-Type", "") if exc.headers else ""
            if "text/html" in ctype.lower() and exc.code in (302, 401, 403):
                raise OJError(
                    "WebVPN rejected the request (HTML response). "
                    "Update WebVPN cookie or switch to --transport bsk.",
                    code="webvpn_auth_required",
                    status=exc.code,
                )
            try:
                parsed = json.loads(raw) if raw.strip() else None
            except json.JSONDecodeError:
                parsed = raw
            return exc.code, parsed
        except urllib.error.URLError as exc:
            raise OJError(f"Network error requesting {url}: {exc.reason}", code="network_error")

    def refresh_direct(self) -> str:
        refresh_token = self.store.data.get("refresh_token")
        if not refresh_token:
            raise OJError(
                "Access token expired and no refresh_token is stored. Run `auth login` first.",
                code="auth_required",
                status=401,
            )
        status, data = self._direct_raw(
            "POST",
            "/api/users/token/refresh/",
            body={"refresh": refresh_token},
            use_auth=False,
        )
        if status != 200 or not isinstance(data, dict) or not data.get("access"):
            raise OJError(
                "Token refresh failed; refresh_token may be expired. Run `auth login` again.",
                code="token_refresh_failed",
                status=status,
                details=data,
            )
        self.store.data["access_token"] = data["access"]
        if data.get("refresh"):
            self.store.data["refresh_token"] = data["refresh"]
        self.store.save()
        return data["access"]

    # ---- bsk browser transport ----

    def _run_bsk(self, args: List[str], timeout: float = 30.0) -> Any:
        cmd = ["bsk"] + args
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except FileNotFoundError:
            raise OJError(
                "`bsk` CLI not found in PATH. Install browser-skill or use --transport direct.",
                code="bsk_not_found",
            )
        except subprocess.TimeoutExpired:
            raise OJError(f"`bsk` command timed out after {timeout}s", code="bsk_timeout")

        out = proc.stdout.strip()
        err = proc.stderr.strip()
        if proc.returncode != 0:
            # Try parsing structured JSON error from bsk
            parsed = None
            for text in (out, err):
                if text.startswith("{"):
                    try:
                        parsed = json.loads(text)
                        break
                    except json.JSONDecodeError:
                        pass
            if isinstance(parsed, dict):
                msg = parsed.get("message") or f"bsk exited with code {proc.returncode}"
                raw_code = parsed.get("code")
                msg_lower = msg.lower()
                if not raw_code and (
                    "ensure daemon is running" in msg_lower
                    or ("daemon" in msg_lower and "breakaway" in msg_lower)
                ):
                    err_code = "bsk_daemon_unavailable"
                else:
                    err_code = f"bsk_{raw_code or 'error'}"
                raise OJError(
                    msg,
                    code=err_code,
                    details=parsed,
                )
            combined_lower = (err or out).lower()
            if "ensure daemon is running" in combined_lower or (
                "daemon" in combined_lower and "breakaway" in combined_lower
            ):
                raise OJError(
                    err or out or f"bsk daemon is unavailable (exit code {proc.returncode})",
                    code="bsk_daemon_unavailable",
                )
            raise OJError(
                err or out or f"bsk exited with code {proc.returncode}",
                code="bsk_error",
            )

        if not out:
            return {}
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            return {"raw": out}

    def _list_bsk_browsers(self) -> List[Dict[str, Any]]:
        res = self._run_bsk(["browsers", "--json"], timeout=15.0)
        if isinstance(res, list):
            return [b for b in res if isinstance(b, dict)]
        return []

    def _resolve_bsk_browser(self) -> Optional[str]:
        browsers = self._list_bsk_browsers()
        summaries = [
            {
                "instance_id": b.get("instance_id"),
                "browser_name": b.get("browser_name"),
                "browser_version": b.get("browser_version"),
                "label": b.get("label") or "",
                "session_count": b.get("session_count", 0),
                "unresponsive": bool(b.get("unresponsive", False)),
            }
            for b in browsers
        ]
        if not browsers:
            raise OJError(
                "No browsers are connected to the bsk daemon. Open a browser with the BrowserSkill extension enabled and retry.",
                code="bsk_no_browser",
                details={"browsers": []},
            )

        if self.bsk_browser:
            req = self.bsk_browser.strip()
            for b in browsers:
                if b.get("instance_id") == req or (b.get("label") and b.get("label") == req):
                    return b.get("instance_id") or req

            req_lower = req.lower()
            name_matches = [
                b for b in browsers if str(b.get("browser_name") or "").lower() == req_lower
            ]
            if len(name_matches) == 1:
                return name_matches[0].get("instance_id")
            if len(name_matches) > 1:
                matched_summaries = [
                    {
                        "instance_id": b.get("instance_id"),
                        "browser_name": b.get("browser_name"),
                        "browser_version": b.get("browser_version"),
                        "label": b.get("label") or "",
                        "session_count": b.get("session_count", 0),
                        "unresponsive": bool(b.get("unresponsive", False)),
                    }
                    for b in name_matches
                ]
                raise OJError(
                    f"Multiple '{req}' browser instances are connected to bsk. "
                    "Ask the user to choose one and pass --bsk-browser <instance_id|label>.",
                    code="bsk_multiple_browsers",
                    details={"requested": req, "browsers": matched_summaries},
                )
            raise OJError(
                f"Requested bsk browser '{req}' was not found among connected browsers.",
                code="bsk_browser_not_found",
                details={"requested": req, "browsers": summaries},
            )

        if len(browsers) > 1:
            raise OJError(
                "Multiple browsers are connected to bsk. Ask the user which browser to use, "
                "then re-run with --bsk-browser <instance_id|label|browser_name> "
                "(or persist via `auth config --set-bsk-browser`).",
                code="bsk_multiple_browsers",
                details={"browsers": summaries},
            )
        return browsers[0].get("instance_id")

    def _ensure_bsk_session(self) -> None:
        browser_id = self._resolve_bsk_browser()
        args = ["open", "--scope", self.bsk_scope]
        if browser_id:
            args.extend(["--browser", browser_id])
        args.extend([f"{self.base_url}/home", "--json"])
        self._run_bsk(args, timeout=30.0)

    def _sync_bsk_context(self) -> Optional[str]:
        res = self._run_bsk(
            ["cooperate", "sync", "--scope", self.bsk_scope, "--settle", "--max-tokens", "256", "--json"],
            timeout=30.0,
        )
        ctx = (res.get("context_id") or res.get("context")) if isinstance(res, dict) else None
        if isinstance(ctx, str) and ctx:
            self._bsk_context = ctx
            return ctx
        return None

    def _bsk_eval(self, js_expr: str) -> Any:
        opened_session = False
        synced_context = False
        eval_timeout = max(30.0, self.timeout + 10.0)

        while True:
            args = ["evaluate", "--unverified", "--scope", self.bsk_scope, "--json"]
            if self._bsk_context:
                args.extend(["--context", self._bsk_context])
            args.append(js_expr)

            try:
                res = self._run_bsk(args, timeout=eval_timeout)
                return res.get("value") if isinstance(res, dict) else res
            except OJError as exc:
                msg_lower = exc.message.lower()
                # Auto-recover from idle timeout / missing session by opening the OJ home page
                if (
                    not opened_session
                    and exc.code in ("bsk_not_found", "bsk_error")
                    and ("session" in msg_lower or "no active session" in msg_lower)
                ):
                    self._bsk_context = None
                    self._ensure_bsk_session()
                    opened_session = True
                    continue

                # Auto-recover when the tab entered shared/cooperation mode and requires a fresh control context
                if (
                    not synced_context
                    and (
                        exc.code == "bsk_permission_denied"
                        or "cooperate sync" in msg_lower
                        or "control context" in msg_lower
                    )
                ):
                    if self._sync_bsk_context():
                        synced_context = True
                        continue

                raise

    def _bsk_request(
        self,
        method: str,
        api_path: str,
        body: Optional[Dict[str, Any]] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        use_auth: bool = True,
    ) -> Tuple[int, Any]:
        req_cfg = {
            "method": method.upper(),
            "url": api_path,
            "body": body,
            "extraHeaders": extra_headers or {},
            "useAuth": use_auth,
        }
        js = f"""(async () => {{
          const cfg = {json.dumps(req_cfg, ensure_ascii=False)};
          async function doFetch(accessToken) {{
            const headers = Object.assign({{
              "Accept": "application/json, text/plain, */*",
              "Accept-Language": "zh-hans"
            }}, cfg.extraHeaders);
            if (cfg.body !== null) headers["Content-Type"] = "application/json";
            if (cfg.useAuth && accessToken) headers["Authorization"] = "Bearer " + accessToken;
            const resp = await fetch(cfg.url, {{
              method: cfg.method,
              headers,
              body: cfg.body !== null ? JSON.stringify(cfg.body) : undefined
            }});
            const ctype = resp.headers.get("content-type") || "";
            const text = await resp.text();
            let parsed = null;
            if (text.trim()) {{
              try {{ parsed = JSON.parse(text); }} catch {{ parsed = text; }}
            }}
            return {{ status: resp.status, ctype, data: parsed }};
          }}
          let token = localStorage.getItem("accessToken");
          let res = await doFetch(token);
          if (res.status === 401 && cfg.useAuth && !cfg.url.includes("/auth/login/")) {{
            const refresh = localStorage.getItem("refreshToken");
            if (refresh) {{
              const refResp = await fetch("/api/users/token/refresh/", {{
                method: "POST",
                headers: {{ "Content-Type": "application/json" }},
                body: JSON.stringify({{ refresh }})
              }});
              if (refResp.ok) {{
                const refData = await refResp.json();
                if (refData && refData.access) {{
                  localStorage.setItem("accessToken", refData.access);
                  if (refData.refresh) localStorage.setItem("refreshToken", refData.refresh);
                  res = await doFetch(refData.access);
                }}
              }}
            }}
          }}
          return res;
        }})()"""
        result = self._bsk_eval(js)
        if not isinstance(result, dict):
            raise OJError("Unexpected empty response from bsk evaluate", code="bsk_error")
        ctype = str(result.get("ctype") or "")
        status = int(result.get("status") or 0)
        if "text/html" in ctype.lower():
            raise OJError(
                "Browser received HTML instead of JSON. Please check WebVPN login state in your browser.",
                code="webvpn_auth_required",
                status=status,
            )
        return status, result.get("data")

    # ---- Unified request entry ----

    def request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        body: Optional[Dict[str, Any]] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        use_auth: bool = True,
    ) -> Any:
        api_path = self._build_url(path, params)
        if self.transport == "bsk":
            status, data = self._bsk_request(method, api_path, body, extra_headers, use_auth)
        else:
            status, data = self._direct_raw(method, api_path, body, extra_headers, use_auth)
            if status == 401 and use_auth and not api_path.startswith("/api/auth/login/"):
                self.refresh_direct()
                status, data = self._direct_raw(method, api_path, body, extra_headers, use_auth)

        if 200 <= status < 300:
            return data

        detail = None
        if isinstance(data, dict):
            detail = data.get("detail") or data.get("error") or data.get("message")
        msg = str(detail) if detail else f"HTTP {status} from {method.upper()} {api_path}"
        code = "auth_required" if status == 401 else "api_error"
        raise OJError(msg, code=code, status=status, details=data)

    # ---- High-level domain methods ----

    def login(self, username: str, password: str) -> Dict[str, Any]:
        data = self.request(
            "POST",
            "/auth/login/",
            body={"username": username, "password": password},
            use_auth=False,
        )
        if not isinstance(data, dict) or not data.get("access"):
            raise OJError("Login response did not contain access token", code="login_failed", details=data)
        self.store.data["access_token"] = data["access"]
        if data.get("refresh"):
            self.store.data["refresh_token"] = data["refresh"]
        self.store.data["base_url"] = self.base_url
        if self.cookie:
            self.store.data["cookie"] = self.cookie
        self.store.save()
        return data

    def sync_tokens_from_bsk(self) -> Dict[str, Any]:
        js = """(() => ({
          access: localStorage.getItem("accessToken"),
          refresh: localStorage.getItem("refreshToken"),
          origin: location.origin
        }))()"""
        vals = self._bsk_eval(js)
        if not isinstance(vals, dict) or not vals.get("access"):
            raise OJError(
                "No accessToken found in browser localStorage. Ensure you are logged in to InsightC OJ.",
                code="auth_required",
            )
        self.store.data["access_token"] = vals["access"]
        if vals.get("refresh"):
            self.store.data["refresh_token"] = vals["refresh"]
        if vals.get("origin"):
            self.store.data["base_url"] = vals["origin"].rstrip("/")
        self.store.save()
        return {
            "base_url": self.store.data["base_url"],
            "access_ttl_seconds": jwt_remaining_seconds(vals["access"]),
            "refresh_ttl_seconds": jwt_remaining_seconds(vals.get("refresh")),
        }

    def get_problem_set(self, course_id: int, problem_set_id: int) -> Dict[str, Any]:
        return self.request("GET", f"/courses/{course_id}/problem-sets/{problem_set_id}/")

    def list_all_problem_sets(
        self,
        course_id: int,
        category: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        page = 1
        while True:
            data = self.request(
                "GET",
                f"/courses/{course_id}/problem-sets/",
                params={"category": category, "page": page},
            )
            if isinstance(data, list):
                results.extend(data)
                break
            if not isinstance(data, dict):
                break
            batch = data.get("results") or []
            results.extend(batch)
            if not data.get("next") or not batch:
                break
            page += 1
        return results

    def get_course_rank(self, course_id: int) -> Dict[str, Any]:
        data = self.request(
            "GET",
            f"/courses/{course_id}/members/",
            params={"page": 1, "page_size": 1},
        )
        if not isinstance(data, dict) or not isinstance(data.get("my_summary"), dict):
            raise OJError(
                f"Course {course_id} members response did not include my_summary.",
                code="api_error",
                details=data,
            )
        return data["my_summary"]

    def get_course_score(
        self,
        course_id: int,
        page: int = 1,
        page_size: int = 50,
        mine: bool = False,
    ) -> Dict[str, Any]:
        data = self.request(
            "GET",
            f"/courses/{course_id}/score/",
            params={"page": page, "page_size": page_size},
        )
        if not isinstance(data, dict):
            return {"results": data}
        ps_meta = {
            ps.get("id"): ps
            for ps in (data.get("problem_sets") or [])
            if isinstance(ps, dict) and ps.get("id") is not None
        }
        rows = data.get("results") or []
        if mine:
            me = self.request("GET", "/users/me/")
            my_id = me.get("id") if isinstance(me, dict) else None
            my_username = me.get("username") if isinstance(me, dict) else None
            matched = [
                r
                for r in rows
                if (my_id is not None and r.get("user_id") == my_id)
                or (my_username and r.get("username") == my_username)
            ]
            # If not on the first page, scan remaining pages when pagination exists
            cur_page = page
            while not matched and data.get("next"):
                cur_page += 1
                more = self.request(
                    "GET",
                    f"/courses/{course_id}/score/",
                    params={"page": cur_page, "page_size": page_size},
                )
                if not isinstance(more, dict):
                    break
                data = more
                matched = [
                    r
                    for r in (more.get("results") or [])
                    if (my_id is not None and r.get("user_id") == my_id)
                    or (my_username and r.get("username") == my_username)
                ]
            rows = matched

        enriched_rows = []
        for row in rows:
            new_row = dict(row)
            enriched_ps = []
            for item in row.get("ps_scores") or []:
                meta = ps_meta.get(item.get("ps_id")) or {}
                enriched_ps.append(
                    {
                        **item,
                        "title": meta.get("title"),
                        "category": meta.get("category"),
                        "stats_deadline": meta.get("stats_deadline"),
                    }
                )
            new_row["ps_scores"] = enriched_ps
            enriched_rows.append(new_row)

        out = dict(data)
        out["results"] = enriched_rows
        return out

    def get_problem(
        self,
        problem_id: int,
        course_id: Optional[int] = None,
        problem_set_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        if course_id is not None and problem_set_id is not None:
            data = self.request("GET", f"/courses/{course_id}/problem-sets/{problem_set_id}/problems/{problem_id}/")
            if isinstance(data, dict) and data.get("submit_token"):
                self.store.set_submit_token(course_id, problem_set_id, problem_id, data["submit_token"])
            return data
        return self.request("GET", f"/problems/{problem_id}/")

    def submit_code(
        self,
        problem_id: int,
        language_slug: str,
        code: str,
        course_id: Optional[int] = None,
        problem_set_id: Optional[int] = None,
        submit_token: Optional[str] = None,
        typing_ms: Optional[int] = None,
        keystrokes: Optional[int] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "problem_id": problem_id,
            "language_slug": language_slug,
            "code": code,
        }
        if problem_set_id is not None:
            payload["problem_set_id"] = problem_set_id
            tok = submit_token
            if not tok and course_id is not None:
                tok = self.store.get_submit_token(course_id, problem_set_id, problem_id)
                if not tok:
                    pd = self.get_problem(problem_id, course_id=course_id, problem_set_id=problem_set_id)
                    tok = pd.get("submit_token") if isinstance(pd, dict) else None
            if tok:
                payload["submit_token"] = tok
        if typing_ms is not None:
            payload["typing_ms"] = typing_ms
        if keystrokes is not None:
            payload["keystrokes"] = keystrokes

        idem_key = secrets.token_hex(16)
        data = self.request(
            "POST",
            "/submissions/",
            body=payload,
            extra_headers={"Idempotency-Key": idem_key},
        )
        if (
            isinstance(data, dict)
            and data.get("submit_token")
            and course_id is not None
            and problem_set_id is not None
        ):
            self.store.set_submit_token(course_id, problem_set_id, problem_id, data["submit_token"])
        return data

    def get_submission(self, submission_id: int) -> Dict[str, Any]:
        return self.request("GET", f"/submissions/{submission_id}/")

    def wait_submission(
        self,
        submission_id: int,
        poll_interval: float = 1.5,
        timeout: float = 120.0,
    ) -> Dict[str, Any]:
        deadline = time.monotonic() + timeout
        last_data: Optional[Dict[str, Any]] = None
        while True:
            last_data = self.get_submission(submission_id)
            status = str(last_data.get("status", "")).upper()
            if status and status not in PENDING_STATUSES:
                return last_data
            if time.monotonic() >= deadline:
                raise OJError(
                    f"Timed out waiting for submission #{submission_id} (last status: {status})",
                    code="poll_timeout",
                    details=last_data,
                )
            time.sleep(max(0.5, poll_interval))


# ---- Output formatters ----


def print_output(data: Any, as_json: bool, human_fn=None) -> None:
    if as_json:
        print(json.dumps({"ok": True, "data": data}, ensure_ascii=False, indent=2))
    elif human_fn is not None:
        human_fn(data)
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2))


def fmt_courses(data: Any) -> None:
    items = data.get("results", data) if isinstance(data, dict) else data
    if not items:
        print("No courses found.")
        return
    for c in items:
        print(f"[{c.get('id')}] {c.get('name') or c.get('title')}  (term: {c.get('term') or '-'}, sets: {c.get('problem_set_count', '-')})")


def fmt_problem_sets(data: Any) -> None:
    items = data.get("results", data) if isinstance(data, dict) else data
    if not items:
        print("No problem sets found.")
        return
    for ps in items:
        extra = []
        if ps.get("stats_deadline"):
            extra.append(f"stats_deadline={ps.get('stats_deadline')}")
        if ps.get("end_at"):
            extra.append(f"end_at={ps.get('end_at')}")
        suffix = ("  " + "  ".join(extra)) if extra else ""
        print(
            f"[{ps.get('id')}] {ps.get('title')}  "
            f"category={ps.get('category', '-')}  "
            f"problems={ps.get('problem_count', '-')}{suffix}"
        )


def fmt_problem_set_detail(ps: Dict[str, Any]) -> None:
    print(f"# [{ps.get('id')}] {ps.get('title')}")
    print(
        f"Category: {ps.get('category', '-')} | Status: {ps.get('status', '-')} | "
        f"Progress: {ps.get('user_ac_count', '-')}/{ps.get('problem_count', '-')} | "
        f"Mode: {ps.get('mode', '-')}"
    )
    print("Deadlines:")
    print(f"  start_at:       {ps.get('start_at') or '-'}")
    print(f"  stats_deadline: {ps.get('stats_deadline') or '-'}  (按时统计截止)")
    print(f"  end_at:         {ps.get('end_at') or '-'}  (总提交截止)")
    if ps.get("time_info"):
        print(f"  time_info:      {ps.get('time_info')}")
    print("Scoring:")
    print(f"  score_convert_scheme: {ps.get('score_convert_scheme') or '-'}")
    print(f"  score_pass_raw:       {ps.get('score_pass_raw') if ps.get('score_pass_raw') is not None else '-'}")
    print("Submit Policy:")
    print(
        f"  submit_interval={ps.get('submit_interval', '-')}s | "
        f"disable_paste={ps.get('disable_paste')} | "
        f"max_code_length_kb={ps.get('max_code_length_kb', '-')} | "
        f"allow_code_view={ps.get('allow_code_view')}"
    )


def fmt_deadlines(items: List[Dict[str, Any]]) -> None:
    if not items:
        print("No problem sets found.")
        return
    for ps in items:
        scheme = ps.get("score_convert_scheme")
        pass_raw = ps.get("score_pass_raw")
        scheme_str = f"  scheme={scheme}(pass={pass_raw})" if scheme or pass_raw is not None else ""
        print(
            f"[{ps.get('id')}] {ps.get('title')} ({ps.get('category', '-')}) "
            f"AC={ps.get('user_ac_count', '-')}/{ps.get('problem_count', '-')} | "
            f"stats_deadline={ps.get('stats_deadline') or '-'} | "
            f"end_at={ps.get('end_at') or '-'}{scheme_str}"
        )


def fmt_rank(s: Dict[str, Any]) -> None:
    who = f"{s.get('display_name') or s.get('username')} ({s.get('username')}, {s.get('class_name') or '-'})"
    rank_str = f"全课程第 {s.get('rank', '-')} / {s.get('total_students', '-')}"
    if s.get("class_rank") is not None:
        rank_str += f" · 班内第 {s.get('class_rank')}"
    print(
        f"{who} | 解题={s.get('ac_problems', 0)} | 提交={s.get('submit_count', 0)} | "
        f"正确率={s.get('ac_rate', 0)}% | {rank_str}"
    )


def fmt_score(data: Dict[str, Any]) -> None:
    rows = data.get("results") or []
    if not rows:
        print("No score records found.")
        return
    for row in rows:
        print(
            f"{row.get('display_name') or row.get('username')} ({row.get('username')}, {row.get('class_name') or '-'}) | "
            f"overall={row.get('overall', '-')} ({row.get('overall_percent', '-')}%)"
        )
        for ps in row.get("ps_scores") or []:
            title = ps.get("title") or f"PS#{ps.get('ps_id')}"
            print(
                f"  [{ps.get('ps_id')}] {title}: "
                f"grade={ps.get('grade', '-')} ({ps.get('percent', '-')}%) | "
                f"AC={ps.get('ac_count', 0)}/{ps.get('total_count', 0)} ({ps.get('ac_rate', 0)}%) | "
                f"ontime={ps.get('ontime_count', 0)}/{ps.get('total_count', 0)} ({ps.get('ontime_rate', 0)}%) | "
                f"stats_deadline={ps.get('stats_deadline') or '-'}"
            )


def fmt_problems(data: Any) -> None:
    items = data.get("results", data) if isinstance(data, dict) else data
    if isinstance(items, dict):
        items = items.get("problems", [])
    if not items:
        print("No problems found.")
        return
    for p in items:
        pid = p.get("problem_id") or (p.get("problem") or {}).get("id") or p.get("id")
        status = p.get("user_status") or ("AC" if p.get("accepted") else "-")
        print(f"[problem_id={pid}] #{p.get('order', '-')} {p.get('title')}  status={status}  score={p.get('user_best_score', '-')}/{p.get('score', '-')}")


def fmt_problem_detail(p: Dict[str, Any]) -> None:
    print(f"# [{p.get('id')}] {p.get('title')}")
    print(
        f"Time Limit: {p.get('time_limit_ms')} ms | "
        f"Memory Limit: {p.get('memory_limit_kb')} KB | "
        f"Judge: {p.get('judge_type')} | Mode: {p.get('mode')}"
    )
    langs = p.get("available_languages") or []
    if langs:
        slugs = [l.get("slug") if isinstance(l, dict) else str(l) for l in langs]
        print("Languages:", ", ".join(slugs))
    if p.get("submit_token"):
        print("submit_token: [present & cached]")
    for label, key in [
        ("Description", "description_md"),
        ("Input", "input_desc_md"),
        ("Output", "output_desc_md"),
        ("Constraints", "constraints_md"),
        ("Note", "note_md"),
    ]:
        val = p.get(key)
        if val:
            print(f"\n## {label}\n{val}")
    samples = p.get("samples") or []
    for idx, s in enumerate(samples, 1):
        order = s.get("order") or idx
        inp = s.get("input_text")
        if inp is None:
            inp = s.get("input", "")
        out = s.get("output_text")
        if out is None:
            out = s.get("output", "")
        exp = s.get("explanation_md") or s.get("explanation") or ""
        print(f"\n## Sample {order}")
        print(f"Input:\n{inp if inp != '' else '(empty)'}")
        print(f"Output:\n{out if out != '' else '(empty)'}")
        if exp:
            print(f"Explanation:\n{exp}")
    preset = p.get("preset_code")
    if isinstance(preset, dict) and preset:
        print("\n## Preset Code")
        for lang_slug, code in preset.items():
            if code:
                print(f"[{lang_slug}]\n{code}")


def fmt_submission(s: Dict[str, Any]) -> None:
    lang = s.get("language")
    lang_str = lang.get("slug") if isinstance(lang, dict) else str(lang or "-")
    print(
        f"Submission #{s.get('id')} | status={s.get('status')} | "
        f"score={s.get('score')} | time={s.get('time_ms')}ms | "
        f"mem={s.get('memory_kb')}KB | lang={lang_str}"
    )
    if s.get("compile_error") or s.get("error_message"):
        print("Message:", s.get("compile_error") or s.get("error_message"))
    cases = s.get("test_case_results") or []
    if cases:
        print("Test cases:")
        for tc in cases:
            print(
                f"  #{tc.get('order', '-')}: {tc.get('status')} "
                f"score={tc.get('score')} time={tc.get('time_ms')}ms mem={tc.get('memory_kb')}KB"
            )


def fmt_languages(data: Any) -> None:
    items = data.get("results", data) if isinstance(data, dict) else data
    for l in items:
        print(f"{l.get('slug'):12s}  {l.get('name')} (id={l.get('id')})")


# ---- CLI parser ----


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oj_cli.py",
        description="InsightC OJ headless CLI (supports direct HTTP and bsk browser transport)",
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")
    parser.add_argument("--transport", choices=["direct", "bsk"], help="Transport mode (overrides config/env)")
    parser.add_argument("--base-url", help=f"OJ base URL (default: {DEFAULT_BASE_URL})")
    parser.add_argument("--bsk-scope", help=f"bsk caller scope (default: {DEFAULT_BSK_SCOPE})")
    parser.add_argument(
        "--bsk-browser",
        help="bsk target browser instance_id, label, or browser_name (e.g. chrome, edge); overrides config/env OJ_BSK_BROWSER",
    )
    parser.add_argument("--cookie", help="WebVPN/HTTP Cookie header for direct transport")
    parser.add_argument(
        "--session-file",
        type=Path,
        default=Path(os.environ.get("OJ_SESSION_FILE", str(DEFAULT_SESSION_PATH))),
        help=f"Session file path (default: {DEFAULT_SESSION_PATH})",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    # auth
    p_auth = sub.add_parser("auth", help="Manage authentication and transport config")
    auth_sub = p_auth.add_subparsers(dest="auth_cmd", required=True)

    p_login = auth_sub.add_parser("login", help="Login with username & password via POST /api/auth/login/")
    p_login.add_argument("--username", required=True)
    p_login.add_argument("--password")
    p_login.add_argument("--password-stdin", action="store_true", help="Read password from stdin")

    p_set = auth_sub.add_parser("set-tokens", help="Manually save access/refresh JWT tokens")
    p_set.add_argument("--access", required=True)
    p_set.add_argument("--refresh")

    auth_sub.add_parser("refresh", help="Refresh access token using stored refresh token")
    auth_sub.add_parser("sync-bsk", help="Copy access/refresh JWT from live bsk browser tab into session file")
    auth_sub.add_parser("whoami", help="Fetch current user profile (GET /api/users/me/)")
    auth_sub.add_parser("status", help="Show local config and token TTL status")

    p_cfg = auth_sub.add_parser("config", help="Persist default transport/base-url/bsk-scope/bsk-browser/cookie")
    p_cfg.add_argument("--set-transport", choices=["direct", "bsk"])
    p_cfg.add_argument("--set-base-url")
    p_cfg.add_argument("--set-bsk-scope")
    p_cfg.add_argument("--set-bsk-browser", help="Persist default bsk browser (pass empty string '' to clear)")
    p_cfg.add_argument("--set-cookie", help="Persist WebVPN/HTTP Cookie header (pass empty string '' to clear)")

    # languages
    sub.add_parser("languages", help="List supported language slugs")

    # courses
    p_courses = sub.add_parser(
        "courses",
        help="List courses (paginated, ordered by -start_at; default scope=selected)",
    )
    p_courses.add_argument(
        "--scope",
        default="selected",
        choices=["selected", "available", "all"],
        help="Course visibility scope (default: selected)",
    )
    p_courses.add_argument("--page", type=int, default=1, help="Page number (default: 1)")
    p_courses.add_argument("--page-size", type=int, default=50, help="Items per page (default: 50)")

    # problem-sets
    p_ps = sub.add_parser(
        "problem-sets",
        help="List problem sets in a course (single-page paginated; inspect `next` for more pages)",
    )
    p_ps.add_argument("--course", type=int, required=True, help="Course ID")
    p_ps.add_argument("--category", help="Filter by category (e.g. assignment, experiment, exam)")
    p_ps.add_argument("--page", type=int, default=1, help="Page number (default: 1)")

    # problem-set (single detail: dual deadlines + conversion scheme)
    p_ps_one = sub.add_parser(
        "problem-set",
        help="Show a problem set's dual deadlines (stats_deadline/end_at), score conversion scheme, and submit policy",
    )
    p_ps_one.add_argument("--course", type=int, required=True, help="Course ID")
    p_ps_one.add_argument("--problem-set", type=int, required=True, help="Problem set ID")

    # deadlines (course-wide dual deadlines & optional conversion schemes)
    p_dl = sub.add_parser(
        "deadlines",
        help="Auto-paginate all visible problem sets in a course and list dual deadlines (+08:00, backend order)",
    )
    p_dl.add_argument("--course", type=int, required=True, help="Course ID")
    p_dl.add_argument("--category", help="Filter by category (e.g. assignment, experiment, exam)")
    p_dl.add_argument(
        "--with-scheme",
        action="store_true",
        help="Also fetch per-set detail to include score_convert_scheme and score_pass_raw (otherwise null)",
    )

    # rank (current user's course & class rank summary only, without full leaderboard)
    p_rank = sub.add_parser(
        "rank",
        help="Show current user's overall & class rank summary from course members leaderboard (omits full list)",
    )
    p_rank.add_argument("--course", type=int, required=True, help="Course ID")

    # score (course score overview)
    p_score = sub.add_parser(
        "score",
        help="Show course score overview (note: backend returns stats_deadline in UTC +00:00)",
    )
    p_score.add_argument("--course", type=int, required=True, help="Course ID")
    p_score.add_argument("--mine", action="store_true", help="Filter to only the current logged-in user")
    p_score.add_argument("--page", type=int, default=1, help="Page number (default: 1)")
    p_score.add_argument("--page-size", type=int, default=50, help="Items per page (default: 50)")

    # problems
    p_probs = sub.add_parser("problems", help="List problems in a course problem set")
    p_probs.add_argument("--course", type=int, required=True, help="Course ID")
    p_probs.add_argument("--problem-set", type=int, required=True, help="Problem set ID")

    # problem
    p_prob = sub.add_parser("problem", help="Fetch full problem statement, samples, and submit_token")
    p_prob.add_argument("--problem", type=int, required=True, help="Real problem_id (NOT relation id)")
    p_prob.add_argument("--course", type=int, help="Course ID (required for course problem sets)")
    p_prob.add_argument("--problem-set", type=int, help="Problem set ID (required for course problem sets)")

    # submit
    p_sub = sub.add_parser("submit", help="Submit code and optionally poll until judged")
    p_sub.add_argument("--problem", type=int, required=True, help="Real problem_id")
    p_sub.add_argument("--course", type=int, help="Course ID (for auto-fetching/caching submit_token)")
    p_sub.add_argument("--problem-set", type=int, help="Problem set ID (required for course homework)")
    p_sub.add_argument("--lang", required=True, help="Language slug (e.g. c++17, python3, c)")
    src_group = p_sub.add_mutually_exclusive_group(required=True)
    src_group.add_argument("--file", type=Path, help="Path to source code file")
    src_group.add_argument("--code", help="Inline source code string")
    src_group.add_argument("--stdin", action="store_true", help="Read source code from stdin")
    p_sub.add_argument("--submit-token", help="Explicit submit_token override")
    p_sub.add_argument("--typing-ms", type=int, help="Optional typing_ms telemetry field")
    p_sub.add_argument("--keystrokes", type=int, help="Optional keystrokes telemetry field")
    p_sub.add_argument("--no-wait", action="store_true", help="Return immediately after enqueueing submission")
    p_sub.add_argument("--poll-interval", type=float, default=1.5, help="Polling interval in seconds (default: 1.5)")
    p_sub.add_argument("--timeout", type=float, default=120.0, help="Max wait seconds when polling (default: 120)")

    # submission
    p_one = sub.add_parser("submission", help="Fetch or poll a single submission by ID")
    p_one.add_argument("submission_id", type=int)
    p_one.add_argument("--wait", action="store_true", help="Poll until status leaves PENDING/JUDGING")
    p_one.add_argument("--poll-interval", type=float, default=1.5)
    p_one.add_argument("--timeout", type=float, default=120.0)

    # submissions
    p_list = sub.add_parser("submissions", help="List recent submissions")
    p_list.add_argument("--course", type=int, required=True, help="Course ID")
    p_list.add_argument("--problem-set", type=int, help="Optional problem set ID")
    p_list.add_argument("--problem", type=int, help="Optional problem ID filter")
    p_list.add_argument("--page", type=int, default=1, help="Page number (default: 1)")
    p_list.add_argument("--page-size", type=int, default=20, help="Items per page (default: 20)")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(args.json)

    try:
        store = SessionStore(args.session_file)
        client = OJClient(
            store=store,
            transport=args.transport,
            base_url=args.base_url,
            bsk_scope=args.bsk_scope,
            bsk_browser=args.bsk_browser,
            cookie=args.cookie,
        )

        if args.command == "auth":
            if args.auth_cmd == "login":
                if args.password_stdin:
                    password = sys.stdin.read().rstrip("\r\n")
                elif args.password is not None:
                    password = args.password
                else:
                    password = getpass.getpass("Password: ")
                res = client.login(args.username, password)
                safe = {
                    "user": res.get("user") or decode_jwt_payload(res.get("access")),
                    "access_ttl_seconds": jwt_remaining_seconds(res.get("access")),
                    "refresh_ttl_seconds": jwt_remaining_seconds(res.get("refresh")),
                }
                print_output(safe, as_json)
            elif args.auth_cmd == "set-tokens":
                store.data["access_token"] = args.access
                if args.refresh:
                    store.data["refresh_token"] = args.refresh
                if args.base_url:
                    store.data["base_url"] = args.base_url.rstrip("/")
                if args.cookie:
                    store.data["cookie"] = args.cookie
                store.save()
                print_output(
                    {
                        "saved": True,
                        "access_ttl_seconds": jwt_remaining_seconds(args.access),
                        "refresh_ttl_seconds": jwt_remaining_seconds(args.refresh),
                    },
                    as_json,
                )
            elif args.auth_cmd == "refresh":
                new_access = client.refresh_direct()
                print_output({"refreshed": True, "access_ttl_seconds": jwt_remaining_seconds(new_access)}, as_json)
            elif args.auth_cmd == "sync-bsk":
                client.transport = "bsk"
                info = client.sync_tokens_from_bsk()
                print_output(info, as_json)
            elif args.auth_cmd == "whoami":
                me = client.request("GET", "/users/me/")
                print_output(me, as_json)
            elif args.auth_cmd == "config":
                if args.set_transport:
                    store.data["transport"] = args.set_transport
                if args.set_base_url:
                    store.data["base_url"] = args.set_base_url.rstrip("/")
                if args.set_bsk_scope:
                    store.data["bsk_scope"] = args.set_bsk_scope
                if args.set_bsk_browser is not None:
                    store.data["bsk_browser"] = args.set_bsk_browser or None
                if args.set_cookie is not None:
                    store.data["cookie"] = args.set_cookie or None
                store.save()
                print_output(
                    {
                        "transport": store.data.get("transport"),
                        "base_url": store.data.get("base_url"),
                        "bsk_scope": store.data.get("bsk_scope"),
                        "bsk_browser": store.data.get("bsk_browser"),
                        "has_cookie": bool(store.data.get("cookie")),
                    },
                    as_json,
                )
            elif args.auth_cmd == "status":
                status_info = {
                    "session_file": str(store.path),
                    "transport": client.transport,
                    "base_url": client.base_url,
                    "bsk_scope": client.bsk_scope,
                    "bsk_browser": client.bsk_browser,
                    "has_cookie": bool(client.cookie),
                    "has_access_token": bool(store.data.get("access_token")),
                    "access_ttl_seconds": jwt_remaining_seconds(store.data.get("access_token")),
                    "has_refresh_token": bool(store.data.get("refresh_token")),
                    "refresh_ttl_seconds": jwt_remaining_seconds(store.data.get("refresh_token")),
                    "cached_submit_tokens": len(store.data.get("submit_tokens", {})),
                }
                print_output(status_info, as_json)

        elif args.command == "languages":
            data = client.request("GET", "/languages/")
            print_output(data, as_json, fmt_languages)

        elif args.command == "courses":
            data = client.request(
                "GET",
                "/courses/",
                params={
                    "scope": args.scope,
                    "ordering": "-start_at",
                    "page": args.page,
                    "page_size": args.page_size,
                },
            )
            print_output(data, as_json, fmt_courses)

        elif args.command == "problem-sets":
            data = client.request(
                "GET",
                f"/courses/{args.course}/problem-sets/",
                params={"category": args.category, "page": args.page},
            )
            print_output(data, as_json, fmt_problem_sets)

        elif args.command == "problem-set":
            data = client.get_problem_set(args.course, args.problem_set)
            print_output(data, as_json, fmt_problem_set_detail)

        elif args.command == "deadlines":
            items = client.list_all_problem_sets(args.course, category=args.category)
            summary: List[Dict[str, Any]] = []
            for ps in items:
                ps_id = ps.get("id")
                detail = (
                    client.get_problem_set(args.course, int(ps_id))
                    if (args.with_scheme and ps_id is not None)
                    else ps
                )
                summary.append(
                    {
                        "id": detail.get("id", ps_id),
                        "title": detail.get("title", ps.get("title")),
                        "category": detail.get("category", ps.get("category")),
                        "status": detail.get("status", ps.get("status")),
                        "problem_count": detail.get("problem_count", ps.get("problem_count")),
                        "user_ac_count": detail.get("user_ac_count", ps.get("user_ac_count")),
                        "start_at": detail.get("start_at", ps.get("start_at")),
                        "stats_deadline": detail.get("stats_deadline", ps.get("stats_deadline")),
                        "end_at": detail.get("end_at", ps.get("end_at")),
                        "time_info": detail.get("time_info", ps.get("time_info")),
                        "score_convert_scheme": detail.get("score_convert_scheme", ps.get("score_convert_scheme")),
                        "score_pass_raw": detail.get("score_pass_raw", ps.get("score_pass_raw")),
                        "submit_interval": detail.get("submit_interval", ps.get("submit_interval")),
                    }
                )
            print_output(summary, as_json, fmt_deadlines)

        elif args.command == "rank":
            data = client.get_course_rank(args.course)
            print_output(data, as_json, fmt_rank)

        elif args.command == "score":
            data = client.get_course_score(
                course_id=args.course,
                page=args.page,
                page_size=args.page_size,
                mine=args.mine,
            )
            print_output(data, as_json, fmt_score)

        elif args.command == "problems":
            data = client.request("GET", f"/courses/{args.course}/problem-sets/{args.problem_set}/problems/")
            print_output(data, as_json, fmt_problems)

        elif args.command == "problem":
            data = client.get_problem(
                problem_id=args.problem,
                course_id=args.course,
                problem_set_id=args.problem_set,
            )
            print_output(data, as_json, fmt_problem_detail)

        elif args.command == "submit":
            if args.file is not None:
                code = args.file.read_text(encoding="utf-8")
            elif args.stdin:
                code = sys.stdin.read()
            else:
                code = args.code
            if not code or not code.strip():
                raise OJError("Source code is empty.", code="invalid_input")

            created = client.submit_code(
                problem_id=args.problem,
                language_slug=args.lang,
                code=code,
                course_id=args.course,
                problem_set_id=args.problem_set,
                submit_token=args.submit_token,
                typing_ms=args.typing_ms,
                keystrokes=args.keystrokes,
            )
            sub_id = created.get("id")
            if args.no_wait or not sub_id:
                print_output(created, as_json, fmt_submission)
            else:
                final = client.wait_submission(
                    submission_id=int(sub_id),
                    poll_interval=args.poll_interval,
                    timeout=args.timeout,
                )
                print_output(final, as_json, fmt_submission)

        elif args.command == "submission":
            if args.wait:
                data = client.wait_submission(
                    submission_id=args.submission_id,
                    poll_interval=args.poll_interval,
                    timeout=args.timeout,
                )
            else:
                data = client.get_submission(args.submission_id)
            print_output(data, as_json, fmt_submission)

        elif args.command == "submissions":
            if args.problem_set is not None:
                path = f"/courses/{args.course}/problem-sets/{args.problem_set}/submissions/"
            else:
                path = f"/courses/{args.course}/submissions/"
            data = client.request(
                "GET",
                path,
                params={"problem": args.problem, "page": args.page, "page_size": args.page_size},
            )
            print_output(data, as_json)

        return 0
    except OJError as exc:
        if as_json:
            print(json.dumps(exc.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(f"Error [{exc.code}]: {exc.message}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())

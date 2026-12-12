#!/usr/bin/env python3

import html.parser
import http.cookiejar
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

ORIGIN = "https://login.thenextup.com"
HOST = "login.thenextup.com"
BODY_MAX = 1_500_000
INTERVAL = 60
RETRY = 15

PLUGIN = os.path.dirname(os.path.abspath(__file__))
POSITION_JS = os.path.join(PLUGIN, "extension", "position.js")
READER = os.path.join(PLUGIN, "reader.json")

NODE_ORDER = r"""
const fs = require("fs")
const { peopleFromPayload } = require(process.env.POSITION_JS)
const input = JSON.parse(fs.readFileSync(0, "utf8"))
const rows = peopleFromPayload(input.payload, input.reps, input.shift)
process.stdout.write(rows ? JSON.stringify(rows) : "null")
"""

stop = False
MOBILE_DEVICE_KEYS = {}


class ReaderError(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class OffHost(Exception):
    pass


class PageParser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.inputs = {}
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        data = {key.lower(): value for key, value in attrs}
        if tag.lower() == "input":
            key = data.get("id") or data.get("name")
            if key:
                self.inputs[key] = data.get("value") or ""
        elif tag.lower() == "a":
            href = data.get("href") or ""
            if href:
                self.hrefs.append(href)


class SameHost(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlparse(newurl).hostname != HOST:
            raise OffHost()
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def state_dir():
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    path = os.path.join(base, "omarchy", "giaodn.up")
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def state_file():
    override = os.environ.get("NEXTUP_UP_STATE")
    if override:
        return override
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "omarchy", "giaodn.up.json")


def session_file():
    return os.path.join(state_dir(), "session.txt")


def code_file():
    return os.path.join(state_dir(), "code")


def join_file():
    return os.path.join(state_dir(), "join")


def leave_file():
    return os.path.join(state_dir(), "leave")


def board_file():
    return os.path.join(state_dir(), "board-path")


def phase_file():
    return os.path.join(state_dir(), "phase")


def cooldown_file():
    return os.path.join(state_dir(), "cooldown")


def read_note(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except FileNotFoundError:
        return ""


def write_note(path, value):
    if not value:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(value)


def cooled():
    stamp = read_note(cooldown_file())
    try:
        return time.time() >= float(stamp)
    except ValueError:
        return True


def cool_for(seconds):
    write_note(cooldown_file(), str(time.time() + seconds))


def as_refs(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return value
    return []


def references():
    with open(READER, encoding="utf-8") as handle:
        data = json.load(handle)
    username = as_refs(data.get("username"))
    password = as_refs(data.get("password"))
    if not username or not password:
        raise ReaderError("item")
    return username, password, as_refs(data.get("code"))


def op_reason(stderr):
    text = (stderr or "").lower()
    if any(word in text for word in (
        "integrate with 1password",
        "not configured",
        "connecting to desktop",
        "authorization",
        "locked",
        "biometric",
        "not signed in",
    )):
        return "locked"
    if any(word in text for word in (
        "isn't an item",
        "not found",
        "could not find",
        "no item",
        "multiple items",
    )):
        return "item"
    return "signin"


def op_read(ref):
    try:
        proc = subprocess.run(
            ["op", "read", ref],
            check=False,
            capture_output=True,
            text=True,
            timeout=90,
            env={**os.environ, "OP_BIOMETRIC_UNLOCK_ENABLED": "true"},
        )
    except subprocess.TimeoutExpired as exc:
        raise ReaderError("locked") from exc
    if proc.returncode != 0:
        raise ReaderError(op_reason(proc.stderr))
    value = proc.stdout
    if value.endswith("\n"):
        value = value[:-1]
    if not value:
        raise ReaderError("item")
    return value


def read_login():
    user_refs, pass_refs, _code_refs = references()
    username = first_secret(user_refs)
    password = first_secret(pass_refs)
    return username, password


def read_saved_code():
    _user_refs, _pass_refs, code_refs = references()
    for ref in code_refs:
        try:
            return op_read(ref)
        except ReaderError as exc:
            if exc.reason == "locked":
                raise
    return ""


def first_secret(refs):
    last = "item"
    for ref in refs:
        try:
            return op_read(ref)
        except ReaderError as exc:
            if exc.reason == "locked":
                raise
            last = exc.reason
    raise ReaderError(last)


def parse_page(text):
    parser = PageParser()
    parser.feed(text)
    parser.close()
    return parser


def classify_verify(body):
    text = (body or "").strip()
    if text.startswith('"') and text.endswith('"'):
        try:
            text = json.loads(text)
        except json.JSONDecodeError:
            text = text.strip('"')
    if not isinstance(text, str):
        text = str(text)
    folded = text.strip()
    if folded == "Account doesn't exist!":
        return "signin"
    if folded.lower() == "false":
        return "code"
    return "password"


def peek_code():
    try:
        with open(code_file(), encoding="utf-8") as handle:
            code = handle.read().strip()
    except FileNotFoundError:
        return ""
    if len(code) < 4 or len(code) > 12 or not code.isalnum():
        return ""
    return code


def take_code():
    code = peek_code()
    try:
        os.remove(code_file())
    except FileNotFoundError:
        pass
    return code


def peek_join():
    try:
        with open(join_file(), encoding="utf-8") as handle:
            raw = handle.read(256).strip()
    except FileNotFoundError:
        return ""
    if not raw:
        return ""
    token = raw
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return ""
        if not isinstance(parsed, dict):
            return ""
        value = parsed.get("id")
        token = "" if value is None else str(value).strip()
    if not token or len(token) > 32 or not all(ch.isalnum() or ch in "-_" for ch in token):
        return ""
    return token


def take_join():
    token = peek_join()
    try:
        os.remove(join_file())
    except FileNotFoundError:
        pass
    return token


def peek_leave():
    try:
        with open(leave_file(), encoding="utf-8") as handle:
            raw = handle.read(256).strip()
    except FileNotFoundError:
        return ""
    if not raw:
        return ""
    token = raw
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return ""
        if not isinstance(parsed, dict):
            return ""
        value = parsed.get("id")
        token = "" if value is None else str(value).strip()
    if not token or len(token) > 32 or not all(ch.isalnum() or ch in "-_" for ch in token):
        return ""
    return token


def take_leave():
    token = peek_leave()
    try:
        os.remove(leave_file())
    except FileNotFoundError:
        pass
    return token


def sanitize_message(value, limit=120):
    if not isinstance(value, str):
        value = "" if value is None else str(value)
    if "<" in value or ">" in value:
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f\u2028\u2029]+", " ", value)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:limit]


def as_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    return str(value or "").strip().lower() in ("true", "1")


def parse_json_payload(body):
    text = (body or "").strip()
    if not text:
        return None
    data = json.loads(text)
    if isinstance(data, str):
        inner = data.strip()
        if not inner:
            return None
        try:
            data = json.loads(inner)
        except json.JSONDecodeError:
            return inner
    return data


def public_rows(rows):
    clean = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        name = row.get("name")
        if not isinstance(name, str) or not name or "<" in name or ">" in name:
            continue
        clock = row.get("time") if isinstance(row.get("time"), str) else ""
        clean.append({"name": name[:80], "time": clock[:24], "point": row.get("point") is True})
        if len(clean) >= 40:
            break
    return clean


def action_result(result):
    if not isinstance(result, dict):
        return None
    action_id = str(result.get("id") or "").strip()[:32]
    status = str(result.get("status") or "").strip()[:32]
    if not action_id:
        return None
    return {
        "id": action_id,
        "ok": result.get("ok") is True,
        "status": status,
        "message": sanitize_message(result.get("message") or ""),
    }


def save_state(open_board, rows, reason, can_join=False, can_leave=False, joined=False, activity=False, join_result=None, leave_result=None):
    payload = {
        "updated": int(time.time() * 1000),
        "open": open_board is True,
        "reason": reason if reason in ("ok", "locked", "code", "signin", "item", "offline") else "offline",
        "rows": public_rows(rows) if open_board else [],
        "canJoin": (can_join is True) if open_board else False,
        "canLeave": (can_leave is True) if open_board else False,
        "joined": (joined is True) if open_board else False,
        "activity": (activity is True) if open_board else False,
    }
    recorded = action_result(join_result)
    if recorded:
        payload["join"] = recorded
    recorded = action_result(leave_result)
    if recorded:
        payload["leave"] = recorded
    path = state_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
        handle.write("\n")
    os.replace(temporary, path)


def build_opener(jar):
    return urllib.request.build_opener(
        SameHost(),
        urllib.request.HTTPCookieProcessor(jar),
    )


def load_jar():
    jar = http.cookiejar.MozillaCookieJar(session_file())
    if os.path.exists(jar.filename):
        try:
            jar.load(ignore_discard=True, ignore_expires=True)
        except (OSError, http.cookiejar.LoadError):
            pass
    return jar


def store_jar(jar):
    path = session_file()
    jar.save(path, ignore_discard=True, ignore_expires=True)
    os.chmod(path, 0o600)


def request(opener, url, data=None, headers=None, method=None):
    parsed = urllib.parse.urlparse(url)
    if parsed.hostname != HOST or parsed.scheme != "https":
        raise OffHost()
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with opener.open(req, timeout=20) as response:
            if urllib.parse.urlparse(response.geturl()).hostname != HOST:
                raise OffHost()
            body = response.read(BODY_MAX + 1)
            if len(body) > BODY_MAX:
                raise ReaderError("offline")
            return response.geturl(), response.status, body.decode("utf-8", "replace")
    except OffHost:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ReaderError("signin") from exc
        try:
            raw = exc.read(BODY_MAX + 1)
        except Exception:
            raw = b""
        if len(raw) > BODY_MAX:
            raise ReaderError("offline") from exc
        return url, exc.code, raw.decode("utf-8", "replace")
    except urllib.error.URLError as exc:
        raise ReaderError("offline") from exc
    except TimeoutError as exc:
        raise ReaderError("offline") from exc


def form_token(page):
    token = parse_page(page).inputs.get("__RequestVerificationToken", "")
    if not token:
        raise ReaderError("offline")
    return token


def submit_login(opener, username, secret, reset):
    url, _status, page = request(opener, ORIGIN + "/Account/Login?ReturnUrl=%2F")
    token = form_token(page)
    fields = {
        "__RequestVerificationToken": token,
        "UserName": username,
        "Password": secret,
        "PasswordReset": "true" if reset else "false",
    }
    body = urllib.parse.urlencode(fields).encode("utf-8")
    _final, _status, landed = request(
        opener,
        ORIGIN + "/Account/Login?ReturnUrl=%2F",
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    return landed


def sign_in(opener):
    username, password = read_login()
    try:
        _url, _status, verify_page = request(opener, ORIGIN + "/Account/Login?ReturnUrl=%2F")
        _token = form_token(verify_page)
        raw = json.dumps({"userName": username}).encode("utf-8")
        _url, _status, verdict = request(
            opener,
            ORIGIN + "/Account/VerifyUserName",
            data=raw,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/plain, */*",
                "X-Requested-With": "XMLHttpRequest",
            },
            method="POST",
        )
        kind = classify_verify(verdict)
        if kind == "signin":
            raise ReaderError("signin")
        if kind == "code":
            code = take_code() or read_saved_code()
            if not code:
                raise ReaderError("code")
            landed = submit_login(opener, username, code, True)
        else:
            landed = submit_login(opener, username, password, False)
    finally:
        password = ""
        username = ""
    if still_login(landed):
        raise ReaderError("signin")
    return landed


def still_login(page):
    parsed = parse_page(page)
    return "UserName" in parsed.inputs and not parsed.inputs.get("UplistConfigId")


def board_params(page):
    context = board_context(page)
    return dict(context["query"]) if context else None


def board_context(page, fallback_fields=None, device_key=""):
    fields = parse_page(page).inputs
    merged = dict(fallback_fields or {})
    for key, value in fields.items():
        if value or key not in merged:
            merged[key] = value
    config = (merged.get("UplistConfigId") or "").strip()
    if not config:
        return None
    time_offset = merged.get("TimeOffset") or merged.get("txbTimeOffset") or ""
    reps = merged.get("RepsOnPoint") or "1"
    shift = merged.get("ShiftTypeId") or "0"
    view_raw = merged.get("ViewId") or "0"
    view_id = str(int(view_raw) if view_raw.lstrip("-").isdigit() else 0)
    device_type = (merged.get("txbDeviceType") or "2").strip() or "2"
    person_id = (merged.get("txbAuthUserId") or merged.get("txbPersonId") or "").strip()
    add_device_key = (merged.get("txbAddDeviceKey") or "").strip()
    effective_device_key = add_device_key or (merged.get("DeviceKey") or device_key or "").strip()
    rule_device_type = "2" if add_device_key else ""
    user_add_self = merged.get("txbIsUserAddSelf") == "True"
    user_remove_self = merged.get("txbIsUserRemoveSelf") == "True"
    add_keys = ("IsAddActive", "txbIsUserAddAll", "IsAddSelfActive", "txbIsUserAddSelf")
    remove_keys = ("IsRemoveActive", "txbIsUserRemoveAll", "IsRemoveSelfActive", "txbIsUserRemoveSelf")
    if not person_id:
        can_join = False
        can_leave = False
    else:
        if any(key in merged for key in add_keys):
            can_join = (
                (merged.get("IsAddActive") == "True" and merged.get("txbIsUserAddAll") == "True")
                or (merged.get("IsAddSelfActive") == "True" and user_add_self)
            )
        else:
            can_join = True
        if any(key in merged for key in remove_keys):
            can_leave = (
                (merged.get("IsRemoveActive") == "True" and merged.get("txbIsUserRemoveAll") == "True")
                or (merged.get("IsRemoveSelfActive") == "True" and user_remove_self)
            )
        else:
            can_leave = True
    return {
        "query": {
            "upListConfigId": config,
            "timeOffset": time_offset,
            "isShowNonOpp": "true" if merged.get("IsShowNonOpp") == "True" else "false",
            "deviceTypeId": device_type,
            "selViewType": "1",
            "strDate": "",
            "viewId": view_id,
            "cache": "false",
            "reps": reps,
            "shift": shift,
        },
        "upListConfigId": config,
        "timeOffset": time_offset,
        "deviceTypeId": device_type,
        "personId": person_id,
        "authName": (merged.get("txbAuthUserName") or "").strip(),
        "locationId": (merged.get("LocationId") or "").strip(),
        "serviceTypeCategoryId": (merged.get("ServiceTypeCategoryId") or "").strip(),
        "advFinTypeId": (merged.get("AdvFinTypeId") or "0").strip() or "0",
        "locGroupId": (merged.get("txbLocGroupId") or "0").strip() or "0",
        "isBeta": (merged.get("IsBeta") or "False").strip() or "False",
        "isFinancePause": "true" if merged.get("IsFinancePause") == "True" else "false",
        "isJumpList": "true" if merged.get("IsJumpList") == "True" else "false",
        "isGuestWaitQueue": "true" if merged.get("IsGuestWaitQueue") == "True" else "false",
        "isPaga": "true" if merged.get("IsPaga") == "True" else "false",
        "isFinanceLink": "true" if merged.get("IsFinanceLink") == "True" else "false",
        "graceTop": (merged.get("ReturnGracePeriodTop") or "0").strip() or "0",
        "graceBottom": (merged.get("ReturnGracePeriodBottom") or "0").strip() or "0",
        "deviceKey": effective_device_key,
        "parentDeviceKey": (merged.get("ParentDeviceKey") or "").strip(),
        "ruleDeviceTypeId": rule_device_type,
        "userAddSelf": user_add_self,
        "userRemoveSelf": user_remove_self,
        "canJoin": can_join,
        "canLeave": can_leave,
    }


def same_origin_path(href):
    if not href or href.startswith(("#", "javascript:", "mailto:")):
        return ""
    parsed = urllib.parse.urlparse(href)
    if parsed.scheme and parsed.scheme not in ("https", ""):
        return ""
    if parsed.hostname and parsed.hostname != HOST:
        return ""
    if not parsed.path.startswith("/"):
        return ""
    return parsed.path


def candidate_paths(page, remembered):
    found = []
    if remembered:
        found.append(remembered)
    for href in parse_page(page).hrefs:
        path = same_origin_path(href)
        if path and path not in found:
            found.append(path)
    for path in ("/", "/Dv", "/Dv/Index", "/Home", "/Home/Index"):
        if path not in found:
            found.append(path)
    return found[:12]


def remember_board(path):
    with open(board_file(), "w", encoding="utf-8") as handle:
        handle.write(path)


def remembered_board():
    try:
        with open(board_file(), encoding="utf-8") as handle:
            path = handle.read().strip()
    except FileNotFoundError:
        return ""
    if path.startswith("/") and "://" not in path and ".." not in path:
        return path
    return ""


def choose_device(devices):
    if not isinstance(devices, list) or not devices:
        return None
    desktops = []
    for device in devices:
        if not isinstance(device, dict) or not device.get("DeviceKey"):
            continue
        try:
            kind = int(device.get("DeviceTypeId") or 0)
        except (TypeError, ValueError):
            kind = 0
        if kind == 2:
            desktops.append(device)
    pool = desktops or [device for device in devices if isinstance(device, dict) and device.get("DeviceKey")]
    for device in pool:
        if str(device.get("UpListName") or "").lower() == "new":
            return device
    return pool[0] if pool else None


def fetch_mobile_device_key(opener, mob_parent, up_list_config_id):
    query = urllib.parse.urlencode({"parentKey": mob_parent})
    _final, status, body = request(
        opener,
        ORIGIN + "/Dv/GetDeviceList?" + query,
        headers={
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
        },
    )
    if still_login(body):
        raise ReaderError("signin")
    if status != 200:
        return ""
    try:
        devices = parse_json_payload(body)
    except (ValueError, json.JSONDecodeError):
        return ""
    if not isinstance(devices, list):
        return ""
    for item in devices:
        if not isinstance(item, dict):
            continue
        if str(item.get("UpListConfigId") or "").strip() == str(up_list_config_id):
            key = str(item.get("DeviceKey") or "").strip()
            if key:
                return key
    return ""


def find_mobile_board_context(opener, controller, desktop_context, fallback_fields=None):
    needs_self_add = not desktop_context.get("canJoin") and desktop_context.get("userAddSelf")
    needs_self_remove = not desktop_context.get("canLeave") and desktop_context.get("userRemoveSelf")
    if not desktop_context or not (needs_self_add or needs_self_remove):
        return None
    parent_key = str(desktop_context.get("parentDeviceKey") or "").strip()
    if not parent_key.upper().startswith("DESK") or len(parent_key) <= 4:
        return None
    up_list_config_id = str(desktop_context.get("upListConfigId") or "").strip()
    person_id = str(desktop_context.get("personId") or "").strip()
    if not up_list_config_id or not person_id:
        return None
    mob_parent = "MOB" + parent_key[4:]
    cache_key = (mob_parent, up_list_config_id)
    mob_fallback = dict(fallback_fields or {})
    for field_key, ctx_key in (
        ("txbAuthUserId", "personId"),
        ("txbAuthUserName", "authName"),
        ("LocationId", "locationId"),
        ("ServiceTypeCategoryId", "serviceTypeCategoryId"),
        ("TimeOffset", "timeOffset"),
    ):
        if not mob_fallback.get(field_key) and desktop_context.get(ctx_key):
            mob_fallback[field_key] = desktop_context[ctx_key]

    for _attempt in range(2):
        cached = MOBILE_DEVICE_KEYS.get(cache_key)
        mob_key = cached or fetch_mobile_device_key(opener, mob_parent, up_list_config_id)
        if not mob_key:
            return None
        MOBILE_DEVICE_KEYS[cache_key] = mob_key
        query = urllib.parse.urlencode({
            "deviceType": "3",
            "deviceKey": mob_key,
            "lst": up_list_config_id,
            "p": person_id,
        })
        _final, _status, mob_board = request(opener, ORIGIN + "/" + controller + "?" + query)
        if still_login(mob_board):
            raise ReaderError("signin")
        mob_ctx = board_context(mob_board, fallback_fields=mob_fallback, device_key=mob_key)
        if mob_ctx:
            improved = (
                (needs_self_add and mob_ctx.get("canJoin"))
                or (needs_self_remove and mob_ctx.get("canLeave"))
            )
            return mob_ctx if improved else None
        MOBILE_DEVICE_KEYS.pop(cache_key, None)
        if not cached:
            return None
    return None


def find_board_context(opener, landed=""):
    page = landed
    if not page or ("txbAccordion" not in parse_page(page).inputs and not board_context(page or "")):
        _final, _status, page = request(opener, ORIGIN + "/")
    if still_login(page):
        raise ReaderError("signin")
    context = board_context(page)
    if context:
        if not context["canJoin"] or not context["canLeave"]:
            try:
                mobile_ctx = find_mobile_board_context(opener, "Dv", context)
            except ReaderError as exc:
                if exc.reason == "signin":
                    raise
                mobile_ctx = None
            except OffHost:
                mobile_ctx = None
            if mobile_ctx:
                return mobile_ctx
        return context
    fields = parse_page(page).inputs
    raw = fields.get("txbAccordion") or ""
    if not raw:
        return None
    try:
        devices = json.loads(raw)
    except json.JSONDecodeError:
        return None
    device = choose_device(devices)
    if not device:
        return None
    controller = "Dv3" if "dv3" in (fields.get("hdnBeta") or "").lower() else "Dv"
    device_key = str(device.get("DeviceKey") or "")
    query = urllib.parse.urlencode({
        "deviceType": device.get("DeviceTypeId") or 2,
        "deviceKey": device_key,
    })
    _final, _status, board = request(opener, ORIGIN + "/" + controller + "?" + query)
    if still_login(board):
        raise ReaderError("signin")
    fallback = {
        key: fields[key]
        for key in ("txbAuthUserId", "txbPersonId", "txbAuthUserName")
        if fields.get(key)
    }
    desktop_ctx = board_context(board, fallback_fields=fallback, device_key=device_key)
    if desktop_ctx and (not desktop_ctx["canJoin"] or not desktop_ctx["canLeave"]):
        try:
            mobile_ctx = find_mobile_board_context(opener, controller, desktop_ctx, fallback_fields=fallback)
        except ReaderError as exc:
            if exc.reason == "signin":
                raise
            mobile_ctx = None
        except OffHost:
            mobile_ctx = None
        if mobile_ctx:
            return mobile_ctx
    return desktop_ctx


def find_board(opener, landed=""):
    context = find_board_context(opener, landed)
    return dict(context["query"]) if context else None


OFF_SHIFT_STATUS = 15
OFF_SHIFT_NAME = "Off Shift"
LEGACY_CONVERSION_ID = {21: 11, 22: 12, 24: 13, 25: 14, 26: 15}


def self_position(payload, auth_user_id="", shift_type_id="0"):
    meta = position_meta(payload, auth_user_id, shift_type_id)
    if not meta or not meta["joined"]:
        return None
    try:
        data = parse_json_payload(payload)
    except (ValueError, json.JSONDecodeError):
        return None
    board = data[0] if isinstance(data, list) and data else data
    if not isinstance(board, dict):
        return None
    wanted = str(auth_user_id or "").strip()
    visible = []
    try:
        shift = int(shift_type_id or 0)
    except (TypeError, ValueError):
        shift = 0
    for row in board.get("PositionList") or []:
        if not isinstance(row, dict):
            continue
        try:
            status = int(row.get("StatusId") or 0)
        except (TypeError, ValueError):
            status = 0
        try:
            leap = int(row.get("LeapFrogTypeId") or 0)
        except (TypeError, ValueError):
            leap = 0
        marked = as_bool(row.get("IsBookMark"))
        down_band = 10 < status < 21
        special = (status in (43, 44) or marked) and leap > 0
        if (down_band or special) and not (status in (43, 44) or marked or shift == 1):
            continue
        visible.append(row)
    for index, row in enumerate(visible):
        if str(row.get("PersonId") or "").strip() != wanted:
            continue
        try:
            status = int(row.get("StatusId") or 0)
        except (TypeError, ValueError):
            status = 0
        neighbors = [item for item in visible if item is not row]
        return {
            "position": index,
            "statusId": status,
            "activity": as_bool(row.get("IsBookMark")) or status in (43, 44),
            "rowVer": str(row.get("PosRowVerString") or "").strip(),
            "topRepId": str(neighbors[0].get("PersonId") or "0") if neighbors else "0",
            "nextRepId": str((neighbors[1] if len(neighbors) > 1 else neighbors[0]).get("PersonId") or "0") if neighbors else "0",
            "upListRepCount": max(0, len(visible) - 1),
        }
    return None


def position_meta(payload, auth_user_id="", shift_type_id="0"):
    try:
        data = parse_json_payload(payload)
    except (ValueError, json.JSONDecodeError):
        return None
    board = data[0] if isinstance(data, list) and data else data
    if not isinstance(board, dict) or not isinstance(board.get("PositionList"), list):
        return None
    try:
        shift = int(shift_type_id or 0)
    except (TypeError, ValueError):
        shift = 0
    wanted = str(auth_user_id or "").strip()
    joined = False
    leap_frog = False
    active_count = 0
    for row in board["PositionList"]:
        if not isinstance(row, dict):
            continue
        try:
            leap = int(row.get("LeapFrogTypeId") or 0)
        except (TypeError, ValueError):
            leap = 0
        if leap in (1, 2):
            leap_frog = True
        try:
            status = int(row.get("StatusId") or 0)
        except (TypeError, ValueError):
            status = 0
        marked = as_bool(row.get("IsBookMark"))
        down_band = 10 < status < 21
        special = (status in (43, 44) or marked) and leap > 0
        if (down_band or special) and not (status in (43, 44) or marked or shift == 1):
            continue
        active_count += 1
        if wanted and str(row.get("PersonId") or "").strip() == wanted:
            joined = True
    return {
        "joined": joined,
        "isLeapFrogPresent": leap_frog,
        "upListRepCount": active_count,
    }


def order_rows(payload, reps, shift):
    proc = subprocess.run(
        ["node", "-e", NODE_ORDER],
        input=json.dumps({"payload": payload, "reps": reps, "shift": shift}),
        text=True,
        capture_output=True,
        timeout=10,
        env={**os.environ, "POSITION_JS": POSITION_JS},
        check=False,
    )
    if proc.returncode != 0:
        raise ReaderError("offline")
    text = proc.stdout.strip()
    if text == "null" or not text:
        return None
    rows = json.loads(text)
    if not isinstance(rows, list):
        return None
    clean = []
    for row in rows[:40]:
        if not isinstance(row, dict):
            continue
        name = row.get("name")
        if not isinstance(name, str) or not name or "<" in name or ">" in name:
            continue
        clock = row.get("time") if isinstance(row.get("time"), str) else ""
        clean.append({"name": name[:80], "time": clock[:24], "point": row.get("point") is True})
    return clean


def fetch_board_snapshot(opener, context=None):
    ctx = context or find_board_context(opener)
    if not ctx:
        return None
    params = dict(ctx["query"])
    reps = params.pop("reps")
    shift = params.pop("shift")
    query = urllib.parse.urlencode(params)
    _url, status, body = request(
        opener,
        ORIGIN + "/Dv/GetDisplayViewUpListConfig?" + query,
        headers={
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
        },
    )
    if still_login(body):
        raise ReaderError("signin")
    if status != 200:
        return None
    rows = order_rows(body, reps, shift)
    if rows is None:
        return None
    meta = position_meta(body, ctx.get("personId", ""), shift) or {
        "joined": False,
        "isLeapFrogPresent": False,
        "upListRepCount": len(rows),
    }
    seat = self_position(body, ctx.get("personId", ""), shift) if meta["joined"] else None
    return {
        "context": ctx,
        "rows": rows,
        "canJoin": ctx.get("canJoin") is True,
        "canLeave": ctx.get("canLeave") is True,
        "joined": meta["joined"],
        "activity": bool(seat and seat.get("activity")),
        "isLeapFrogPresent": meta["isLeapFrogPresent"],
        "upListRepCount": meta["upListRepCount"],
        "payload": body,
        "shift": shift,
    }


def fetch_rows(opener):
    snapshot = fetch_board_snapshot(opener)
    return snapshot["rows"] if snapshot else None


def check_holds(opener, person_id):
    query = urllib.parse.urlencode({
        "personId": person_id,
        "listHistoryId": "0",
        "cache": "false",
    })
    _url, status, body = request(
        opener,
        ORIGIN + "/Dv/GetPersonHoldsByListHistoryId?" + query,
        headers={
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
        },
    )
    if still_login(body):
        raise ReaderError("signin")
    if status != 200:
        return ""
    try:
        data = parse_json_payload(body)
    except (ValueError, json.JSONDecodeError):
        return ""
    if not isinstance(data, dict):
        return ""
    if as_bool(data.get("IsOnHold")):
        return "You have a manager hold on Nextup."
    if as_bool(data.get("IsCrmLock")):
        return "You have a CRM lock on Nextup."
    if as_bool(data.get("IsFinanceLock")):
        return "You have a finance lock on Nextup."
    return ""


def build_add_rep_payload(context, up_list_rep_count, is_leap_frog_present):
    if not isinstance(context, dict):
        return None
    required = ("upListConfigId", "personId", "locationId", "serviceTypeCategoryId")
    if any(not str(context.get(key) or "").strip() for key in required):
        return None
    device_type = str(context.get("deviceTypeId") or "2").strip() or "2"
    auth_name = str(context.get("authName") or "").strip()
    if not auth_name and device_type == "1":
        auth_name = "Kiosk"
    payload = {
        "serviceTypeCategoryId": str(context["serviceTypeCategoryId"]).strip(),
        "upListConfigId": str(context["upListConfigId"]).strip(),
        "personId": str(context["personId"]).strip(),
        "authName": auth_name,
        "timeOffset": str(context.get("timeOffset") or "").strip(),
        "prMin": "0",
        "prSec": "0",
        "jumpFromListId": "0",
        "locationId": str(context["locationId"]).strip(),
        "upListRepCount": str(max(0, int(up_list_rep_count))),
        "deviceTypeId": device_type,
        "advFinTypeId": str(context.get("advFinTypeId") or "0").strip() or "0",
        "locGroupId": str(context.get("locGroupId") or "0").strip() or "0",
        "rowVer": "",
        "isBeta": str(context.get("isBeta") or "False").strip() or "False",
        "isFinancePause": str(context.get("isFinancePause") or "false").strip() or "false",
        "isJumpList": str(context.get("isJumpList") or "false").strip() or "false",
        "isLeapFrogPresent": "true" if is_leap_frog_present else "false",
        "isGuestWaitQueue": str(context.get("isGuestWaitQueue") or "false").strip() or "false",
        "isPaga": str(context.get("isPaga") or "false").strip() or "false",
        "deviceKey": str(context.get("deviceKey") or "").strip(),
    }
    if context.get("ruleDeviceTypeId"):
        payload["ruleDeviceTypeId"] = str(context["ruleDeviceTypeId"]).strip()
    return payload


def parse_add_rep_result(body):
    try:
        data = parse_json_payload(body)
    except (ValueError, json.JSONDecodeError):
        return False, sanitize_message(body)
    if isinstance(data, dict):
        ok = as_bool(data.get("Result"))
        message = sanitize_message(data.get("Message") or "")
        return ok, message
    ok = as_bool(data)
    return ok, "" if ok else sanitize_message(body)


def collapsed_status(value):
    try:
        status = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return LEGACY_CONVERSION_ID.get(status, status)


def id_list_contains(status_id, raw):
    if isinstance(raw, list):
        parts = raw
    else:
        text = str(raw or "").strip()
        if not text:
            return False
        parts = text.split(",")
    wanted = collapsed_status(status_id)
    for part in parts:
        if collapsed_status(part) == wanted and wanted != 0:
            return True
    return False


def fetch_json(opener, path, query):
    _url, status, body = request(
        opener,
        ORIGIN + path + "?" + urllib.parse.urlencode(query),
        headers={
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
        },
    )
    if still_login(body):
        raise ReaderError("signin")
    if status != 200:
        return False, None
    try:
        return True, parse_json_payload(body)
    except (ValueError, json.JSONDecodeError):
        return False, None


def open_record(data):
    if not isinstance(data, dict):
        return None
    try:
        person = int(data.get("PersonId") or 0)
    except (TypeError, ValueError):
        return None
    if person <= 0:
        return None
    return data


def tree_payload(data):
    if isinstance(data, list):
        data = data[0] if data else None
    if not isinstance(data, dict):
        return None
    return data


def conversion_needs_questions(button):
    if as_bool(button.get("IsVisitType")) or as_bool(button.get("IsMgrIntro")) or as_bool(button.get("IsSchedOppShown")):
        return True
    try:
        source = int(button.get("SourceId") or 0)
    except (TypeError, ValueError):
        source = 0
    if source > 0:
        return True
    for key in ("IsAdditionalQuestion1", "IsAdditionalQuestion2", "IsAdditionalQuestion3", "IsAdditionalQuestion4"):
        if as_bool(button.get(key)):
            return True
    return False


def is_appt_beback(record):
    if not isinstance(record, dict):
        return False
    status = return_filter_status(collapsed_status(record.get("StatusId")))
    if status == 12:
        return True
    parts = []
    for key in ("StatusName", "StatusValue"):
        parts.append(str(record.get(key) or ""))
    name = " ".join(parts).lower()
    return "appt" in name or "be back" in name or "beback" in name


def open_activity_rows(payload, person_id):
    try:
        data = parse_json_payload(payload)
    except (ValueError, json.JSONDecodeError):
        return []
    if isinstance(data, list):
        data = data[0] if data else None
    if not isinstance(data, dict):
        return []
    wanted = str(person_id or "").strip()
    if not wanted:
        return []
    mine = []
    for row in data.get("ActivityList") or []:
        if isinstance(row, dict) and str(row.get("PersonId") or "").strip() == wanted:
            mine.append(row)
    appointments = [row for row in mine if is_appt_beback(row)]
    if appointments:
        return appointments
    others = []
    for row in mine:
        status = collapsed_status(row.get("StatusId"))
        if as_bool(row.get("IsBookMark")) or 10 < status < 21 or status in (43, 44):
            others.append(row)
    return others


def history_rows(data):
    if isinstance(data, dict):
        for key in ("History", "Records", "Data"):
            nested = data.get(key)
            if isinstance(nested, list):
                data = nested
                break
        else:
            if any(data.get(key) for key in ("UpListHistoryId", "PersonId", "StatusId")):
                data = [data]
            else:
                return []
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


def form_number(value, default="0"):
    text = str(value if value is not None else "").strip()
    if not text:
        return default
    try:
        return str(int(text))
    except ValueError:
        return default


def history_id(row):
    if not isinstance(row, dict):
        return ""
    return str(row.get("UpListHistoryId") or row.get("ListHistoryId") or "").strip()


def identity_value(record):
    if not isinstance(record, dict):
        return ""
    for key in ("UpListIdentity", "upListIdentity"):
        text = form_number(record.get(key), "")
        if text and text != "0":
            return text
    return ""


def checkin_category(context, answer):
    try:
        opportunity = int(str((answer or {}).get("opportunityTypeId") or "0").strip() or "0")
    except ValueError:
        opportunity = 0
    if opportunity > 0:
        category = form_number((context or {}).get("serviceTypeCategoryId"), "")
        if category and category != "0":
            return category
    return "1"


def merge_checkin_row(history_row, activity):
    merged = dict(history_row)
    hid = history_id(history_row)
    match = None
    for row in activity:
        if history_id(row) == hid and hid:
            match = row
            break
    if match is None and len(activity) == 1:
        match = activity[0]
    if not match:
        return merged
    if not str(merged.get("RowVerString") or "").strip():
        act = str(match.get("ActRowVerString") or "").strip()
        if act:
            merged["ActRowVerString"] = match.get("ActRowVerString")
    for key in (
        "UpListIdentity",
        "UpListId",
        "UpListHistoryId",
        "StatusId",
        "StatusName",
        "StatusValue",
        "FriendlyName",
        "StatusDateLocal",
        "TurnToManagerId",
        "TurnToManagerName",
        "ServiceTypeCategoryId",
        "OpportunityTypeId",
    ):
        if key == "UpListIdentity":
            missing = not identity_value(merged)
        else:
            missing = not str(merged.get(key) or "").strip()
        if missing and str(match.get(key) or "").strip() and (key != "UpListIdentity" or identity_value(match)):
            merged[key] = match.get(key)
    return merged


def checkin_rows(activity, history):
    ids = {history_id(row) for row in activity}
    ids.discard("")
    ids.discard("0")
    chosen = []
    for row in history:
        hid = history_id(row)
        if ids:
            if hid in ids:
                chosen.append(merge_checkin_row(row, activity))
        elif is_appt_beback(row):
            chosen.append(merge_checkin_row(row, activity))
    if chosen:
        appointments = [row for row in chosen if is_appt_beback(row)]
        return appointments or chosen
    return list(activity)


def fetch_onlist_history(opener, context, activity):
    ids = {history_id(row) for row in activity}
    ids.discard("")
    ids.discard("0")

    def load(hid):
        try:
            found, data = fetch_json(opener, "/Dv/GetRepOnListActiveHistory", {
                "upListConfigId": context.get("upListConfigId") or "",
                "personId": context.get("personId") or "",
                "upListHistoryId": hid,
                "cache": "false",
            })
        except ReaderError as exc:
            if exc.reason == "signin":
                raise
            return []
        if not found:
            return []
        return history_rows(data)

    opened = load("0")
    if opened and (not ids or any(history_id(row) in ids for row in opened)):
        return opened
    for hid in ids:
        specific = load(hid)
        if specific:
            return specific
    return opened


def appointment_completion(tree):
    payload = tree_payload(tree) or {}
    name = "Appt/BeBack"
    for button in payload.get("ReturnButtons") or []:
        if isinstance(button, dict) and collapsed_status(button.get("StatusId")) == 12:
            found = str(button.get("StatusName") or "").strip()
            if found:
                name = found
            break
    opportunity = "1"
    for button in payload.get("RemoveButtons") or []:
        if isinstance(button, dict) and collapsed_status(button.get("StatusId")) == 12:
            opportunity = str(button.get("OpportunityTypeId") or "1").strip() or "1"
            break
    return {"statusId": "12", "statusName": name, "opportunityTypeId": opportunity}


def appt_beback_answer(matches, wanted):
    if wanted != 12:
        return None
    for complete_id in (12, 23):
        for button in matches:
            if collapsed_status(button.get("StatusId")) == complete_id:
                return button
    return None


def return_filter_status(status):
    if status == 43:
        return 12
    if status == 44:
        return 13
    return status


def choose_return_answer(record, tree):
    payload = tree_payload(tree)
    if not payload or not isinstance(record, dict):
        return None
    try:
        status = int(record.get("StatusId") or 0)
    except (TypeError, ValueError):
        status = 0
    wanted = return_filter_status(collapsed_status(status))
    matches = []
    for button in payload.get("ReturnButtons") or []:
        if not isinstance(button, dict):
            continue
        try:
            kind = int(button.get("StatusTypeId") or 0)
        except (TypeError, ValueError):
            kind = 0
        if kind != 3 or as_bool(button.get("IsGraceBottom")):
            continue
        listed = button.get("RemoveStatusIdArray")
        if id_list_contains(wanted, listed) or id_list_contains(status, listed):
            matches.append(button)
    def display_order(button):
        try:
            return int(button.get("DisplayOrder") or 0)
        except (TypeError, ValueError):
            return 0

    matches.sort(key=display_order)
    chosen = None
    if len(matches) == 1 and (as_bool(matches[0].get("IsAutoReturn")) or not conversion_needs_questions(matches[0])):
        chosen = matches[0]
    if chosen is None:
        chosen = appt_beback_answer(matches, wanted)
    if chosen is None:
        return None
    try:
        convert_id = int(chosen.get("StatusId") or 0)
    except (TypeError, ValueError):
        convert_id = 0
    if convert_id <= 0:
        return None
    opportunity = "0"
    for button in payload.get("RemoveButtons") or []:
        if not isinstance(button, dict):
            continue
        if collapsed_status(button.get("ReturnStatusId")) == collapsed_status(convert_id):
            opportunity = str(button.get("OpportunityTypeId") or "0").strip() or "0"
            break
    return {
        "statusId": str(convert_id),
        "statusName": str(chosen.get("StatusName") or "").strip(),
        "opportunityTypeId": opportunity,
    }


def open_record_label(record):
    name = str(record.get("StatusName") or "").strip()
    if "| " in name:
        name = name.split("| ", 1)[1].strip()
    return sanitize_message(name, limit=40)


def record_is_today(raw, time_offset):
    text = str(raw or "")
    month = day = year = None
    slash = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    dashed = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if slash:
        month, day, year = int(slash.group(1)), int(slash.group(2)), int(slash.group(3))
    elif dashed:
        year, month, day = int(dashed.group(1)), int(dashed.group(2)), int(dashed.group(3))
    else:
        return True
    try:
        hours = int(str(time_offset or "0").strip() or "0")
    except ValueError:
        hours = 0
    now = datetime.now(timezone.utc) + timedelta(hours=hours)
    return (now.year, now.month, now.day) == (year, month, day)


def build_return_payload(context, snapshot, record, answer):
    auth_name = str(context.get("authName") or "").strip()
    if not auth_name and str(context.get("deviceTypeId") or "") == "1":
        auth_name = "Kiosk"
    record_list = str(record.get("UpListId") or context.get("upListConfigId") or "").strip()
    current_list = str(context.get("upListConfigId") or "").strip()
    jumping = bool(record_list and current_list and record_list != current_list)
    history = str(record.get("UpListHistoryId") or record.get("ListHistoryId") or "0").strip() or "0"
    status = return_filter_status(collapsed_status(record.get("StatusId")))
    status_text = str(status) if status > 0 else str(record.get("StatusId") or "").strip()
    status_name = str(record.get("StatusName") or record.get("StatusValue") or "").strip()
    return {
        "locationId": str(context.get("locationId") or "").strip(),
        "upListId": record_list,
        "upListIdentity": str(record.get("UpListIdentity") or "0").strip() or "0",
        "personId": str(context.get("personId") or "").strip(),
        "serviceTypeCategoryId": checkin_category(context, answer),
        "friendlyName": auth_name,
        "convertStatusId": answer["statusId"],
        "convertsName": answer["statusName"],
        "statusId": status_text,
        "statusName": status_name,
        "source": "",
        "securityId": "0",
        "customReturn": "",
        "updatedBy": auth_name,
        "yesNoArray": "",
        "isOriginalPosition": "false",
        "isBottomPosition": "false",
        "timeOffset": str(context.get("timeOffset") or "").strip(),
        "turnToId": "0",
        "turnToName": "",
        "turnFromId": "0",
        "turnFromName": "",
        "turnToManagerId": str(record.get("TurnToManagerId") or "0").strip() or "0",
        "turnToManagerName": str(record.get("TurnToManagerName") or ""),
        "anotherRepId": "0",
        "anotherRepName": "",
        "isEarlyReturn": "false",
        "isEveryUpAndUp": "false",
        "sourceId": "0",
        "prMin": "0",
        "prSec": "0",
        "manufacturerId": "0",
        "manufacturerName": "",
        "graceMin": str(context.get("graceTop") or "0"),
        "upListRepCount": str(max(0, int(snapshot.get("upListRepCount") or 0))),
        "jumpFromListId": current_list if jumping else "0",
        "upListHistoryId": history,
        "currentUserId": str(context.get("personId") or "").strip(),
        "opportunityTypeId": answer["opportunityTypeId"],
        "deviceTypeId": str(context.get("deviceTypeId") or "2").strip() or "2",
        "locGroupId": str(context.get("locGroupId") or "0").strip() or "0",
        "rowVer": str(record.get("RowVerString") or record.get("ActRowVerString") or ""),
        "isBeta": str(context.get("isBeta") or "False").strip() or "False",
        "dynQ1": "",
        "dynQ2": "",
        "dynQ3": "",
        "dynQ4": "",
        "isJumpList": str(context.get("isJumpList") or "false").strip() or "false",
        "isFinanceList": "false",
        "isFinanceLink": str(context.get("isFinanceLink") or "false").strip() or "false",
        "isLeapFrogPresent": "true" if snapshot.get("isLeapFrogPresent") else "false",
        "scheduleEventId": "0",
        "convertToAnotherId": "41",
        "convertToAnotherName": "On List",
        "advFinTypeId": str(context.get("advFinTypeId") or "0").strip() or "0",
        "isGuestWaitQueue": str(context.get("isGuestWaitQueue") or "false").strip() or "false",
        "isPaga": str(context.get("isPaga") or "false").strip() or "false",
        "isToday": "true" if record_is_today(record.get("StatusDateLocal"), context.get("timeOffset")) else "false",
        "isFinancePause": str(context.get("isFinancePause") or "false").strip() or "false",
    }, jumping


def post_form(opener, path, payload):
    body = urllib.parse.urlencode(payload).encode("utf-8")
    return request(
        opener,
        ORIGIN + path,
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
        },
        method="POST",
    )


def refusal_text(body, fallback):
    try:
        data = parse_json_payload(body)
    except (ValueError, json.JSONDecodeError):
        data = None
    if isinstance(data, dict):
        message = sanitize_message(data.get("Message") or data.get("message") or "")
        if message:
            return message
    text = sanitize_message(body)
    if text and "doctype" not in text[:40].lower():
        return text
    return fallback


def active_history_record(data):
    if isinstance(data, list):
        data = data[0] if data else None
    return open_record(data)


def fetch_active_history(opener, context, history_id):
    category = form_number((context or {}).get("serviceTypeCategoryId"), "")
    if not category or category == "0":
        return None
    found, data = fetch_json(opener, "/Dv/GetRepActiveHistory", {
        "locationId": context.get("locationId") or "",
        "serviceTypeCategoryId": category,
        "upListConfigId": context.get("upListConfigId") or "",
        "personId": context.get("personId") or "",
        "timeOffset": context.get("timeOffset") or "",
        "upListHistoryId": history_id or "0",
        "cache": "false",
    })
    if not found:
        return None
    return active_history_record(data)


def fill_return_identity(opener, context, record):
    if not isinstance(record, dict) or identity_value(record):
        return record
    hid = history_id(record)
    queries = ["0"]
    if hid and hid != "0":
        queries.append(hid)
    chosen = None
    for query_id in queries:
        active = fetch_active_history(opener, context, query_id)
        if not active or not identity_value(active):
            continue
        if hid and history_id(active) == hid:
            chosen = active
            break
        if chosen is None:
            chosen = active
    if chosen is None:
        return record
    same = bool(hid and history_id(chosen) == hid)
    merged = dict(chosen)
    merged["UpListIdentity"] = chosen.get("UpListIdentity", identity_value(chosen))
    if same or not history_id(chosen) or history_id(chosen) == "0":
        merged["UpListHistoryId"] = "0"
        merged.pop("ListHistoryId", None)
        merged.pop("ActRowVerString", None)
        if not str(merged.get("RowVerString") or "").strip():
            if str(record.get("RowVerString") or "").strip():
                merged["RowVerString"] = record.get("RowVerString")
            elif str(record.get("ActRowVerString") or "").strip():
                merged["ActRowVerString"] = record.get("ActRowVerString")
    else:
        merged.pop("ActRowVerString", None)
    if not str(merged.get("StatusName") or "").strip():
        label = str(record.get("StatusValue") or record.get("StatusName") or "").strip()
        if label:
            merged["StatusName"] = label
    return merged


def post_uplist_return(opener, context, snapshot, record, answer, destination=None):
    record = fill_return_identity(opener, context, record)
    payload, jumping = build_return_payload(context, snapshot, record, answer)
    if destination:
        payload["convertToAnotherId"] = str(destination["statusId"])
        payload["convertToAnotherName"] = str(destination["statusName"])
        jumping = False
    if not str(payload.get("friendlyName") or "").strip():
        return {"ok": False, "status": "unavailable", "message": ""}
    if not identity_value({"UpListIdentity": payload.get("upListIdentity")}):
        return {
            "ok": False,
            "status": "refused",
            "message": "Nextup did not return an id for the open record.",
        }
    _url, status, resp = post_form(opener, "/Dv/UpListReturn", payload)
    if still_login(resp):
        raise ReaderError("signin")
    if status != 200:
        detail = refusal_text(resp, "Nextup refused the check-in.")
        marker = "h=" + str(payload.get("upListHistoryId") or "") + " i=" + str(payload.get("upListIdentity") or "") + " s=" + str(payload.get("statusId") or "") + " u=" + str(payload.get("upListId") or "")
        return {"ok": False, "status": "refused", "message": sanitize_message(detail + " " + marker, limit=180)}
    try:
        data = parse_json_payload(resp)
    except (ValueError, json.JSONDecodeError):
        return {"ok": False, "status": "refused", "message": sanitize_message(resp)}
    if data == 500 or data == "500":
        return {"ok": False, "status": "offline", "message": ""}
    if not (isinstance(data, dict) and as_bool(data.get("IsValid"))):
        message = sanitize_message(data.get("Message") or "") if isinstance(data, dict) else ""
        return {"ok": False, "status": "refused", "message": message or "This data has been changed by someone else."}
    if not jumping:
        return {"ok": True, "status": "joined", "message": ""}
    jump = {
        "serviceTypeCategoryId": str(context.get("serviceTypeCategoryId") or "").strip(),
        "personId": str(context.get("personId") or "").strip(),
        "listIdFrom": str(record.get("UpListId") or "").strip(),
        "listIdTo": str(context.get("upListConfigId") or "").strip(),
        "friendlyName": str(context.get("authName") or "").strip(),
        "updatedBy": str(context.get("authName") or "").strip(),
        "locationId": str(context.get("locationId") or "").strip(),
        "timeOffset": str(context.get("timeOffset") or "").strip(),
        "deviceTypeId": str(context.get("deviceTypeId") or "2").strip() or "2",
        "advFinTypeId": str(context.get("advFinTypeId") or "0").strip() or "0",
    }
    _url, jump_status, jump_body = post_form(opener, "/Dv/JumpOnListToOnList", jump)
    if still_login(jump_body):
        raise ReaderError("signin")
    if jump_status != 200 or str(jump_body or "").strip().strip('"').lower() == "false":
        return {"ok": False, "status": "refused", "message": "This data has been changed by someone else."}
    return {"ok": True, "status": "joined", "message": ""}


def answer_history_rows(opener, context, snapshot, rows, destination=None):
    found, tree = fetch_json(opener, "/Dv/GetDataTreeBtns", {
        "listId": context.get("upListConfigId") or "",
        "deviceTypeId": context.get("deviceTypeId") or "2",
        "isShowNonOpp": (context.get("query") or {}).get("isShowNonOpp") or "false",
    })
    if not found:
        tree = None
    for record in rows:
        if is_appt_beback(record):
            answer = appointment_completion(tree)
        else:
            answer = choose_return_answer(record, tree) if tree is not None else None
        if not answer:
            label = open_record_label(record)
            message = "You have an open " + label + " to answer on Nextup." if label else "You have an open record to answer on Nextup."
            return {"ok": False, "status": "refused", "message": message}
        outcome = post_uplist_return(opener, context, snapshot, record, answer, destination=destination)
        if not outcome["ok"]:
            return outcome
    return {"ok": True, "status": "joined", "message": ""}


def answer_open_record(opener, context, snapshot, record, destination=None):
    found, tree = fetch_json(opener, "/Dv/GetDataTreeBtns", {
        "listId": context.get("upListConfigId") or "",
        "deviceTypeId": context.get("deviceTypeId") or "2",
        "isShowNonOpp": (context.get("query") or {}).get("isShowNonOpp") or "false",
    })
    if is_appt_beback(record):
        return post_uplist_return(
            opener,
            context,
            snapshot,
            record,
            appointment_completion(tree if found else None),
            destination=destination,
        )
    if not found:
        return {"ok": False, "status": "offline", "message": ""}
    answer = choose_return_answer(record, tree)
    if not answer:
        label = open_record_label(record)
        message = "You have an open " + label + " to answer on Nextup." if label else "You have an open record to answer on Nextup."
        return {"ok": False, "status": "refused", "message": message}
    return post_uplist_return(opener, context, snapshot, record, answer, destination=destination)


def close_open_record(opener, context, snapshot, destination=None):
    activity = open_activity_rows(snapshot.get("payload") or "", context.get("personId") or "")
    history = fetch_onlist_history(opener, context, activity)
    rows = checkin_rows(activity, history)
    if rows:
        return answer_history_rows(opener, context, snapshot, rows, destination=destination)
    found, active = fetch_json(opener, "/Dv/GetRepActiveHistory", {
        "locationId": context.get("locationId") or "",
        "serviceTypeCategoryId": context.get("serviceTypeCategoryId") or "",
        "upListConfigId": context.get("upListConfigId") or "",
        "personId": context.get("personId") or "",
        "timeOffset": context.get("timeOffset") or "",
        "upListHistoryId": "0",
        "cache": "false",
    })
    if not found:
        return {"ok": False, "status": "offline", "message": ""}
    record = active_history_record(active)
    if record:
        return answer_open_record(opener, context, snapshot, record, destination=destination)
    return {"ok": True, "status": "none", "message": ""}


def join_board(opener):
    context = find_board_context(opener)
    if not context:
        return {"ok": False, "status": "away", "message": ""}
    if not context.get("canJoin"):
        return {"ok": False, "status": "disallowed", "message": ""}
    snapshot = fetch_board_snapshot(opener, context)
    if not snapshot:
        return {"ok": False, "status": "offline", "message": ""}
    if snapshot["joined"]:
        return {"ok": True, "status": "already", "message": ""}
    payload = build_add_rep_payload(
        context,
        snapshot["upListRepCount"],
        snapshot["isLeapFrogPresent"],
    )
    if not payload:
        return {"ok": False, "status": "unavailable", "message": ""}
    hold = check_holds(opener, context["personId"])
    if hold:
        return {"ok": False, "status": "hold", "message": hold}
    closed = close_open_record(opener, context, snapshot)
    if closed["status"] != "none":
        return closed
    body = urllib.parse.urlencode(payload).encode("utf-8")
    _url, status, resp = request(
        opener,
        ORIGIN + "/Dv/AddRep",
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
        },
        method="POST",
    )
    if still_login(resp):
        raise ReaderError("signin")
    if status != 200:
        return {"ok": False, "status": "offline", "message": ""}
    ok, message = parse_add_rep_result(resp)
    if ok:
        return {"ok": True, "status": "joined", "message": message}
    return {"ok": False, "status": "refused", "message": message}


def build_remove_payload(context, seat):
    if not isinstance(context, dict) or not isinstance(seat, dict):
        return None
    required = ("upListConfigId", "personId", "locationId", "serviceTypeCategoryId", "timeOffset")
    if any(not str(context.get(key) or "").strip() for key in required):
        return None
    device_type = str(context.get("deviceTypeId") or "2").strip() or "2"
    auth_name = str(context.get("authName") or "").strip()
    if not auth_name and device_type == "1":
        auth_name = "Kiosk"
    try:
        position = int(seat.get("position") or 0)
    except (TypeError, ValueError):
        position = 0
    grace = context.get("graceTop") if position == 0 else context.get("graceBottom")
    try:
        grace_min = str(int(grace or 0))
    except (TypeError, ValueError):
        grace_min = "0"
    return {
        "serviceTypeCategoryId": str(context["serviceTypeCategoryId"]).strip(),
        "locationId": str(context["locationId"]).strip(),
        "upListId": str(context["upListConfigId"]).strip(),
        "personId": str(context["personId"]).strip(),
        "statusId": str(OFF_SHIFT_STATUS),
        "statusName": OFF_SHIFT_NAME,
        "updatedBy": auth_name,
        "timeOffset": str(context["timeOffset"]).strip(),
        "upListRepCount": str(max(0, int(seat.get("upListRepCount") or 0))),
        "prMin": "0",
        "prSec": "0",
        "graceMin": grace_min,
        "position": str(position),
        "curStatusId": str(seat.get("statusId") or "41"),
        "opportunityTypeId": "0",
        "deviceTypeId": device_type,
        "currentUserId": str(context["personId"]).strip(),
        "jumpFromListId": "0",
        "topRepId": str(seat.get("topRepId") or "0"),
        "nextRepId": str(seat.get("nextRepId") or "0"),
        "rowVer": str(seat.get("rowVer") or ""),
        "isBeta": str(context.get("isBeta") or "False").strip() or "False",
        "isJumpList": str(context.get("isJumpList") or "false").strip() or "false",
        "withCustomer": "false",
        "isFinanceList": "false",
        "isFinanceLink": str(context.get("isFinanceLink") or "false").strip() or "false",
        "isLeapFrogPresent": "true" if seat.get("isLeapFrogPresent") else "false",
        "advFinTypeId": str(context.get("advFinTypeId") or "0").strip() or "0",
        "isPaga": str(context.get("isPaga") or "false").strip() or "false",
    }


def build_clear_activity_payload(context, seat):
    if not isinstance(context, dict) or not isinstance(seat, dict):
        return None
    required = ("upListConfigId", "personId", "locationId", "timeOffset")
    if any(not str(context.get(key) or "").strip() for key in required):
        return None
    try:
        position = int(seat.get("position") or 0)
    except (TypeError, ValueError):
        position = 0
    device_type = str(context.get("deviceTypeId") or "2").strip() or "2"
    return {
        "locationId": str(context["locationId"]).strip(),
        "upListId": str(context["upListConfigId"]).strip(),
        "personId": str(context["personId"]).strip(),
        "timeOffset": str(context["timeOffset"]).strip(),
        "position": str(position),
        "upListRepCount": str(max(0, int(seat.get("upListRepCount") or 0))),
        "topRepId": str(seat.get("topRepId") or "0"),
        "isJumpList": str(context.get("isJumpList") or "false").strip() or "false",
        "isLeapFrogPresent": "true" if seat.get("isLeapFrogPresent") else "false",
        "rowVer": str(seat.get("rowVer") or ""),
        "isBeta": str(context.get("isBeta") or "False").strip() or "False",
        "deviceTypeId": device_type,
    }


def parse_remove_result(body):
    text = (body or "").strip()
    if text.startswith('"') and text.endswith('"'):
        try:
            text = json.loads(text)
        except json.JSONDecodeError:
            text = text.strip('"')
    code = str(text).strip()
    if code in ("97", "98", "99"):
        return False, {
            "97": "Rotation in progress. Please try again.",
            "98": "This data has been changed by someone else.",
            "99": "Getting most recent data.",
        }[code]
    if code.lower() in ("true", "1", ""):
        return True, ""
    return False, sanitize_message(code)


def parse_clear_activity_result(body):
    text = (body or "").strip()
    if text.startswith('"') and text.endswith('"'):
        try:
            text = json.loads(text)
        except json.JSONDecodeError:
            text = text.strip('"')
    code = str(text).strip()
    if code.lower() == "false":
        return False, "This data has been changed by someone else."
    if code.lower() in ("true", "1", ""):
        return True, ""
    return False, sanitize_message(code)


def leave_board(opener):
    context = find_board_context(opener)
    if not context:
        return {"ok": False, "status": "away", "message": ""}
    if not context.get("canLeave"):
        return {"ok": False, "status": "disallowed", "message": ""}
    snapshot = fetch_board_snapshot(opener, context)
    if not snapshot:
        return {"ok": False, "status": "offline", "message": ""}
    closed = close_open_record(opener, context, snapshot, {
        "statusId": str(OFF_SHIFT_STATUS),
        "statusName": OFF_SHIFT_NAME,
    })
    if not closed["ok"]:
        return closed
    if closed["status"] != "none":
        snapshot = fetch_board_snapshot(opener, context)
        if not snapshot:
            return {"ok": False, "status": "offline", "message": ""}
    if not snapshot["joined"]:
        if closed["status"] == "none":
            return {"ok": True, "status": "already", "message": ""}
        return {"ok": True, "status": "left", "message": ""}
    seat = self_position(
        snapshot.get("payload") or "",
        context.get("personId", ""),
        snapshot.get("shift") or "0",
    )
    if not seat:
        return {"ok": False, "status": "unavailable", "message": ""}
    seat["isLeapFrogPresent"] = snapshot["isLeapFrogPresent"]
    if seat.get("activity"):
        payload = build_clear_activity_payload(context, seat)
        endpoint = "/Dv/RepRemoveOnListWithAppt"
        interpret = parse_clear_activity_result
    else:
        payload = build_remove_payload(context, seat)
        endpoint = "/Dv/RemoveRep"
        interpret = parse_remove_result
    if not payload:
        return {"ok": False, "status": "unavailable", "message": ""}
    body = urllib.parse.urlencode(payload).encode("utf-8")
    _url, status, resp = request(
        opener,
        ORIGIN + endpoint,
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
        },
        method="POST",
    )
    if still_login(resp):
        raise ReaderError("signin")
    if status != 200:
        return {"ok": False, "status": "offline", "message": ""}
    ok, message = interpret(resp)
    if ok:
        return {"ok": True, "status": "left", "message": message}
    return {"ok": False, "status": "refused", "message": message}


def has_auth(jar):
    return any(cookie.name == ".ASPXAUTH" and cookie.value for cookie in jar)


def publish(opener, jar, join_result=None, leave_result=None):
    snapshot = fetch_board_snapshot(opener)
    if snapshot is None:
        save_state(False, [], "offline", join_result=join_result, leave_result=leave_result)
        print("offline", flush=True)
        return RETRY
    store_jar(jar)
    write_note(phase_file(), "")
    write_note(cooldown_file(), "")
    save_state(
        True,
        snapshot["rows"],
        "ok",
        can_join=snapshot["canJoin"],
        can_leave=snapshot["canLeave"],
        joined=snapshot["joined"],
        activity=snapshot["activity"],
        join_result=join_result,
        leave_result=leave_result,
    )
    print("rows", len(snapshot["rows"]), flush=True)
    return INTERVAL


def join_and_publish(opener, jar, join_id):
    outcome = join_board(opener)
    outcome["id"] = join_id
    print("join", outcome["status"], flush=True)
    return publish(opener, jar, join_result=outcome)


def leave_and_publish(opener, jar, leave_id):
    outcome = leave_board(opener)
    outcome["id"] = leave_id
    print("leave", outcome["status"], flush=True)
    return publish(opener, jar, leave_result=outcome)


def finish_code(opener, jar, join_id="", leave_id=""):
    code = peek_code() or read_saved_code()
    if not code:
        join_result = {"id": join_id, "ok": False, "status": "code", "message": ""} if join_id else None
        leave_result = {"id": leave_id, "ok": False, "status": "code", "message": ""} if leave_id else None
        save_state(False, [], "code", join_result=join_result, leave_result=leave_result)
        print("code", flush=True)
        return RETRY
    user_refs, _password_refs, _code_refs = references()
    username = first_secret(user_refs)
    if peek_code():
        code = take_code()
    try:
        landed = submit_login(opener, username, code, True)
    finally:
        username = ""
        code = ""
    if still_login(landed):
        write_note(phase_file(), "")
        cool_for(300)
        join_result = {"id": join_id, "ok": False, "status": "signin", "message": ""} if join_id else None
        leave_result = {"id": leave_id, "ok": False, "status": "signin", "message": ""} if leave_id else None
        save_state(False, [], "signin", join_result=join_result, leave_result=leave_result)
        print("signin", flush=True)
        return 300
    if join_id:
        return join_and_publish(opener, jar, join_id)
    if leave_id:
        return leave_and_publish(opener, jar, leave_id)
    return publish(opener, jar)


def pending_results(join_id, leave_id, status):
    join_result = {"id": join_id, "ok": False, "status": status, "message": ""} if join_id else None
    leave_result = {"id": leave_id, "ok": False, "status": status, "message": ""} if leave_id else None
    return join_result, leave_result


def cycle():
    jar = load_jar()
    opener = build_opener(jar)
    join_id = take_join()
    leave_id = take_leave()
    if has_auth(jar):
        try:
            if join_id:
                return join_and_publish(opener, jar, join_id)
            if leave_id:
                return leave_and_publish(opener, jar, leave_id)
            return publish(opener, jar)
        except ReaderError as exc:
            if exc.reason != "signin":
                join_result, leave_result = pending_results(join_id, leave_id, exc.reason)
                save_state(False, [], exc.reason, join_result=join_result, leave_result=leave_result)
                print(exc.reason, flush=True)
                return RETRY
            try:
                os.remove(session_file())
            except FileNotFoundError:
                pass
            jar = http.cookiejar.MozillaCookieJar(session_file())
            opener = build_opener(jar)
        except OffHost:
            join_result, leave_result = pending_results(join_id, leave_id, "offline")
            save_state(False, [], "offline", join_result=join_result, leave_result=leave_result)
            print("offline", flush=True)
            return RETRY
    if read_note(phase_file()) == "code":
        try:
            return finish_code(opener, jar, join_id=join_id, leave_id=leave_id)
        except ReaderError as exc:
            join_result, leave_result = pending_results(join_id, leave_id, exc.reason)
            save_state(False, [], exc.reason, join_result=join_result, leave_result=leave_result)
            print(exc.reason, flush=True)
            return 60 if exc.reason == "locked" else RETRY
        except OffHost:
            join_result, leave_result = pending_results(join_id, leave_id, "offline")
            save_state(False, [], "offline", join_result=join_result, leave_result=leave_result)
            print("offline", flush=True)
            return RETRY
    if not cooled():
        if join_id or leave_id:
            join_result, leave_result = pending_results(join_id, leave_id, "signin")
            save_state(False, [], "signin", join_result=join_result, leave_result=leave_result)
        return 60
    try:
        sign_in(opener)
        if join_id:
            return join_and_publish(opener, jar, join_id)
        if leave_id:
            return leave_and_publish(opener, jar, leave_id)
        return publish(opener, jar)
    except ReaderError as exc:
        if exc.reason == "code":
            write_note(phase_file(), "code")
        if exc.reason == "signin":
            cool_for(300)
        delay = 60 if exc.reason in ("locked", "item", "signin") else RETRY
        join_result, leave_result = pending_results(join_id, leave_id, exc.reason)
        save_state(False, [], exc.reason, join_result=join_result, leave_result=leave_result)
        print(exc.reason, flush=True)
        return delay
    except OffHost:
        join_result, leave_result = pending_results(join_id, leave_id, "offline")
        save_state(False, [], "offline", join_result=join_result, leave_result=leave_result)
        print("offline", flush=True)
        return RETRY


def wait(seconds):
    end = time.monotonic() + seconds
    while not stop and time.monotonic() < end:
        if peek_join() or peek_leave():
            return False
        if read_note(phase_file()) == "code" and peek_code():
            return False
        time.sleep(min(0.25, end - time.monotonic()))
    return stop


def run_action_cli(action):
    state_dir()
    jar = load_jar()
    opener = build_opener(jar)
    action_id = str(int(time.time() * 1000))
    perform = join_board if action == "join" else leave_board
    try:
        if has_auth(jar):
            try:
                outcome = perform(opener)
            except ReaderError as exc:
                if exc.reason != "signin":
                    raise
                try:
                    os.remove(session_file())
                except FileNotFoundError:
                    pass
                jar = http.cookiejar.MozillaCookieJar(session_file())
                opener = build_opener(jar)
                sign_in(opener)
                outcome = perform(opener)
        else:
            sign_in(opener)
            outcome = perform(opener)
        outcome["id"] = action_id
        recorded = {"join_result": outcome} if action == "join" else {"leave_result": outcome}
        publish(opener, jar, **recorded)
        if outcome["ok"]:
            print(outcome["status"], flush=True)
            return 0
        print(outcome["message"] or outcome["status"], file=sys.stderr, flush=True)
        return 1
    except ReaderError as exc:
        recorded = {"id": action_id, "ok": False, "status": exc.reason, "message": ""}
        fields = {"join_result": recorded} if action == "join" else {"leave_result": recorded}
        save_state(False, [], exc.reason, **fields)
        print(exc.reason, file=sys.stderr, flush=True)
        return 1
    except OffHost:
        recorded = {"id": action_id, "ok": False, "status": "offline", "message": ""}
        fields = {"join_result": recorded} if action == "join" else {"leave_result": recorded}
        save_state(False, [], "offline", **fields)
        print("offline", file=sys.stderr, flush=True)
        return 1


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("--join", "join"):
        sys.exit(run_action_cli("join"))
    if len(sys.argv) > 1 and sys.argv[1] in ("--leave", "leave"):
        sys.exit(run_action_cli("leave"))

    def handle(_signum, _frame):
        global stop
        stop = True

    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)
    state_dir()
    while not stop:
        try:
            delay = cycle()
        except Exception:
            print("cycle failed", flush=True)
            delay = RETRY
        if wait(delay):
            break


if __name__ == "__main__":
    main()

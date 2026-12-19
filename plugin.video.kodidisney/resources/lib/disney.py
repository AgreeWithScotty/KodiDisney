# -*- coding: utf-8 -*-
"""Disney+ account client for Kodi.

Sign-in, catalog, search, and the playback manifest use the same public TV
endpoints as the Android app. Playback is a normal Widevine license request
made later by inputstream.adaptive. This module does not handle CDM data.
"""

import base64
import gzip
import hashlib
import http.client
import json
import re
import socket
import ssl
import threading
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CLIENT = "disney-svod-3d9324fc"
CLIENT_KEY = "ZGlzbmV5JmFuZHJvaWQmMS4wLjA.bkeb0m230uUhv8qrAXuNu39tbE_mD5EEhM_NAcohjyA"
DEVICE_GRAPH = "https://disney.api.edge.bamgrid.com/graph/v1/device/graphql"
ACCOUNT_GRAPH = "https://disney.api.edge.bamgrid.com/v1/public/graphql"
EXPLORE = "https://disney.api.edge.bamgrid.com/explore/v1.10"
# Published Brands set browsed by Smooth-Dis menus().
BRAND_SET = "552e2219-3eba-4bbd-94df-e99fca24553a"
LICENSE_URL = "https://disney.playback.edge.bamgrid.com/widevine/v1/obtain-license"
# Published Android TV client contract. Explore answers HTTP 400 invalid-request
# when X-Application-Version is this add-on's own version. Smooth-Dis uses this
# same string for provider calls that check the header.
PROVIDER_VERSION = "26.6.0+rc5-2026.04.21.0"
USER_AGENT = "BAMSDK/v19.0.0 (%s %s; v7.0/v19.0.0; android; tv)" % (CLIENT, PROVIDER_VERSION)
HOME_DEEPLINK = EXPLORE + "/deeplink?refId=home&refIdType=deeplinkId&action=browse"

REGISTER = (
    "mutation ($registerDevice: RegisterDeviceInput!) { "
    "registerDevice(registerDevice: $registerDevice) { __typename } }"
)
REQUEST_OTP = (
    "mutation requestOtp($input: RequestOtpInput!) { "
    "requestOtp(requestOtp: $input) { accepted } }"
)
AUTHENTICATE = (
    "mutation authenticateWithOtp($input: AuthenticateWithOtpInput!) { "
    "authenticateWithOtp(authenticateWithOtp: $input) { actionGrant securityAction } }"
)
ACTION_GRANT = (
    "mutation loginWithActionGrant($input: LoginWithActionGrantInput!) { "
    "loginWithActionGrant(login: $input) { "
    "account { id } activeSession { isSubscriber inSupportedLocation entitlements } } }"
)
REFRESH = (
    "mutation refreshToken($input: RefreshTokenInput!) { "
    "refreshToken(refreshToken: $input) { activeSession { sessionId } } }"
)
PROFILES = (
    "query AppProfiles { me { account { id activeProfile { id } profiles { id name "
    "attributes { avatar { id } languagePreferences { appLanguage } kidsModeEnabled "
    "parentalControls { isPinProtected } } } } activeSession { location { countryCode } "
    "preferredMaturityRating { impliedMaturityRating } sessionId } } }"
)
SWITCH = (
    "mutation switchProfile($input: SwitchProfileInput!) { "
    "switchProfile(switchProfile: $input) { account { activeProfile { id } } } }"
)
VERIFY = (
    "query LoginSessionCheck { me { account { id } activeSession { "
    "isSubscriber inSupportedLocation entitlements } } }"
)

_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_JWT = re.compile(r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+")
_BEARER = re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-+/=]+")
_SECRET_FIELD = re.compile(
    r'(?i)("?(?:accessToken|refreshToken|actionGrant|subject_token|actor_token|authorization|passcode)"?\s*[:=]\s*"?)[^"\s,}]+'
)


class _KeepStatus(urllib.request.HTTPErrorProcessor):
    """Leave 3xx and 4xx responses in place. Android does not follow redirects."""

    def http_response(self, request, response):
        return response

    https_response = http_response


_OPENER = urllib.request.build_opener(_KeepStatus)


class _IPv4HTTPSConnection(http.client.HTTPSConnection):
    """One connection that resolves AF_INET only. It does not replace getaddrinfo."""

    def connect(self):
        port = self.port or 443
        results = socket.getaddrinfo(self.host, port, socket.AF_INET, socket.SOCK_STREAM)
        last = None
        for family, socktype, proto, _canon, address in results:
            sock = socket.socket(family, socktype, proto)
            try:
                if self.timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                    sock.settimeout(self.timeout)
                if getattr(self, "source_address", None):
                    sock.bind(self.source_address)
                sock.connect(address)
            except OSError as error:
                sock.close()
                last = error
                continue
            context = self._context if getattr(self, "_context", None) is not None else ssl.create_default_context()
            self.sock = context.wrap_socket(sock, server_hostname=self.host)
            return
        if last is not None:
            raise last
        raise OSError("no IPv4 address")


class _IPv4HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(
            _IPv4HTTPSConnection,
            req,
            context=self._context,
            check_hostname=self._check_hostname,
        )


_IPV4_OPENER = urllib.request.build_opener(_KeepStatus, _IPv4HTTPSHandler())
_TRANSIENT = (
    urllib.error.URLError,
    TimeoutError,
    socket.timeout,
    ssl.SSLError,
    ConnectionResetError,
    ConnectionAbortedError,
    http.client.RemoteDisconnected,
)


def _transient(error):
    current = error
    seen = []
    while current is not None and current not in seen:
        seen.append(current)
        if isinstance(current, _TRANSIENT):
            return True
        current = getattr(current, "reason", None) or getattr(current, "__cause__", None)
    text = str(error).lower()
    return "timed out" in text or "handshake" in text or "_ssl.c" in text


def _handshake_timeout(error):
    """A connect-time TLS timeout is the case that should move to IPv4."""
    text = str(error).lower()
    reason = getattr(error, "reason", None)
    if reason is not None and reason is not error:
        text += " " + str(reason).lower()
    return "timed out" in text or "handshake" in text or "_ssl.c" in text


class _PoolResponse(object):
    def __init__(self, status, body):
        self.status = status
        self._body = body or b""

    def read(self, limit=None):
        if limit is None:
            return self._body
        return self._body[:limit]


class ConnectionPool(object):
    """One idle socket per host. IPv4 is first, and the next call reuses that socket."""

    def __init__(self):
        self._lock = threading.Lock()
        self._idle = {}
        self._mode = {}

    def connect(self, scheme, host, port, timeout, ipv4):
        if scheme == "http":
            return http.client.HTTPConnection(host, port, timeout=timeout)
        if ipv4:
            return _IPv4HTTPSConnection(host, port, timeout=timeout)
        return http.client.HTTPSConnection(host, port, timeout=timeout)

    def exchange(self, request, timeout, ipv4=None):
        """ipv4 is ignored when a live socket exists, so a later False cannot miss it."""
        parts = urllib.parse.urlsplit(request.full_url)
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == "https" else 80)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        headers = {}
        for key, value in request.header_items():
            headers[key] = value
        headers["Connection"] = "keep-alive"
        headers["Accept-Encoding"] = "gzip, deflate"
        key = (parts.scheme, host, port)
        mode = self._mode_for(key)
        started = time.time()
        conn, reused = self._borrow(key)
        opened = not reused
        if opened:
            try:
                conn = self.connect(parts.scheme, host, port, timeout, mode == "ipv4")
            except OSError:
                if mode != "ipv4":
                    raise
                mode = "dual"
                self._set_mode(key, mode)
                conn = self.connect(parts.scheme, host, port, timeout, False)
        try:
            conn.request(request.get_method(), path, body=request.data, headers=headers)
            response = conn.getresponse()
            raw = _decode_body(response.read(), response.getheader("Content-Encoding"))
            status = response.status
            self._recycle(key, conn)
            self._set_mode(key, mode)
            _log_info(
                "Smooth Disney+ %s %s %dms %s %s"
                % (
                    request.get_method(),
                    _log_target(request.full_url),
                    int((time.time() - started) * 1000),
                    mode,
                    "reused" if reused else "new",
                )
            )
            return _PoolResponse(status, raw)
        except Exception as error:
            self._discard(key, conn)
            if not _transient(error):
                raise
            if mode == "ipv4" and _no_ipv4(error):
                self._set_mode(key, "dual")
            raise

    def _mode_for(self, key):
        with self._lock:
            return self._mode.get(key, "ipv4")

    def _set_mode(self, key, mode):
        with self._lock:
            self._mode[key] = mode

    def _borrow(self, key):
        with self._lock:
            pile = self._idle.get(key)
            if pile:
                return pile.pop(), True
        return None, False

    def _recycle(self, key, conn):
        with self._lock:
            pile = self._idle.setdefault(key, [])
            pile.append(conn)
            while len(pile) > 4:
                extra = pile.pop(0)
                try:
                    extra.close()
                except Exception:
                    pass

    def _discard(self, key, conn):
        try:
            conn.close()
        except Exception:
            pass
        with self._lock:
            pile = self._idle.get(key) or []
            self._idle[key] = [item for item in pile if item is not conn]


def _decode_body(raw, encoding):
    encoding = (encoding or "").lower()
    if not raw or not encoding:
        return raw or b""
    if "gzip" in encoding:
        return gzip.decompress(raw)
    if "deflate" in encoding:
        try:
            return zlib.decompress(raw)
        except zlib.error:
            return zlib.decompress(raw, -zlib.MAX_WBITS)
    return raw


_POOL = ConnectionPool()


class ArtPrefetcher(object):
    """One worker, the next few images only. A later focus replaces the queue."""

    def __init__(self, pool, limit=4):
        self.pool = pool
        self.limit = limit
        self.fetched = []
        self._seen = set()
        self._pending = []
        self._lock = threading.Lock()
        self._thread = None

    def submit(self, urls):
        chosen = []
        for url in urls or []:
            if not isinstance(url, str) or not url.startswith("https://"):
                continue
            if url in chosen:
                continue
            chosen.append(url)
            if len(chosen) >= self.limit:
                break
        with self._lock:
            fresh = [url for url in chosen if url not in self._seen]
            for url in fresh:
                self._seen.add(url)
            if not fresh:
                return []
            self._pending = list(fresh)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, daemon=True)
                self._thread.start()
        return fresh

    def _run(self):
        while True:
            with self._lock:
                if not self._pending:
                    return
                url = self._pending.pop(0)
            try:
                request = urllib.request.Request(url, method="GET")
                self.pool.exchange(request, 8)
            except Exception:
                pass
            with self._lock:
                self.fetched.append(url)

    def join(self, timeout=2):
        thread = self._thread
        if thread is not None:
            thread.join(timeout)


def _no_ipv4(error):
    text = str(error).lower()
    return "no ipv4" in text or "nodename nor servname" in text or "name or service not known" in text or "gaierror" in text


def _log_target(url):
    parts = urllib.parse.urlsplit(redact_url(url))
    shown = parts.path or "/"
    if parts.query:
        shown += "?" + parts.query
    return shown[:180]


def _log_info(text):
    try:
        import xbmc
    except ImportError:
        return
    xbmc.log(text, getattr(xbmc, "LOGINFO", 1))


def _urlopen(request, timeout=8, ipv4=None):
    """Every caller shares one pool. An explicit ipv4=False cannot open a second socket."""
    return _POOL.exchange(request, timeout, ipv4)


def _profile_hash(profile_id):
    if not profile_id:
        return ""
    return hashlib.sha256(profile_id.encode("utf-8")).hexdigest()[:20]


def _scrub(value):
    secret = {"accesstoken", "refreshtoken", "authorization", "token", "cookie", "entrypin", "passcode"}
    if isinstance(value, dict):
        return {key: _scrub(item) for key, item in value.items() if str(key).lower() not in secret}
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    return value


class CatalogCache(object):
    """Ten-minute catalog pages. Older than two minutes is served and refreshed."""

    def __init__(self, path=None, ttl=600, refresh_after=120):
        self.path = path
        self.ttl = ttl
        self.refresh_after = refresh_after
        self._lock = threading.Lock()
        self._pages = {}
        self._links = {}
        self._bound = ""
        self._hash = ""

    def bind(self, profile_id):
        if not profile_id or self._bound == profile_id:
            return
        self._bound = profile_id
        self._hash = _profile_hash(profile_id)
        self._load()

    def lookup(self, key):
        with self._lock:
            item = self._pages.get(key)
            if not item:
                return None, None
            saved, value = item
            age = time.time() - saved
            if age > self.ttl:
                self._pages.pop(key, None)
                state = None
                value = None
            else:
                state = "stale" if age > self.refresh_after else "fresh"
                value = {"rows": list(value.get("rows") or []), "next": value.get("next")}
        if value is None:
            self._save()
        return value, state

    def get(self, key):
        value, _state = self.lookup(key)
        return value

    def put(self, key, value):
        with self._lock:
            self._pages[key] = (time.time(), {"rows": _scrub(list(value.get("rows") or [])), "next": _scrub(value.get("next"))})
        self._save()

    def deeplink(self, profile, ref):
        with self._lock:
            return self._links.get((profile, ref))

    def remember_deeplink(self, profile, ref, page_id):
        if profile and ref and page_id:
            with self._lock:
                self._links[(profile, ref)] = page_id
            self._save()

    def invalidate(self, profile, ref):
        with self._lock:
            page_id = self._links.pop((profile, ref), None)
            self._pages = {
                key: item
                for key, item in self._pages.items()
                if not (key[0] == profile and (key[2] == ref or (page_id and key[2] == page_id)))
            }
        self._save()

    def _load(self):
        path = self.path
        if not path or not path.is_file() or not self._hash:
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        now = time.time()
        with self._lock:
            for item in data.get("pages") or []:
                if not isinstance(item, dict) or item.get("profile") != self._hash:
                    continue
                saved = float(item.get("saved") or 0)
                if now - saved > self.ttl:
                    continue
                key = (self._bound, item.get("kind") or "", item.get("ref") or "", int(item.get("offset") or 0))
                self._pages[key] = (saved, {"rows": item.get("rows") or [], "next": item.get("next")})
            for item in data.get("links") or []:
                if isinstance(item, dict) and item.get("profile") == self._hash and item.get("ref") and item.get("page"):
                    self._links[(self._bound, item["ref"])] = item["page"]

    def _save(self):
        path = self.path
        if not path or not self._hash:
            return
        with self._lock:
            pages = []
            links = []
            for key, (saved, value) in self._pages.items():
                if _profile_hash(key[0]) != self._hash:
                    continue
                pages.append(
                    {
                        "profile": self._hash,
                        "kind": key[1],
                        "ref": key[2],
                        "offset": key[3],
                        "saved": saved,
                        "rows": value.get("rows") or [],
                        "next": value.get("next"),
                    }
                )
            seen = set()
            for (profile, ref), page_id in self._links.items():
                if _profile_hash(profile) != self._hash or (profile, ref) in seen:
                    continue
                seen.add((profile, ref))
                links.append({"profile": self._hash, "ref": ref, "page": page_id})
            body = json.dumps({"pages": pages, "links": links})
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        except OSError:
            return


def fetch_bytes(url, timeout=8, limit=8 * 1024 * 1024):
    """GET a picture through the same IPv4 keep-alive pool. A timeout returns empty bytes."""
    if not url:
        return b""
    for attempt in range(3):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            response = _urlopen(request, timeout=timeout)
            return response.read(limit) or b""
        except Exception as error:
            if not _transient(error) or attempt == 2:
                return b""
    return b""


class DisneyError(Exception):
    def __init__(self, stage, status=0, method="", url="", body="", code="", api_message="", headers=None):
        self.stage = stage
        self.status = status
        self.method = method
        self.url = url
        self.body = body
        self.code = code
        self.api_message = api_message
        self.headers = headers or {}
        super(DisneyError, self).__init__("Disney+ request failed")

    def log_line(self):
        line = "Smooth Disney+ %s %s status %s %s" % (
            self.method or "-",
            self.url or "-",
            self.status or "-",
            self.body or "",
        )
        if self.headers and 400 <= int(self.status or 0) < 500:
            line += " headers " + json.dumps(self.headers, sort_keys=True)
        return line

    def dialog_text(self):
        parts = []
        if self.status:
            parts.append("HTTP %s" % self.status)
        if self.code:
            parts.append(str(self.code))
        if self.api_message:
            parts.append(self.api_message)
        return " ".join(parts)[:180] or "Disney+ did not accept that request."


def redact_text(text):
    text = _BEARER.sub("Bearer [redacted]", text or "")
    text = _JWT.sub("[redacted-jwt]", text)
    text = _SECRET_FIELD.sub(r"\1[redacted]", text)
    text = _EMAIL.sub("[redacted-email]", text)
    return text[:500]


def redact_headers(headers):
    safe = {}
    for key, value in (headers or {}).items():
        text = str(value)
        if re.search(r"(?i)authorization|token|cookie", key):
            safe[key] = "Bearer [redacted]" if text.lower().startswith("bearer ") else "[redacted]"
        else:
            safe[key] = redact_text(text)
    return safe


def redact_url(url):
    parts = urllib.parse.urlsplit(url or "")
    query = []
    for key, value in urllib.parse.parse_qsl(parts.query, keep_blank_values=True):
        if re.search(r"(?i)token|email|passcode|code|auth", key):
            value = "[redacted]"
        else:
            value = redact_text(value)
        query.append("%s=%s" % (key, value))
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "&".join(query), ""))


def _api_fields(data):
    if not isinstance(data, dict):
        return "", ""
    errors = data.get("errors")
    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
        err = errors[0]
        ext = err.get("extensions") if isinstance(err.get("extensions"), dict) else {}
        code = ext.get("code") or err.get("code") or ""
        message = err.get("message") or err.get("description") or ""
        return str(code)[:80], redact_text(str(message))[:180]
    if data.get("error"):
        return str(data.get("error_code") or data.get("error"))[:80], redact_text(
            str(data.get("error_description") or "")
        )[:180]
    return "", ""


def _warn(error):
    """One warning line per failed Disney request. Tokens stay redacted."""
    try:
        import xbmc
    except ImportError:
        return
    xbmc.log(error.log_line(), getattr(xbmc, "LOGWARNING", 2))


def _fail(stage, **kwargs):
    error = DisneyError(stage, **kwargs)
    _warn(error)
    raise error


def urllib_transport(url, payload, headers):
    method = "GET" if payload is None else "POST"
    raw = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
    response = None
    body = b""
    status = 0
    # One try plus two retries. Eight seconds is the longest a dead socket may block.
    for attempt in range(3):
        request = urllib.request.Request(url, data=raw, headers=headers, method=method)
        sent = False
        try:
            response = _urlopen(request, timeout=8)
            sent = True
            status = response.status
            body = response.read()
            break
        except Exception as error:
            # A handshake timeout happens before the request is sent, so a POST
            # retry cannot duplicate it. A failure while reading a POST is not retried.
            if not _transient(error) or (sent and payload is not None) or attempt == 2:
                _fail("network", method=method, url=redact_url(url), api_message=redact_text(str(error))[:180])
    text = body.decode("utf-8", "replace")
    redacted = redact_text(text)
    safe_url = redact_url(url)
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        data = None
    code, message = _api_fields(data) if isinstance(data, dict) else ("", "")
    if status < 200 or status >= 300 or code or (isinstance(data, dict) and data.get("errors")):
        _fail(
            "http",
            status=status,
            method=method,
            url=safe_url,
            body=redacted,
            code=code,
            api_message=message,
            headers=redact_headers(headers) if 400 <= status < 500 else None,
        )
    if data is None:
        _fail("json", status=status, method=method, url=safe_url, body=redacted)
    return data


class Client(object):
    def __init__(self, profile_dir, transport=None, quality="regular"):
        self.profile = Path(profile_dir)
        self.transport = transport or urllib_transport
        self.quality = quality if quality in ("regular", "high") else "regular"
        self._device = None
        self._refreshed = False
        self._avatar_region = ""
        self._avatar_maturity = ""
        self._ensured = ""
        self._cache = CatalogCache(self.profile / "catalog_cache.json")
        self._prewarming = False
        self._refreshing = set()
        self._refresh_lock = threading.Lock()
        self._refresh_result = ""
        self._refresh_owner = None
        self._refresh_scheduled = False
        self._bg_refresh = None
        self._progress_retry_at = 0
        self._prefetch_lock = threading.Lock()
        self._prefetching = set()
        self._art = ArtPrefetcher(_POOL)

    def _session_path(self):
        return self.profile / "session.json"

    def load_session(self):
        path = self._session_path()
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            return None
        if not data.get("accessToken") or not data.get("refreshToken"):
            return None
        return data

    def save_session(self, access, refresh, profile_id=None, session_id=None):
        current = self.load_session() or {}
        if profile_id is None:
            profile_id = current.get("profileId") or ""
        if session_id is None:
            session_id = current.get("sessionId") or ""
        body = {"accessToken": access, "refreshToken": refresh}
        if profile_id:
            body["profileId"] = profile_id
        if session_id:
            body["sessionId"] = session_id
        exp = _jwt_exp(access)
        if exp:
            body["expires_at"] = exp
        self.profile.mkdir(parents=True, exist_ok=True)
        path = self._session_path()
        path.write_text(json.dumps(body), encoding="utf-8")
        try:
            path.chmod(0o600)
        except OSError:
            pass

    def clear_local_progress(self):
        self._write_progress_store({})

    def clear_session(self):
        path = self._session_path()
        if path.is_file():
            path.unlink()
        self._device = None

    def _headers(self, token, playback, identity=False):
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.media-service+json" if playback else "application/json",
            "Accept-Encoding": "identity",
            "X-Application-Version": PROVIDER_VERSION,
            "X-BAMSDK-Transaction-Id": str(uuid.uuid4()),
            "X-BAMSDK-Platform-Id": "android-tv",
            "X-BAMSDK-Platform": "android/google/tv",
            "X-BAMSDK-Client-Id": CLIENT,
            "X-BAMSDK-Version": "19.0.0",
        }
        if playback:
            headers["X-DSS-Feature-Filtering"] = "true"
            headers["X-DSS-Edge-Accept"] = "vnd.dss.edge+json; version=2"
        if identity:
            headers["X-Disney-Identity-Operation"] = "refreshToken"
        if token:
            headers["Authorization"] = "Bearer " + token
        return headers

    def _request(self, url, payload, token, playback=False, identity=False):
        headers = self._headers(token, playback, identity)
        if payload is not None:
            headers["Content-Type"] = "application/json"
        try:
            return self.transport(url, payload, headers)
        except DisneyError:
            raise
        except Exception as error:
            _fail("network", method="POST" if payload is not None else "GET", url=redact_url(url), api_message=redact_text(str(error))[:180])

    def _tokens(self, response):
        try:
            token = response["extensions"]["sdk"]["token"]
            access = token["accessToken"]
            refresh = token["refreshToken"]
        except (KeyError, TypeError):
            _fail("token")
        if not access or not refresh:
            _fail("token")
        return access, refresh

    def _tokens_if_present(self, response, access, refresh):
        """Prefer the token LoginSessionCheck returns over the grant token."""
        try:
            token = response["extensions"]["sdk"]["token"]
        except (KeyError, TypeError):
            return access, refresh
        if not isinstance(token, dict):
            return access, refresh
        return token.get("accessToken") or access, token.get("refreshToken") or refresh

    def register(self):
        data = self._request(
            DEVICE_GRAPH,
            {
                "query": REGISTER,
                "variables": {
                    "registerDevice": {
                        "applicationRuntime": "android",
                        "attributes": {
                            "osDeviceIds": [],
                            "manufacturer": "Kodi",
                            "model": "Kodi",
                            "operatingSystem": "Android",
                            "operatingSystemVersion": "14",
                            "brand": "Kodi",
                        },
                        "deviceFamily": "android",
                        "deviceLanguage": "en",
                        "deviceProfile": "tv",
                        "devicePlatformId": "android-tv",
                    }
                },
            },
            CLIENT_KEY,
        )
        access, _refresh = self._tokens(data)
        self._device = access
        return access

    def request_code(self, email):
        if not self._device:
            self.register()
        data = self._request(
            ACCOUNT_GRAPH,
            {
                "operationName": "requestOtp",
                "query": REQUEST_OTP,
                "variables": {"input": {"email": email, "reason": "Login"}},
            },
            self._device,
        )
        try:
            accepted = data["data"]["requestOtp"]["accepted"]
        except (KeyError, TypeError):
            _fail("code")
        if not accepted:
            _fail("code")

    def confirm_code(self, email, code):
        if not self._device:
            _fail("code")
        # Android sends the typed code as a string, including any leading zeros.
        passcode = str(code).strip()
        authenticated = self._request(
            ACCOUNT_GRAPH,
            {
                "operationName": "authenticateWithOtp",
                "query": AUTHENTICATE,
                "variables": {"input": {"email": email, "passcode": passcode}},
            },
            self._device,
        )
        try:
            action = authenticated["data"]["authenticateWithOtp"]
            grant = action.get("actionGrant") or ""
        except (KeyError, TypeError):
            _fail("verify")
        if not grant:
            reason = "Disney+ asked for an extra security check" if action.get("securityAction") else "Disney+ did not return a sign-in grant"
            _fail("verify", api_message=reason)
        login = self._request(
            ACCOUNT_GRAPH,
            {
                "operationName": "loginWithActionGrant",
                "query": ACTION_GRANT,
                "variables": {"input": {"actionGrant": grant}},
            },
            self._device,
        )
        access, refresh = self._tokens(login)
        checked = self._request(
            ACCOUNT_GRAPH,
            {"operationName": "LoginSessionCheck", "query": VERIFY, "variables": {}},
            access,
        )
        access, refresh = self._tokens_if_present(checked, access, refresh)
        self.save_session(access, refresh)
        self._device = None
        return access

    def access_token(self):
        session = self.load_session()
        if not session:
            _fail("session")
        access = session["accessToken"]
        remaining = _token_remaining_ms(access, session.get("expires_at"))
        if remaining is None or remaining > 300000:
            return access
        if remaining <= 0:
            return self._refresh_locked()
        self._refresh_background()
        return access

    def _refresh_background(self):
        """One quiet refresh when the token is inside five minutes. Callers do not wait."""
        with self._refresh_lock:
            busy = self._refresh_scheduled or (self._bg_refresh is not None and self._bg_refresh.is_alive())
            if busy:
                return
            self._refresh_scheduled = True
            self._bg_refresh = threading.Thread(target=self._refresh_quiet, daemon=True)
            self._bg_refresh.start()

    def _refresh_quiet(self):
        try:
            self._refresh_locked()
        except DisneyError:
            return
        finally:
            with self._refresh_lock:
                self._refresh_scheduled = False

    def _refresh_locked(self, force=False, seen=""):
        """One refresh at a time. A waiter uses the token another caller just stored."""
        with self._refresh_lock:
            session = self.load_session() or {}
            access = session.get("accessToken") or ""
            remaining = _token_remaining_ms(access, session.get("expires_at"))
            if force and seen and access and access != seen:
                return access
            if not force and remaining is not None and remaining > 300000:
                return access
            owner = self._refresh_owner
            if owner is not None and owner.is_alive() and owner is not threading.current_thread():
                pass
            else:
                self._refresh_owner = threading.current_thread()
                owner = None
        if owner is not None:
            owner.join(20)
            session = self.load_session() or {}
            return session.get("accessToken") or access
        try:
            new = self.refresh()
            self._refresh_result = new
            return new
        finally:
            with self._refresh_lock:
                if self._refresh_owner is threading.current_thread():
                    self._refresh_owner = None

    def refresh(self):
        session = self.load_session()
        if not session:
            _fail("session")
        data = self._request(
            DEVICE_GRAPH,
            {
                "operationName": "refreshToken",
                "query": REFRESH,
                "variables": {"input": {"refreshToken": session["refreshToken"]}},
            },
            CLIENT_KEY,
            identity=True,
        )
        access, refresh = self._tokens(data)
        checked = self._request(
            ACCOUNT_GRAPH,
            {"operationName": "LoginSessionCheck", "query": VERIFY, "variables": {}},
            access,
        )
        access, refresh = self._tokens_if_present(checked, access, refresh)
        self.save_session(access, refresh)
        return access

    def _authed(self, url, payload=None, playback=False):
        token = self.access_token()
        try:
            return self._request(url, payload, token, playback)
        except DisneyError as error:
            if error.status != 401:
                raise
            fresh = self._refresh_locked(force=True, seen=token)
            if not fresh or fresh == token:
                raise
            return self._request(url, payload, fresh, playback)

    def profiles(self):
        data = self._authed(
            ACCOUNT_GRAPH,
            {"operationName": "AppProfiles", "query": PROFILES, "variables": {}},
        )
        try:
            me = data["data"]["me"]
            account = me["account"]
            rows = account["profiles"]
        except (KeyError, TypeError):
            _fail("profiles")
        session = me.get("activeSession") if isinstance(me.get("activeSession"), dict) else {}
        location = session.get("location") if isinstance(session.get("location"), dict) else {}
        rating = session.get("preferredMaturityRating") if isinstance(session.get("preferredMaturityRating"), dict) else {}
        self._avatar_region = location.get("countryCode") or ""
        maturity = rating.get("impliedMaturityRating")
        if isinstance(maturity, bool):
            self._avatar_maturity = ""
        elif isinstance(maturity, int) or (isinstance(maturity, float) and maturity == int(maturity)):
            self._avatar_maturity = str(int(maturity))
        elif isinstance(maturity, str):
            self._avatar_maturity = maturity
        else:
            self._avatar_maturity = ""
        session_id = session.get("sessionId") or ""
        current = self.load_session()
        if session_id and current:
            self.save_session(current["accessToken"], current["refreshToken"], current.get("profileId") or "", session_id)
        profiles = []
        for row in rows:
            attrs = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
            controls = attrs.get("parentalControls") if isinstance(attrs.get("parentalControls"), dict) else {}
            avatar = attrs.get("avatar") if isinstance(attrs.get("avatar"), dict) else {}
            language = attrs.get("languagePreferences") if isinstance(attrs.get("languagePreferences"), dict) else {}
            profiles.append(
                {
                    "id": row.get("id") or "",
                    "name": row.get("name") or "Profile",
                    "pin": bool(controls.get("isPinProtected")),
                    "avatar_id": avatar.get("id") or "",
                    "language": language.get("appLanguage") or "",
                    "kids": bool(attrs.get("kidsModeEnabled")),
                }
            )
        active = (account.get("activeProfile") or {}).get("id") or ""
        return profiles, active

    def avatar_image(self):
        """Public https avatar. Same batch URL and /scale?width=900 suffix as Smooth-Dis."""
        profiles, active = self.profiles()
        row = None
        for item in profiles:
            if item["id"] == active:
                row = item
                break
        if row is None and profiles:
            row = profiles[0]
        if not row:
            return ""
        avatar_id = row.get("avatar_id") or ""
        language = row.get("language") or ""
        region = self._avatar_region or ""
        maturity = self._avatar_maturity or ""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", avatar_id):
            return ""
        if not re.fullmatch(r"[A-Za-z]{2}", region):
            return ""
        if not re.fullmatch(r"[A-Za-z-]{2,20}", language):
            return ""
        if not re.fullmatch(r"[0-9]{1,6}", maturity):
            return ""
        kids = "true" if row.get("kids") else "false"
        url = (
            "https://disney.api.edge.bamgrid.com/avatar/v1.9/batch?language=%s"
            "&country_code=%s&audience=k-%s,l-true&maturity=%s&avatarIds=%s"
            % (language, region, kids, maturity, avatar_id)
        )
        data = self._authed(url)
        items = (((data.get("data") or {}).get("Avatars") or {}).get("avatars")) or []
        if not isinstance(items, list):
            return ""
        for item in items:
            if not isinstance(item, dict) or item.get("avatarId") != avatar_id:
                continue
            image = _avatar_url(item)
            if image:
                return image
        return ""

    def avatar_map(self, profiles):
        """One batch request for every profile picture. A miss does not hide the chooser."""
        ids = []
        language = ""
        kids = False
        for row in profiles or []:
            avatar_id = (row or {}).get("avatar_id") or ""
            if re.fullmatch(r"[A-Za-z0-9_-]{1,200}", avatar_id) and avatar_id not in ids:
                ids.append(avatar_id)
            if not language and (row or {}).get("language"):
                language = row["language"]
            kids = kids or bool((row or {}).get("kids"))
        if not self._avatar_region or not self._avatar_maturity:
            self.profiles()
        region = self._avatar_region or ""
        maturity = self._avatar_maturity or ""
        if (
            not ids
            or not re.fullmatch(r"[A-Za-z]{2}", region)
            or not re.fullmatch(r"[A-Za-z-]{2,20}", language)
            or not re.fullmatch(r"[0-9]{1,6}", maturity)
        ):
            return {}
        url = (
            "https://disney.api.edge.bamgrid.com/avatar/v1.9/batch?language=%s"
            "&country_code=%s&audience=k-%s,l-true&maturity=%s&avatarIds=%s"
            % (language, region, "true" if kids else "false", maturity, ",".join(ids))
        )
        data = self._authed(url)
        found = {}
        items = (((data.get("data") or {}).get("Avatars") or {}).get("avatars")) or []
        if not isinstance(items, list):
            return {}
        for item in items:
            if not isinstance(item, dict):
                continue
            image = _avatar_url(item)
            if image and item.get("avatarId"):
                found[item["avatarId"]] = image
        return found

    def switch_profile(self, profile_id, pin=None):
        variables = {"input": {"profileId": profile_id}}
        if pin:
            variables["input"]["entryPin"] = pin
        data = self._authed(
            ACCOUNT_GRAPH,
            {"operationName": "switchProfile", "query": SWITCH, "variables": variables},
        )
        access, refresh = self._tokens(data)
        self.save_session(access, refresh, profile_id)
        self._ensured = profile_id
        self._cache.bind(profile_id)

    def ensure_profile(self):
        """Browse uses the profile token, which switchProfile rotates into place."""
        if self._ensured:
            return self._ensured
        session = self.load_session()
        if not session:
            _fail("session")
        if session.get("profileId"):
            self._ensured = session["profileId"]
            self._cache.bind(self._ensured)
            return self._ensured
        profiles, active = self.profiles()
        session = self.load_session() or session
        chosen = active or (profiles[0]["id"] if profiles else "")
        row = None
        for item in profiles:
            if item["id"] == chosen:
                row = item
                break
        if chosen and row and not row.get("pin"):
            self.switch_profile(chosen)
            self._ensured = chosen
            self._cache.bind(self._ensured)
            return chosen
        if chosen:
            self.save_session(session["accessToken"], session["refreshToken"], chosen)
            self._ensured = chosen
            self._cache.bind(self._ensured)
        return chosen

    def prewarm(self):
        """Warm the five hubs together after the profile is known. The window is already up."""
        if self._prewarming:
            return
        self._prewarming = True
        try:
            self.ensure_profile()
            jobs = (
                self._warm_home,
                self.brand_rows,
                self.hulu_studios,
                self.genre_rows,
                self.watchlist_titles,
            )

            def run(fn):
                try:
                    fn()
                except DisneyError:
                    return None

            with ThreadPoolExecutor(max_workers=5) as pool:
                list(pool.map(run, jobs))
        finally:
            self._prewarming = False

    def _warm_home(self):
        found = self.home_rails()
        if found and found[0].get("set_id"):
            self.catalog_page("set", found[0]["set_id"])

    def home_rails(self, force=False):
        self.ensure_profile()
        profile = self._ensured
        page_id = self._cache.deeplink(profile, "home")
        if not page_id:
            link = self._authed(HOME_DEEPLINK)
            try:
                page_id = _browse_page(link["data"]["deeplink"])
            except (KeyError, TypeError):
                _fail("home")
            if not page_id:
                _fail("home")
            self._cache.remember_deeplink(profile, "home", page_id)
        key = (profile, "rails", page_id, 0)
        if not force:
            cached, state = self._cache.lookup(key)
        else:
            cached, state = None, None
        if cached is not None:
            _log_info("Smooth Disney+ cache hit rails")
            if state == "stale":
                threading.Thread(target=self._refresh_home, daemon=True).start()
            return cached["rows"]
        page = self._authed(_page_url(page_id))
        try:
            found = rails(page["data"]["page"])
        except (KeyError, TypeError):
            _fail("home")
        self._cache.put(key, {"rows": found, "next": None})
        return found

    def home_ready(self):
        """True when the first home rail can paint without another request."""
        try:
            self.ensure_profile()
        except DisneyError:
            return False
        page_id = self._cache.deeplink(self._ensured, "home")
        if not page_id:
            return False
        cached, _state = self._cache.lookup((self._ensured, "rails", page_id, 0))
        if not cached or not cached.get("rows"):
            return False
        first = cached["rows"][0]
        if first.get("items"):
            return True
        return bool(first.get("set_id") and self._cache.get((self._ensured, "set", first["set_id"], 0)))

    def home_screen(self):
        """First paint from the page's embedded rail. A set request waits for a scroll."""
        found = self.home_rails()
        if not found:
            _fail("home", api_message="Disney+ did not return a rail.")
        first = found[0]
        if first.get("items"):
            return {"rows": first["items"], "next": first.get("next")}
        if first.get("set_id"):
            return self.catalog_page("set", first["set_id"])
        return {"rows": [], "next": None}

    def _refresh_home(self):
        try:
            self.home_rails(force=True)
        except DisneyError:
            return

    def rail(self, set_id):
        self.ensure_profile()
        data = self._authed(EXPLORE + "/set/%s?limit=40&offset=0" % urllib.parse.quote(set_id, safe=""))
        body = (data.get("data") or {}).get("set") or (data.get("data") or {})
        return titles(body)

    def search(self, query):
        text = (query or "").strip()
        if not text or len(text) > 200:
            _fail("search")
        self.ensure_profile()
        data = self._authed(EXPLORE + "/search?query=" + urllib.parse.quote(text))
        try:
            return titles(data["data"]["page"])
        except (KeyError, TypeError):
            _fail("search")

    def page(self, page_id):
        self.ensure_profile()
        data = self._authed(_page_url(page_id))
        try:
            body = data["data"]["page"]
        except (KeyError, TypeError):
            _fail("page")
        found = titles(body)
        return found or rails(body)

    def browse_ref(self, kind, ref_id, offset=0):
        """Open a page, set, season, or deeplink the way DisneyAuth.browse does."""
        return self.catalog_page(kind, ref_id, offset)["rows"]

    def catalog_page(self, kind, ref_id, offset=0, force=False):
        """One provider page. Later pages stay on the cursor instead of blocking the screen."""
        self.ensure_profile()
        profile = self._ensured
        kind = kind or ""
        ref_id = ref_id or ""
        offset = int(offset or 0)
        if kind == "deeplink":
            page_id = self._cache.deeplink(profile, ref_id)
            if not page_id:
                link = self._authed(
                    EXPLORE + "/deeplink?refId=%s&refIdType=deeplinkId&action=browse" % urllib.parse.quote(ref_id)
                )
                page_id = _browse_page((link.get("data") or {}).get("deeplink") or {})
                if not page_id:
                    _fail("catalog_deeplink", api_message="Disney+ did not return a page for that link.")
                self._cache.remember_deeplink(profile, ref_id, page_id)
            kind, ref_id, offset = "page", page_id, 0
        key = (profile, kind, ref_id, offset)
        if not force:
            cached, state = self._cache.lookup(key)
            if cached is not None:
                _log_info("Smooth Disney+ cache hit %s %s" % (kind, ref_id))
                if state == "stale":
                    threading.Thread(
                        target=self._refresh_page, args=(kind, ref_id, offset), daemon=True
                    ).start()
                return cached
        if kind == "page":
            data = self._authed(_page_url(ref_id))
            body = (data.get("data") or {}).get("page") or {}
        elif kind == "set":
            data = self._authed(
                EXPLORE + "/set/%s?limit=40&offset=%s" % (urllib.parse.quote(ref_id, safe=""), offset)
            )
            body = (data.get("data") or {}).get("set") or {}
        elif kind == "season":
            data = self._authed(
                EXPLORE + "/season/%s?limit=40&offset=%s" % (urllib.parse.quote(ref_id, safe=""), offset)
            )
            body = (data.get("data") or {}).get("season") or (data.get("data") or {})
        else:
            _fail("catalog_browse", api_message="That catalog link is not a Disney page.")
        seasons = _season_rows(body)
        rows = seasons or titles(body) or rails(body)
        paging = body.get("pagination") if isinstance(body.get("pagination"), dict) else {}
        item_count = len(body.get("items")) if isinstance(body.get("items"), list) else 0
        nxt = None
        if kind in ("set", "season") and isinstance(paging.get("hasMore"), bool) and paging.get("hasMore"):
            if item_count <= 0:
                _fail("catalog_browse", api_message="Disney declared another page without items.")
            nxt = {"kind": kind, "ref": ref_id, "offset": offset + item_count}
        result = {"rows": rows, "next": nxt}
        self._cache.put(key, result)
        return result

    def _refresh_page(self, kind, ref_id, offset):
        token = (kind, ref_id, int(offset or 0))
        with self._cache._lock:
            if token in self._refreshing:
                return
            self._refreshing.add(token)
        try:
            self.catalog_page(kind, ref_id, offset, force=True)
        except DisneyError:
            return
        finally:
            with self._cache._lock:
                self._refreshing.discard(token)

    def collect_set(self, set_id, pages=25):
        """Follow pagination.hasMore the way Smooth-Dis walks a studio set, up to 25 pages."""
        offset = 0
        rows = []
        seen = set()
        for _ in range(pages):
            page = self.catalog_page("set", set_id, offset)
            for row in page["rows"]:
                key = row.get("resource_id") or row.get("page_id") or row.get("set_id") or row.get("title")
                if key not in seen:
                    seen.add(key)
                    rows.append(row)
            nxt = page["next"]
            if not nxt or nxt.get("offset") == offset:
                break
            offset = nxt["offset"]
        return rows

    def browse_feed(self, sources, limit=40):
        """Merge movie and series collections until LIMIT titles, keeping a cursor for the rest."""
        pending = [dict(source) for source in sources or []]
        visited = set()
        rows = []
        seen = set()
        while pending and len(rows) < limit:
            source = pending.pop(0)
            fingerprint = "%s:%s:%s" % (source.get("kind"), source.get("ref"), int(source.get("offset") or 0))
            if fingerprint in visited:
                continue
            visited.add(fingerprint)
            if len(visited) > 2000 or len(pending) > 1000:
                _fail("catalog_feed", api_message="That genre feed is larger than Disney allows.")
            page = self.catalog_page(source.get("kind"), source.get("ref"), source.get("offset") or 0)
            for row in page["rows"]:
                if row.get("set_id") and row.get("items"):
                    for item in row["items"]:
                        key = item.get("resource_id") or item.get("page_id") or item.get("title")
                        if key not in seen:
                            seen.add(key)
                            rows.append(item)
                            if len(rows) >= limit:
                                break
                    if row.get("next") and len(rows) < limit:
                        pending.append(row["next"])
                    continue
                if row.get("set_id") and not row.get("resource_id"):
                    pending.append({"kind": "set", "ref": row["set_id"], "offset": 0})
                    continue
                key = row.get("resource_id") or row.get("page_id") or row.get("title")
                if key not in seen:
                    seen.add(key)
                    rows.append(row)
                    if len(rows) >= limit:
                        break
            if page["next"]:
                pending.append(page["next"])
        return {"rows": rows, "next": {"feed": pending} if pending else None}

    def genre_rows(self):
        """One row per genre, combining the movies and series collections that share its name."""
        buckets = {}
        order = []
        for ref in ("movies", "series"):
            for row in self.browse_ref("deeplink", ref):
                kind, ident = _row_target(row)
                if not kind or not ident:
                    continue
                key = _category_key(row.get("title") or "")
                if not key or key == "genres":
                    continue
                bucket = buckets.setdefault(key, {"title": row.get("title") or key, "sources": []})
                if key not in order:
                    order.append(key)
                source = {"kind": kind, "ref": ident, "offset": 0}
                if source not in bucket["sources"]:
                    bucket["sources"].append(source)
        rows = []
        for key in order:
            bucket = buckets[key]
            sources = bucket["sources"]
            if len(sources) == 1:
                row = {"title": bucket["title"]}
                row[{"set": "set_id", "page": "page_id", "deeplink": "deeplink_id", "season": "season_id"}[sources[0]["kind"]]] = sources[0]["ref"]
            else:
                row = {"title": bucket["title"], "feed": sources}
            rows.append(row)
        return rows

    def continue_watching(self):
        """Provider Continue Watching, or this device's unfinished plays when Disney cannot be reached."""
        return self.continue_page()["rows"]

    def continue_page(self):
        try:
            matches = [row for row in self.home_rails() if (row.get("title") or "").strip().lower() == "continue watching"]
            if not matches:
                return {"rows": self._merge_continue([]), "next": None}
            self._cache.remember_deeplink(self._ensured, "continue", matches[0]["set_id"])
            if matches[0].get("items"):
                return {"rows": self._merge_continue(matches[0]["items"]), "next": matches[0].get("next")}
            page = self.catalog_page("set", matches[0]["set_id"])
            page["rows"] = self._merge_continue(page["rows"])
            return page
        except DisneyError:
            return {"rows": self.local_continue(), "next": None}

    def local_continue(self):
        session = self.load_session() or {}
        profile_id = session.get("profileId") or ""
        store = self._progress_store()
        history = (store.get("history") or {}).get(profile_id) or []
        positions = (store.get("positions") or {}).get(profile_id) or {}
        rows = []
        for item in history:
            if not isinstance(item, dict):
                continue
            state = positions.get(item.get("resource_id") or "")
            if not isinstance(state, dict):
                continue
            if int(state.get("position") or 0) > 0 and not state.get("completed"):
                rows.append(dict(item))
        return rows

    def watchlist_titles(self):
        rows = self.browse_ref("deeplink", "watchlist")
        inline = _use_inline(rows)
        if inline is not None:
            return inline["rows"]
        return self.catalog_page("set", rows[0]["set_id"])["rows"]

    def brand_rows(self):
        """The published Brands set Smooth-Dis menus() browses, with each brand's own action."""
        rows = self.browse_ref("set", BRAND_SET)
        names = ("Disney", "Pixar", "Marvel", "Star Wars", "National Geographic", "The Simpsons")
        chosen = []
        for name in names:
            for row in rows:
                label = (row.get("title") or "").strip().lower()
                if label == name.lower() or (name == "Disney" and label == "disney+"):
                    picked = dict(row)
                    picked["title"] = name
                    chosen.append(picked)
                    break
        for row in rows:
            if not (row.get("set_id") or row.get("page_id") or row.get("deeplink_id")):
                continue
            if any(row.get("set_id") and row.get("set_id") == item.get("set_id") for item in chosen):
                continue
            if any(row.get("page_id") and row.get("page_id") == item.get("page_id") for item in chosen):
                continue
            chosen.append(row)
        if not chosen:
            _fail("catalog_menus", api_message="Disney+ did not return brand collections.")
        return chosen

    def hulu_studios(self):
        target = self._named_target("Hulu")
        rows = self.browse_ref(target["kind"], target["ref"])
        studios = []
        for row in rows:
            label = (row.get("title") or "").lower().replace("&", "and")
            label = " ".join(label.split())
            if label == "studios and networks" and row.get("set_id"):
                studios.append(row)
        if len(studios) != 1:
            if rows and not studios:
                return rows
            _fail(
                "catalog_hulu_studios",
                api_message="Hulu did not return its studios collection." if not studios else "Hulu returned more than one studios collection.",
            )
        if studios[0].get("items"):
            return studios[0]["items"]
        return self.catalog_page("set", studios[0]["set_id"])["rows"]

    def espn_titles(self):
        target = self._named_target("ESPN")
        return self.browse_ref(target["kind"], target["ref"])

    def _named_target(self, label):
        for row in self._navigation_rows():
            if (row.get("title") or "").lower() == label.lower() and (row.get("kind") and row.get("ref")):
                return row
        for row in self.brand_rows():
            if (row.get("title") or "").lower() == label.lower():
                kind, ref = _row_target(row)
                if kind and ref:
                    return {"title": row["title"], "kind": kind, "ref": ref}
        if label == "Watchlist":
            return {"title": label, "kind": "deeplink", "ref": "watchlist"}
        _fail("catalog_navigation", api_message="%s is not available for this profile." % label)

    def _navigation_rows(self):
        self.ensure_profile()
        key = (self._ensured, "globalNav", "nav", 0)
        cached, state = self._cache.lookup(key)
        if cached is not None:
            _log_info("Smooth Disney+ cache hit globalNav")
            if state == "stale":
                threading.Thread(target=self._refresh_nav, daemon=True).start()
            return cached["rows"]
        data = self._authed(EXPLORE + "/globalNav")
        found = []
        _scan_nav(data, found, 0)
        self._cache.put(key, {"rows": found, "next": None})
        return found

    def _refresh_nav(self):
        try:
            self.ensure_profile()
            data = self._authed(EXPLORE + "/globalNav")
            found = []
            _scan_nav(data, found, 0)
            self._cache.put((self._ensured, "globalNav", "nav", 0), {"rows": found, "next": None})
        except DisneyError:
            return

    def save_watchlist(self, page_info, action_info, add=True):
        """POST the same watchlist envelope Smooth-Dis sends. No local fake list."""
        self.ensure_profile()
        session = self.load_session() or {}
        if not session.get("sessionId"):
            self.profiles()
            session = self.load_session() or {}
        session_id = session.get("sessionId") or ""
        profile_id = session.get("profileId") or ""
        if not session_id or not profile_id or page_info is None or action_info is None:
            _fail("watchlist_update", api_message="Disney did not return the watchlist action.")
        moment = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        event = {
            "data": {
                "action_info_block": action_info,
                "page_info_block": page_info,
                "event_type": "add" if add else "remove",
                "event_occurred_timestamp": moment,
            },
            "datacontenttype": "application/json;charset=utf-8",
            "subject": "sessionId=%s,profileId=%s" % (session_id, profile_id),
            "source": "urn:dss:source:sdk:android:google:tv",
            "type": "urn:dss:event:cs:user-content-actions:preference:v1:watchlist",
            "schemaurl": "https://github.bamtech.co/schema-registry/schema-registry-client-signals/blob/series/0.X.X/smithy/dss/cs/event/user-content-actions/preference/v1/watchlist.smithy",
            "id": str(uuid.uuid4()),
            "time": moment,
        }
        headers = {
            "Authorization": "Bearer " + self.access_token(),
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        try:
            result = self.transport("https://disney.api.edge.bamgrid.com/envelope", [event], headers)
        except DisneyError:
            raise
        except Exception as error:
            _fail("watchlist_update", api_message=redact_text(str(error))[:180])
        self._cache.invalidate(profile_id, "watchlist")
        return result

    def playback(self, resource_id):
        self.ensure_profile()
        scenario = "ctr-high" if self.quality == "high" else "ctr-regular"
        attributes = {
            "codecs": {"supportsMultiCodecMaster": False},
            "protocol": "HTTPS",
            "frameRates": [60],
            "assetInsertionStrategy": "SGAI",
            "playbackInitializationContext": "ONLINE",
        }
        if scenario == "ctr-regular":
            attributes["resolution"] = {"max": ["1280x720"]}
        data = self._authed(
            "https://disney.playback.edge.bamgrid.com/v7/playback/" + scenario,
            {"playbackId": resource_id, "playback": {"attributes": attributes}},
            playback=True,
        )
        try:
            manifest = data["stream"]["sources"][0]["complete"]["url"]
        except (KeyError, IndexError, TypeError):
            _fail("playback")
        if not manifest.startswith("https://"):
            _fail("playback")
        telemetry = ((data.get("tracking") or {}).get("telemetry") or {}) if isinstance(data.get("tracking"), dict) else {}
        return {
            "manifest": manifest,
            "license": LICENSE_URL,
            "access": self.access_token(),
            "media_id": telemetry.get("mediaId") or "",
            "fguid": telemetry.get("fguid") or "",
            "resource_id": resource_id,
            "milestones": parse_milestones(data),
        }

    def saved_position(self, resource_id):
        """Unfinished position on this device, in milliseconds. A watched title starts over."""
        state = self.progress_for(resource_id)
        if not isinstance(state, dict) or state.get("watched") or state.get("completed"):
            return 0
        if state.get("position_ms"):
            return int(state["position_ms"])
        return int(state.get("position") or 0) * 1000

    def progress_for(self, resource_id):
        session = self.load_session() or {}
        profile_id = session.get("profileId") or ""
        if not profile_id or not resource_id:
            return None
        state = ((self._progress_store().get("positions") or {}).get(profile_id) or {}).get(resource_id)
        return state if isinstance(state, dict) else None

    def remember_progress(self, resource_id, position_ms, duration_ms, ended=False, row=None):
        """Keep a position on this device. Watched means the film ended or passed 90 percent."""
        session = self.load_session() or {}
        profile_id = session.get("profileId") or ""
        if not profile_id or not resource_id or position_ms < 0 or duration_ms <= 0:
            return
        store = self._progress_store()
        positions = store.setdefault("positions", {}).setdefault(profile_id, {})
        positions[resource_id] = progress_record(position_ms, duration_ms, ended)
        if isinstance(row, dict) and row.get("title"):
            history = store.setdefault("history", {}).setdefault(profile_id, [])
            history = [item for item in history if item.get("resource_id") != resource_id]
            history.insert(0, {key: row.get(key) for key in ("title", "resource_id", "page_id", "art", "poster")})
            store["history"][profile_id] = history[:40]
        self._write_progress_store(store)
        self._cache.invalidate(profile_id, "home")
        self._cache.invalidate(profile_id, "continue")

    def report_progress(self, media_id, fguid, position_ms):
        """POST Smooth-Dis's stream-sample to /telemetry. 404 and 410 keep the local position."""
        if not media_id or not fguid:
            return False
        if time.time() < self._progress_retry_at:
            return False
        sample = {
            "server": {"fguid": fguid, "mediaId": media_id},
            "client": {
                "event": "urn:bamtech:api:stream-sample",
                "timestamp": str(int(time.time() * 1000)),
                "play_head": max(0, int(position_ms / 1000)),
            },
        }
        headers = {
            "Authorization": "Bearer " + self.access_token(),
            "Content-Type": 'application/json; event="urn:bamtech:api:batch"; version=1',
            "User-Agent": USER_AGENT,
            "X-Application-Version": PROVIDER_VERSION,
            "Accept": "*/*",
            "x-bamtech-event-transport-timestamp": str(int(time.time() * 1000)),
        }
        try:
            self.transport("https://disney.api.edge.bamgrid.com/telemetry", [sample], headers)
        except DisneyError as error:
            if error.status in (404, 410):
                self._progress_retry_at = time.time() + 15 * 60
                return False
            raise
        return True

    def report_progress_async(self, media_id, fguid, position_ms):
        """Telemetry never blocks pause or stop. A 404 or 410 backs off for 15 minutes."""

        def run():
            try:
                self.report_progress(media_id, fguid, position_ms)
            except DisneyError:
                return

        threading.Thread(target=run, daemon=True).start()

    def prefetch_page(self, page_id):
        """Warm one title page. Cached and in-flight ids are not requested again."""
        if not page_id:
            return False
        try:
            self.ensure_profile()
        except DisneyError:
            return False
        if self._cache.get((self._ensured, "page", page_id, 0)):
            return False
        with self._prefetch_lock:
            if page_id in self._prefetching:
                return False
            self._prefetching.add(page_id)

        def run():
            try:
                self.catalog_page("page", page_id)
            except DisneyError:
                return
            finally:
                with self._prefetch_lock:
                    self._prefetching.discard(page_id)

        threading.Thread(target=run, daemon=True).start()
        return True

    def prefetch_art(self, urls):
        return self._art.submit(urls)

    def load_track_prefs(self):
        session = self.load_session() or {}
        profile_id = session.get("profileId") or ""
        store = _read_json(self.profile / "track_prefs.json")
        row = (store.get("profiles") or {}).get(profile_id) if profile_id else {}
        if not isinstance(row, dict):
            row = {}
        return {
            "audio": row.get("audio") or "",
            "subtitle": row.get("subtitle") or "",
            "enabled": bool(row.get("enabled")),
        }

    def save_track_prefs(self, audio, subtitle, enabled):
        session = self.load_session() or {}
        profile_id = session.get("profileId") or ""
        if not profile_id:
            return
        path = self.profile / "track_prefs.json"
        store = _read_json(path)
        profiles = store.get("profiles") if isinstance(store.get("profiles"), dict) else {}
        profiles[profile_id] = {
            "audio": audio or "",
            "subtitle": subtitle or "",
            "enabled": bool(enabled),
        }
        self.profile.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"profiles": profiles}), encoding="utf-8")

    def _merge_continue(self, remote):
        local = self.local_continue()
        seen = {row.get("resource_id") for row in local if row.get("resource_id")}
        rows = list(local)
        for row in remote or []:
            if row.get("resource_id") in seen:
                continue
            rows.append(row)
        return rows

    def _progress_path(self):
        return self.profile / "progress.json"

    def _progress_store(self):
        path = self._progress_path()
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def _write_progress_store(self, store):
        self.profile.mkdir(parents=True, exist_ok=True)
        self._progress_path().write_text(json.dumps(store), encoding="utf-8")


def license_key(plan):
    """Header string inputstream.adaptive sends with the Widevine challenge."""
    headers = "&".join(
        [
            "Authorization=Bearer %s" % plan["access"],
            "Content-Type=application/octet-stream",
            "X-Application-Version=%s" % PROVIDER_VERSION,
        ]
    )
    return "%s|%s|R{SSM}|" % (plan["license"], headers)


def _category_key(label):
    key = " ".join((label or "").strip().lower().split())
    if key in ("action/adventure", "action & adventure", "action and adventure"):
        return "action/adventure"
    return key


def _jwt_exp(token):
    """Unix expiry from a JWT, 0 when the payload is unreadable, None when it is not a JWT."""
    parts = (token or "").split(".")
    if len(parts) != 3:
        return None
    try:
        pad = "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + pad))
        return int(payload.get("exp") or 0)
    except (ValueError, TypeError):
        return 0


def _token_remaining_ms(token, expires_at=None):
    """Milliseconds until expiry. None means the token has no readable clock."""
    expiry = None
    if expires_at not in (None, ""):
        try:
            expiry = float(expires_at)
        except (TypeError, ValueError):
            expiry = None
        if expiry is not None:
            if expiry < 1000000000000:
                expiry *= 1000
    if expiry is None:
        exp = _jwt_exp(token)
        if exp is None:
            return None
        expiry = exp * 1000
    return expiry - time.time() * 1000


def _token_fresh(token):
    """True when the access token is more than five minutes from expiry."""
    remaining = _token_remaining_ms(token)
    if remaining is None:
        return True
    return remaining > 300000


def _read_json(path):
    if not path or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


_MILESTONE_START = {
    "intro": ("intro_start", "ffei"),
    "recap": ("recap_start", "ffec"),
}
_MILESTONE_END = {
    "intro": ("intro_end", "lfei"),
    "recap": ("recap_end", "lfec"),
}
_UP_NEXT_NAMES = ("up_next", "credits_start", "ffcr")


def parse_milestones(node):
    """Intro, recap, and up-next from named milestones or BAMGrid editorial codes."""
    marks = {}

    def add(name, value):
        key = (name or "").strip().lower().replace("-", "_").replace(" ", "_")
        if not key:
            return
        try:
            millis = int(value)
        except (TypeError, ValueError):
            return
        if millis < 0:
            return
        marks.setdefault(key, []).append(millis)

    def walk(current, depth):
        if depth > 8:
            return
        if isinstance(current, dict):
            label = ""
            for key in ("milestoneType", "type", "label", "name"):
                if isinstance(current.get(key), str):
                    label = current[key]
                    break
            if label:
                for key in ("startMillis", "offsetMillis", "time", "offset"):
                    if key in current and not isinstance(current.get(key), (dict, list)):
                        add(label, current.get(key))
                nested = current.get("milestoneTime")
                if isinstance(nested, list):
                    for child in nested:
                        if isinstance(child, dict):
                            for key in ("startMillis", "offsetMillis"):
                                if key in child:
                                    add(label, child.get(key))
                        elif isinstance(child, (int, float)):
                            add(label, child)
            for key, value in current.items():
                if not isinstance(key, str):
                    continue
                normal = key.strip().lower().replace("-", "_")
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    add(normal, value)
                elif isinstance(value, dict) and normal in ("intro", "recap", "up_next", "credits"):
                    if "startMillis" in value:
                        add(normal + "_start" if normal in ("intro", "recap") else normal, value.get("startMillis"))
                    if "endMillis" in value:
                        add(normal + "_end", value.get("endMillis"))
            for value in current.values():
                if isinstance(value, (dict, list)):
                    walk(value, depth + 1)
        elif isinstance(current, list):
            for child in current:
                walk(child, depth + 1)

    walk(node, 0)

    def window(kind):
        starts = []
        ends = []
        for name in _MILESTONE_START[kind]:
            starts.extend(marks.get(name, []))
        for name in _MILESTONE_END[kind]:
            ends.extend(marks.get(name, []))
        if not ends:
            return None
        start = min(starts) if starts else 0
        later = [item for item in ends if item > start]
        end = min(later) if later else None
        if end is None:
            return None
        return (start, end)

    up = []
    for name in _UP_NEXT_NAMES:
        up.extend(marks.get(name, []))
    return {"intro": window("intro"), "recap": window("recap"), "up_next": min(up) if up else None}


class PlaybackGuide(object):
    """Skip Intro, Skip Recap, and Up Next from one playback timeline."""

    def __init__(self, milestones, auto_skip=False, auto_next=False):
        self.milestones = milestones or {}
        self.auto_skip = bool(auto_skip)
        self.auto_next = bool(auto_next)
        self._seen = set()

    def consider(self, position_ms, has_next=False, ended=False):
        position = int(position_ms or 0)
        if not ended:
            for name, action, label in (
                ("intro", "skip_intro", "Skip Intro"),
                ("recap", "skip_recap", "Skip Recap"),
            ):
                span = self.milestones.get(name)
                if not span or name in self._seen:
                    continue
                start, end = span
                if start <= position < end:
                    self._seen.add(name)
                    return {"action": action, "seek_ms": end, "auto": self.auto_skip, "label": label}
        if has_next and "up_next" not in self._seen:
            up = self.milestones.get("up_next")
            if ended or (up is not None and position >= up):
                self._seen.add("up_next")
                return {"action": "up_next", "seek_ms": None, "auto": self.auto_next, "label": "Up Next"}
        return None


def choose_tracks(audio, subtitles, prefs):
    """Pick saved audio, full subtitles, or a forced subtitle when dialogue is foreign."""
    prefs = prefs or {}
    wanted_audio = (prefs.get("audio") or "").lower()
    wanted_sub = (prefs.get("subtitle") or "").lower()
    enabled = bool(prefs.get("enabled"))
    audio_index = None
    chosen_audio = ""
    for stream in audio or []:
        language = (stream.get("language") or "").lower()
        if wanted_audio and (language == wanted_audio or language.startswith(wanted_audio[:2])):
            audio_index = stream.get("index")
            chosen_audio = language
            break
    if audio_index is None and audio:
        chosen_audio = (audio[0].get("language") or "").lower()
    subtitle_index = None
    show = False
    if enabled and wanted_sub:
        for stream in subtitles or []:
            language = (stream.get("language") or "").lower()
            if stream.get("forced"):
                continue
            if language == wanted_sub or language.startswith(wanted_sub[:2]):
                subtitle_index = stream.get("index")
                show = True
                break
    elif not enabled and wanted_audio and (audio_index is not None or chosen_audio.startswith(wanted_audio[:2])):
        for stream in subtitles or []:
            if stream.get("forced"):
                subtitle_index = stream.get("index")
                show = True
                break
    return {"audio_index": audio_index, "subtitle_index": subtitle_index, "show": show}


def prefs_from_active(audio, subtitles, audio_index, subtitle_index, showing):
    """Remember the active languages. A forced subtitle does not turn full subtitles on."""
    chosen_audio = ""
    for stream in audio or []:
        if stream.get("index") == audio_index:
            chosen_audio = stream.get("language") or ""
            break
    chosen_sub = None
    for stream in subtitles or []:
        if stream.get("index") == subtitle_index:
            chosen_sub = stream
            break
    enabled = bool(showing and chosen_sub and not chosen_sub.get("forced"))
    return {
        "audio": chosen_audio,
        "subtitle": (chosen_sub.get("language") or "") if enabled else "",
        "enabled": enabled,
    }


def next_in_season(rows, resource_id):
    rows = rows or []
    for index, row in enumerate(rows):
        if row.get("resource_id") == resource_id and index + 1 < len(rows):
            nxt = rows[index + 1]
            if nxt.get("resource_id"):
                return nxt
    return None


def normalize_streams(raw):
    found = []
    for index, item in enumerate(raw or []):
        if isinstance(item, str):
            found.append({"index": index, "language": item, "forced": False})
        elif isinstance(item, dict):
            found.append(
                {
                    "index": item.get("index", index),
                    "language": item.get("language") or item.get("name") or "",
                    "forced": bool(item.get("forced") or item.get("isforced")),
                }
            )
    return found


def _page_url(page_id):
    return EXPLORE + "/page/%s?disableSmartFocus=true&limit=20&enhancedContainersLimit=20" % urllib.parse.quote(page_id, safe="")


def _row_target(row):
    for kind, key in (("set", "set_id"), ("season", "season_id"), ("page", "page_id"), ("deeplink", "deeplink_id")):
        if row.get(key):
            return kind, row[key]
    return "", ""


_NAV_NAMES = {
    "for you": "For You",
    "home": "For You",
    "hulu": "Hulu",
    "espn": "ESPN",
    "watchlist": "Watchlist",
    "continue watching": "Continue Watching",
    "disney+": "Disney+",
}


def _nav_label(node, depth=0):
    if depth > 2 or not isinstance(node, dict):
        return ""
    for key in ("title", "label", "text", "name", "displayText"):
        value = node.get(key)
        if isinstance(value, str):
            mapped = _NAV_NAMES.get(value.strip().lower())
            if mapped:
                return mapped
        elif isinstance(value, dict):
            found = _nav_label(value, depth + 1)
            if found:
                return found
    visuals = node.get("visuals")
    if isinstance(visuals, dict) and depth < 2:
        return _nav_label(visuals, depth + 1)
    return ""


def _nav_target(node, depth=0):
    if depth > 4 or not isinstance(node, dict):
        return None
    actions = node.get("actions")
    if isinstance(actions, list):
        for action in actions:
            if not isinstance(action, dict):
                continue
            if action.get("type") == "browse" and action.get("pageId"):
                return "page", action["pageId"]
            if action.get("deeplinkId"):
                return "deeplink", action["deeplinkId"]
    if isinstance(node.get("deeplinkId"), str) and node.get("deeplinkId"):
        return "deeplink", node["deeplinkId"]
    if node.get("pageId") and node.get("type") in ("browse", "navigate"):
        return "page", node["pageId"]
    for value in node.values():
        if isinstance(value, dict):
            found = _nav_target(value, depth + 1)
            if found:
                return found
        elif isinstance(value, list):
            for child in value[:40]:
                if isinstance(child, dict):
                    found = _nav_target(child, depth + 1)
                    if found:
                        return found
    return None


def _scan_nav(node, found, depth):
    if depth > 8:
        return
    if isinstance(node, dict):
        label = _nav_label(node)
        target = _nav_target(node)
        if label and target and all(item.get("title") != label for item in found):
            found.append({"title": label, "kind": target[0], "ref": target[1]})
        for value in node.values():
            _scan_nav(value, found, depth + 1)
    elif isinstance(node, list):
        for child in node:
            _scan_nav(child, found, depth + 1)


def _season_rows(node):
    found = []

    def walk(current, depth):
        if depth > 6 or not isinstance(current, dict) or len(found) >= 40:
            return
        if current.get("type") == "episodes":
            for season in current.get("seasons") or []:
                if not isinstance(season, dict) or not season.get("id"):
                    continue
                visuals = season.get("visuals") if isinstance(season.get("visuals"), dict) else {}
                found.append(
                    {
                        "title": _text(visuals, "title", "name") or "Season",
                        "season_id": season["id"],
                        "art": _artwork(season),
                        "poster": _poster(season),
                    }
                )
            return
        for key in ("containers", "items"):
            children = current.get(key)
            if isinstance(children, list):
                for child in children:
                    walk(child, depth + 1)

    walk(node, 0)
    return found


def _save_blocks(node):
    if not isinstance(node, dict) or node.get("infoBlock") is None:
        return None, None
    actions = node.get("actions")
    if not isinstance(actions, list):
        return None, None
    for action in actions:
        if isinstance(action, dict) and action.get("type") == "modifySaves" and action.get("infoBlock") is not None:
            return node.get("infoBlock"), action.get("infoBlock")
    return None, None


def _browse_page(node):
    actions = node.get("actions") if isinstance(node, dict) else None
    if not isinstance(actions, list):
        return ""
    for action in actions:
        if isinstance(action, dict) and action.get("type") == "browse" and action.get("pageId"):
            return action["pageId"]
    return ""


def _text(node, *keys):
    if not isinstance(node, dict):
        return ""
    for key in keys:
        value = node.get(key)
        found = _text_value(value)
        if found:
            return found
    return ""


def _text_value(value):
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, dict):
        for inner in ("full", "medium", "brief", "text"):
            found = _text_value(value.get(inner))
            if found:
                return found
    return ""


def _exclusion(value):
    key = "".join(ch for ch in str(value or "").lower() if ch.isalnum())
    if key in ("short", "shorts", "shortfilm", "shortfilms", "shortform"):
        return "short"
    if key in ("trailer", "trailers"):
        return "trailer"
    return ""


def _media_kind(node):
    """Disney's own type fields. Runtime never hides a title."""
    visuals = node.get("visuals") if isinstance(node.get("visuals"), dict) else {}
    meta = visuals.get("metastringParts") if isinstance(visuals.get("metastringParts"), dict) else {}
    for obj in (node, visuals):
        if not isinstance(obj, dict):
            continue
        for field in ("type", "contentType", "programType", "entityType", "mediaType"):
            marked = _exclusion(obj.get(field))
            if marked:
                return marked
    genres = meta.get("genres") if isinstance(meta.get("genres"), dict) else {}
    for value in genres.get("values") or []:
        marked = _exclusion(value if isinstance(value, str) else "")
        if marked:
            return marked
    badges = visuals.get("badges") if isinstance(visuals.get("badges"), dict) else {}
    for slot in ("slot1", "slot2", "slot3"):
        badge = badges.get(slot) if isinstance(badges.get(slot), dict) else {}
        for field in ("brief", "full", "displayTextTts"):
            marked = _exclusion(badge.get(field))
            if marked:
                return marked
    if visuals.get("episodeTitle"):
        return "episode"
    if "runtime" in meta:
        return "movie"
    if meta:
        return "series"
    return "title"


def _logo(node):
    visuals = node.get("visuals") if isinstance(node.get("visuals"), dict) else {}
    artwork = visuals.get("artwork") if isinstance(visuals.get("artwork"), dict) else {}
    standard = artwork.get("standard") if isinstance(artwork.get("standard"), dict) else {}
    for source in (standard, artwork):
        for key in ("title_treatment", "logo", "watermark"):
            found = _first_https(source.get(key))
            if found:
                return _size_art(found, 500, "png")
    return ""


def keep_row(row, fmt="all"):
    """All / TV / Movies. Shorts and trailers are hidden. A short movie is kept."""
    kind = (row or {}).get("media_kind") or "title"
    if kind in ("short", "trailer"):
        return False
    if fmt == "tv":
        return kind in ("series", "episode")
    if fmt == "movies":
        return kind == "movie"
    return True


def _runtime_ms(node):
    meta = ((node.get("visuals") or {}).get("metastringParts") or {})
    runtime = (meta.get("runtime") or {}) if isinstance(meta, dict) else {}
    value = runtime.get("runtimeMs") if isinstance(runtime, dict) else None
    if isinstance(value, (int, float)) and value > 0:
        return int(value)
    return 0


def left_label(progress, duration_ms=0):
    """Continue Watching's remaining clock. Unknown progress stays blank."""
    if progress is None or progress == "":
        return ""
    try:
        percent = float(progress)
    except (TypeError, ValueError):
        return ""
    if percent >= 100:
        return "Watched"
    duration = int(duration_ms or 0)
    if duration <= 0:
        return ""
    left = max(0, duration - int(duration * percent / 100.0))
    mark = "~" if 0 < percent < 100 else ""
    return "%s%s left" % (mark, _clock(left))


def watch_label(progress, duration_ms=0):
    """Smooth-Dis 0.7.6 clocks. Percentage-only times are estimates."""
    if progress is None or progress == "":
        return ""
    try:
        percent = float(progress)
    except (TypeError, ValueError):
        return ""
    if percent >= 100:
        return "Watched"
    if percent <= 0:
        return "Unwatched"
    duration = int(duration_ms or 0)
    if duration > 0:
        played = int(duration * percent / 100.0)
        left = max(0, duration - played)
        return "~%s played  ·  ~%s left" % (_clock(played), _clock(left))
    shown = int(percent) if percent == int(percent) else percent
    return "%s%% watched" % shown


def _as_int(value):
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, (int, float)) and value > 0:
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    if isinstance(value, dict):
        for key in ("episodeNumber", "seasonNumber", "number", "text", "value"):
            found = _as_int(value.get(key))
            if found:
                return found
    return 0


def _episode_fields(node):
    """Disney stores these on visuals, and sometimes under metastringParts."""
    visuals = node.get("visuals") if isinstance(node, dict) and isinstance(node.get("visuals"), dict) else {}
    meta = visuals.get("metastringParts") if isinstance(visuals.get("metastringParts"), dict) else {}
    episode = (
        _as_int(visuals.get("episodeNumber"))
        or _as_int(meta.get("episodeNumber"))
        or _as_int(node.get("episodeNumber") if isinstance(node, dict) else 0)
    )
    season = (
        _as_int(visuals.get("seasonNumber"))
        or _as_int(meta.get("seasonNumber"))
        or _as_int(node.get("seasonNumber") if isinstance(node, dict) else 0)
    )
    return season, episode


def episode_label(title, episode=0, season=0, index=None):
    """E1 · Title, or S1 E1 · Title when the season number is known."""
    number = int(episode or 0)
    if number <= 0 and index is not None:
        number = int(index) + 1
    title = title or "Episode"
    if int(season or 0) > 0 and number > 0:
        return "S%s E%s · %s" % (int(season), number, title)
    if number > 0:
        return "E%s · %s" % (number, title)
    return title


def season_step(index, count, delta):
    """Up on the first season and Down on the last season stay put."""
    count = int(count or 0)
    if count <= 0:
        return 0
    index = max(0, min(int(index or 0), count - 1))
    nxt = index + int(delta or 0)
    if nxt < 0 or nxt >= count:
        return index
    return nxt


def order_seasons(rows):
    """Season 1 through Season N. A missing number keeps provider order."""
    def key(pair):
        index, row = pair
        number = int((row or {}).get("season_number") or 0)
        if number <= 0:
            match = re.search(r"(\d+)", (row or {}).get("title") or "")
            number = int(match.group(1)) if match else index + 1
        return (number, index)

    return [row for _index, row in sorted(enumerate(rows or []), key=key)]


def progress_record(position_ms, duration_ms, ended=False):
    """Seconds in the file. Watched at the real end or at 90 percent."""
    position_ms = max(0, int(position_ms or 0))
    duration_ms = max(0, int(duration_ms or 0))
    watched = bool(ended) or (duration_ms > 0 and position_ms * 100 >= duration_ms * 90)
    return {
        "position": position_ms // 1000,
        "duration": duration_ms // 1000,
        "position_ms": position_ms,
        "duration_ms": duration_ms,
        "watched": watched,
        "completed": watched,
        "updated": int(time.time() * 1000),
    }


def merge_progress(row, state):
    """Overlay this TV's saved play on a catalog row."""
    if not isinstance(state, dict):
        return row
    row = dict(row or {})
    duration_ms = int(state.get("duration_ms") or int(state.get("duration") or 0) * 1000)
    position_ms = int(state.get("position_ms") or int(state.get("position") or 0) * 1000)
    if state.get("watched") or state.get("completed"):
        row["progress"] = 100
    elif duration_ms > 0 and position_ms > 0:
        row["progress"] = min(99.0, 100.0 * position_ms / float(duration_ms))
    elif duration_ms > 0 and position_ms <= 0:
        row["progress"] = 0
    if duration_ms > 0:
        row["duration_ms"] = duration_ms
    return row


def display_art(item, art=""):
    """The URL Kodi should load. Poster and tile fill in when hero art is missing."""
    for candidate in (art, (item or {}).get("art"), (item or {}).get("poster"), (item or {}).get("thumb"), (item or {}).get("logo")):
        if candidate:
            return candidate
    return ""


def _clock(milliseconds):
    seconds = max(0, int(milliseconds)) // 1000
    if seconds >= 3600:
        return "%d:%02d:%02d" % (seconds // 3600, (seconds // 60) % 60, seconds % 60)
    return "%d:%02d" % (seconds // 60, seconds % 60)


def _title(node):
    return _text(node.get("visuals") or {}, "title", "name", "episodeTitle")


def _plot(node):
    return _text((node.get("visuals") or {}).get("description") or {}, "full", "medium", "brief")


def _size_art(url, width, fmt):
    """Right-size Disney ripcut URLs. Leave any other host untouched."""
    if not isinstance(url, str) or not url.startswith("https://"):
        return url or ""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if "ripcut" not in host and "bamgrid" not in host and "disney-plus.net" not in host and "/scale" not in parts.path:
        return url
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    kept = [(key, value) for key, value in query if key.lower() not in ("width", "format")]
    kept.append(("width", str(width)))
    kept.append(("format", fmt))
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(kept), ""))


def _artwork(node):
    """Hero, then the poster/tile, then any other https image. Never a blank orb."""
    hero, poster = _android_art(node)
    chosen = hero or poster
    if not chosen:
        urls = _art_urls(node)
        chosen = urls[0] if urls else ""
    return _size_art(chosen, 900, "jpeg")


def _poster(node):
    _hero, poster = _android_art(node)
    if not poster:
        urls = _art_urls(node)
        poster = urls[1] if len(urls) > 1 else (urls[0] if urls else "")
    return _size_art(poster, 400, "jpeg")


def _android_art(node):
    """Hero and poster the way UiData.image picks them, including imageId ripcut URLs."""
    visuals = node.get("visuals") if isinstance(node, dict) else {}
    artwork = visuals.get("artwork") if isinstance(visuals, dict) else {}
    if not isinstance(artwork, dict):
        artwork = {}
    standard = artwork.get("standard") if isinstance(artwork.get("standard"), dict) else {}
    hero = _image_slot(
        standard,
        ("background_details", "background", "hero_collection", "thumbnail", "tile"),
        ("1.00", "1.33", "1.78"),
        1200,
    )
    poster = _image_slot(
        standard,
        ("tile", "thumbnail", "watermark"),
        ("0.71", "0.75", "0.80", "1.00", "1.78"),
        320,
    )
    if not hero:
        for name in ("hero", "brand", "up_next"):
            group = artwork.get(name) if isinstance(artwork.get(name), dict) else {}
            hero = _image_slot(group, ("background", "tile"), ("1.78", "1.00"), 1000)
            if hero:
                break
    return hero, poster


def _image_slot(standard, types, ratios, width):
    if not isinstance(standard, dict):
        return ""
    for kind in types:
        group = standard.get(kind)
        if not isinstance(group, dict):
            continue
        for ratio in ratios:
            image = group.get(ratio)
            if not isinstance(image, dict):
                continue
            for key in ("url", "href"):
                url = image.get(key)
                if isinstance(url, str) and url.startswith("https://"):
                    return url
            image_id = image.get("imageId") or ""
            if isinstance(image_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,250}", image_id):
                return (
                    "https://disney.images.edge.bamgrid.com/ripcut-delivery/v2/variant/disney/%s/scale?width=%s"
                    % (image_id, width)
                )
            default = image.get("default") if isinstance(image.get("default"), dict) else {}
            nested = default.get("image") if isinstance(default.get("image"), dict) else {}
            url = nested.get("url") or ""
            if isinstance(url, str) and url.startswith("https://"):
                return url
    return ""


def _avatar_url(item):
    image = _nested(item, ("image", "tile", "1.00", "avatar", "default", "url"))
    if isinstance(image, str) and image.startswith("https://"):
        return image + "/scale?width=900"
    return ""


def _nested(node, keys):
    current = node
    for key in keys:
        if not isinstance(current, dict):
            return ""
        current = current.get(key)
    return current or ""


def _art_urls(node):
    urls = []

    def walk(value):
        if isinstance(value, str) and value.startswith("https://") and value not in urls:
            urls.append(value)
        elif isinstance(value, dict):
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk((node.get("visuals") or {}).get("artwork"))
    return urls


def _genres(node):
    meta = ((node.get("visuals") or {}).get("metastringParts") or {})
    values = (meta.get("genres") or {}).get("values") or []
    if not isinstance(values, list):
        return []
    return [item.strip() for item in values if isinstance(item, str) and item.strip()][:4]


def _credits(node):
    visuals = node.get("visuals") or {}
    lines = []
    for key, prefix in (("director", "Directed by "), ("creator", "Created by "), ("cast", "With ")):
        text = _text_value(visuals.get(key))
        if text:
            lines.append(prefix + text)
    return "\n".join(lines)


def _badge(node):
    badges = (node.get("visuals") or {}).get("badges") or {}
    if not isinstance(badges, dict):
        return ""
    for key in ("slot2", "slot1"):
        slot = badges.get(key) or {}
        if isinstance(slot, dict):
            text = _text_value(slot.get("brief") or slot.get("full") or slot.get("displayText") or "")
            if text:
                return text
    return ""


def _service(node):
    visuals = node.get("visuals") or {}
    service = visuals.get("serviceAttribution") or {}
    if isinstance(service, dict):
        return _text_value(service.get("ttsText") or service.get("slug") or "")
    return ""


def _meta_line(node):
    meta = ((node.get("visuals") or {}).get("metastringParts") or {})
    bits = []
    rating = ((meta.get("ratingInfo") or {}).get("rating") or {})
    rating_text = _text_value(rating.get("text") if isinstance(rating, dict) else "")
    if rating_text:
        bits.append(rating_text)
    year = (meta.get("releaseYearRange") or {}).get("startYear")
    if year:
        bits.append(str(year))
    runtime = (meta.get("runtime") or {}).get("runtimeMs")
    if isinstance(runtime, (int, float)) and runtime > 0:
        minutes = int(runtime / 60000)
        hours, mins = divmod(minutes, 60)
        bits.append("%dh %dm" % (hours, mins) if hours else "%dm" % mins)
    flags = (meta.get("audioVisual") or {}).get("flags") or []
    if isinstance(flags, list):
        for flag in flags:
            if isinstance(flag, str) and flag.strip():
                bits.append(flag.strip())
            elif isinstance(flag, dict):
                text = _text_value(flag.get("text") or flag.get("value") or flag.get("brief") or "")
                if text:
                    bits.append(text)
    return "  ·  ".join(bits)


def _tagline(node):
    desc = (node.get("visuals") or {}).get("description") or {}
    if not isinstance(desc, dict):
        return ""
    return _text_value(desc.get("brief"))


def _synopsis(node):
    desc = (node.get("visuals") or {}).get("description") or {}
    if not isinstance(desc, dict):
        return ""
    longer = _text_value(desc.get("full")) or _text_value(desc.get("medium"))
    brief = _text_value(desc.get("brief"))
    if longer and longer != brief:
        return longer
    return ""


def _progress(node):
    progress = node.get("progress") or {}
    if not isinstance(progress, dict):
        return None
    value = progress.get("progressPercentage")
    if isinstance(value, (int, float)) and 0 <= value <= 100:
        return float(value)
    return None


def _trailer(node):
    actions = node.get("actions") if isinstance(node, dict) else None
    if not isinstance(actions, list):
        return ""
    for action in actions:
        if isinstance(action, dict) and action.get("type") == "trailer" and action.get("resourceId"):
            return action["resourceId"]
    return ""


def _watchlist(node):
    actions = node.get("actions") if isinstance(node, dict) else None
    if not isinstance(actions, list):
        return False
    return any(isinstance(action, dict) and action.get("type") in ("modifySaves", "watchlist") for action in actions)


def _first_https(value):
    if isinstance(value, str) and value.startswith("https://"):
        return value
    if isinstance(value, dict):
        for child in value.values():
            found = _first_https(child)
            if found:
                return found
    if isinstance(value, list):
        for child in value:
            found = _first_https(child)
            if found:
                return found
    return ""


def _actions(node):
    resource = ""
    page_id = ""
    actions = node.get("actions") if isinstance(node, dict) else None
    if isinstance(actions, list):
        for action in actions:
            if not isinstance(action, dict):
                continue
            if action.get("type") == "playback" and action.get("resourceId"):
                resource = action["resourceId"]
            if action.get("type") == "browse" and action.get("pageId"):
                page_id = action["pageId"]
    return resource, page_id


def _skip(title):
    return title.strip().lower() == "hulu"


def _inline_set(node):
    """Titles already embedded in a page container. No second set request."""
    rows = []
    items = node.get("items") if isinstance(node.get("items"), list) else []
    for child in items:
        if isinstance(child, dict):
            _walk(child, rows, "title", 0)
    paging = node.get("pagination") if isinstance(node.get("pagination"), dict) else {}
    nxt = None
    if paging.get("hasMore") is True and node.get("id") and items:
        nxt = {"kind": "set", "ref": node["id"], "offset": len(items)}
    return rows, nxt


def _use_inline(rows):
    """Prefer embedded titles. Fetch the set only when the page did not include them."""
    if len(rows or []) == 1 and rows[0].get("set_id"):
        if rows[0].get("items"):
            return {"rows": rows[0]["items"], "next": rows[0].get("next")}
        return None
    return {"rows": rows or [], "next": None}


def rails(page):
    found = []
    _walk(page, found, "set", 0)
    return found


def titles(page):
    found = []
    _walk(page, found, "title", 0)
    return found


def _walk(node, found, want, depth):
    if depth > 8 or len(found) >= 60 or not isinstance(node, dict):
        return
    kind = node.get("type")
    title = _title(node)
    if kind == "set" and want == "set" and node.get("id") and title and not _skip(title):
        if _exclusion(title):
            return
        inline, nxt = _inline_set(node)
        found.append(
            {
                "title": title,
                "set_id": node["id"],
                "art": _artwork(node),
                "items": inline,
                "next": nxt,
            }
        )
        return
    if want == "title" and title and kind != "set" and not _skip(title):
        resource, page_id = _actions(node)
        if (resource or page_id) and _media_kind(node) not in ("short", "trailer"):
            found.append(
                {
                    "title": title,
                    "plot": _synopsis(node) or _plot(node),
                    "tagline": _tagline(node),
                    "synopsis": _synopsis(node),
                    "art": _artwork(node),
                    "poster": _poster(node),
                    "meta": _meta_line(node),
                    "genres": _genres(node),
                    "credits": _credits(node),
                    "badge": _badge(node),
                    "service": _service(node),
                    "trailer_id": _trailer(node),
                    "watchlist": _watchlist(node),
                    "save_page": _save_blocks(node)[0],
                    "save_action": _save_blocks(node)[1],
                    "progress": _progress(node),
                    "duration_ms": _runtime_ms(node),
                    "media_kind": _media_kind(node),
                    "logo": _logo(node),
                    "season_number": _episode_fields(node)[0],
                    "episode_number": _episode_fields(node)[1],
                    "resource_id": resource,
                    "page_id": page_id,
                }
            )
            return
    for key in ("containers", "items"):
        children = node.get(key)
        if isinstance(children, list):
            for child in children:
                _walk(child, found, want, depth + 1)

# -*- coding: utf-8 -*-
"""Disney+ account client for Kodi.

Sign-in, catalog, search, and the playback manifest use the same public TV
endpoints as the Android app. Playback is a normal Widevine license request
made later by inputstream.adaptive. This module does not handle CDM data.
"""

import base64
import json
import re
import time
import uuid
import urllib.parse
import urllib.request
from pathlib import Path

CLIENT = "disney-svod-3d9324fc"
CLIENT_KEY = "ZGlzbmV5JmFuZHJvaWQmMS4wLjA.bkeb0m230uUhv8qrAXuNu39tbE_mD5EEhM_NAcohjyA"
DEVICE_GRAPH = "https://disney.api.edge.bamgrid.com/graph/v1/device/graphql"
ACCOUNT_GRAPH = "https://disney.api.edge.bamgrid.com/v1/public/graphql"
EXPLORE = "https://disney.api.edge.bamgrid.com/explore/v1.10"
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
    "preferredMaturityRating { impliedMaturityRating } } } }"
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
        return "\n".join(parts) or "Disney+ did not accept that request."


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
    request = urllib.request.Request(url, data=raw, headers=headers, method=method)
    try:
        response = _OPENER.open(request, timeout=20)
        status = response.status
        body = response.read()
    except Exception as error:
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

    def save_session(self, access, refresh, profile_id=None):
        if profile_id is None:
            current = self.load_session() or {}
            profile_id = current.get("profileId") or ""
        body = {"accessToken": access, "refreshToken": refresh}
        if profile_id:
            body["profileId"] = profile_id
        self.profile.mkdir(parents=True, exist_ok=True)
        path = self._session_path()
        path.write_text(json.dumps(body), encoding="utf-8")
        try:
            path.chmod(0o600)
        except OSError:
            pass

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
        if _token_fresh(access) or self._refreshed:
            return access
        self._refreshed = True
        try:
            return self.refresh()
        except DisneyError:
            self._refreshed = False
            raise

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
        try:
            return self._request(url, payload, self.access_token(), playback)
        except DisneyError as error:
            if error.status != 401:
                raise
            return self._request(url, payload, self.refresh(), playback)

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
            image = _nested(item, ("image", "tile", "1.00", "avatar", "default", "url"))
            if isinstance(image, str) and image.startswith("https://"):
                return image + "/scale?width=900"
        return ""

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

    def ensure_profile(self):
        """Browse uses the profile token, which switchProfile rotates into place."""
        session = self.load_session()
        if not session:
            _fail("session")
        if session.get("profileId"):
            return session["profileId"]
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
            return chosen
        if chosen:
            self.save_session(session["accessToken"], session["refreshToken"], chosen)
        return chosen

    def home_rails(self):
        self.ensure_profile()
        link = self._authed(HOME_DEEPLINK)
        try:
            page_id = _browse_page(link["data"]["deeplink"])
        except (KeyError, TypeError):
            _fail("home")
        if not page_id:
            _fail("home")
        page = self._authed(_page_url(page_id))
        try:
            return rails(page["data"]["page"])
        except (KeyError, TypeError):
            _fail("home")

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
        return {"manifest": manifest, "license": LICENSE_URL, "access": self.access_token()}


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


def _token_fresh(token):
    """Account JWTs are refreshed inside the two-minute window Android uses."""
    parts = (token or "").split(".")
    if len(parts) != 3:
        return True
    try:
        pad = "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + pad))
        exp = int(payload.get("exp") or 0)
    except (ValueError, TypeError):
        return False
    if exp <= 0:
        return False
    return exp * 1000 - time.time() * 1000 > 120000


def _page_url(page_id):
    return EXPLORE + "/page/%s?disableSmartFocus=true&limit=20&enhancedContainersLimit=20" % urllib.parse.quote(page_id, safe="")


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


def _title(node):
    return _text(node.get("visuals") or {}, "title", "name", "episodeTitle")


def _plot(node):
    return _text((node.get("visuals") or {}).get("description") or {}, "full", "medium", "brief")


def _artwork(node):
    hero, _poster_url = _android_art(node)
    if hero:
        return hero
    urls = _art_urls(node)
    return urls[0] if urls else ""


def _poster(node):
    _hero, poster = _android_art(node)
    if poster:
        return poster
    urls = _art_urls(node)
    return urls[1] if len(urls) > 1 else (urls[0] if urls else "")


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
        found.append({"title": title, "set_id": node["id"], "art": _artwork(node)})
        return
    if want == "title" and title and kind != "set" and not _skip(title):
        resource, page_id = _actions(node)
        if resource or page_id:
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
                    "progress": _progress(node),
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

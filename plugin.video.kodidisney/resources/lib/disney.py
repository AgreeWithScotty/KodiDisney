# -*- coding: utf-8 -*-
"""Disney+ account client for Kodi.

Sign-in, catalog, search, and the playback manifest use the same public TV
endpoints as the Android app. Playback is a normal Widevine license request
made later by inputstream.adaptive. This module does not handle CDM data.
"""

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CLIENT = "disney-svod-3d9324fc"
CLIENT_KEY = "ZGlzbmV5JmFuZHJvaWQmMS4wLjA.bkeb0m230uUhv8qrAXuNu39tbE_mD5EEhM_NAcohjyA"
DEVICE_GRAPH = "https://disney.api.edge.bamgrid.com/graph/v1/device/graphql"
ACCOUNT_GRAPH = "https://disney.api.edge.bamgrid.com/v1/public/graphql"
EXPLORE = "https://disney.api.edge.bamgrid.com/explore/v1.10"
LICENSE_URL = "https://disney.playback.edge.bamgrid.com/widevine/v1/obtain-license"
USER_AGENT = "BAMSDK/v19.0.0 (%s 0.1.0; v7.0/v19.0.0; android; tv)" % CLIENT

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
    "attributes { kidsModeEnabled parentalControls { isPinProtected } } } } } }"
)
SWITCH = (
    "mutation switchProfile($input: SwitchProfileInput!) { "
    "switchProfile(switchProfile: $input) { account { activeProfile { id } } } }"
)


class DisneyError(Exception):
    def __init__(self, stage):
        super(DisneyError, self).__init__("Disney+ request failed")
        self.stage = stage


def urllib_transport(url, payload, headers):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        error.read()
        raise DisneyError("http")
    if status < 200 or status >= 300:
        raise DisneyError("http")
    try:
        return json.loads(body.decode("utf-8"))
    except ValueError:
        raise DisneyError("json")


class Client(object):
    def __init__(self, profile_dir, transport=None, quality="regular"):
        self.profile = Path(profile_dir)
        self.transport = transport or urllib_transport
        self.quality = quality if quality in ("regular", "high") else "regular"
        self._device = None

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

    def save_session(self, access, refresh):
        self.profile.mkdir(parents=True, exist_ok=True)
        path = self._session_path()
        path.write_text(
            json.dumps({"accessToken": access, "refreshToken": refresh}),
            encoding="utf-8",
        )
        try:
            path.chmod(0o600)
        except OSError:
            pass

    def clear_session(self):
        path = self._session_path()
        if path.is_file():
            path.unlink()
        self._device = None

    def _headers(self, token, playback):
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.media-service+json" if playback else "application/json",
            "X-Application-Version": "0.1.0",
            "X-BAMSDK-Platform-Id": "android-tv",
            "X-BAMSDK-Platform": "android/google/tv",
            "X-BAMSDK-Client-Id": CLIENT,
            "X-BAMSDK-Version": "19.0.0",
        }
        if playback:
            headers["X-DSS-Feature-Filtering"] = "true"
            headers["X-DSS-Edge-Accept"] = "vnd.dss.edge+json; version=2"
        if token:
            headers["Authorization"] = "Bearer " + token
        return headers

    def _request(self, url, payload, token, playback=False):
        headers = self._headers(token, playback)
        if payload is not None:
            headers["Content-Type"] = "application/json"
        try:
            return self.transport(url, payload, headers)
        except DisneyError:
            raise
        except Exception:
            raise DisneyError("network")

    def _tokens(self, response):
        try:
            token = response["extensions"]["sdk"]["token"]
            access = token["accessToken"]
            refresh = token["refreshToken"]
        except (KeyError, TypeError):
            raise DisneyError("token")
        if not access or not refresh:
            raise DisneyError("token")
        return access, refresh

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
                            "operatingSystem": "Linux",
                            "operatingSystemVersion": "21",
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
            raise DisneyError("code")
        if not accepted:
            raise DisneyError("code")

    def confirm_code(self, email, code):
        if not self._device:
            raise DisneyError("code")
        authenticated = self._request(
            ACCOUNT_GRAPH,
            {
                "operationName": "authenticateWithOtp",
                "query": AUTHENTICATE,
                "variables": {"input": {"email": email, "passcode": code}},
            },
            self._device,
        )
        try:
            grant = authenticated["data"]["authenticateWithOtp"].get("actionGrant") or ""
        except (KeyError, TypeError):
            raise DisneyError("verify")
        if not grant:
            raise DisneyError("verify")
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
        self.save_session(access, refresh)
        self._device = None
        return access

    def access_token(self):
        session = self.load_session()
        if not session:
            raise DisneyError("session")
        return session["accessToken"]

    def refresh(self):
        session = self.load_session()
        if not session:
            raise DisneyError("session")
        data = self._request(
            DEVICE_GRAPH,
            {
                "operationName": "refreshToken",
                "query": REFRESH,
                "variables": {"input": {"refreshToken": session["refreshToken"]}},
            },
            CLIENT_KEY,
        )
        access, refresh = self._tokens(data)
        self.save_session(access, refresh)
        return access

    def _authed(self, url, payload=None, playback=False):
        try:
            return self._request(url, payload, self.access_token(), playback)
        except DisneyError:
            return self._request(url, payload, self.refresh(), playback)

    def profiles(self):
        data = self._authed(
            ACCOUNT_GRAPH,
            {"operationName": "AppProfiles", "query": PROFILES, "variables": {}},
        )
        try:
            account = data["data"]["me"]["account"]
            rows = account["profiles"]
        except (KeyError, TypeError):
            raise DisneyError("profiles")
        profiles = []
        for row in rows:
            controls = ((row.get("attributes") or {}).get("parentalControls") or {})
            profiles.append(
                {
                    "id": row.get("id") or "",
                    "name": row.get("name") or "Profile",
                    "pin": bool(controls.get("isPinProtected")),
                }
            )
        active = (account.get("activeProfile") or {}).get("id") or ""
        return profiles, active

    def switch_profile(self, profile_id, pin=None):
        variables = {"input": {"profileId": profile_id}}
        if pin:
            variables["input"]["entryPin"] = pin
        data = self._authed(
            ACCOUNT_GRAPH,
            {"operationName": "switchProfile", "query": SWITCH, "variables": variables},
        )
        access, refresh = self._tokens(data)
        self.save_session(access, refresh)

    def home_rails(self):
        link = self._authed(
            EXPLORE + "/deeplink?refId=home&refIdType=deeplinkId&action=browse"
        )
        try:
            page_id = _browse_page(link["data"]["deeplink"])
        except (KeyError, TypeError):
            raise DisneyError("home")
        if not page_id:
            raise DisneyError("home")
        page = self._authed(_page_url(page_id))
        try:
            return rails(page["data"]["page"])
        except (KeyError, TypeError):
            raise DisneyError("home")

    def rail(self, set_id):
        data = self._authed(EXPLORE + "/set/%s?limit=30&offset=0" % urllib.parse.quote(set_id, safe=""))
        body = (data.get("data") or {}).get("set") or (data.get("data") or {})
        return titles(body)

    def search(self, query):
        text = (query or "").strip()
        if not text or len(text) > 200:
            raise DisneyError("search")
        data = self._authed(EXPLORE + "/search?query=" + urllib.parse.quote(text))
        try:
            return titles(data["data"]["page"])
        except (KeyError, TypeError):
            raise DisneyError("search")

    def page(self, page_id):
        data = self._authed(_page_url(page_id))
        try:
            body = data["data"]["page"]
        except (KeyError, TypeError):
            raise DisneyError("page")
        found = titles(body)
        return found or rails(body)

    def playback(self, resource_id):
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
            raise DisneyError("playback")
        if not manifest.startswith("https://"):
            raise DisneyError("playback")
        return {"manifest": manifest, "license": LICENSE_URL, "access": self.access_token()}


def license_key(plan):
    """Header string inputstream.adaptive sends with the Widevine challenge."""
    headers = "&".join(
        [
            "Authorization=Bearer %s" % plan["access"],
            "Content-Type=application/octet-stream",
            "X-Application-Version=0.1.0",
        ]
    )
    return "%s|%s|R{SSM}|" % (plan["license"], headers)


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
    return _text((node.get("visuals") or {}).get("description") or {}, "brief", "medium", "full")


def _artwork(node):
    return _first_https((node.get("visuals") or {}).get("artwork"))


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
                    "plot": _plot(node),
                    "art": _artwork(node),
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

# -*- coding: utf-8 -*-
"""Run Smooth Disney+ against stubbed Kodi modules and a fake Disney+ API."""

import json
import os
import sys
import tempfile
import types

ADDON = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "plugin.video.kodidisney"))
sys.path.insert(0, ADDON)


class InfoTag(object):
    def __init__(self):
        self.title = ""
        self.plot = ""

    def setTitle(self, value):
        self.title = value

    def setPlot(self, value):
        self.plot = value


class ListItem(object):
    def __init__(self, label="", path="", offscreen=False):
        self.label = label
        self.path = path
        self.art = {}
        self.properties = {}
        self.mime = ""
        self.info = InfoTag()

    def setArt(self, art):
        self.art = dict(art)

    def setProperty(self, key, value):
        self.properties[key] = value

    def setMimeType(self, value):
        self.mime = value

    def getVideoInfoTag(self):
        return self.info


class Dialog(object):
    def __init__(self):
        self.messages = []

    def input(self, heading, type=0):
        self.messages.append(("input", heading))
        return ""

    def ok(self, heading, message):
        self.messages.append(("ok", heading, message))
        return True

    def notification(self, heading, message, icon=None, time=0):
        self.messages.append(("notification", heading, message))

    def select(self, heading, choices):
        self.messages.append(("select", heading, list(choices)))
        return -1


class Addon(object):
    def __init__(self, profile):
        self.profile = profile

    def getAddonInfo(self, key):
        if key == "profile":
            return self.profile
        return ""

    def getSetting(self, key):
        if key == "quality":
            return "regular"
        return ""


def install_stubs(profile):
    dialog = Dialog()
    directory = []
    resolved = []

    xbmc = types.ModuleType("xbmc")
    xbmc.LOGERROR = 4
    xbmc.logs = []

    def log(message, level):
        xbmc.logs.append((level, message))

    xbmc.log = log

    xbmcgui = types.ModuleType("xbmcgui")
    xbmcgui.ListItem = ListItem
    xbmcgui.Dialog = lambda: dialog
    xbmcgui.INPUT_NUMERIC = 2
    xbmcgui.NOTIFICATION_INFO = 1

    xbmcplugin = types.ModuleType("xbmcplugin")

    def add_directory_item(handle, url, item, isFolder=False):
        directory.append(
            {
                "url": url,
                "label": item.label,
                "folder": isFolder,
                "playable": item.properties.get("IsPlayable") == "true",
                "art": item.art.get("thumb", ""),
                "title": item.info.title,
            }
        )
        return True

    def end_of_directory(handle, succeeded=True):
        directory.append({"end": True, "succeeded": succeeded})

    def set_resolved_url(handle, success, item):
        resolved.append({"success": success, "item": item})

    def set_content(handle, content):
        directory.append({"content": content})

    xbmcplugin.addDirectoryItem = add_directory_item
    xbmcplugin.endOfDirectory = end_of_directory
    xbmcplugin.setResolvedUrl = set_resolved_url
    xbmcplugin.setContent = set_content

    xbmcaddon = types.ModuleType("xbmcaddon")
    xbmcaddon.Addon = lambda addon_id="": Addon(profile)

    xbmcvfs = types.ModuleType("xbmcvfs")
    xbmcvfs.translatePath = lambda path: path

    helper_mod = types.ModuleType("inputstreamhelper")

    class Helper(object):
        def __init__(self, protocol, drm=None):
            self.protocol = protocol
            self.drm = drm

        def check_inputstream(self):
            return True

    helper_mod.Helper = Helper

    sys.modules["xbmc"] = xbmc
    sys.modules["xbmcgui"] = xbmcgui
    sys.modules["xbmcplugin"] = xbmcplugin
    sys.modules["xbmcaddon"] = xbmcaddon
    sys.modules["xbmcvfs"] = xbmcvfs
    sys.modules["inputstreamhelper"] = helper_mod
    return directory, resolved, dialog


def transport_factory(calls):
    def transport(url, payload, headers):
        calls.append({"url": url, "payload": payload, "authorization": headers.get("Authorization", "")})
        name = (payload or {}).get("operationName") if isinstance(payload, dict) else ""
        if name == "AppProfiles":
            return {
                "data": {
                    "me": {
                        "account": {
                            "id": "acct",
                            "activeProfile": {"id": "prof-1"},
                            "profiles": [
                                {
                                    "id": "prof-1",
                                    "name": "Home",
                                    "attributes": {"parentalControls": {"isPinProtected": False}},
                                }
                            ],
                        }
                    }
                }
            }
        if name == "switchProfile":
            return {
                "extensions": {
                    "sdk": {"token": {"accessToken": "test-access-token", "refreshToken": "test-refresh-token"}}
                }
            }
        if url.endswith("/deeplink?refId=home&refIdType=deeplinkId&action=browse"):
            return {"data": {"deeplink": {"actions": [{"type": "browse", "pageId": "page-home"}]}}}
        if "/page/page-home" in url:
            return {
                "data": {
                    "page": {
                        "containers": [
                            {
                                "type": "set",
                                "id": "set-featured",
                                "visuals": {"title": "Featured"},
                            },
                            {"type": "set", "id": "set-hulu", "visuals": {"title": "Hulu"}},
                        ]
                    }
                }
            }
        if "/set/set-featured" in url:
            return {
                "data": {
                    "set": {
                        "items": [
                            {
                                "visuals": {
                                    "title": "Encanto",
                                    "description": {"brief": "A family story"},
                                    "artwork": {"tile": "https://images.example.test/encanto.jpg"},
                                },
                                "actions": [{"type": "playback", "resourceId": "res-1"}],
                            },
                            {
                                "visuals": {"title": "The Series"},
                                "actions": [{"type": "browse", "pageId": "page-series"}],
                            },
                        ]
                    }
                }
            }
        if "/search?query=encanto" in url:
            return {
                "data": {
                    "page": {
                        "containers": [
                            {
                                "items": [
                                    {
                                        "visuals": {"title": "Encanto"},
                                        "actions": [{"type": "playback", "resourceId": "res-1"}],
                                    }
                                ]
                            }
                        ]
                    }
                }
            }
        if url.endswith("/v7/playback/ctr-regular"):
            return {"stream": {"sources": [{"complete": {"url": "https://example.test/video.mpd"}}]}}
        raise AssertionError("unexpected url %s" % url)

    return transport


def show(title, rows):
    print("== %s ==" % title)
    for row in rows:
        if "end" in row or "content" in row:
            print(" ", json.dumps(row, sort_keys=True))
            continue
        print(
            " ",
            json.dumps(
                {
                    "label": row["label"],
                    "folder": row["folder"],
                    "playable": row["playable"],
                    "url": row["url"],
                    "art": row["art"],
                },
                sort_keys=True,
            ),
        )


def main():
    profile = tempfile.mkdtemp(prefix="kodidisney-")
    directory, resolved, _dialog = install_stubs(profile)
    from resources.lib.plugin import run
    from resources.lib.disney import Client

    client = Client(profile, quality="regular")
    client.save_session("test-access-token", "test-refresh-token")
    calls = []
    transport = transport_factory(calls)
    base = "plugin://plugin.video.kodidisney/"

    directory[:] = []
    run([base, "1", ""], transport=transport)
    root_rows = list(directory)
    show("root", root_rows)

    directory[:] = []
    run([base, "1", "?action=rail&id=set-featured"], transport=transport)
    show("rail", directory)

    directory[:] = []
    run([base, "1", "?action=search&q=encanto"], transport=transport)
    show("search", directory)

    run([base, "1", "?action=play&resource=res-1"], transport=transport)
    item = resolved[-1]["item"]
    license_value = item.properties.get("inputstream.adaptive.license_key", "")
    shown = license_value.replace("test-access-token", "REDACTED")
    print("== play ==")
    print(" success", resolved[-1]["success"])
    print(" path", item.path)
    print(" inputstream", item.properties.get("inputstream"))
    print(" manifest_type", item.properties.get("inputstream.adaptive.manifest_type"))
    print(" license_type", item.properties.get("inputstream.adaptive.license_type"))
    print(" license_key", shown)
    print(" mime", item.mime)
    expected = (
        "https://disney.playback.edge.bamgrid.com/widevine/v1/obtain-license"
        "|Authorization=Bearer test-access-token"
        "&Content-Type=application/octet-stream"
        "&X-Application-Version=26.6.0+rc5-2026.04.21.0|R{SSM}|"
    )
    if license_value != expected:
        raise SystemExit("license_key mismatch")
    if item.properties.get("inputstream") != "inputstream.adaptive":
        raise SystemExit("inputstream was not set")
    if not any(row["label"] == "Featured" and row["folder"] for row in root_rows):
        raise SystemExit("root did not list Featured")
    if any(row.get("label") == "Hulu" for row in root_rows):
        raise SystemExit("Hulu was listed")
    playback_urls = [call["url"] for call in calls if "/playback/" in call["url"]]
    print(" playback_url", playback_urls[-1])
    print(" session_file_keys", sorted(json.loads(open(os.path.join(profile, "session.json"), encoding="utf-8").read())))
    otp_redeem_shape()
    home_request_matches_android()
    catalog_fields_follow_the_android_map()
    http_error_is_visible()
    directory_call_does_not_open_the_window(profile)
    refused_window_returns(profile)
    artwork_and_avatar_follow_android()
    former_stubs_call_disney()
    smooth_dis_gaps()
    old_pillow_paints_the_orb()
    smooth_077_rules()
    handshake_retries_over_ipv4()
    artwork_timeout_stays_quiet()
    landing_circle_has_a_clear_margin()
    landing_back_closes_immediately()
    scott_0215_fixes()
    fast_0216()
    sticky_0217()
    inline_0218()
    features_0219()


def otp_redeem_shape():
    """The email-code redeem calls match Smooth-Dis DisneyAuth.confirmCode."""
    from resources.lib.disney import (
        ACCOUNT_GRAPH,
        ACTION_GRANT,
        AUTHENTICATE,
        CLIENT,
        VERIFY,
        Client,
    )

    profile = tempfile.mkdtemp(prefix="kodidisney-otp-")
    calls = []

    def transport(url, payload, headers):
        calls.append({"url": url, "payload": payload, "headers": headers})
        name = (payload or {}).get("operationName")
        if name == "authenticateWithOtp":
            return {"data": {"authenticateWithOtp": {"actionGrant": "grant-1", "securityAction": None}}}
        if name == "loginWithActionGrant":
            return {"extensions": {"sdk": {"token": {"accessToken": "access-1", "refreshToken": "refresh-1"}}}}
        if name == "LoginSessionCheck":
            return {
                "data": {"me": {"account": {"id": "acct"}, "activeSession": {"isSubscriber": True}}},
                "extensions": {
                    "sdk": {"token": {"accessToken": "access-checked", "refreshToken": "refresh-checked"}}
                },
            }
        raise AssertionError(name)

    client = Client(profile, transport=transport)
    client._device = "device-access"
    client.confirm_code("viewer@example.test", "012345")
    auth, login, verify = calls
    assert auth["url"] == ACCOUNT_GRAPH
    assert auth["headers"]["Authorization"] == "Bearer device-access"
    assert auth["headers"]["Accept"] == "application/json"
    assert auth["headers"]["Accept-Encoding"] == "identity"
    assert auth["headers"]["Content-Type"] == "application/json"
    assert auth["headers"]["X-BAMSDK-Platform-Id"] == "android-tv"
    assert auth["headers"]["X-BAMSDK-Platform"] == "android/google/tv"
    assert auth["headers"]["X-BAMSDK-Client-Id"] == CLIENT
    assert auth["headers"]["X-BAMSDK-Version"] == "19.0.0"
    assert auth["headers"]["X-Application-Version"] == "26.6.0+rc5-2026.04.21.0"
    assert "android; tv" in auth["headers"]["User-Agent"]
    assert auth["headers"]["X-BAMSDK-Transaction-Id"]
    assert auth["payload"]["operationName"] == "authenticateWithOtp"
    assert auth["payload"]["query"] == AUTHENTICATE
    entered = auth["payload"]["variables"]["input"]
    assert entered["email"] == "viewer@example.test"
    assert entered["passcode"] == "012345"
    assert isinstance(entered["passcode"], str)
    assert login["url"] == ACCOUNT_GRAPH
    assert login["headers"]["Authorization"] == "Bearer device-access"
    assert login["payload"]["operationName"] == "loginWithActionGrant"
    assert login["payload"]["query"] == ACTION_GRANT
    assert login["payload"]["variables"]["input"] == {"actionGrant": "grant-1"}
    assert verify["payload"]["operationName"] == "LoginSessionCheck"
    assert verify["payload"]["query"] == VERIFY
    assert verify["payload"]["variables"] == {}
    assert verify["headers"]["Authorization"] == "Bearer access-1"
    saved = json.loads(open(os.path.join(profile, "session.json"), encoding="utf-8").read())
    assert verify["headers"]["Authorization"] == "Bearer access-1"
    assert saved["accessToken"] == "access-checked"
    assert saved["refreshToken"] == "refresh-checked"
    print("== otp redeem ==")
    print(" authenticateWithOtp", auth["url"], "passcode_type", type(entered["passcode"]).__name__)
    print(" loginWithActionGrant", login["payload"]["operationName"])
    print(" LoginSessionCheck", verify["headers"]["Authorization"].split(" ", 1)[0])
    print(" saved_token", saved["accessToken"])


def home_request_matches_android():
    """Home, rails, search, and playback follow the Android TV explore contract."""
    import base64
    import time

    from resources.lib.disney import CLIENT, CLIENT_KEY, DEVICE_GRAPH, EXPLORE, PROVIDER_VERSION, Client

    profile = tempfile.mkdtemp(prefix="kodidisney-home-")
    payload = base64.urlsafe_b64encode(json.dumps({"exp": int(time.time()) - 30}).encode()).rstrip(b"=").decode()
    expired = "eyJhbGciOiJIUzI1NiJ9.%s.sig" % payload
    calls = []

    def transport(url, body, headers):
        calls.append({"url": url, "payload": body, "headers": headers})
        name = (body or {}).get("operationName") if isinstance(body, dict) else ""
        if name == "refreshToken":
            return {"extensions": {"sdk": {"token": {"accessToken": "access-refreshed", "refreshToken": "refresh-new"}}}}
        if name == "LoginSessionCheck":
            return {
                "data": {"me": {"account": {"id": "acct"}, "activeSession": {"isSubscriber": True}}},
                "extensions": {"sdk": {"token": {"accessToken": "access-checked", "refreshToken": "refresh-checked"}}},
            }
        if name == "AppProfiles":
            return {
                "data": {
                    "me": {
                        "account": {
                            "id": "acct",
                            "activeProfile": {"id": "prof-1"},
                            "profiles": [
                                {
                                    "id": "prof-1",
                                    "name": "Home",
                                    "attributes": {"parentalControls": {"isPinProtected": False}},
                                }
                            ],
                        }
                    }
                }
            }
        if name == "switchProfile":
            assert headers["Authorization"] == "Bearer access-checked"
            return {"extensions": {"sdk": {"token": {"accessToken": "access-profile", "refreshToken": "refresh-profile"}}}}
        if url.endswith("/deeplink?refId=home&refIdType=deeplinkId&action=browse"):
            return {"data": {"deeplink": {"actions": [{"type": "browse", "pageId": "page-home"}]}}}
        if "/page/page-home?" in url:
            return {"data": {"page": {"containers": []}}}
        if "/set/set-1?" in url:
            return {"data": {"set": {"items": []}}}
        if "/search?query=encanto" in url:
            return {"data": {"page": {"containers": []}}}
        if url.endswith("/v7/playback/ctr-regular"):
            return {"stream": {"sources": [{"complete": {"url": "https://example.test/video.mpd"}}]}}
        raise AssertionError(url)

    client = Client(profile, transport=transport)
    client.save_session(expired, "refresh-old")
    client.home_rails()
    client.rail("set-1")
    client.search("encanto")
    client.playback("res-1")
    names = [(call["payload"] or {}).get("operationName") for call in calls]
    assert names[:4] == ["refreshToken", "LoginSessionCheck", "AppProfiles", "switchProfile"]
    assert calls[0]["url"] == DEVICE_GRAPH
    assert calls[0]["headers"]["Authorization"] == "Bearer " + CLIENT_KEY
    assert calls[0]["headers"]["X-Disney-Identity-Operation"] == "refreshToken"
    deep = next(call for call in calls if call["url"].endswith("/deeplink?refId=home&refIdType=deeplinkId&action=browse"))
    assert deep["url"] == EXPLORE + "/deeplink?refId=home&refIdType=deeplinkId&action=browse"
    assert deep["headers"]["Authorization"] == "Bearer access-profile"
    assert deep["headers"]["Accept"] == "application/json"
    assert deep["headers"]["X-Application-Version"] == PROVIDER_VERSION
    assert PROVIDER_VERSION in deep["headers"]["User-Agent"]
    assert deep["headers"]["X-BAMSDK-Platform"] == "android/google/tv"
    assert deep["headers"]["X-BAMSDK-Platform-Id"] == "android-tv"
    assert deep["headers"]["X-BAMSDK-Client-Id"] == CLIENT
    assert deep["headers"]["X-BAMSDK-Version"] == "19.0.0"
    assert "X-DSS-Feature-Filtering" not in deep["headers"]
    assert "Content-Type" not in deep["headers"]
    page = next(call for call in calls if "/page/page-home" in call["url"])
    assert page["url"] == EXPLORE + "/page/page-home?disableSmartFocus=true&limit=20&enhancedContainersLimit=20"
    assert page["headers"]["Authorization"] == "Bearer access-profile"
    rail = next(call for call in calls if "/set/set-1" in call["url"])
    assert rail["url"] == EXPLORE + "/set/set-1?limit=40&offset=0"
    search = next(call for call in calls if "/search?" in call["url"])
    assert search["url"] == EXPLORE + "/search?query=encanto"
    play = next(call for call in calls if call["url"].endswith("/v7/playback/ctr-regular"))
    assert play["headers"]["Accept"] == "application/vnd.media-service+json"
    assert play["headers"]["X-DSS-Feature-Filtering"] == "true"
    assert play["headers"]["X-DSS-Edge-Accept"] == "vnd.dss.edge+json; version=2"
    assert play["headers"]["Authorization"] == "Bearer access-profile"
    assert play["payload"]["playbackId"] == "res-1"
    assert play["payload"]["playback"]["attributes"]["protocol"] == "HTTPS"
    saved = json.loads(open(os.path.join(profile, "session.json"), encoding="utf-8").read())
    assert saved["accessToken"] == "access-profile"
    assert saved["profileId"] == "prof-1"
    assert expired not in deep["headers"]["Authorization"]
    print("== home request ==")
    print(" ", deep["url"])
    print(" authorization", deep["headers"]["Authorization"].split(" ", 1)[0], "access-profile")
    print(" version", deep["headers"]["X-Application-Version"])
    print(" refreshed_before_deeplink", names[0] == "refreshToken")


def catalog_fields_follow_the_android_map():
    from resources.lib.disney import titles

    page = {
        "containers": [
            {
                "type": "movie",
                "visuals": {
                    "title": "Encanto",
                    "description": {"brief": "A family story", "full": "A longer telling of the family story."},
                    "artwork": {"hero": "https://images.example.test/hero.jpg", "tile": "https://images.example.test/tile.jpg"},
                    "metastringParts": {
                        "genres": {"values": ["Drama", "Music"]},
                        "ratingInfo": {"rating": {"text": "PG"}},
                        "releaseYearRange": {"startYear": 2021},
                        "runtime": {"runtimeMs": 6120000},
                        "audioVisual": {"flags": ["HD", "5.1"]},
                    },
                    "badges": {"slot2": {"brief": "NEW MOVIE"}},
                    "serviceAttribution": {"ttsText": "Disney+"},
                    "director": "Byron Howard",
                },
                "actions": [
                    {"type": "playback", "resourceId": "res-1"},
                    {"type": "trailer", "resourceId": "trail-1"},
                    {"type": "modifySaves"},
                ],
                "progress": {"progressPercentage": 42},
            }
        ]
    }
    row = titles(page)[0]
    assert row["poster"] == "https://images.example.test/tile.jpg"
    assert row["genres"] == ["Drama", "Music"]
    assert row["credits"] == "Directed by Byron Howard"
    assert row["badge"] == "NEW MOVIE"
    assert row["service"] == "Disney+"
    assert row["trailer_id"] == "trail-1"
    assert row["watchlist"] is True
    assert row["progress"] == 42
    assert row["meta"] == "PG  ·  2021  ·  1h 42m  ·  HD  ·  5.1"
    assert row["tagline"] == "A family story"
    assert row["synopsis"] == "A longer telling of the family story."
    print("== catalog fields ==")
    print(" genres", ",".join(row["genres"]), "progress", row["progress"])


def http_error_is_visible():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from resources.lib.disney import DisneyError, urllib_transport

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            body = json.dumps(
                {
                    "errors": [
                        {
                            "message": "bad code for user@example.test",
                            "extensions": {"code": "idp.error.otp.invalid"},
                        }
                    ],
                    "accessToken": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.aaaaaaaaaa.bbbbbbbbbb",
                }
            ).encode("utf-8")
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.daemon = True
    thread.start()
    port = server.server_address[1]
    try:
        urllib_transport(
            "http://127.0.0.1:%s/v1/public/graphql" % port,
            {"operationName": "authenticateWithOtp"},
            {"Content-Type": "application/json", "Authorization": "Bearer device-access"},
        )
    except DisneyError as error:
        caught = error
    else:
        raise SystemExit("http error was not raised")
    finally:
        server.shutdown()
    if caught.status != 400:
        raise SystemExit("status %s" % caught.status)
    if "idp.error.otp.invalid" not in caught.dialog_text() or "HTTP 400" not in caught.dialog_text():
        raise SystemExit(caught.dialog_text())
    detail = caught.log_line()
    if "user@example.test" in detail or "eyJhbGci" in detail or "device-access" in detail:
        raise SystemExit("secret leaked: %s" % detail)
    print("== http error ==")
    print(" ", caught.dialog_text().replace("\n", " | "))
    print(" ", detail)


def directory_call_does_not_open_the_window(profile):
    """plugin:// root must end the directory and must not enter doModal."""
    import sys

    xbmc = sys.modules["xbmc"]
    xbmcgui = sys.modules["xbmcgui"]
    xbmcplugin = sys.modules["xbmcplugin"]
    builtins = []
    modal = []

    class WindowXML(object):
        def __init__(self, *args, **kwargs):
            pass

        def doModal(self):
            modal.append("doModal")
            raise SystemExit("doModal ran inside the directory call")

        def show(self):
            modal.append("show")

        def close(self):
            modal.append("close")

    xbmcgui.WindowXML = WindowXML
    xbmc.executebuiltin = lambda command: builtins.append(command)
    directory = []

    def end_of_directory(handle, succeeded=True, **kwargs):
        directory.append({"end": True, "succeeded": succeeded})

    xbmcplugin.end_of_directory_prev = xbmcplugin.endOfDirectory
    xbmcplugin.endOfDirectory = end_of_directory
    from resources.lib.plugin import run

    run(["plugin://plugin.video.kodidisney/", "1", ""])
    xbmcplugin.endOfDirectory = xbmcplugin.end_of_directory_prev
    del xbmcgui.WindowXML
    if modal:
        raise SystemExit("window method called from the directory: %s" % modal)
    if not directory or directory[0].get("succeeded") is not False:
        raise SystemExit("directory did not finish first: %s" % directory)
    if not builtins or not builtins[0].startswith("RunScript(plugin.video.kodidisney"):
        raise SystemExit("window was not queued: %s" % builtins)
    print("== directory does not open the window ==")
    print(" ", directory[0], builtins[0])


def refused_window_returns(profile):
    """A busy dialog or a refused activation must return and notify."""
    import sys

    xbmc = sys.modules["xbmc"]
    xbmcgui = sys.modules["xbmcgui"]
    xbmc.sleep = lambda _ms: None
    xbmc.executebuiltin = lambda _command: None
    state = {"busy": True}
    xbmc.getCondVisibility = lambda _cond: state["busy"]
    notes = []
    calls = []

    class Dialog(object):
        def notification(self, heading, message, icon=None, time=0):
            notes.append(message)

    xbmcgui.Dialog = Dialog

    class WindowXML(object):
        def __init__(self, *args, **kwargs):
            pass

        def doModal(self):
            import time

            calls.append("doModal")
            for _ in range(200):
                if self.finished:
                    return
                time.sleep(0.01)
            raise SystemExit("doModal hung after a refused activation")

        def close(self):
            calls.append("close")
            self.finished = True

    xbmcgui.WindowXML = WindowXML
    sys.modules["xbmcaddon"].Addon = lambda: type(
        "A",
        (),
        {
            "getAddonInfo": lambda self, key: profile if key == "profile" else "",
            "getSetting": lambda self, key: "regular" if key == "quality" else "",
        },
    )()
    # Import after WindowXML exists so SmoothWindow subclasses this stub.
    sys.modules.pop("resources.lib.ui", None)
    import resources.lib

    if hasattr(resources.lib, "ui"):
        delattr(resources.lib, "ui")
    from resources.lib.ui import open_home

    open_home(object(), activate_timeout=0.2)
    if calls:
        raise SystemExit("busy dialog still called the window: %s" % calls)
    if notes != ["Kodi was still busy, so the window was not opened."]:
        raise SystemExit("busy path notes: %s" % notes)

    state["busy"] = False
    open_home(object(), activate_timeout=0.2)
    if "doModal" not in calls or "close" not in calls:
        raise SystemExit("refused activation calls: %s" % calls)
    if "The window did not open." not in notes:
        raise SystemExit("refused path notes: %s" % notes)
    print("== refused window returns ==")
    print(" ", " | ".join(notes))


def artwork_and_avatar_follow_android():
    import tempfile

    from resources.lib.disney import Client, _artwork, _poster

    hero_node = {
        "visuals": {
            "artwork": {
                "standard": {
                    "background": {"1.78": {"imageId": "HERO_ID"}},
                    "tile": {"0.71": {"imageId": "POSTER_ID"}},
                }
            }
        }
    }
    hero = _artwork(hero_node)
    poster = _poster(hero_node)
    if hero != "https://disney.images.edge.bamgrid.com/ripcut-delivery/v2/variant/disney/HERO_ID/scale?width=900&format=jpeg":
        raise SystemExit("hero %s" % hero)
    if poster != "https://disney.images.edge.bamgrid.com/ripcut-delivery/v2/variant/disney/POSTER_ID/scale?width=400&format=jpeg":
        raise SystemExit("poster %s" % poster)
    direct = {"visuals": {"artwork": {"standard": {"background": {"1.78": {"url": "https://images.example.test/hero.jpg"}}}}}}
    if _artwork(direct) != "https://images.example.test/hero.jpg":
        raise SystemExit("direct hero")
    calls = []

    def transport(url, payload, headers):
        calls.append(url)
        if "avatar/v1.9/batch" in url:
            return {
                "data": {
                    "Avatars": {
                        "avatars": [
                            {
                                "avatarId": "ava-1",
                                "image": {"tile": {"1.00": {"avatar": {"default": {"url": "https://images.example.test/avatar"}}}}},
                            }
                        ]
                    }
                }
            }
        return {
            "data": {
                "me": {
                    "account": {
                        "id": "acct",
                        "activeProfile": {"id": "prof"},
                        "profiles": [
                            {
                                "id": "prof",
                                "name": "Home",
                                "attributes": {
                                    "avatar": {"id": "ava-1"},
                                    "languagePreferences": {"appLanguage": "en"},
                                    "kidsModeEnabled": False,
                                    "parentalControls": {"isPinProtected": False},
                                },
                            }
                        ],
                    },
                    "activeSession": {
                        "location": {"countryCode": "US"},
                        "preferredMaturityRating": {"impliedMaturityRating": 1830},
                    },
                }
            }
        }

    folder = tempfile.mkdtemp(prefix="kodidisney-avatar-")
    client = Client(folder, transport=transport)
    client.save_session("test-access-token", "test-refresh-token")
    image = client.avatar_image()
    if image != "https://images.example.test/avatar/scale?width=900":
        raise SystemExit("avatar %s" % image)
    batch = [url for url in calls if "avatar/v1.9/batch" in url]
    expected = (
        "https://disney.api.edge.bamgrid.com/avatar/v1.9/batch?language=en"
        "&country_code=US&audience=k-false,l-true&maturity=1830&avatarIds=ava-1"
    )
    if batch != [expected]:
        raise SystemExit("avatar url %s" % batch)
    print("== artwork and avatar ==")
    print(" hero", hero)
    print(" avatar", image)


def former_stubs_call_disney():
    """Every former placeholder action hits a Disney catalog call and returns titles."""
    import os
    import tempfile

    addon = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "plugin.video.kodidisney"))
    for folder, _dirs, names in os.walk(addon):
        for name in names:
            if not name.endswith((".py", ".xml", ".txt", ".po")):
                continue
            text = open(os.path.join(folder, name), encoding="utf-8").read()
            if "wasn't included in this build" in text or "not in this Kodi build" in text:
                raise SystemExit("placeholder still in %s" % name)

    from resources.lib.disney import BRAND_SET, Client

    calls = []

    def transport(url, payload, headers):
        calls.append(url)
        if url.endswith("/globalNav"):
            return {
                "data": {
                    "items": [
                        {"title": "Hulu", "actions": [{"type": "browse", "pageId": "hulu-page"}]},
                        {"title": "ESPN", "actions": [{"type": "browse", "pageId": "espn-page"}]},
                    ]
                }
            }
        if "refId=home" in url:
            return {"data": {"deeplink": {"actions": [{"type": "browse", "pageId": "home-page"}]}}}
        if "refId=watchlist" in url:
            return {"data": {"deeplink": {"actions": [{"type": "browse", "pageId": "wl-page"}]}}}
        if "home-page" in url:
            return {
                "data": {
                    "page": {
                        "containers": [
                            {"type": "set", "id": "cw-set", "visuals": {"title": "Continue Watching"}},
                        ]
                    }
                }
            }
        if "cw-set" in url:
            return {
                "data": {
                    "set": {
                        "items": [
                            {
                                "type": "view",
                                "infoBlock": "page-cw",
                                "visuals": {"title": "In Progress"},
                                "actions": [
                                    {"type": "playback", "resourceId": "res-cw"},
                                    {"type": "modifySaves", "infoBlock": "act-cw"},
                                ],
                            }
                        ]
                    }
                }
            }
        if "wl-page" in url:
            return {"data": {"page": {"containers": [{"type": "set", "id": "wl-set", "visuals": {"title": "Watchlist"}}]}}}
        if "wl-set" in url:
            return {
                "data": {
                    "set": {
                        "items": [
                            {
                                "type": "view",
                                "visuals": {"title": "Saved Show"},
                                "actions": [{"type": "playback", "resourceId": "res-saved"}],
                            }
                        ]
                    }
                }
            }
        if "hulu-page" in url:
            return {
                "data": {
                    "page": {
                        "containers": [
                            {"type": "set", "id": "studios-set", "visuals": {"title": "Studios and Networks"}}
                        ]
                    }
                }
            }
        if "studios-set" in url:
            return {
                "data": {
                    "set": {
                        "items": [
                            {
                                "type": "view",
                                "visuals": {"title": "FX"},
                                "actions": [{"type": "browse", "pageId": "fx-page"}],
                            }
                        ]
                    }
                }
            }
        if "espn-page" in url:
            return {
                "data": {
                    "page": {
                        "items": [
                            {
                                "type": "view",
                                "visuals": {"title": "NFL Live"},
                                "actions": [{"type": "playback", "resourceId": "res-nfl"}],
                            }
                        ]
                    }
                }
            }
        if BRAND_SET in url:
            return {
                "data": {
                    "set": {
                        "items": [
                            {"type": "set", "id": "pixar-set", "visuals": {"title": "Pixar"}},
                        ]
                    }
                }
            }
        if "/season/" in url:
            return {
                "data": {
                    "season": {
                        "items": [
                            {
                                "type": "view",
                                "visuals": {"title": "Episode 1"},
                                "actions": [{"type": "playback", "resourceId": "ep-1"}],
                            }
                        ]
                    }
                }
            }
        if url.endswith("/envelope"):
            if not isinstance(payload, list) or payload[0]["data"]["event_type"] != "add":
                raise SystemExit("watchlist body %s" % payload)
            if not payload[0]["type"].endswith("watchlist"):
                raise SystemExit("watchlist type")
            return {}
        if "/page/" in url and "episodes" in url:
            return {
                "data": {
                    "page": {
                        "type": "episodes",
                        "seasons": [{"id": "season-1", "visuals": {"title": "Season 1"}}],
                    }
                }
            }
        return {"data": {"page": {"items": []}}}

    folder = tempfile.mkdtemp(prefix="kodidisney-stubs-")
    client = Client(folder, transport=transport)
    client.save_session("test-access-token", "test-refresh-token", "prof-1", "sess-1")
    continued = client.continue_watching()
    if [row["title"] for row in continued] != ["In Progress"]:
        raise SystemExit("continue %s" % continued)
    if continued[0].get("save_page") != "page-cw" or continued[0].get("save_action") != "act-cw":
        raise SystemExit("watchlist blocks missing")
    saved = client.watchlist_titles()
    if [row["title"] for row in saved] != ["Saved Show"]:
        raise SystemExit("watchlist %s" % saved)
    hulu = client.hulu_studios()
    if [row["title"] for row in hulu] != ["FX"]:
        raise SystemExit("hulu %s" % hulu)
    espn = client.espn_titles()
    if [row["title"] for row in espn] != ["NFL Live"]:
        raise SystemExit("espn %s" % espn)
    brands = client.brand_rows()
    if brands[0]["title"] != "Pixar" or brands[0].get("set_id") != "pixar-set":
        raise SystemExit("brands %s" % brands)
    episodes = client.browse_ref("season", "season-1")
    if [row["title"] for row in episodes] != ["Episode 1"] or episodes[0].get("resource_id") != "ep-1":
        raise SystemExit("season %s" % episodes)
    series = client.browse_ref("page", "show-episodes")
    if [row.get("season_id") for row in series] != ["season-1"]:
        raise SystemExit("series %s" % series)
    client.save_watchlist("page-cw", "act-cw", True)
    if not any(url.endswith("/envelope") for url in calls):
        raise SystemExit("watchlist was not posted")
    print("== former stubs ==")
    print(" continue", continued[0]["title"], "watchlist", saved[0]["title"], "hulu", hulu[0]["title"])


def smooth_dis_gaps():
    """Genre feeds, pagination past 40, offline continue watching, and telemetry."""
    import tempfile

    from resources.lib.disney import Client, DisneyError

    pages = {"calls": []}

    def paged(url, payload, headers):
        pages["calls"].append(url)
        if "offset=0" in url:
            items = [
                {
                    "type": "view",
                    "visuals": {"title": "Item %s" % index},
                    "actions": [{"type": "playback", "resourceId": "r%s" % index}],
                }
                for index in range(40)
            ]
            return {"data": {"set": {"items": items, "pagination": {"hasMore": True}}}}
        if "offset=40" in url:
            return {
                "data": {
                    "set": {
                        "items": [
                            {
                                "type": "view",
                                "visuals": {"title": "Item 40"},
                                "actions": [{"type": "playback", "resourceId": "r40"}],
                            }
                        ],
                        "pagination": {"hasMore": False},
                    }
                }
            }
        raise DisneyError("network", api_message="unexpected %s" % url)

    folder = tempfile.mkdtemp(prefix="kodidisney-page-")
    client = Client(folder, transport=paged)
    client.save_session("test-access-token", "test-refresh-token", "prof-1")
    collected = client.collect_set("studio-set")
    if len(collected) != 41 or collected[-1]["title"] != "Item 40":
        raise SystemExit("pagination %s" % len(collected))
    if not any("offset=40" in url for url in pages["calls"]):
        raise SystemExit("second page was not requested")

    def genres(url, payload, headers):
        if "refId=movies" in url:
            return {"data": {"deeplink": {"actions": [{"type": "browse", "pageId": "movies-page"}]}}}
        if "refId=series" in url:
            return {"data": {"deeplink": {"actions": [{"type": "browse", "pageId": "series-page"}]}}}
        if "movies-page" in url:
            return {
                "data": {
                    "page": {
                        "containers": [
                            {"type": "set", "id": "comedy-movies", "visuals": {"title": "Comedy"}},
                            {"type": "set", "id": "action-movies", "visuals": {"title": "Action"}},
                        ]
                    }
                }
            }
        if "series-page" in url:
            return {
                "data": {
                    "page": {
                        "containers": [
                            {"type": "set", "id": "comedy-series", "visuals": {"title": "Comedy"}},
                        ]
                    }
                }
            }
        if "comedy-movies" in url:
            return {
                "data": {
                    "set": {
                        "items": [
                            {
                                "type": "view",
                                "visuals": {"title": "Movie Laugh"},
                                "actions": [{"type": "playback", "resourceId": "m1"}],
                            }
                        ]
                    }
                }
            }
        if "comedy-series" in url:
            return {
                "data": {
                    "set": {
                        "items": [
                            {
                                "type": "view",
                                "visuals": {"title": "Series Laugh"},
                                "actions": [{"type": "playback", "resourceId": "s1"}],
                            }
                        ]
                    }
                }
            }
        raise DisneyError("network", api_message=url)

    genre_client = Client(tempfile.mkdtemp(prefix="kodidisney-genre-"), transport=genres)
    genre_client.save_session("test-access-token", "test-refresh-token", "prof-1")
    genres_rows = genre_client.genre_rows()
    comedy = [row for row in genres_rows if row["title"] == "Comedy"]
    if len(comedy) != 1 or len(comedy[0].get("feed") or []) != 2:
        raise SystemExit("genre rows %s" % genres_rows)
    fed = genre_client.browse_feed(comedy[0]["feed"])
    titles = sorted(row["title"] for row in fed["rows"])
    if titles != ["Movie Laugh", "Series Laugh"]:
        raise SystemExit("feed %s" % titles)

    offline = Client(tempfile.mkdtemp(prefix="kodidisney-offline-"), transport=paged)
    offline.save_session("test-access-token", "test-refresh-token", "prof-9")
    offline.remember_progress("local-1", 5000, 100000, False, {"title": "On this TV", "resource_id": "local-1"})
    if offline.saved_position("local-1") != 5000:
        raise SystemExit("saved position %s" % offline.saved_position("local-1"))

    def down(url, payload, headers):
        raise DisneyError("network", api_message="offline")

    offline.transport = down
    local_rows = offline.continue_watching()
    if [row["title"] for row in local_rows] != ["On this TV"]:
        raise SystemExit("offline continue %s" % local_rows)

    posted = []

    def telemetry(url, payload, headers):
        posted.append((url, payload, headers.get("Content-Type"), headers.get("X-Application-Version")))
        return {}

    reporter = Client(tempfile.mkdtemp(prefix="kodidisney-telemetry-"), transport=telemetry)
    reporter.save_session("test-access-token", "test-refresh-token", "prof-1")
    if reporter.report_progress("", "fg", 1000):
        raise SystemExit("empty media id should not post")
    if not reporter.report_progress("media-1", "fguid-1", 15000):
        raise SystemExit("telemetry was not accepted")
    url, payload, content_type, version = posted[0]
    if not url.endswith("/telemetry"):
        raise SystemExit(url)
    if payload[0]["server"] != {"fguid": "fguid-1", "mediaId": "media-1"}:
        raise SystemExit(payload)
    if payload[0]["client"]["play_head"] != 15:
        raise SystemExit(payload[0]["client"])
    if content_type != 'application/json; event="urn:bamtech:api:batch"; version=1':
        raise SystemExit(content_type)
    if version != "26.6.0+rc5-2026.04.21.0":
        raise SystemExit(version)
    print("== smooth-dis gaps ==")
    print(" pages", len(collected), "genres", titles, "offline", local_rows[0]["title"])


def old_pillow_paints_the_orb():
    """Kodi 21's Pillow FreeTypeFont has getsize and no getbbox."""
    from PIL import Image, ImageFont

    from resources.lib.pillowcompat import lanczos, text_bbox
    from resources.lib.serif import render_title
    from resources.lib.ui import _circle

    class OldFont(object):
        def __init__(self, inner):
            self._inner = inner

        def getsize(self, text):
            if hasattr(self._inner, "getbbox"):
                box = self._inner.getbbox(text)
                return (max(1, box[2] - box[0]), max(1, box[3] - box[1]))
            return self._inner.getsize(text)

        def __getattr__(self, name):
            if name in ("getbbox", "getlength"):
                raise AttributeError(name)
            return getattr(self._inner, name)

    real_truetype = ImageFont.truetype
    font_path = os.path.join(ADDON, "resources", "skins", "Default", "fonts", "NotoSerifDisplay-Regular.ttf")

    class _OldImage(object):
        LANCZOS = 1
        ANTIALIAS = 1

    if lanczos(_OldImage) != 1:
        raise SystemExit("lanczos fallback")

    def wrapped(path, size=10, *args, **kwargs):
        return OldFont(real_truetype(path, size, *args, **kwargs))

    folder = tempfile.mkdtemp(prefix="kodidisney-pillow-")
    try:
        ImageFont.truetype = wrapped
        sample = wrapped(font_path, 32)
        if hasattr(sample, "getbbox"):
            raise SystemExit("old font still exposes getbbox")
        box = text_bbox("The Mandalorian", sample, object())
        if box[2] <= box[0] or box[3] <= box[1]:
            raise SystemExit("text box %s" % (box,))
        title_path = os.path.join(folder, "title.png")
        painted = render_title("The Mandalorian", title_path, 480, 96, 40)
        if not painted or os.path.getsize(painted) < 32:
            raise SystemExit("title png %s" % painted)
        poster = os.path.join(folder, "poster.png")
        Image.new("RGBA", (90, 130), (30, 70, 140, 255)).save(poster)
        orb = _circle(poster, title="The Mandalorian", meta="TV-14")
        if not orb or not os.path.isfile(orb) or os.path.getsize(orb) < 32:
            raise SystemExit("orb png %s" % orb)
    finally:
        ImageFont.truetype = real_truetype
    print("== old pillow ==")
    print(" title", os.path.getsize(painted), "orb", os.path.getsize(orb))


def smooth_077_rules():
    """0.7.7 filters, watch clocks, Hulu's 5-slot window, and the double-Back exit."""
    from resources.lib.arc import guide_slots, studio_window
    from resources.lib.disney import _media_kind, keep_row, left_label, titles, watch_label
    from resources.lib.ui import clamped_index, exit_decision

    if studio_window(8, 0) != (0, 0, 5):
        raise SystemExit("studio start %s" % (studio_window(8, 0),))
    if studio_window(8, 2) != (0, 2, 5):
        raise SystemExit("studio center %s" % (studio_window(8, 2),))
    if studio_window(8, 3) != (1, 2, 5):
        raise SystemExit("studio scroll %s" % (studio_window(8, 3),))
    if studio_window(8, 7) != (3, 4, 5):
        raise SystemExit("studio end %s" % (studio_window(8, 7),))
    olaf = {"title": "Olaf's Frozen Adventure", "media_kind": "movie"}
    if not keep_row(olaf, "movies") or not keep_row(olaf, "all"):
        raise SystemExit("short movie was hidden")
    if keep_row({"media_kind": "trailer", "title": "Trailer"}, "all"):
        raise SystemExit("trailer kept")
    if keep_row({"media_kind": "short", "title": "Short"}, "movies"):
        raise SystemExit("short kept")
    if keep_row({"media_kind": "movie"}, "tv") or not keep_row({"media_kind": "series"}, "tv"):
        raise SystemExit("tv filter")
    trailer = {"type": "trailer", "visuals": {"title": "Preview", "metastringParts": {"runtime": {"text": "90s"}}}}
    movie = {"visuals": {"title": "Olaf's Frozen Adventure", "metastringParts": {"runtime": {"text": "22m"}}}}
    if _media_kind(trailer) != "trailer" or _media_kind(movie) != "movie":
        raise SystemExit("kinds %s %s" % (_media_kind(trailer), _media_kind(movie)))
    if watch_label(None) != "" or watch_label(100) != "Watched" or watch_label(0) != "Unwatched":
        raise SystemExit("watch edges")
    if watch_label(25, 60000) != "~0:15 played  ·  ~0:45 left":
        raise SystemExit(watch_label(25, 60000))
    if exit_decision("menu", 92) != "close" or exit_decision("menu", 10) != "close":
        raise SystemExit("landing back")
    if exit_decision("home", 92) != "back":
        raise SystemExit("child back should not close")
    if left_label(25, 60000) != "~0:45 left" or left_label(100, 60000) != "Watched" or left_label(None) != "":
        raise SystemExit(left_label(25, 60000))
    trailer = {
        "type": "view",
        "contentType": "trailer",
        "visuals": {"title": "Preview"},
        "actions": [{"type": "playback", "resourceId": "trailer-resource"}],
    }
    if titles(trailer):
        raise SystemExit("trailer with a play id was kept")
    olaf_page = {
        "type": "view",
        "visuals": {"title": "Olaf's Frozen Adventure", "metastringParts": {"runtime": {"runtimeMs": 1320000}}},
        "actions": [{"type": "playback", "resourceId": "olaf"}],
    }
    olaf_rows = titles(olaf_page)
    if not olaf_rows or olaf_rows[0]["media_kind"] != "movie" or olaf_rows[0]["duration_ms"] != 1320000:
        raise SystemExit("olaf %s" % (olaf_rows,))
    slots = guide_slots(["Disney", "Pixar", "Marvel", "Star Wars", "National Geographic", "The Simpsons"], 4)
    if not any(slot["index"] == 4 for slot in slots):
        raise SystemExit("national geographic left the arc %s" % (slots,))
    if clamped_index(8, 7) != 7 or clamped_index(8, 99) != 7 or clamped_index(0, 3) != 0:
        raise SystemExit("scroll restore")
    print("== smooth 0.7.7 ==")
    print(" studios", studio_window(8, 7), "watch", watch_label(25, 60000), "arc", len(slots))


def handshake_retries_over_ipv4():
    """A handshake timeout on the first attempt retries, and the retry is IPv4."""
    import urllib.error

    from resources.lib import disney

    calls = []

    class Response(object):
        status = 200

        def read(self):
            return b'{"ok": true}'

    def fake_open(request, timeout=8, ipv4=None):
        calls.append(timeout)
        if len(calls) == 1:
            raise urllib.error.URLError(TimeoutError("_ssl.c:1119: The handshake operation timed out"))
        return Response()

    original = disney._urlopen
    disney._urlopen = fake_open
    try:
        data = disney.urllib_transport("https://disney.api.edge.bamgrid.com/explore/v1.10/set/watchlist", None, {})
    finally:
        disney._urlopen = original
    if calls != [8, 8]:
        raise SystemExit("handshake attempts %s" % (calls,))
    if data != {"ok": True}:
        raise SystemExit(data)
    print("== handshake retry ==")
    print(" attempts", calls)


def artwork_timeout_stays_quiet():
    """A picture that never connects returns empty bytes and does not raise."""
    import urllib.error

    from resources.lib import disney

    def always_timeout(request, timeout, ipv4=False):
        raise urllib.error.URLError(TimeoutError("_ssl.c:1119: The handshake operation timed out"))

    original = disney._urlopen
    disney._urlopen = always_timeout
    try:
        data = disney.fetch_bytes("https://disney.images.edge.bamgrid.com/avatar.png", timeout=8)
    finally:
        disney._urlopen = original
    if data != b"":
        raise SystemExit("artwork timeout returned %s" % (data[:20],))
    print("== artwork timeout ==")
    print(" bytes", 0)


def landing_circle_has_a_clear_margin():
    """The avatar PNG is transparent on all four edges, not clipped flat."""
    import tempfile

    from PIL import Image, ImageDraw

    from resources.lib.ui import _circle

    folder = tempfile.mkdtemp()
    src = os.path.join(folder, "avatar.png")
    art = Image.new("RGBA", (400, 400), (180, 40, 40, 255))
    ImageDraw.Draw(art).ellipse((20, 20, 380, 380), fill=(240, 200, 80, 255))
    art.save(src)
    previous = os.environ.get("KODIDISNEY_SHOTS")
    os.environ["KODIDISNEY_SHOTS"] = folder
    try:
        painted = _circle(src)
    finally:
        if previous is None:
            os.environ.pop("KODIDISNEY_SHOTS", None)
        else:
            os.environ["KODIDISNEY_SHOTS"] = previous
    if not painted or not os.path.isfile(painted):
        raise SystemExit("circle was not painted")
    image = Image.open(painted).convert("RGBA")
    width, height = image.size
    pixels = image.load()
    for x in range(width):
        if pixels[x, 0][3] or pixels[x, height - 1][3]:
            raise SystemExit("circle touches the top or bottom")
    for y in range(height):
        if pixels[0, y][3] or pixels[width - 1, y][3]:
            raise SystemExit("circle touches the left or right")
    if pixels[width // 2, height // 2][3] == 0:
        raise SystemExit("circle center is empty")
    print("== circle margin ==")
    print(" size", image.size)


def landing_back_closes_immediately():
    """The first Back or Escape on the landing screen closes the window."""
    from resources.lib.ui import SmoothWindow

    class Action(object):
        def __init__(self, action_id, button=0):
            self.action_id = action_id
            self.button = button

        def getId(self):
            return self.action_id

        def getButtonCode(self):
            return self.button

    def one_press(action):
        window = SmoothWindow("SmoothHome.xml", "/", "Default", "1080i")
        window.view = "menu"
        window.history = [{"view": "home"}]
        closed = []
        window.close = lambda: closed.append(window.view)
        window._handle_action(action)
        if closed != ["menu"]:
            raise SystemExit("first press did not close: %s %s" % (action.getId(), closed))
        if window.history:
            raise SystemExit("history kept the window open")

    one_press(Action(92))
    one_press(Action(10))
    one_press(Action(0, 61467))
    print("== landing back ==")
    print(" closed", 92, 10, "escape")


def scott_0215_fixes():
    """Profile chooser, direct artwork URLs, episode numbers, season ends, and play time."""
    import tempfile

    from PIL import Image

    from resources.lib.disney import (
        Client,
        display_art,
        episode_label,
        fetch_bytes,
        merge_progress,
        progress_record,
        season_step,
        titles,
        watch_label,
    )
    from resources.lib.ui import activate_profile

    skin = os.path.join(ADDON, "resources", "skins", "Default", "1080i", "SmoothHome.xml")
    xml = open(skin, encoding="utf-8").read()
    if 'id="134"' not in xml or "<onleft>134</onleft>" not in xml:
        raise SystemExit("profile circle is not a D-pad target")
    if 'id="1110"' not in xml or "ListItem.Art(thumb)" not in xml:
        raise SystemExit("profile chooser has no avatar")

    class Switch(object):
        def __init__(self):
            self.calls = []

        def switch_profile(self, profile_id, pin=None):
            self.calls.append((profile_id, pin))

    client = Switch()
    if activate_profile(client, {"id": "kids", "name": "Kids", "pin": False}) != "switched":
        raise SystemExit("profile did not switch")
    if activate_profile(client, {"id": "pin", "pin": True}, "") != "pin":
        raise SystemExit("pin was skipped")
    if activate_profile(client, {"id": "pin", "pin": True}, "1234") != "switched":
        raise SystemExit("pin profile did not switch")
    if client.calls != [("kids", None), ("pin", "1234")]:
        raise SystemExit(client.calls)

    calls = []
    import resources.lib.disney as disney_mod

    original = disney_mod.fetch_bytes

    def boom(*_args, **_kwargs):
        calls.append("download")
        raise AssertionError("artwork download blocked the screen")

    disney_mod.fetch_bytes = boom
    try:
        hero = display_art({"art": "", "poster": "https://cdn.example/poster.jpg", "title": "Andor"})
        direct = display_art({"art": "https://cdn.example/hero.jpg", "poster": "https://cdn.example/poster.jpg"})
    finally:
        disney_mod.fetch_bytes = original
    if calls or hero != "https://cdn.example/poster.jpg" or direct != "https://cdn.example/hero.jpg":
        raise SystemExit("art %s %s %s" % (hero, direct, calls))
    if hero == direct:
        raise SystemExit("two titles would share one texture filename")
    page = {
        "type": "view",
        "visuals": {
            "title": "Only A Tile",
            "artwork": {"standard": {"tile": {"0.71": {"imageId": "TILE_ONLY"}}}},
        },
        "actions": [{"type": "playback", "resourceId": "tile"}],
    }
    tiled = titles(page)
    if not tiled or "TILE_ONLY" not in tiled[0]["art"]:
        raise SystemExit("tile fallback %s" % tiled)
    cut = Image.open(os.path.join(ADDON, "resources", "skins", "Default", "media", "circle_cutout.png")).convert("RGBA")
    width, height = cut.size
    if cut.getpixel((0, 0))[3] == 0 or cut.getpixel((width // 2, height // 2))[3] != 0:
        raise SystemExit("cutout is not a frame with a clear hole")

    first = {
        "type": "view",
        "visuals": {"title": "The Rescue", "episodeNumber": 1, "seasonNumber": 1},
        "actions": [{"type": "playback", "resourceId": "e1"}],
    }
    second = {
        "type": "view",
        "visuals": {"title": "The Next", "metastringParts": {"episodeNumber": 2}},
        "actions": [{"type": "playback", "resourceId": "e2"}],
    }
    one = titles(first)[0]
    two = titles(second)[0]
    label_one = episode_label(one["title"], one["episode_number"], one["season_number"])
    label_two = episode_label(two["title"], two["episode_number"], two["season_number"], 1)
    if "E1" not in label_one or "E2" not in label_two:
        raise SystemExit("%s / %s" % (label_one, label_two))
    omitted = episode_label("Cold Open", 0, 1, 0)
    if not omitted.startswith("S1 E1"):
        raise SystemExit(omitted)

    if season_step(0, 4, -1) != 0 or season_step(3, 4, 1) != 3 or season_step(1, 4, 1) != 2:
        raise SystemExit("season wrap")
    if xml.count("<wrap>false</wrap>") < 2:
        raise SystemExit("season list can still wrap in the skin")

    partial = progress_record(30000, 100000, False)
    almost = progress_record(95000, 100000, False)
    ended = progress_record(10000, 100000, True)
    unstarted = progress_record(0, 100000, False)
    if partial["watched"] or partial["position"] != 30 or not almost["watched"] or not ended["watched"]:
        raise SystemExit("record %s %s %s" % (partial, almost, ended))
    if watch_label(merge_progress({}, partial)["progress"], 100000) != "~0:30 played  ·  ~1:10 left":
        raise SystemExit(watch_label(merge_progress({}, partial)["progress"], 100000))
    if watch_label(merge_progress({}, almost)["progress"], 100000) != "Watched":
        raise SystemExit("almost was not watched")
    if watch_label(merge_progress({}, unstarted)["progress"], 100000) != "Unwatched":
        raise SystemExit("unstarted")
    folder = tempfile.mkdtemp()
    store = Client(folder)
    store.save_session("access-token", "refresh-token", "profile-1")
    store.remember_progress("andor", 30000, 100000, False, {"title": "Andor", "resource_id": "andor"})
    saved = json.loads(open(os.path.join(folder, "progress.json"), encoding="utf-8").read())
    row = saved["positions"]["profile-1"]["andor"]
    if row["position"] != 30 or row["duration"] != 100 or row["watched"]:
        raise SystemExit(row)
    print("== scott 0.2.15 ==")
    print(" profile", client.calls[-1], "art", hero, "episodes", label_one, label_two)


def fast_0216():
    """Keep-alive, catalog cache, one-page open, and artwork that never blanks."""
    import gzip as gzip_mod
    import tempfile

    from resources.lib import disney
    from resources.lib.disney import Client
    from resources.lib.ui import image_update

    class Response(object):
        status = 200

        def __init__(self, body, encoding):
            self._body = body
            self._encoding = encoding

        def read(self):
            return self._body

        def getheader(self, name):
            if name.lower() == "content-encoding":
                return self._encoding
            return ""

    class Conn(object):
        made = 0

        def __init__(self, host, port=None, timeout=None):
            Conn.made += 1
            self.headers = {}

        def request(self, method, path, body=None, headers=None):
            self.headers = headers or {}

        def getresponse(self):
            return Response(gzip_mod.compress(b'{"ok": true}'), "gzip")

        def close(self):
            pass

    pool = disney._POOL
    original = pool.connect
    Conn.made = 0
    pool.connect = lambda scheme, host, port, timeout, ipv4: Conn(host, port, timeout)
    try:
        first = disney.urllib_transport("https://disney.api.edge.bamgrid.com/explore/v1.10/set/one", None, {})
        second = disney.urllib_transport("https://disney.api.edge.bamgrid.com/explore/v1.10/set/two", None, {"Accept": "application/json"})
    finally:
        pool.connect = original
        with pool._lock:
            pool._idle.clear()
    if Conn.made != 1 or first != {"ok": True} or second != {"ok": True}:
        raise SystemExit("pool %s %s" % (Conn.made, first))
    sent = Conn.made
    if sent != 1:
        raise SystemExit("connection was not reused")

    calls = []

    def transport(url, payload, headers):
        calls.append(url)
        if url.endswith("/envelope"):
            return {"accepted": True}
        if "refId=watchlist" in url:
            return {"data": {"deeplink": {"actions": [{"type": "browse", "pageId": "watch-page"}]}}}
        if "refId=movies" in url:
            return {"data": {"deeplink": {"actions": [{"type": "browse", "pageId": "movies-page"}]}}}
        if "refId=series" in url:
            return {"data": {"deeplink": {"actions": [{"type": "browse", "pageId": "series-page"}]}}}
        if "watch-page" in url or "movies-page" in url or "series-page" in url:
            return {"data": {"page": {"containers": [{"type": "set", "id": "shelf", "visuals": {"title": "Featured"}}]}}}
        if "/set/shelf" in url and "offset=0" in url:
            return {
                "data": {
                    "set": {
                        "items": [
                            {
                                "type": "view",
                                "visuals": {"title": "Andor"},
                                "actions": [{"type": "playback", "resourceId": "andor"}],
                            }
                        ],
                        "pagination": {"hasMore": True},
                    }
                }
            }
        raise SystemExit("unexpected %s" % url)

    folder = tempfile.mkdtemp(prefix="kodidisney-fast-")
    client = Client(folder, transport=transport)
    client.save_session("access-token", "refresh-token", "profile-1", "session-1")
    page = client.catalog_page("set", "shelf")
    if not page["next"] or len(calls) != 1:
        raise SystemExit("first page blocked %s %s" % (len(calls), page["next"]))
    again = client.catalog_page("set", "shelf")
    if len(calls) != 1 or again["rows"][0]["title"] != "Andor":
        raise SystemExit("set cache missed")
    client.catalog_page("deeplink", "watchlist")
    marked = len(calls)
    client.catalog_page("deeplink", "watchlist")
    if len(calls) != marked:
        raise SystemExit("deeplink was fetched twice")
    client.genre_rows()
    marked = len(calls)
    client.genre_rows()
    if len(calls) != marked:
        raise SystemExit("genres were fetched twice")
    client.save_watchlist("watch-page", "act", True)
    client.catalog_page("deeplink", "watchlist")
    if len(calls) == marked:
        raise SystemExit("watchlist cache survived a change")

    from resources.lib.disney import _artwork, _logo, _poster

    node = {
        "visuals": {
            "artwork": {
                "standard": {
                    "background": {"1.78": {"imageId": "HERO"}},
                    "tile": {"0.71": {"imageId": "POSTER"}},
                    "title_treatment": {"1.78": {"url": "https://disney.images.edge.bamgrid.com/ripcut-delivery/v2/variant/disney/LOGO/scale?width=100"}},
                }
            }
        }
    }
    hero = _artwork(node)
    poster = _poster(node)
    logo = _logo(node)
    if "width=900" not in hero or "format=jpeg" not in hero:
        raise SystemExit(hero)
    if "width=400" not in poster or "format=jpeg" not in poster:
        raise SystemExit(poster)
    if "width=500" not in logo or "format=png" not in logo:
        raise SystemExit(logo)
    if image_update("https://cdn/a.jpg", "https://cdn/a.jpg")[1]:
        raise SystemExit("same art was set again")
    if image_update("https://cdn/a.jpg", "")[1]:
        raise SystemExit("art was blanked")
    if image_update("https://cdn/a.jpg", "https://cdn/b.jpg") != ("https://cdn/b.jpg", True):
        raise SystemExit("new art was not applied")
    print("== fast 0.2.16 ==")
    print(" reused", Conn.made, "hero", hero)


def sticky_0217():
    """IPv4 sockets stay in the pool, hubs warm together, and a relaunch reads disk."""
    import tempfile
    import threading
    import time

    from resources.lib import disney
    from resources.lib.disney import Client

    class Response(object):
        status = 200

        def __init__(self):
            self._body = b'{"ok": true}'

        def read(self):
            return self._body

        def getheader(self, name):
            return ""

    class Conn(object):
        made = 0

        def __init__(self, host, port=None, timeout=None):
            Conn.made += 1

        def request(self, method, path, body=None, headers=None):
            return None

        def getresponse(self):
            return Response()

        def close(self):
            return None

    pool = disney._POOL
    original = pool.connect
    Conn.made = 0
    pool.connect = lambda scheme, host, port, timeout, ipv4: Conn(host, port, timeout)
    try:
        disney.urllib_transport("https://disney.api.edge.bamgrid.com/explore/v1.10/set/one", None, {})
        import urllib.request

        request = urllib.request.Request("https://disney.api.edge.bamgrid.com/explore/v1.10/set/two")
        disney._urlopen(request, timeout=8, ipv4=False)
    finally:
        pool.connect = original
        with pool._lock:
            pool._idle.clear()
    if Conn.made != 1:
        raise SystemExit("ipv4=False opened another socket %s" % Conn.made)

    state = {"inflight": 0, "peak": 0}
    lock = threading.Lock()

    def transport(url, payload, headers):
        with lock:
            state["inflight"] += 1
            state["peak"] = max(state["peak"], state["inflight"])
        time.sleep(0.05)
        with lock:
            state["inflight"] -= 1
        if "deeplink" in url:
            ref = "home"
            for name in ("movies", "series", "watchlist", "home"):
                if ("refId=%s" % name) in url:
                    ref = name
            return {"data": {"deeplink": {"actions": [{"type": "browse", "pageId": ref + "-page"}]}}}
        if "/page/" in url:
            return {"data": {"page": {"containers": [{"type": "set", "id": "shelf", "visuals": {"title": "Featured"}}]}}}
        if "/set/" in url:
            return {
                "data": {
                    "set": {
                        "items": [
                            {
                                "type": "view",
                                "visuals": {"title": "Andor"},
                                "actions": [{"type": "playback", "resourceId": "andor"}],
                            }
                        ]
                    }
                }
            }
        return {"data": {}}

    folder = tempfile.mkdtemp(prefix="kodidisney-sticky-")
    client = Client(folder, transport=transport)
    client.save_session("access-token", "refresh-token", "profile-1")
    client.prewarm()
    if state["peak"] < 2:
        raise SystemExit("prewarm stayed serial %s" % state["peak"])
    disk = open(client.profile.joinpath("catalog_cache.json"), encoding="utf-8").read()
    if "access-token" in disk or "refresh-token" in disk or "profile-1" in disk:
        raise SystemExit("catalog cache stored a secret")
    calls = {"n": 0}

    def boom(url, payload, headers):
        calls["n"] += 1
        raise SystemExit("fresh client used the network %s" % url)

    again = Client(folder, transport=boom)
    again.save_session("access-token", "refresh-token", "profile-1")
    page = again.catalog_page("set", "shelf")
    if calls["n"] or not page["rows"] or page["rows"][0]["title"] != "Andor":
        raise SystemExit("disk cache miss %s %s" % (calls["n"], page))
    print("== sticky 0.2.17 ==")
    print(" sockets", Conn.made, "parallel", state["peak"])


def inline_0218():
    """Inline page items skip the set request, and a slow hub does not block the click."""
    import tempfile
    import time

    from resources.lib.disney import Client
    from resources.lib.ui import SmoothWindow

    calls = []

    def transport(url, payload, headers):
        calls.append(url)
        if "refId=home" in url:
            return {"data": {"deeplink": {"actions": [{"type": "browse", "pageId": "home-page"}]}}}
        if "home-page" in url:
            return {
                "data": {
                    "page": {
                        "containers": [
                            {
                                "type": "set",
                                "id": "for-you",
                                "visuals": {"title": "For You"},
                                "pagination": {"hasMore": True},
                                "items": [
                                    {
                                        "type": "view",
                                        "visuals": {"title": "Andor"},
                                        "actions": [{"type": "playback", "resourceId": "andor"}],
                                    }
                                ],
                            }
                        ]
                    }
                }
            }
        raise SystemExit("follow-up request %s" % url)

    folder = tempfile.mkdtemp(prefix="kodidisney-inline-")
    client = Client(folder, transport=transport)
    client.save_session("access-token", "refresh-token", "profile-1")
    screen = client.home_screen()
    if screen["rows"][0]["title"] != "Andor" or not screen.get("next"):
        raise SystemExit("inline home %s" % screen)
    if any("/set/" in url for url in calls):
        raise SystemExit("set waterfall %s" % calls)

    class Box(object):
        def __getattr__(self, _name):
            return lambda *_args, **_kwargs: 0

    class Slow(object):
        def home_ready(self):
            return False

        def home_screen(self):
            time.sleep(0.25)
            return {"rows": [{"title": "Andor"}], "next": None}

        def progress_for(self, _resource):
            return None

    window = SmoothWindow("SmoothHome.xml", "/", "Default", "1080i")
    window.getControl = lambda _id: Box()
    window.setProperty = lambda *_args: None
    window.setFocusId = lambda *_args: None
    window.client = Slow()
    window.view = "menu"
    started = time.time()
    window._open_home()
    elapsed = time.time() - started
    if elapsed >= 0.05 or window.view != "home" or window.screen_title != "For You":
        raise SystemExit("click blocked %.3f %s" % (elapsed, window.view))
    time.sleep(0.4)
    if not window.results or window.results[0]["title"] != "Andor":
        raise SystemExit("worker did not paint %s" % window.results)

    window = SmoothWindow("SmoothHome.xml", "/", "Default", "1080i")
    window.getControl = lambda _id: Box()
    window.setProperty = lambda *_args: None
    window.setFocusId = lambda *_args: None
    window.client = Slow()
    window.view = "menu"
    window._open_home()
    window._back()
    time.sleep(0.4)
    if window.view != "menu":
        raise SystemExit("back did not restore %s" % window.view)
    if any((row or {}).get("title") == "Andor" for row in window.results or []):
        raise SystemExit("stale worker overwrote the menu")
    print("== inline 0.2.18 ==")
    print(" calls", len(calls), "click_ms", int(elapsed * 1000))


def _jwt(exp):
    import base64
    import json

    payload = base64.urlsafe_b64encode(json.dumps({"exp": int(exp)}).encode("utf-8")).decode("ascii").rstrip("=")
    return "eyJhbGciOiJub25lIn0." + payload + ".sig"


def features_0219():
    """Focus prefetch, milestones, progress backoff, token refresh, tracks, and artwork."""
    import tempfile
    import threading
    import time

    from resources.lib.disney import (
        ArtPrefetcher,
        Client,
        DisneyError,
        PlaybackGuide,
        choose_tracks,
        parse_milestones,
        prefs_from_active,
    )
    from resources.lib.plugin import ProgressPlayer, apply_playback_decision
    from resources.lib.ui import FocusAhead

    pages = []
    nexts = []
    arts = []
    ahead = FocusAhead(pages.append, nexts.append, arts.append, delay=0.3)
    ahead.move({"page_id": "cold"}, 0, 30, {"kind": "set", "ref": "early", "offset": 0}, ["https://cdn/cold.jpg"])
    ahead.move({"page_id": "resting"}, 1, 30, {"kind": "set", "ref": "early", "offset": 0}, ["https://cdn/rest.jpg"])
    time.sleep(0.12)
    if pages:
        raise SystemExit("focus prefetch was not debounced %s" % pages)
    time.sleep(0.4)
    if pages != ["resting"] or nexts:
        raise SystemExit("debounce %s %s" % (pages, nexts))
    ahead.move({"page_id": "tail"}, 26, 30, {"kind": "season", "ref": "season-1", "offset": 40}, ["https://cdn/tail.jpg"])
    time.sleep(0.45)
    if not nexts or nexts[-1]["ref"] != "season-1":
        raise SystemExit("near-end prefetch %s" % nexts)
    if arts[0] != ["https://cdn/cold.jpg"]:
        raise SystemExit("art window %s" % arts)

    codes = parse_milestones(
        {
            "milestones": [
                {"milestoneType": "FFEI", "offsetMillis": 0},
                {"milestoneType": "LFEI", "offsetMillis": 5000},
                {"milestoneType": "FFEC", "offsetMillis": 5000},
                {"milestoneType": "LFEC", "offsetMillis": 8000},
                {"milestoneType": "FFCR", "offsetMillis": 20000},
            ]
        }
    )
    named = parse_milestones({"intro_start": 0, "intro_end": 5000, "recap_start": 5000, "recap_end": 8000, "credits_start": 20000})
    if codes != named:
        raise SystemExit("milestones %s %s" % (codes, named))
    guide = PlaybackGuide(codes, auto_skip=False, auto_next=False)
    intro = guide.consider(1000)
    if not intro or intro["action"] != "skip_intro" or intro["auto"] or intro["seek_ms"] != 5000:
        raise SystemExit("skip intro %s" % intro)
    if guide.consider(1000):
        raise SystemExit("intro prompted twice")
    recap = guide.consider(6000)
    if not recap or recap["action"] != "skip_recap" or recap["seek_ms"] != 8000:
        raise SystemExit("skip recap %s" % recap)
    up = guide.consider(20000, has_next=True)
    if not up or up["action"] != "up_next" or up["auto"]:
        raise SystemExit("up next %s" % up)
    auto = PlaybackGuide(named, auto_skip=True, auto_next=True)

    class Target(object):
        def __init__(self):
            self.actions = []

        def seek_ms(self, millis):
            self.actions.append(("seek", millis))

        def play_next(self):
            self.actions.append("next")

        def prompt(self, label):
            self.actions.append(("prompt", label))

    target = Target()
    if apply_playback_decision(target, auto.consider(100)) != "seek" or target.actions != [("seek", 5000)]:
        raise SystemExit("auto skip %s" % target.actions)
    ended = PlaybackGuide({}, auto_next=False)
    prompt = ended.consider(0, has_next=True, ended=True)
    if not prompt or prompt["label"] != "Up Next" or prompt["auto"]:
        raise SystemExit("manual up next %s" % prompt)

    class Pool(object):
        def __init__(self):
            self.urls = []

        def exchange(self, request, timeout, ipv4=None):
            time.sleep(0.08)
            self.urls.append(request.full_url)

    pool = Pool()
    prefetcher = ArtPrefetcher(pool, limit=4)
    started = time.time()
    accepted = prefetcher.submit(["https://cdn/%d.jpg" % index for index in range(8)])
    if time.time() - started >= 0.05 or len(accepted) != 4:
        raise SystemExit("art prefetch blocked %s" % accepted)
    prefetcher.join()
    if prefetcher.fetched != accepted:
        raise SystemExit("art fetched %s" % prefetcher.fetched)
    prefetcher.submit(["https://cdn/0.jpg", "https://cdn/9.jpg"])
    prefetcher.join()
    if prefetcher.fetched.count("https://cdn/0.jpg") != 1 or "https://cdn/9.jpg" not in prefetcher.fetched:
        raise SystemExit("art dedupe %s" % prefetcher.fetched)

    calls = []

    def slow_page(url, payload, headers):
        calls.append(url)
        time.sleep(0.2)
        return {"data": {"page": {"containers": [{"type": "view", "visuals": {"title": "Andor"}, "actions": [{"type": "browse", "pageId": "andor"}]}]}}}

    folder = tempfile.mkdtemp(prefix="kodidisney-prefetch-")
    client = Client(folder, transport=slow_page)
    client.save_session("opaque-token", "refresh-token", "profile-1")
    if not client.prefetch_page("andor") or client.prefetch_page("andor"):
        raise SystemExit("in-flight page prefetch was not deduped")
    time.sleep(0.45)
    if client.prefetch_page("andor"):
        raise SystemExit("cached page was fetched again")
    if len([url for url in calls if "/page/" in url]) != 1:
        raise SystemExit("page calls %s" % calls)

    posted = {"n": 0}

    def telemetry(url, payload, headers):
        posted["n"] += 1
        if "telemetry" in url:
            time.sleep(0.25)
            raise DisneyError("http", status=404)
        return {}

    progress = Client(tempfile.mkdtemp(prefix="kodidisney-progress-"), transport=telemetry)
    progress.save_session("opaque-token", "refresh-token", "profile-1")
    started = time.time()
    progress.report_progress_async("media-1", "fguid-1", 1000)
    if time.time() - started >= 0.05:
        raise SystemExit("progress sync blocked pause")
    time.sleep(0.45)
    if posted["n"] != 1 or progress.report_progress("media-1", "fguid-1", 2000):
        raise SystemExit("404 backoff %s" % posted)
    progress._progress_retry_at = 0

    def gone(url, payload, headers):
        posted["n"] += 1
        raise DisneyError("http", status=410)

    progress.transport = gone
    if progress.report_progress("media-1", "fguid-1", 3000):
        raise SystemExit("410 was accepted")
    if progress.report_progress("media-1", "fguid-1", 4000) or posted["n"] != 2:
        raise SystemExit("410 backoff %s" % posted)

    refreshes = []

    def token_transport(url, payload, headers):
        text = "" if payload is None else str(payload)
        if "refreshToken" in text and "mutation" in text:
            refreshes.append(1)
            time.sleep(0.05)
            return {
                "extensions": {
                    "sdk": {
                        "token": {
                            "accessToken": _jwt(int(time.time()) + 90000 + len(refreshes)),
                            "refreshToken": "refresh-%s" % len(refreshes),
                        }
                    }
                },
                "data": {"me": {}},
            }
        if "/page/" in url:
            token_transport.hits += 1
            if token_transport.hits == 1:
                raise DisneyError("http", status=401)
            return {"data": {"page": {"containers": [{"type": "view", "visuals": {"title": "Hub"}, "actions": [{"type": "browse", "pageId": "hub"}]}]}}}
        return {"data": {"me": {}}}

    token_transport.hits = 0
    soon = Client(tempfile.mkdtemp(prefix="kodidisney-token-"), transport=token_transport)
    soon.save_session(_jwt(int(time.time()) + 240), "refresh-1", "profile-1")
    returned = []
    started = time.time()

    def grab():
        returned.append(soon.access_token())

    threads = [threading.Thread(target=grab) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if time.time() - started >= 0.2:
        raise SystemExit("token refresh blocked the caller")
    soon._bg_refresh.join(2)
    if len(refreshes) != 1 or any(item == soon.load_session()["accessToken"] for item in returned):
        raise SystemExit("proactive refresh %s %s" % (len(refreshes), len(returned)))
    denied = Client(tempfile.mkdtemp(prefix="kodidisney-401-"), transport=token_transport)
    denied.save_session(_jwt(int(time.time()) + 7200), "refresh-1", "profile-1")
    before = len(refreshes)
    page = denied.catalog_page("page", "hub")
    if page["rows"][0]["title"] != "Hub" or len(refreshes) != before + 1 or token_transport.hits != 2:
        raise SystemExit("401 retry %s %s %s" % (page, len(refreshes) - before, token_transport.hits))

    audio = [{"index": 0, "language": "en"}, {"index": 1, "language": "es"}]
    subtitles = [{"index": 0, "language": "es", "forced": False}, {"index": 1, "language": "en", "forced": True}]
    forced = choose_tracks(audio, subtitles, {"audio": "en", "subtitle": "", "enabled": False})
    if forced["audio_index"] != 0 or forced["subtitle_index"] != 1 or not forced["show"]:
        raise SystemExit("forced subtitle %s" % forced)
    full = choose_tracks(audio, subtitles, {"audio": "en", "subtitle": "es", "enabled": True})
    if full["subtitle_index"] != 0 or not full["show"]:
        raise SystemExit("full subtitle %s" % full)
    remembered = prefs_from_active(audio, subtitles, 1, 0, True)
    if remembered["audio"] != "es" or remembered["subtitle"] != "es" or not remembered["enabled"]:
        raise SystemExit("track change %s" % remembered)
    tracks = Client(tempfile.mkdtemp(prefix="kodidisney-tracks-"), transport=lambda *args: {})
    tracks.save_session("opaque-token", "refresh-token", "profile-1")
    tracks.save_track_prefs(remembered["audio"], remembered["subtitle"], remembered["enabled"])
    if tracks.load_track_prefs() != remembered:
        raise SystemExit("track file %s" % tracks.load_track_prefs())
    seen = []
    player = ProgressPlayer(tracks, {"resource_id": "ep", "milestones": codes, "media_id": "m", "fguid": "f"}, {"resource_id": "ep"}, None)
    player.setAudioStream = lambda index: seen.append(("audio", index))
    player.setSubtitleStream = lambda index: seen.append(("sub", index))
    player.showSubtitles = lambda enabled: seen.append(("show", enabled))
    player.apply_tracks(audio, subtitles)
    if ("audio", 1) not in seen or ("sub", 0) not in seen:
        raise SystemExit("apply tracks %s" % seen)
    player.getAudioStream = lambda: 0
    player.getSubtitleStream = lambda: 1
    player.getSubtitles = lambda: True
    player.remember_tracks(audio, subtitles)
    if tracks.load_track_prefs()["enabled"]:
        raise SystemExit("forced subtitle was stored as a full subtitle preference")
    print("== disney 0.2.19 ==")
    print(" prefetch", len(pages), "art", len(prefetcher.fetched), "refresh", len(refreshes))


if __name__ == "__main__":
    main()

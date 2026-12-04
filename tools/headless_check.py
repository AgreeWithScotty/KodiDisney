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
    xbmcaddon.Addon = lambda: Addon(profile)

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
        "&X-Application-Version=0.1.0|R{SSM}|"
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


if __name__ == "__main__":
    main()

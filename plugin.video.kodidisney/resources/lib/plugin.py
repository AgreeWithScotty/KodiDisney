# -*- coding: utf-8 -*-
"""Kodi screens for Smooth Disney+."""

import os
import threading
import time
import urllib.parse

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
import xbmcvfs

from resources.lib.disney import Client, DisneyError, license_key


def run(argv, transport=None):
    base = argv[0]
    handle = int(argv[1])
    query = argv[2][1:] if len(argv) > 2 and argv[2].startswith("?") else ""
    params = dict(urllib.parse.parse_qsl(query))
    addon = xbmcaddon.Addon("plugin.video.kodidisney")
    profile = xbmcvfs.translatePath(addon.getAddonInfo("profile"))
    quality = addon.getSetting("quality") or "regular"
    client = Client(profile, transport=transport, quality=quality)
    action = params.get("action") or "root"
    try:
        if action == "root" and hasattr(xbmcgui, "WindowXML"):
            # The videos window is already showing a modal busy dialog for this
            # directory call. Opening WindowXML here is refused (window 13000)
            # and doModal never returns, so the spinner stays up. Finish the
            # directory first. RunScript starts only after this script returns
            # and that dialog is gone.
            xbmcplugin.endOfDirectory(handle, succeeded=False)
            addon_id = addon.getAddonInfo("id") or "plugin.video.kodidisney"
            xbmc.executebuiltin("RunScript(%s)" % addon_id)
            return
        if action == "root":
            _root(handle, base, client)
        elif action == "rail":
            _show_titles(handle, base, client.rail(params.get("id") or ""))
        elif action == "page":
            _show_titles(handle, base, client.page(params.get("id") or ""))
        elif action == "search":
            text = params.get("q") or ""
            if not text:
                text = xbmcgui.Dialog().input("Search Disney+")
            if text:
                _show_titles(handle, base, client.search(text))
            else:
                xbmcplugin.endOfDirectory(handle, succeeded=False)
        elif action == "play":
            _play(handle, client, params.get("resource") or "")
            return
        elif action == "signout":
            client.clear_session()
            xbmcgui.Dialog().notification("Smooth Disney+", "Signed out", xbmcgui.NOTIFICATION_INFO, 3000)
            xbmcplugin.endOfDirectory(handle, succeeded=False)
            return
        else:
            xbmcplugin.endOfDirectory(handle, succeeded=False)
    except DisneyError as error:
        xbmcgui.Dialog().notification("Smooth Disney+", (error.dialog_text() or "Disney+ request failed.")[:90], xbmcgui.NOTIFICATION_INFO, 6000)
        xbmcplugin.endOfDirectory(handle, succeeded=False)


def launch_window():
    """Open the UI from RunScript, outside a plugin:// directory call."""
    addon = xbmcaddon.Addon("plugin.video.kodidisney")
    profile = xbmcvfs.translatePath(addon.getAddonInfo("profile"))
    quality = addon.getSetting("quality") or "regular"
    client = Client(profile, quality=quality)
    showcase = os.environ.get("KODIDISNEY_SHOWCASE") == "1"
    from resources.lib.ui import open_home

    open_home(client, showcase=showcase)


def _root(handle, base, client):
    if not client.load_session():
        if not _sign_in(client):
            xbmcplugin.endOfDirectory(handle, succeeded=False)
            return
    for rail in client.home_rails():
        _folder(handle, base, {"action": "rail", "id": rail["set_id"]}, rail["title"], rail.get("art") or "")
    _folder(handle, base, {"action": "search"}, "Search", "")
    _item(handle, base, {"action": "signout"}, "Sign out", "", folder=False, playable=False)
    xbmcplugin.endOfDirectory(handle)


def _sign_in(client):
    dialog = xbmcgui.Dialog()
    email = dialog.input("Disney+ email")
    if not email or "@" not in email or len(email) > 200:
        return False
    client.request_code(email.strip())
    code = dialog.input("Email code", type=xbmcgui.INPUT_NUMERIC)
    if not code:
        return False
    client.confirm_code(email.strip(), code.strip())
    profiles, active = client.profiles()
    if len(profiles) <= 1:
        return True
    names = [row["name"] for row in profiles]
    choice = dialog.select("Profile", names)
    if choice < 0:
        return True
    selected = profiles[choice]
    if selected["id"] == active:
        return True
    pin = None
    if selected["pin"]:
        pin = dialog.input("Profile PIN", type=xbmcgui.INPUT_NUMERIC)
        if not pin:
            return True
    client.switch_profile(selected["id"], pin)
    return True


def _show_titles(handle, base, rows):
    xbmcplugin.setContent(handle, "videos")
    for row in rows:
        if row.get("resource_id"):
            _item(
                handle,
                base,
                {"action": "play", "resource": row["resource_id"]},
                row["title"],
                row.get("art") or "",
                plot=row.get("plot") or "",
                folder=False,
                playable=True,
            )
        elif row.get("page_id"):
            _folder(handle, base, {"action": "page", "id": row["page_id"]}, row["title"], row.get("art") or "")
    xbmcplugin.endOfDirectory(handle)


def _playback_item(plan):
    item = xbmcgui.ListItem(path=plan["manifest"], offscreen=True)
    manifest_type = "hls" if ".m3u8" in plan["manifest"] else "mpd"
    item.setProperty("inputstream", "inputstream.adaptive")
    item.setProperty("inputstream.adaptive.manifest_type", manifest_type)
    item.setProperty("inputstream.adaptive.license_type", "com.widevine.alpha")
    item.setProperty("inputstream.adaptive.license_key", license_key(plan))
    item.setMimeType("application/vnd.apple.mpegurl" if manifest_type == "hls" else "application/dash+xml")
    return item


_PLAYER = None
_PlayerBase = getattr(xbmc, "Player", object)


class ProgressPlayer(_PlayerBase):
    """Stay referenced so Kodi delivers stop, end, and pause. Sample about every 8 seconds."""

    def __init__(self, client, plan, row=None, window=None):
        if _PlayerBase is not object:
            _PlayerBase.__init__(self)
        self.client = client
        self.plan = plan
        self.row = row
        self.window = window
        self.position = 0.0
        self.duration = 0.0
        self.closed = False

    def onPlayBackPaused(self):
        self._save(False)

    def onPlayBackStopped(self):
        self.closed = True
        self._save(False)
        self._refresh()

    def onPlayBackEnded(self):
        self.closed = True
        self._save(True)
        self._refresh()

    def _save(self, ended):
        try:
            if self.isPlaying():
                self.position = float(self.getTime() or 0)
                self.duration = float(self.getTotalTime() or 0)
        except Exception:
            pass
        if self.duration <= 0 and self.position <= 0:
            return
        self.client.remember_progress(
            self.plan.get("resource_id"),
            int(self.position * 1000),
            int(max(self.duration, self.position) * 1000),
            ended,
            self.row,
        )

    def _refresh(self):
        window = self.window
        if window is None:
            return
        try:
            window.refresh_progress()
        except Exception:
            return


def play_now(client, resource_id, row=None, window=None):
    if not resource_id:
        return
    if not _widevine_ready():
        raise DisneyError("playback", api_message="Widevine is not available, so playback cannot start.")
    try:
        client.ensure_profile()
    except DisneyError:
        pass
    plan = client.playback(resource_id)
    global _PLAYER
    player = ProgressPlayer(client, plan, row, window)
    _PLAYER = player
    player.play(plan["manifest"], _playback_item(plan))
    _watch_progress(player)


def _watch_progress(player):
    """Poll getTime/getTotalTime while the callbacks cover pause, stop, and the real end."""

    def run():
        started = time.time()
        while not player.isPlaying() and not player.closed and time.time() - started < 20:
            xbmc.sleep(250)
        resume = player.client.saved_position(player.plan.get("resource_id"))
        if resume > 1000:
            try:
                player.seekTime(resume / 1000.0)
            except Exception:
                pass
        last_sent = 0
        while player.isPlaying() and not player.closed:
            player._save(False)
            if time.time() - last_sent >= 30:
                _send_progress(player.client, player.plan, int(player.position * 1000))
                last_sent = time.time()
            xbmc.sleep(8000)
        if not player.closed and player.duration > 0:
            player._save(False)
            _send_progress(player.client, player.plan, int(player.position * 1000))
            player._refresh()

    threading.Thread(target=run, daemon=True).start()


def _send_progress(client, plan, position):
    try:
        client.report_progress(plan.get("media_id") or "", plan.get("fguid") or "", position)
    except DisneyError:
        return


def _play(handle, client, resource_id):
    if not resource_id:
        xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())
        return
    if not _widevine_ready():
        xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())
        return
    plan = client.playback(resource_id)
    xbmcplugin.setResolvedUrl(handle, True, _playback_item(plan))


def _widevine_ready():
    import inputstreamhelper

    helper = inputstreamhelper.Helper("mpd", drm="com.widevine.alpha")
    return helper.check_inputstream()


def _folder(handle, base, query, title, art):
    _item(handle, base, query, title, art, folder=True, playable=False)


def _item(handle, base, query, title, art, plot="", folder=False, playable=False):
    item = xbmcgui.ListItem(label=title, offscreen=True)
    if art:
        item.setArt({"thumb": art, "poster": art, "fanart": art})
    tag = item.getVideoInfoTag()
    tag.setTitle(title)
    if plot:
        tag.setPlot(plot)
    if playable:
        item.setProperty("IsPlayable", "true")
    url = base + "?" + urllib.parse.urlencode(query)
    xbmcplugin.addDirectoryItem(handle, url, item, isFolder=folder)

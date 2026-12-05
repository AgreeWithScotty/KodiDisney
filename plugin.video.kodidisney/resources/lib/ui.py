# -*- coding: utf-8 -*-
"""WindowXML for Smooth Disney+. Layout follows the Smooth-Dis TV mockups."""

import os

import xbmc
import xbmcaddon
import xbmcgui

from resources.lib.disney import DisneyError
from resources.lib.plugin import _sign_in as sign_in
from resources.lib.plugin import play_now
from resources.lib.serif import render_title, write_arc

MENU = (
    (111, "For You"),
    (112, "Disney+"),
    (113, "Hulu"),
    (114, "ESPN"),
    (115, "Watchlist"),
    (116, "Continue Watching"),
)
HOME_BUTTONS = (231, 232, 233, 234, 235, 236)
HOME_ART = (221, 222, 223, 224, 225, 226)
MENU_ART = (140, 141, 142, 143, 144)
GENRES = (311, 312, 313, 314)
SEARCH_BUTTONS = (410, 411, 412, 413, 414, 415)
BRANDS = (510, 511, 512, 513, 514, 515)
VIEWS = {
    "signin": 100,
    "menu": 110,
    "home": 200,
    "details": 300,
    "search": 400,
    "brands": 500,
}
FOCUS = {"signin": 102, "menu": 111, "home": 205, "details": 306, "search": 410, "brands": 510}


def open_home(client, showcase=False):
    addon = xbmcaddon.Addon()
    window = SmoothWindow("SmoothHome.xml", addon.getAddonInfo("path"), "Default", "1080i")
    window.client = client
    window.showcase = showcase
    window.doModal()
    del window


class SmoothWindow(xbmcgui.WindowXML):
    def __init__(self, *args, **kwargs):
        self.client = None
        self.showcase = False
        self.view = "menu"
        self.exit_armed = False
        self.hero = None
        self.results = []
        self.origin = "menu"
        self._paint_seq = 0

    def onInit(self):
        self._mock = _showcase_titles() if self.showcase else []
        if self.showcase:
            self._apply_hero(self._mock[0], art=_mock_art("menu-hero"))
            self._fill_menu(self._mock)
            self._fill_home(self._mock[1:])
            self._fill_search(self._mock)
            self._show("menu")
            self._capture()
            return
        if self.client and self.client.load_session():
            self._show("menu")
        else:
            self._show("signin")

    def onClick(self, control_id):
        self.exit_armed = False
        if control_id == 102:
            if sign_in(self.client):
                self._show("menu")
            return
        if control_id == 111:
            self._open_home()
        elif control_id == 112:
            self._show("brands")
        elif control_id in (113, 114, 115, 116):
            self._note("That section is not in this Kodi build.")
        elif control_id in (134, 205, 306, 316):
            self._play_hero()
        elif control_id == 308:
            self._play_trailer()
        elif control_id == 318:
            self._note("Watchlist changes are not in this Kodi build.")
        elif control_id in HOME_BUTTONS or control_id in SEARCH_BUTTONS:
            self._open_result(_button_index(control_id))
        elif control_id in BRANDS:
            label = self.getControl(control_id).getLabel()
            self._search(label)

    def onAction(self, action):
        action_id = action.getId()
        if action_id in (9, 10, 92):
            self._back()
            return
        if self.view == "menu":
            focus = self.getFocusId()
            if focus in dict(MENU):
                self._move_mark(119, focus)
        self.exit_armed = False

    def _back(self):
        if self.view == "details":
            self._show(self.origin if self.origin in VIEWS else "menu")
            return
        if self.view not in ("menu", "signin"):
            self._show("menu" if self.client and self.client.load_session() else "signin")
            return
        if not self.exit_armed:
            self.exit_armed = True
            self._note("Hit Back again to exit")
            return
        self.close()

    def _show(self, name):
        self.view = name
        self.setProperty("SmoothView", name)
        try:
            self.setFocusId(FOCUS[name])
        except RuntimeError:
            pass
        if name == "menu":
            self._move_mark(119, FOCUS["menu"])

    def _note(self, text):
        try:
            self.getControl(118).setLabel(text)
        except RuntimeError:
            pass

    def _apply_hero(self, item, art=""):
        self.hero = item
        title = item.get("title") or ""
        meta = item.get("meta") or ""
        plot = item.get("plot") or ""
        self._paint(title, 152, 132, 1000, 90, 72)
        self._paint(title, 253, 203, 1200, 80, 72)
        self._paint(title, 353, 303, 1040, 100, 78)
        self.getControl(133).setLabel(meta)
        self.getControl(204).setLabel(meta)
        self.getControl(305).setLabel(meta)
        self.getControl(304).setText(plot)
        self.getControl(206).setLabel("  ·  ".join(item.get("genres") or []))
        self.getControl(310).setLabel(item.get("badge") or "")
        self.getControl(317).setLabel(item.get("credits") or "")
        self.getControl(319).setLabel(item.get("service") or "")
        genres = list(item.get("genres") or [])
        for index, control_id in enumerate(GENRES):
            label = genres[index] if index < len(genres) else ""
            self.getControl(control_id).setLabel(label)
            self.getControl(control_id).setVisible(bool(label))
        trailer = bool(item.get("trailer_id"))
        self.getControl(308).setVisible(trailer)
        self.getControl(318).setVisible(bool(item.get("watchlist")))
        self._show_arc(259, item.get("progress"))
        self._show_arc(309, item.get("progress"))
        image = art or item.get("art") or ""
        if image:
            for control_id in (130, 201, 301, 501):
                self.getControl(control_id).setImage(image, False)

    def _fill_menu(self, items):
        for index, control_id in enumerate(MENU_ART):
            poster = _mock_art("menu-%s" % index)
            if not poster and index < len(items):
                poster = items[index].get("poster") or items[index].get("art") or ""
            self.getControl(control_id).setImage(poster or "placeholder.jpg", False)

    def _fill_home(self, items):
        self.results = list(items)
        for index, control_id in enumerate(HOME_BUTTONS):
            label = items[index]["title"] if index < len(items) else ""
            self.getControl(control_id).setLabel(label)
            self.getControl(control_id).setVisible(bool(label))
            poster = ""
            if index < len(items):
                poster = items[index].get("poster") or items[index].get("art") or ""
            self.getControl(HOME_ART[index]).setImage(poster or "placeholder.jpg", False)

    def _fill_search(self, items):
        self.results = list(items)
        for index, control_id in enumerate(SEARCH_BUTTONS):
            label = items[index]["title"] if index < len(items) else ""
            self.getControl(control_id).setLabel(label)
            self.getControl(control_id).setVisible(bool(label))

    def _open_home(self):
        items = self._mock if self.showcase else _safe_rows(lambda: _home_titles(self.client))
        if not items:
            self._note("Disney+ did not return a rail.")
            return
        self._apply_hero(items[0])
        self._fill_home(items[1:7] or items[:6])
        self.origin = "menu"
        self._show("home")

    def _open_result(self, index):
        if index < 0 or index >= len(self.results):
            if self.view == "search":
                self._search("")
            return
        item = self.results[index]
        self.origin = self.view if self.view in ("home", "search", "brands") else "menu"
        self._apply_hero(item)
        self._show("details")

    def _search(self, text):
        if not text and not self.showcase:
            text = xbmcgui.Dialog().input("Search Disney+")
        if self.showcase:
            self._fill_search(self._mock)
            self._show("search")
            return
        if not text:
            return
        items = _safe_rows(lambda: self.client.search(text))
        self._fill_search(items)
        self._show("search")

    def _play_trailer(self):
        if self.showcase or not self.hero:
            self._note("Trailer playback uses the returned trailer when Disney sends one.")
            return
        resource = self.hero.get("trailer_id") or ""
        if not resource:
            self._note("This title has no trailer.")
            return
        play_now(self.client, resource)

    def _paint(self, text, image_id, label_id, width, height, size):
        self._paint_seq += 1
        folder = os.environ.get("KODIDISNEY_SHOTS", "/tmp/kodidisney-shots")
        try:
            os.makedirs(folder)
        except OSError:
            pass
        dest = os.path.join(folder, "title-%s-%s.png" % (image_id, self._paint_seq))
        path = render_title(text, dest, width, height, size) if text else ""
        image = self.getControl(image_id)
        label = self.getControl(label_id)
        if path:
            image.setImage(path, False)
            label.setLabel("")
        else:
            label.setLabel(text or "")

    def _show_arc(self, control_id, percent):
        control = self.getControl(control_id)
        if not isinstance(percent, (int, float)) or percent <= 0:
            control.setVisible(False)
            return
        folder = os.environ.get("KODIDISNEY_SHOTS", "/tmp/kodidisney-shots")
        try:
            os.makedirs(folder)
        except OSError:
            pass
        dest = os.path.join(folder, "arc-%s.png" % control_id)
        if write_arc(dest, percent, 320):
            control.setImage(dest, False)
            control.setVisible(True)

    def _play_hero(self):
        if self.showcase or not self.hero:
            return
        resource = self.hero.get("resource_id") or ""
        if not resource:
            self._note("This title has no play action.")
            return
        play_now(self.client, resource)

    def _move_mark(self, mark_id, button_id):
        button = self.getControl(button_id)
        mark = self.getControl(mark_id)
        mark.setPosition(button.getX() - 16, button.getY() + 14)

    def _capture(self):
        folder = os.environ.get("KODIDISNEY_SHOTS", "/tmp/kodidisney-shots")
        try:
            os.makedirs(folder)
        except OSError:
            pass
        for view, name in (("menu", "main-menu"), ("home", "home"), ("details", "details"), ("search", "search")):
            if view == "home":
                self._apply_hero(self._mock[0], art=_mock_art("hero"))
                self._fill_home(self._mock[1:])
            if view == "details":
                self._apply_hero(self._mock[0], art=_mock_art("hero"))
            self._show(view)
            xbmc.sleep(700)
            xbmc.executebuiltin("TakeScreenshot(%s/%s.png,false)" % (folder, name))
            xbmc.sleep(900)
        continued = dict(self._mock[0])
        continued["progress"] = 42
        self._apply_hero(continued, art=_mock_art("hero"))
        self._show("details")
        xbmc.sleep(700)
        xbmc.executebuiltin("TakeScreenshot(%s/continue.png,false)" % folder)
        xbmc.sleep(900)
        xbmc.executebuiltin("Quit")


def _home_titles(client):
    rails = client.home_rails()
    if not rails:
        return []
    return client.rail(rails[0]["set_id"])


def _safe_rows(fn):
    try:
        return fn() or []
    except DisneyError as error:
        xbmc.log(error.log_line(), xbmc.LOGERROR)
        return []


def _button_index(control_id):
    if control_id in HOME_BUTTONS:
        return HOME_BUTTONS.index(control_id)
    if control_id in SEARCH_BUTTONS:
        return SEARCH_BUTTONS.index(control_id)
    return -1


def _showcase_titles():
    names = (
        "Silver Orchard",
        "The Hollows",
        "Black Harbor",
        "Long Nights",
        "Fading Light",
        "Salt & Silence",
        "What Remains",
    )
    posters = ("menu-0", "hollows", "harbor", "nights", "fading", "salt", "remains")
    items = []
    for index, name in enumerate(names):
        hero = index == 0
        items.append(
            {
                "title": name,
                "plot": "A quiet town discovers an orchard that only blooms after midnight." if hero else "",
                "meta": "Hulu  ·  2025  ·  TV-MA  ·  1h 42m" if hero else "",
                "genres": ["Drama", "Mystery", "Thriller", "Small Town"] if hero else [],
                "credits": "Directed by Mara Ellison\nWith Lena Cho, Marcus Vale" if hero else "",
                "badge": "NEW MOVIE" if hero else "",
                "service": "Hulu" if hero else "",
                "art": _mock_art("hero"),
                "poster": _mock_art(posters[index]),
                "trailer_id": "trailer" if hero else "",
                "watchlist": hero,
                "progress": None,
            }
        )
    return items


def _mock_art(kind):
    root = os.environ.get("KODIDISNEY_MOCKUPS", "")
    path = os.path.join(root, kind + ".jpg")
    if root and os.path.isfile(path):
        return path
    return ""


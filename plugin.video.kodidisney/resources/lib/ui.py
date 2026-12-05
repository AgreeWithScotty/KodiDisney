# -*- coding: utf-8 -*-
"""WindowXML for Smooth Disney+. Layout follows the Smooth-Dis TV mockups."""

import os

import xbmc
import xbmcaddon
import xbmcgui

from resources.lib.disney import DisneyError
from resources.lib.plugin import _sign_in as sign_in
from resources.lib.plugin import play_now
from resources.lib.serif import render_title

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
        self._layout(name)
        if name == "menu":
            self._move_mark(119, FOCUS["menu"])
        if name == "search":
            try:
                self.getControl(402).setLabel("Search for a movie or show")
            except RuntimeError:
                pass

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
        self._paint(title, 253, 203, 724, 160, 68)
        self._paint(title, 353, 303, 900, 158, 106)
        home_meta = "  ·  ".join(part.strip() for part in meta.split("·") if part.strip())
        parts = [part.strip() for part in home_meta.split("  ·  ") if part.strip()]
        self.getControl(204).setLabel("  ·  ".join(parts[:3]))
        self.getControl(305).setLabel(item.get("detail_meta") or home_meta)
        self.getControl(304).setText(item.get("synopsis") or plot)
        try:
            self.getControl(321).setLabel("")
            self.getControl(321).setVisible(False)
        except RuntimeError:
            pass
        self.getControl(206).setLabel("")
        badge = (item.get("badge") or "").upper()
        self.getControl(310).setLabel(badge)
        self.getControl(310).setVisible(bool(badge))
        self.getControl(317).setLabel(item.get("credits") or "")
        self.getControl(319).setLabel(item.get("service") or "")
        genres = "   ·   ".join(item.get("genres") or [])
        self.getControl(311).setLabel(genres)
        self.getControl(311).setVisible(bool(genres))
        for control_id in (312, 313, 314):
            self.getControl(control_id).setVisible(False)
        trailer = bool(item.get("trailer_id"))
        self.getControl(308).setVisible(trailer)
        self.getControl(318).setVisible(bool(item.get("watchlist")))
        resume = isinstance(item.get("progress"), (int, float)) and 0 < item.get("progress") < 100
        self.getControl(306).setLabel("Resume" if resume else "Play")
        self.getControl(308).setLabel("Trailer")
        self.getControl(318).setLabel("Watchlist")
        image = _circle(art or item.get("art") or "")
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

    def _hide(self, control_id):
        try:
            self.getControl(control_id).setVisible(False)
        except RuntimeError:
            pass

    def _place(self, control_id, x, y, width, height):
        try:
            control = self.getControl(control_id)
        except RuntimeError:
            return
        control.setPosition(int(x), int(y))
        control.setWidth(int(width))
        control.setHeight(int(height))

    def _layout(self, name):
        """Positions follow TvUi's 960x540 stage, doubled for 1920x1080."""
        if name == "menu":
            for control_id in MENU_ART:
                self._hide(control_id)
            self._place(130, 480, 108, 860, 860)
            self._hide(131)
            self._hide(134)
            self._hide(152)
            self._hide(132)
            for index, (control_id, _label) in enumerate(MENU):
                self._place(control_id, 1448, 300 + index * 78, 438, 76)
        elif name == "home":
            # TitleOrb is 500px at (280,20). ContentRail cards are 142x140 with a 134x105 poster.
            self._place(201, 560, 40, 1000, 1000)
            self._hide(202)
            self._place(253, 698, 700, 724, 110)
            self._place(203, 698, 700, 724, 110)
            self._place(204, 690, 830, 760, 44)
            self._hide(205)
            self._hide(206)
            for index, art_id in enumerate(HOME_ART):
                top = 130 + index * 280
                self._place(art_id, 66, top, 268, 210)
                self._place(HOME_BUTTONS[index], 66, top + 214, 268, 56)
        elif name == "details":
            self._place(301, 36, 140, 840, 840)
            self._hide(302)
            self._place(353, 960, 120, 900, 158)
            self._place(303, 960, 120, 900, 158)
            self._place(304, 960, 300, 880, 150)
            self._place(305, 960, 460, 880, 36)
            self._place(310, 960, 508, 880, 36)
            self._place(311, 960, 556, 880, 40)
            for control_id in (312, 313, 314):
                self._hide(control_id)
            self._place(317, 960, 608, 880, 72)
            self._place(306, 960, 700, 226, 78)
            self._place(308, 1212, 700, 240, 78)
            self._place(318, 1478, 700, 264, 78)
            self._place(319, 960, 792, 880, 36)
        elif name == "brands":
            # genreGuide() is moveTo(220,356) quadTo(480,500,740,356), doubled.
            slots = ((411, 743), (654, 812), (898, 849), (1141, 853), (1384, 825), (1627, 763))
            for control_id, (x, y) in zip(BRANDS, slots):
                self._place(control_id, x, y, 220, 48)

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
        mark.setPosition(button.getX() + 2, button.getY() + 18)
        mark.setWidth(6)
        mark.setHeight(max(24, button.getHeight() - 36))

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
            _settle()
            xbmc.executebuiltin("TakeScreenshot(%s/%s.png,false)" % (folder, name))
            xbmc.sleep(500)
        continued = dict(self._mock[0])
        continued["progress"] = 42
        self._apply_hero(continued, art=_mock_art("hero"))
        self._fill_home(self._mock[1:])
        self._show("home")
        self.getControl(205).setVisible(True)
        self._place(205, 1606, 862, 288, 72)
        self.getControl(205).setLabel("Resume")
        self.getControl(206).setLabel("18 min left")
        _settle()
        xbmc.executebuiltin("TakeScreenshot(%s/continue.png,false)" % folder)
        xbmc.sleep(500)
        xbmc.executebuiltin("Quit")


def _settle():
    """Wait until Kodi's busy spinner is gone before a screenshot."""
    xbmc.executebuiltin("Dialog.Close(busydialog,true)")
    xbmc.executebuiltin("Dialog.Close(busydialognocancel,true)")
    for _ in range(30):
        busy = xbmc.getCondVisibility("Window.IsActive(busydialog)") or xbmc.getCondVisibility(
            "Window.IsActive(busydialognocancel)"
        )
        if not busy:
            break
        xbmc.sleep(100)
    xbmc.sleep(600)


def _circle(src):
    """Center-crop artwork into one circle so the picture and the ring are the same edge."""
    if not src or not os.path.isfile(src):
        return src
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return src
    folder = os.environ.get("KODIDISNEY_SHOTS", "/tmp/kodidisney-shots")
    try:
        os.makedirs(folder)
    except OSError:
        pass
    dest = os.path.join(folder, "circle-%s.png" % os.path.basename(src))
    image = Image.open(src).convert("RGBA")
    side = min(image.size)
    left = (image.width - side) // 2
    top = max(0, (image.height - side) // 2 - int(side * 0.04))
    image = image.crop((left, top, left + side, min(image.height, top + side)))
    if image.size[0] != image.size[1]:
        side = min(image.size)
        image = image.crop((0, 0, side, side))
    image = image.resize((800, 800), Image.Resampling.LANCZOS)
    mask = Image.new("L", (800, 800), 0)
    # Inset so a source file's own circular edge or a leftover glyph is cut off.
    ImageDraw.Draw(mask).ellipse((36, 36, 763, 763), fill=255)
    image.putalpha(mask)
    image.save(dest)
    return dest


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
                "tagline": "A quiet town discovers an orchard that only blooms after midnight." if hero else "",
                "synopsis": (
                    "In the stillness of night, Silver Orchard reveals more than its blossoms. "
                    "As whispers spread and long-buried secrets surface, the townspeople must decide "
                    "what they're willing to lose in exchange for the truth."
                ) if hero else "",
                "meta": "Hulu  ·  2025  ·  TV-MA  ·  1h 42m" if hero else "",
                "detail_meta": "TV-MA  ·  2025  ·  1h 42m  ·  HD  ·  5.1  ·  CC" if hero else "",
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


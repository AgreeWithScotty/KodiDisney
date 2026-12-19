# -*- coding: utf-8 -*-
"""WindowXML for Smooth Disney+. Layout follows the Smooth-Dis TV mockups."""

import os
import threading
import time
import traceback

import xbmc
import xbmcaddon
import xbmcgui

from resources.lib.arc import guide_slots, place, render_label, render_logo, render_mark_circle, studio_window
from resources.lib.disney import (
    DisneyError,
    display_art,
    episode_label,
    fetch_bytes,
    keep_row,
    left_label,
    merge_progress,
    order_seasons,
    season_step,
    watch_label,
)
from resources.lib.pillowcompat import composite, lanczos, text_bbox, text_width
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
BRAND_IMAGES = (550, 551, 552, 553, 554, 555)
GENRE_BUTTONS = (610, 611, 612, 613, 614, 615)
GENRE_IMAGES = (620, 621, 622, 623, 624, 625)
VIEWS = {
    "signin": 100,
    "menu": 110,
    "home": 200,
    "details": 300,
    "search": 200,
    "brands": 500,
    "genres": 600,
    "seasons": 800,
    "episodes": 900,
    "settings": 1000,
    "profiles": 1100,
    "continue": 200,
    "studios": 500,
}
FOCUS = {
    "signin": 102,
    "menu": 111,
    "home": 700,
    "details": 306,
    "search": 700,
    "brands": 510,
    "genres": 610,
    "seasons": 820,
    "episodes": 910,
    "settings": 1011,
    "profiles": 1110,
    "continue": 700,
    "studios": 560,
}


def exit_decision(view, action_id, button_code=0):
    """The landing screen and sign-in close on the first Back, Stop, or Escape."""
    if view not in ("menu", "signin"):
        return "back"
    try:
        action_id = int(action_id)
    except (TypeError, ValueError):
        action_id = 0
    # 9 parent, 10 previous menu (Escape on Kodi), 13 stop, 92 nav back.
    if action_id in (9, 10, 13, 92):
        return "close"
    try:
        code = int(button_code or 0)
    except (TypeError, ValueError):
        code = 0
    if code in (27, 61467) or (code & 0xFFFF) == 0x1B:
        return "close"
    return "stay"


def image_update(current, url):
    """Never blank the control, and never ask Kodi to reload the same URL."""
    if not url or url == current:
        return current, False
    return url, True


def clamped_index(size, saved):
    if size <= 0:
        return 0
    try:
        saved = int(saved)
    except (TypeError, ValueError):
        saved = 0
    return max(0, min(saved, size - 1))


def _modal_busy():
    return xbmc.getCondVisibility("Window.IsActive(busydialog)") or xbmc.getCondVisibility(
        "Window.IsActive(busydialognocancel)"
    )


def open_home(client, showcase=False, activate_timeout=8):
    """Show the window only after Kodi's directory busy dialog is gone.

    A refused activation never reaches onInit. Poll for that, then close and
    notify, so this call cannot sit in doModal forever.
    """
    ticks = max(1, int(activate_timeout * 10))
    xbmc.executebuiltin("Dialog.Close(busydialog,true)")
    xbmc.executebuiltin("Dialog.Close(busydialognocancel,true)")
    for _ in range(ticks):
        if not _modal_busy():
            break
        xbmc.sleep(100)
    if _modal_busy():
        xbmcgui.Dialog().notification(
            "Smooth Disney+",
            "Kodi was still busy, so the window was not opened.",
            xbmcgui.NOTIFICATION_INFO,
            4000,
        )
        return
    addon = xbmcaddon.Addon()
    window = SmoothWindow("SmoothHome.xml", addon.getAddonInfo("path"), "Default", "1080i")
    window.client = client
    window.showcase = showcase

    def _bail_if_refused():
        xbmc.sleep(int(activate_timeout * 1000))
        if not window.opened:
            try:
                window.close()
            except RuntimeError:
                pass

    threading.Thread(target=_bail_if_refused, daemon=True).start()
    window.doModal()
    if not window.opened:
        xbmcgui.Dialog().notification(
            "Smooth Disney+",
            "The window did not open.",
            xbmcgui.NOTIFICATION_INFO,
            4000,
        )
    del window


class FocusAhead(object):
    """Debounce a resting title, then warm its page and the next rail page."""

    def __init__(self, prefetch_page, prefetch_next, prefetch_art, delay=0.3):
        self.prefetch_page = prefetch_page
        self.prefetch_next = prefetch_next
        self.prefetch_art = prefetch_art
        self.delay = delay
        self.token = 0
        self._lock = threading.Lock()

    def move(self, item, index, count, nxt, art_urls):
        with self._lock:
            self.token += 1
            token = self.token
        if art_urls and self.prefetch_art:
            self.prefetch_art(art_urls)

        def rest():
            time.sleep(self.delay)
            with self._lock:
                if token != self.token:
                    return
            page_id = (item or {}).get("page_id") or ""
            if page_id and self.prefetch_page:
                self.prefetch_page(page_id)
            if nxt and count - index <= 5 and self.prefetch_next:
                self.prefetch_next(nxt)

        threading.Thread(target=rest, daemon=True).start()
        return token


def nearby_art(rows, index, count=4):
    urls = []
    for row in (rows or [])[index + 1 : index + 1 + count]:
        for key in ("poster", "art", "logo"):
            url = row.get(key) or ""
            if isinstance(url, str) and url.startswith("https://") and url not in urls:
                urls.append(url)
    return urls


class SmoothWindow(xbmcgui.WindowXML):
    def __init__(self, *args, **kwargs):
        self.client = None
        self.showcase = False
        self.view = "menu"
        self.exit_armed = False
        self.hero = None
        self.results = []
        self.page_next = None
        self.origin = "menu"
        self._paint_seq = 0
        self.opened = False
        self.finished = False
        self.brand_rows = []
        self.brand_index = 0
        self.studio_rows = []
        self.studio_index = 0
        self.master_rows = []
        self.format = "all"
        self.genre_rows = []
        self.genre_index = 0
        self.genre_start = 0
        self.curve_map = {}
        self.season_rows = []
        self.season_pos = 0
        self.episode_rows = []
        self.episode_pos = 0
        self.profile_rows = []
        self.screen_title = "For You"
        self.history = []
        self._click_from_button = None
        self._nav_token = 0

    def close(self):
        """End doModal on this thread. A second close must not raise."""
        self.finished = True
        try:
            super(SmoothWindow, self).close()
        except Exception:
            pass

    def onInit(self):
        self.opened = True
        self._mock = _showcase_titles() if self.showcase else []
        if os.environ.get("KODIDISNEY_TOUR") == "1":
            self.showcase = True
            self._mock = _showcase_titles()
            self._tour()
            return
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
            self._start_quiet()
        else:
            self._show("signin")

    def onClick(self, control_id):
        # onAction runs after this returns. Remember the control so a Select
        # that already clicked the button is not handled a second time.
        self._click_from_button = control_id
        self._guard(lambda: self._handle_click(control_id))

    def _handle_click(self, control_id):
        self.exit_armed = False
        if control_id == 102:
            if sign_in(self.client):
                self.history = []
                self._show("menu", remember=False)
                self._start_quiet()
            return
        if control_id == 111:
            self._open_home()
        elif control_id == 112:
            self._open_brands()
        elif control_id == 113:
            self._open_named("Hulu")
        elif control_id == 114:
            self._open_named("ESPN")
        elif control_id == 115:
            self._open_named("Watchlist")
        elif control_id == 116:
            self._open_named("Continue Watching")
        elif control_id == 117 or control_id == 711:
            self._search("")
        elif control_id == 127:
            self._open_settings()
        elif control_id == 128 or control_id == 1015:
            self._sign_out()
        elif control_id == 134:
            self._open_profiles()
        elif control_id == 530 or control_id == 710:
            self._open_genres()
        elif control_id == 531 or control_id == 630:
            self._open_home()
        elif control_id in BRANDS or control_id in GENRE_BUTTONS:
            self._activate_curve(control_id)
        elif control_id == 713:
            self._resume_focused()
        elif control_id == 715:
            self._activate_focused_row()
        elif control_id in (720, 721, 722):
            self._set_format({720: "all", 721: "tv", 722: "movies"}[control_id])
        elif control_id in (560, 561, 562, 563, 564):
            self._activate_studio(control_id)
        elif control_id == 820:
            self._activate_listed(self.season_rows, 820)
        elif control_id == 910:
            self._activate_listed(self.episode_rows, 910)
        elif control_id == 1110:
            self._switch_listed_profile()
        elif control_id in (1011, 1012, 1013, 1014, 1016):
            self._settings_click(control_id)
        elif control_id in (205, 306, 316):
            self._play_hero()
        elif control_id == 308:
            self._play_trailer()
        elif control_id == 318:
            self._save_watchlist()
        elif control_id in HOME_BUTTONS or control_id in SEARCH_BUTTONS:
            self._open_result(_button_index(control_id))
        elif control_id == 700:
            listing = self.getControl(700)
            index = listing.getSelectedPosition()
            if 0 <= index < len(self.results):
                self._activate(self.results[index])

    def onAction(self, action):
        self._guard(lambda: self._handle_action(action))

    def _handle_action(self, action):
        action_id = action.getId()
        try:
            button_code = action.getButtonCode()
        except Exception:
            button_code = 0
        # Landing Back is handled before any other work so a later exception
        # cannot leave the window open.
        if exit_decision(self.view, action_id, button_code) == "close":
            self.history = []
            self.close()
            return
        # 7 Select/Enter, 100 mouse click, 401 touch. Buttons with a null
        # texture sometimes move focus and never emit onClick.
        if action_id in (7, 100, 401):
            # onClick already ran for this press when the button emitted it.
            # Focus may have moved to the new screen, so do not click again.
            already = self._click_from_button
            self._click_from_button = None
            if already is None:
                self._handle_click(self.getFocusId())
            return
        self._click_from_button = None
        if self.view == "seasons" and action_id in (3, 4):
            self._nudge_list(820, "season_pos", len(self.season_rows), -1 if action_id == 3 else 1)
            return
        if self.view == "episodes" and action_id in (3, 4):
            self._nudge_list(910, "episode_pos", len(self.episode_rows), -1 if action_id == 3 else 1)
            self._schedule_focus(self.episode_rows, getattr(self, "episode_pos", 0), self.page_next)
            return
        if self.view in ("studios", "brands", "genres") and action_id in (1, 2):
            self._nudge_arc(-1 if action_id == 1 else 1)
            return
        if action_id in (9, 10, 13, 92):
            self._back()
            return
        if self.view in ("home", "search", "continue") and action_id in (3, 4):
            self._sync_focused_row()
        if self.view == "menu":
            focus = self.getFocusId()
            if focus in dict(MENU):
                self._move_mark(119, focus)
        if action_id not in (9, 10, 13, 92):
            self.exit_armed = False

    def _guard(self, fn):
        """Kodi drops exceptions raised from onClick and onAction."""
        try:
            fn()
        except DisneyError as error:
            _surface(error, self)
        except Exception:
            text = traceback.format_exc()
            xbmc.log(text, getattr(xbmc, "LOGWARNING", 2))
            line = text.strip().splitlines()[-1][:140]
            self._note(line)
            xbmcgui.Dialog().notification(
                "Smooth Disney+",
                line[:90],
                xbmcgui.NOTIFICATION_ERROR,
                7000,
            )

    def _back(self):
        self._nav_token = getattr(self, "_nav_token", 0) + 1
        if self.view in ("menu", "signin"):
            self.history = []
            self.close()
            return
        if self.history:
            place = self.history.pop()
            if isinstance(place, str):
                place = {"view": place}
            self._restore(place)
            return
        self._show("menu" if self.client and self.client.load_session() else "signin", remember=False)

    def _selected_index(self):
        control = {"home": 700, "search": 700, "continue": 700, "seasons": 820, "episodes": 910}.get(self.view)
        if not control:
            return 0
        try:
            return self.getControl(control).getSelectedPosition()
        except RuntimeError:
            return 0

    def _capture_place(self):
        return {
            "view": self.view,
            "index": self._selected_index(),
            "format": self.format,
            "studio_index": self.studio_index,
            "brand_index": self.brand_index,
            "genre_index": self.genre_index,
            "results": list(self.results),
            "master": list(self.master_rows),
            "page_next": self.page_next,
            "title": self.screen_title,
            "season_rows": list(self.season_rows),
            "episode_rows": list(self.episode_rows),
            "season_item": getattr(self, "season_item", None),
        }

    def _remember(self):
        if self.view:
            self.history.append(self._capture_place())

    def _restore(self, place):
        self.results = list(place.get("results") or [])
        self.master_rows = list(place.get("master") or self.results)
        self.page_next = place.get("page_next")
        self.format = place.get("format") or "all"
        self.screen_title = place.get("title") or self.screen_title
        self.studio_index = place.get("studio_index") or 0
        self.brand_index = place.get("brand_index") or 0
        self.genre_index = place.get("genre_index") or 0
        self.season_rows = list(place.get("season_rows") or [])
        self.episode_rows = list(place.get("episode_rows") or [])
        self.season_item = place.get("season_item")
        view = place.get("view") or "menu"
        self._show(view, remember=False)
        if view in ("home", "search", "continue"):
            self._fill_rail(self.results)
            self._mark_format()
            try:
                self.getControl(712).setLabel(self.screen_title)
            except RuntimeError:
                pass
            if self.results:
                index = clamped_index(len(self.results), place.get("index"))
                try:
                    self.getControl(700).selectItem(index)
                except RuntimeError:
                    pass
                self._apply_hero(self.results[index])
        elif view == "seasons" and self.season_rows:
            self._fill_named_list(820, self.season_rows)
            self._select_list(820, place.get("index"))
        elif view == "episodes" and self.episode_rows:
            self._fill_episode_list(self.episode_rows)
            self._select_list(910, place.get("index"))
        elif view == "studios":
            self._paint_studios()
        elif view == "brands":
            self._paint_brands()
        elif view == "genres":
            self._paint_genres()

    def _select_list(self, control_id, index):
        try:
            listing = self.getControl(control_id)
            if listing.size() <= 0:
                return
            listing.selectItem(clamped_index(listing.size(), index))
        except RuntimeError:
            pass

    def _show(self, name, remember=True):
        if remember and self.view and self.view != name:
            self._remember()
        self.view = name
        self.setProperty("SmoothView", name)
        try:
            focus = FOCUS[name]
            if name == "home" and self.getControl(700).size() <= 0:
                focus = FOCUS["menu"]
            self.setFocusId(focus)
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
        try:
            self._paint(title, 353, 303, 876, 158, 106)
        except Exception:
            xbmc.log(traceback.format_exc(), getattr(xbmc, "LOGWARNING", 2))
        home_meta = "  ·  ".join(part.strip() for part in meta.split("·") if part.strip())
        parts = [part.strip() for part in home_meta.split("  ·  ") if part.strip()]
        self.getControl(204).setLabel("  ·  ".join(parts[:3]))
        self.getControl(305).setLabel(item.get("detail_meta") or home_meta)
        clock = watch_label(item.get("progress"), item.get("duration_ms") or 0)
        try:
            self.getControl(321).setLabel(clock)
            self.getControl(321).setVisible(bool(clock))
        except RuntimeError:
            pass
        self.getControl(206).setLabel(clock)
        self.getControl(206).setVisible(bool(clock))
        try:
            self.getControl(714).setLabel(left_label(item.get("progress"), item.get("duration_ms") or 0))
        except RuntimeError:
            pass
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
        # Kodi's image control loads the HTTPS URL. Python must not download or
        # Pillow-decode it; that path stayed blank on Windows and blocked the screen.
        url = display_art(self._with_progress(item), art)
        self._show_image(301, url)
        self._show_image(201, url)
        logo = item.get("logo") or ""
        if logo:
            self._show_image(253, logo)
            self.getControl(253).setVisible(True)
            self._hide(203)
        else:
            self._hide(253)
            self.getControl(203).setLabel(title)
            self.getControl(203).setVisible(bool(title))
        self.getControl(204).setVisible(bool(self.getControl(204).getLabel()))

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

    def _load_avatar(self):
        try:
            image = self.client.avatar_image()
        except DisneyError as error:
            _surface(error, self)
            return
        if not image:
            xbmc.log("Smooth Disney+ profile picture was not returned", getattr(xbmc, "LOGWARNING", 2))
            self._note("Profile picture did not load.")
            return
        self._show_image(130, image)

    def _show_image(self, control_id, url):
        shown = getattr(self, "_shown_images", None)
        if shown is None:
            self._shown_images = {}
            shown = self._shown_images
        nxt, changed = image_update(shown.get(control_id), url)
        if not changed:
            return
        try:
            self.getControl(control_id).setImage(nxt, True)
        except RuntimeError:
            return
        shown[control_id] = nxt

    def _start_quiet(self):
        """Catalog prewarm starts only after the landing screen is already up."""
        if getattr(self, "_quiet_started", False):
            return
        self._quiet_started = True
        threading.Thread(target=self._quiet, daemon=True).start()

    def _quiet(self):
        try:
            if self.client:
                self.client.prewarm()
        except Exception:
            xbmc.log(traceback.format_exc(), getattr(xbmc, "LOGWARNING", 2))
        try:
            self._load_avatar()
        except Exception:
            xbmc.log(traceback.format_exc(), getattr(xbmc, "LOGWARNING", 2))

    def _arm_nav(self, title, view):
        """Show the destination at once. The network fetch must not run on this thread."""
        self._nav_token = getattr(self, "_nav_token", 0) + 1
        self._remember()
        self.screen_title = title
        self.results = []
        self.master_rows = []
        self.page_next = None
        self.format = "all"
        try:
            self.getControl(712).setLabel(title)
        except RuntimeError:
            pass
        try:
            self._fill_rail([])
        except RuntimeError:
            pass
        self._note("Loading")
        self._show(view, remember=False)
        return self._nav_token

    def _load_async(self, title, view, fetch, paint):
        token = self._arm_nav(title, view)

        def work():
            try:
                data = fetch()
            except DisneyError as error:
                if token == self._nav_token and not self.finished:
                    _surface(error, self)
                return
            except Exception:
                xbmc.log(traceback.format_exc(), getattr(xbmc, "LOGWARNING", 2))
                return
            if token != self._nav_token or self.finished:
                return
            try:
                self._note("")
                paint(data)
            except Exception:
                xbmc.log(traceback.format_exc(), getattr(xbmc, "LOGWARNING", 2))

        threading.Thread(target=work, daemon=True).start()

    def _open_home(self):
        if self.showcase:
            self._open_rows(self._mock)
            return
        if self.client and self.client.home_ready():
            try:
                screen = self.client.home_screen()
            except DisneyError as error:
                _surface(error, self)
                return
            self._open_rows(screen["rows"], screen.get("next"), "For You")
            return
        self._load_async(
            "For You",
            "home",
            self.client.home_screen,
            lambda screen: self._open_rows(screen["rows"], screen.get("next"), "For You", remember=False),
        )

    def _open_named(self, label):
        def fetch():
            if label == "Continue Watching":
                return self.client.continue_page()
            if label == "Watchlist":
                return {"rows": self.client.watchlist_titles(), "next": None, "view": "home"}
            if label == "Hulu":
                return {"studios": self.client.hulu_studios()}
            if label == "ESPN":
                return {"rows": self.client.espn_titles(), "next": None}
            return {"rows": [], "next": None}

        def paint(data):
            if data.get("studios") is not None:
                self._open_studios(data["studios"], remember=False)
                return
            view = "continue" if label == "Continue Watching" else "home"
            self._open_rows(data.get("rows") or [], data.get("next"), label if label != "Continue Watching" else "Continue watching", view, remember=False)

        self._load_async(label, "studios" if label == "Hulu" else ("continue" if label == "Continue Watching" else "home"), fetch, paint)

    def _open_brands(self):
        def paint(rows):
            self.brand_rows = list(rows or [])
            self.brand_index = 0
            try:
                self.getControl(540).setLabel("Disney+")
            except RuntimeError:
                pass
            self._paint_brands()

        self._load_async("Disney+", "brands", self.client.brand_rows, paint)

    def _open_genres(self):
        def paint(rows):
            self.genre_rows = list(rows or [])
            self.genre_index = 0
            self._paint_genres()

        self._load_async("Genres", "genres", self.client.genre_rows, paint)

    def _open_rows(self, rows, nxt=None, title="For You", view="home", remember=True):
        if remember:
            self._remember()
        rows = [row for row in rows or [] if row.get("title")]
        self.master_rows = list(rows)
        self.format = "all"
        rows = [row for row in rows if keep_row(row, "all")]
        self.screen_title = title
        try:
            self.getControl(712).setLabel(title)
        except RuntimeError:
            pass
        if not rows:
            self.results = []
            self.page_next = None
            self._fill_rail([])
            self._show(view, remember=False)
            empty = "Search for a movie or show" if view == "search" else "No titles available"
            self._note(empty)
            return
        self.results = list(rows)
        self.page_next = nxt
        self._fill_rail(self.results)
        self._mark_format()
        self.origin = "menu"
        self._show(view, remember=False)
        self._apply_hero(self.results[0])
        self._schedule_focus(self.results, 0, self.page_next)

    def _fill_rail(self, rows):
        listing = self.getControl(700)
        listing.reset()
        for row in rows:
            listing.addItem(_rail_item(self._with_progress(row)))
        for control_id in list(HOME_ART) + list(HOME_BUTTONS):
            self._hide(control_id)

    def _sync_focused_row(self):
        if not self.results:
            return
        listing = self.getControl(700)
        index = listing.getSelectedPosition()
        if 0 <= index < len(self.results):
            self._apply_hero(self.results[index])
            self._schedule_focus(self.results, index, self.page_next)

    def _ahead(self):
        if getattr(self, "_focus_ahead", None) is None:
            self._focus_ahead = FocusAhead(
                lambda page_id: self.client.prefetch_page(page_id) if self.client and hasattr(self.client, "prefetch_page") else None,
                self._prefetch_next,
                lambda urls: self.client.prefetch_art(urls) if self.client and hasattr(self.client, "prefetch_art") else None,
            )
        return self._focus_ahead

    def _schedule_focus(self, rows, index, nxt):
        if not self.client or not hasattr(self.client, "prefetch_page"):
            return
        item = rows[index] if rows and 0 <= index < len(rows) else None
        self._ahead().move(item, index, len(rows or []), nxt, nearby_art(rows, index))

    def _prefetch_next(self, nxt):
        """Append the following page off the UI thread. A moved focus drops it."""
        if not nxt or not self.client:
            return
        token = getattr(self, "_nav_token", 0)
        focus = self._ahead().token
        marker = (nxt.get("kind"), nxt.get("ref"), nxt.get("offset"), nxt.get("feed") is not None)
        if getattr(self, "_page_prefetch", None) == marker:
            return
        self._page_prefetch = marker
        try:
            if nxt.get("feed") is not None:
                page = self.client.browse_feed(nxt["feed"])
            else:
                page = self.client.catalog_page(nxt["kind"], nxt["ref"], nxt.get("offset") or 0)
        except DisneyError:
            return
        if token != getattr(self, "_nav_token", 0) or focus != self._ahead().token:
            return
        fresh = [row for row in page.get("rows") or [] if row.get("title")]
        self.master_rows.extend(fresh)
        added = [row for row in fresh if keep_row(row, self.format)]
        self.page_next = page.get("next")
        self._page_prefetch = None
        if self.view == "episodes":
            self.episode_rows.extend(added)
            try:
                listing = self.getControl(910)
                for row in added:
                    listing.addItem(_episode_item(self._with_progress(row), len(self.episode_rows)))
            except (RuntimeError, NameError):
                return
            return
        self.results.extend(added)
        try:
            listing = self.getControl(700)
            for row in added:
                listing.addItem(_rail_item(self._with_progress(row)))
        except RuntimeError:
            return

    def _activate(self, item):
        if not item:
            return
        if self.view == "episodes" and item.get("resource_id"):
            play_now(self.client, item["resource_id"], item, self)
            return
        if item.get("items") and item.get("set_id") and not item.get("resource_id"):
            self._open_rows(item["items"], item.get("next"), item.get("title") or "Titles")
            return
        if item.get("feed"):
            self._load_async(
                item.get("title") or "Genre",
                "home",
                lambda: self.client.browse_feed(item["feed"]),
                lambda page: self._open_rows(page["rows"], page["next"], item.get("title") or "Genre", remember=False),
            )
            return
        if item.get("media_kind") == "series" and item.get("page_id"):
            self._load_async(
                item.get("title") or "Seasons",
                "seasons",
                lambda: self.client.browse_ref("page", item["page_id"]),
                lambda rows: self._open_seasons(item, rows, remember=False),
            )
            return
        if item.get("season_id") and not item.get("resource_id"):
            self._load_async(
                item.get("title") or "Episodes",
                "episodes",
                lambda: self.client.catalog_page("season", item["season_id"]),
                lambda page: self._open_episodes(item, page["rows"], page["next"], remember=False),
            )
            return
        if item.get("set_id") and not item.get("resource_id"):
            self._load_async(
                item.get("title") or "Titles",
                "home",
                lambda: self.client.catalog_page("set", item["set_id"]),
                lambda page: self._open_rows(page["rows"], page["next"], item.get("title") or "Titles", remember=False),
            )
            return
        if item.get("deeplink_id") and not item.get("resource_id"):
            self._load_async(
                item.get("title") or "Titles",
                "home",
                lambda: self.client.browse_ref("deeplink", item["deeplink_id"]),
                lambda rows: self._open_rows(rows, title=item.get("title") or "Titles", remember=False),
            )
            return
        if item.get("page_id") and not item.get("resource_id"):
            def fetch_page():
                return self.client.browse_ref("page", item["page_id"])

            def paint_page(rows):
                if any(row.get("season_id") for row in rows) or item.get("media_kind") == "episode":
                    self._open_seasons(item, rows, remember=False)
                    return
                self._apply_hero(item)
                self._show("details", remember=False)

            self._load_async(item.get("title") or "Disney+", "details", fetch_page, paint_page)
            return
        if item.get("page_id") and item.get("media_kind") == "episode":
            self._load_async(
                item.get("title") or "Seasons",
                "seasons",
                lambda: self.client.browse_ref("page", item["page_id"]),
                lambda rows: self._open_seasons(item, rows, remember=False),
            )
            return
        self.origin = self.view if self.view in ("home", "search", "brands", "studios", "continue") else "menu"
        self._apply_hero(item)
        self._show("details")

    def _save_watchlist(self):
        item = self.hero or {}
        if item.get("save_page") is None or item.get("save_action") is None:
            _surface(DisneyError("watchlist_update", api_message="This title has no watchlist action."), self)
            return
        choice = xbmcgui.Dialog().select("Watchlist", ["Add to Watchlist", "Remove from Watchlist"])
        if choice < 0:
            return
        try:
            self.client.save_watchlist(item["save_page"], item["save_action"], choice == 0)
        except DisneyError as error:
            _surface(error, self)
            return
        xbmcgui.Dialog().notification(
            "Smooth Disney+",
            "Added to Watchlist" if choice == 0 else "Removed from Watchlist",
            xbmcgui.NOTIFICATION_INFO,
            4000,
        )

    def _open_result(self, index):
        if index < 0 or index >= len(self.results):
            if self.view == "search":
                self._search("")
            return
        self._activate(self.results[index])

    def _search(self, text):
        if not text and not self.showcase:
            text = xbmcgui.Dialog().input("Search Disney+")
        if self.showcase:
            self._open_rows(self._mock, title="Search", view="search")
            return
        if not text:
            return
        self._load_async(
            "Search",
            "search",
            lambda: self.client.search(text) or [],
            lambda items: self._open_rows(items, title="Search", view="search", remember=False),
        )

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
            self._place(130, 480, 108, 860, 860)
            self._place(131, 480, 108, 860, 860)
            for index, (control_id, _label) in enumerate(MENU):
                self._place(control_id, 1448, 300 + index * 78, 438, 76)
        elif name == "home":
            # TitleOrb is 500px at (280,20). ContentRail cards are 142x140 with a 134x105 poster.
            self._place(201, 560, 40, 1000, 1000)
            self._place(202, 560, 40, 1000, 1000)
            self._hide(205)
            for index, art_id in enumerate(HOME_ART):
                top = 130 + index * 280
                self._place(art_id, 66, top, 268, 210)
                self._place(HOME_BUTTONS[index], 66, top + 214, 268, 56)
        elif name == "details":
            self._place(301, 36, 140, 840, 840)
            self._place(302, 36, 140, 840, 840)
            self._place(353, 960, 120, 900, 158)
            self._place(303, 960, 120, 900, 158)
            summary = ""
            if self.hero:
                summary = self.hero.get("synopsis") or self.hero.get("plot") or ""
            # Description column is 438px on the 540 stage. Viewport caps at 128px.
            wrapped, box_h = _synopsis_block(summary)
            self._place(304, 960, 298, 876, box_h)
            # Set the text after the width, or Kodi keeps the wrap from the wider XML box.
            synopsis = self.getControl(304)
            synopsis.setText("")
            synopsis.setText(wrapped)
            y = 298 + box_h + 20
            self._place(305, 960, y, 876, 36)
            y += 36 + 20
            self._place(310, 960, y, 876, 40)
            y += 40 + 20
            self._place(311, 960, y, 876, 40)
            for control_id in (312, 313, 314):
                self._hide(control_id)
            y += 40 + 20
            self._place(317, 960, y, 876, 72)
            y += 72 + 8
            self._place(321, 960, y, 876, 36)
            y += 36
            # Play 113, gap 13, Trailer 120, gap 13, Watchlist 132. All doubled.
            self._place(306, 960, y, 226, 78)
            self._place(308, 1212, y, 240, 78)
            self._place(318, 1478, y, 264, 78)
            self._place(319, 960, y + 78 + 28, 876, 36)
        elif name == "brands":
            slots = ((392, 704), (559, 771), (725, 808), (892, 815), (1058, 793), (1245, 733))
            for control_id, (x, y) in zip(BRANDS, slots):
                self._place(control_id, x, y, 220, 80)

    def _set_format(self, fmt):
        """Refresh the open collection. A filter change is not a new Back screen."""
        self.format = fmt
        self.results = [row for row in self.master_rows if keep_row(row, fmt)]
        self._fill_rail(self.results)
        self._mark_format()
        if self.results:
            self._apply_hero(self.results[0])

    def _mark_format(self):
        labels = {720: ("all", "All"), 721: ("tv", "TV"), 722: ("movies", "Movies")}
        active = None
        for control_id, (name, label) in labels.items():
            try:
                button = self.getControl(control_id)
                button.setLabel(label)
                if name == self.format:
                    active = button
            except RuntimeError:
                return
        if active is None:
            return
        try:
            mark = self.getControl(723)
            mark.setPosition(active.getX() + max(0, active.getWidth() // 2 - 26), active.getY() + active.getHeight() - 8)
            mark.setVisible(True)
        except RuntimeError:
            pass

    def _resume_focused(self):
        if not self.results:
            return
        index = self.getControl(700).getSelectedPosition()
        if index < 0 or index >= len(self.results):
            return
        row = self.results[index]
        if row.get("resource_id"):
            try:
                play_now(self.client, row["resource_id"], row, self)
            except DisneyError as error:
                _surface(error, self)
            return
        self._activate(row)

    def _open_studios(self, rows, remember=True):
        if remember:
            self._remember()
        self.studio_rows = [row for row in rows or [] if row.get("title")]
        self.studio_index = 0
        try:
            self.getControl(540).setLabel("Hulu")
        except RuntimeError:
            pass
        for control_id in BRANDS:
            self.getControl(control_id).setVisible(False)
        for control_id in BRAND_IMAGES:
            self._hide(control_id)
        self._show("studios", remember=False)
        self._paint_studios()

    def _paint_studios(self):
        start, slot, visible = studio_window(len(self.studio_rows), self.studio_index)
        length = 0.0
        try:
            from resources.lib.arc import guide_length

            length = guide_length()
        except Exception:
            length = 1.0
        for index, control_id in enumerate((560, 561, 562, 563, 564)):
            button = self.getControl(control_id)
            image_id = 570 + index
            if index >= visible:
                button.setVisible(False)
                self._hide(image_id)
                continue
            row = self.studio_rows[start + index]
            distance = length / 2.0 + (index - (visible - 1) / 2.0) * 104.0
            cx, cy, rotation = place(distance)
            color = (241, 96, 89, 255) if index == slot else (242, 237, 226, 255)
            path, size = _curve_plate(
                row,
                os.path.join(os.environ.get("KODIDISNEY_SHOTS", "/tmp/kodidisney-shots"), "studio-%s.png" % index),
                rotation,
                color,
                34,
                168,
            )
            button.setLabel("")
            button.setVisible(True)
            button.setPosition(int(cx - size[0] / 2), int(cy - size[1] / 2))
            button.setWidth(size[0])
            button.setHeight(max(46, size[1]))
            try:
                image = self.getControl(image_id)
                image.setImage(path, False)
                image.setPosition(int(cx - size[0] / 2), int(cy - size[1] / 2))
                image.setWidth(size[0])
                image.setHeight(size[1])
                image.setVisible(True)
            except RuntimeError:
                button.setLabel(row.get("title") or "")
            if index == slot:
                self._mark_under(control_id)
                self._apply_arc_hero(row, 501)
        self.setFocusId(560 + slot)

    def _activate_studio(self, control_id):
        start, _slot, visible = studio_window(len(self.studio_rows), self.studio_index)
        index = control_id - 560
        if 0 <= index < visible:
            self._activate(self.studio_rows[start + index])

    def _arc_item(self, buttons, rows, control_id):
        if not rows or control_id not in buttons:
            return None
        index = buttons.index(control_id)
        if 0 <= index < len(rows):
            return rows[index]
        return None

    def _nudge_arc(self, delta):
        if self.view == "studios":
            nxt = self.studio_index + delta
            if 0 <= nxt < len(self.studio_rows):
                self.studio_index = nxt
                self._paint_studios()
        elif self.view == "brands":
            nxt = self.brand_index + delta
            if 0 <= nxt < len(self.brand_rows):
                self.brand_index = nxt
                self._paint_brands()
        elif self.view == "genres":
            nxt = self.genre_index + delta
            if 0 <= nxt < len(self.genre_rows):
                self.genre_index = nxt
                self._paint_genres()

    def _activate_curve(self, control_id):
        index = self.curve_map.get(control_id)
        rows = self.brand_rows if control_id in BRANDS else self.genre_rows
        if index is None or index < 0 or index >= len(rows):
            return
        if control_id in BRANDS:
            self.brand_index = index
        else:
            self.genre_index = index
        self._activate(rows[index])

    def _paint_brands(self):
        for control_id in (560, 561, 562, 563, 564, 570, 571, 572, 573, 574):
            try:
                self.getControl(control_id).setVisible(False)
            except RuntimeError:
                pass
        self._paint_curve(self.brand_rows, self.brand_index, BRANDS, BRAND_IMAGES, 501, "brand", 519)

    def _paint_genres(self):
        self._paint_curve(self.genre_rows, self.genre_index, GENRE_BUTTONS, GENRE_IMAGES, 601, "genre", 619)
        total = len(self.genre_rows)
        label = "" if total <= 6 else "%s / %s" % (self.genre_index + 1, total)
        try:
            self.getControl(631).setLabel(label)
        except RuntimeError:
            pass

    def _paint_curve(self, rows, selected, buttons, images, hero_id, prefix, mark_id):
        labels = [row.get("title") or "" for row in rows]
        slots = guide_slots(labels, selected)
        self.curve_map = {}
        folder = os.environ.get("KODIDISNEY_SHOTS", "/tmp/kodidisney-shots")
        focused = None
        for index, control_id in enumerate(buttons):
            image_id = images[index]
            if index >= len(slots):
                try:
                    self.getControl(control_id).setVisible(False)
                except RuntimeError:
                    pass
                self._hide(image_id)
                continue
            slot = slots[index]
            row = rows[slot["index"]]
            color = (241, 96, 89, 255) if slot["index"] == selected else (242, 237, 226, 255)
            path, size = _curve_plate(
                row,
                os.path.join(folder, "%s-%s.png" % (prefix, index)),
                slot["rotation"],
                color,
                max(22, int(slot["font"] * 2)),
                max(90, int(slot["width"] * 2) - 16),
            )
            try:
                button = self.getControl(control_id)
                button.setLabel("")
                button.setVisible(True)
                button.setPosition(int(slot["cx"] - size[0] / 2), int(slot["cy"] - size[1] / 2))
                button.setWidth(size[0])
                button.setHeight(max(48, size[1]))
            except RuntimeError:
                button = None
            try:
                image = self.getControl(image_id)
                image.setImage(path, False)
                image.setPosition(int(slot["cx"] - size[0] / 2), int(slot["cy"] - size[1] / 2))
                image.setWidth(size[0])
                image.setHeight(size[1])
                image.setVisible(True)
            except RuntimeError:
                if button is not None:
                    button.setLabel(labels[slot["index"]])
            self.curve_map[control_id] = slot["index"]
            if slot["index"] == selected:
                focused = control_id
                self._mark_under(control_id, mark_id)
                self._apply_arc_hero(row, hero_id)
        if focused is not None:
            try:
                self.setFocusId(focused)
            except RuntimeError:
                pass

    def _mark_under(self, button_id, mark_id=519):
        try:
            button = self.getControl(button_id)
            mark = self.getControl(mark_id)
        except RuntimeError:
            return
        mark.setPosition(button.getX() + max(0, button.getWidth() // 2 - 36), button.getY() + button.getHeight() - 6)

    def _apply_arc_hero(self, row, image_id):
        self._show_image(image_id, display_art(row))

    def _with_progress(self, row):
        if not row or not self.client:
            return row
        try:
            state = self.client.progress_for(row.get("resource_id") or "")
        except Exception:
            return row
        return merge_progress(row, state)

    def _nudge_list(self, control_id, attr, count, delta):
        """Keep Up on the first row and Down on the last row from wrapping."""
        previous = getattr(self, attr, 0)
        try:
            listing = self.getControl(control_id)
            seen = listing.getSelectedPosition()
        except RuntimeError:
            listing = None
            seen = previous
        if seen is None or seen < 0:
            seen = previous
        wanted = season_step(previous, count, delta)
        wrapped = (delta > 0 and previous >= max(0, count - 1) and seen == 0) or (
            delta < 0 and previous <= 0 and count > 1 and seen == count - 1
        )
        if wrapped:
            nxt = previous
        elif seen == previous:
            nxt = wanted
        else:
            nxt = wanted if seen != wanted else seen
        setattr(self, attr, nxt)
        if listing is not None and nxt != seen:
            try:
                listing.selectItem(nxt)
            except RuntimeError:
                pass

    def refresh_progress(self):
        """Playback stopped. Show Watched or the remaining time on the open screen."""
        if self.view in ("home", "search", "continue") and self.results:
            self.results = [self._with_progress(row) for row in self.results]
            self._fill_rail(self.results)
            self._sync_focused_row()
        elif self.view == "episodes" and self.episode_rows:
            self.episode_rows = [self._with_progress(row) for row in self.episode_rows]
            self._fill_episode_list(self.episode_rows)
            self._select_list(910, getattr(self, "episode_pos", 0))
        elif self.view == "details" and self.hero:
            self._apply_hero(self._with_progress(self.hero))

    def _open_seasons(self, item, rows, remember=True):
        if remember:
            self._remember()
        self.season_rows = order_seasons([row for row in rows if row.get("season_id")])
        self.season_pos = 0
        listing = self.getControl(820)
        listing.reset()
        for row in self.season_rows:
            entry = xbmcgui.ListItem(label=row.get("title") or "Season")
            entry.setLabel2(row.get("plot") or row.get("meta") or "")
            listing.addItem(entry)
        self.getControl(802).setLabel(item.get("title") or "")
        self.getControl(803).setLabel(item.get("meta") or "")
        try:
            self.getControl(804).setText(item.get("synopsis") or item.get("plot") or "")
        except RuntimeError:
            pass
        self._show_image(801, display_art(item))
        self._show("seasons", remember=False)

    def _fill_named_list(self, control_id, rows):
        listing = self.getControl(control_id)
        listing.reset()
        for row in rows:
            entry = xbmcgui.ListItem(label=row.get("title") or "Season")
            entry.setLabel2(row.get("plot") or row.get("meta") or "")
            listing.addItem(entry)

    def _fill_episode_list(self, rows):
        listing = self.getControl(910)
        listing.reset()
        for index, row in enumerate(rows):
            listing.addItem(_episode_item(self._with_progress(row), index))

    def _open_episodes(self, season, rows, nxt, remember=True):
        if remember:
            self._remember()
        self.episode_rows = [row for row in rows or [] if row.get("title")]
        self.episode_pos = 0
        self.page_next = nxt
        self.season_item = season
        self._fill_episode_list(self.episode_rows)
        self.getControl(902).setLabel(season.get("title") or "")
        self.getControl(903).setLabel(season.get("title") or "Episodes")
        self._show_image(901, display_art(season))
        self._show("episodes", remember=False)
        self._schedule_focus(self.episode_rows, 0, self.page_next)

    def _activate_listed(self, rows, control_id):
        index = self.getControl(control_id).getSelectedPosition()
        if 0 <= index < len(rows):
            self._activate(rows[index])

    def _activate_focused_row(self):
        if not self.results:
            return
        index = self.getControl(700).getSelectedPosition()
        if 0 <= index < len(self.results):
            self._activate(self.results[index])

    def _open_settings(self):
        addon = xbmcaddon.Addon()
        quality = addon.getSetting("quality") or "regular"
        self.getControl(1011).setLabel("Video quality: %s" % ("High" if quality == "high" else "Standard"))
        self.getControl(1012).setLabel("Background trailers: %s" % ("On" if addon.getSetting("previews") != "false" else "Off"))
        self.getControl(1013).setLabel("Remember audio and subtitles: %s" % ("On" if addon.getSetting("remember") != "false" else "Off"))
        self.getControl(1016).setLabel("About Smooth Disney+ %s" % (addon.getAddonInfo("version") or ""))
        self._show("settings")

    def _settings_click(self, control_id):
        addon = xbmcaddon.Addon()
        if control_id == 1011:
            addon.setSetting("quality", "regular" if addon.getSetting("quality") == "high" else "high")
            if self.client:
                self.client.quality = addon.getSetting("quality") or "regular"
        elif control_id == 1012:
            addon.setSetting("previews", "false" if addon.getSetting("previews") != "false" else "true")
        elif control_id == 1013:
            addon.setSetting("remember", "false" if addon.getSetting("remember") != "false" else "true")
        elif control_id == 1014:
            if self.client:
                self.client.clear_local_progress()
            self._note("Playback positions cleared on this TV.")
            return
        elif control_id == 1016:
            self._note(self.getControl(1016).getLabel())
            return
        self._open_settings()

    def _sign_out(self):
        if self.client:
            self.client.clear_session()
        self.history = []
        self._show("signin", remember=False)

    def _open_profiles(self):
        try:
            profiles, active = self.client.profiles()
        except DisneyError as error:
            _surface(error, self)
            return
        self.profile_rows = list(profiles)
        avatars = {}
        try:
            avatars = self.client.avatar_map(self.profile_rows)
        except DisneyError as error:
            _surface(error, self)
        listing = self.getControl(1110)
        listing.reset()
        for row in self.profile_rows:
            name = row.get("name") or "Profile"
            if row.get("id") == active:
                name += "  ·  active"
            entry = xbmcgui.ListItem(label=name)
            picture = avatars.get(row.get("avatar_id") or "") or ""
            if picture:
                entry.setArt({"thumb": picture, "icon": picture})
            listing.addItem(entry)
        self._show("profiles")

    def _switch_listed_profile(self):
        index = self.getControl(1110).getSelectedPosition()
        if index < 0 or index >= len(self.profile_rows):
            return
        row = self.profile_rows[index]
        try:
            pin = ""
            if row.get("pin"):
                pin = xbmcgui.Dialog().input("Profile PIN", type=xbmcgui.INPUT_NUMERIC)
                if not pin:
                    return
            if activate_profile(self.client, row, pin) != "switched":
                return
        except DisneyError as error:
            _surface(error, self)
            return
        self.history = []
        self._show("menu", remember=False)
        self._load_avatar()

    def _play_hero(self):
        if self.showcase or not self.hero:
            return
        resource = self.hero.get("resource_id") or ""
        if not resource:
            self._note("This title has no play action.")
            return
        try:
            play_now(self.client, resource, self.hero, self)
        except DisneyError as error:
            _surface(error, self)

    def _move_mark(self, mark_id, button_id):
        button = self.getControl(button_id)
        mark = self.getControl(mark_id)
        mark.setPosition(button.getX() + 2, button.getY() + 18)
        mark.setWidth(6)
        mark.setHeight(max(24, button.getHeight() - 36))

    def _tour(self):
        """Walk every Smooth-Dis screen with local artwork and save screenshots."""
        folder = "/opt/cursor/artifacts"
        try:
            os.makedirs(folder)
        except OSError:
            pass
        hero = _mock_art("hero") or ""
        avatar = _mock_art("avatar") or hero
        if avatar:
            self.getControl(130).setImage(_circle(avatar) or avatar, False)
        self.getControl(140).setLabel("Scott")
        self._show("menu", remember=False)
        self._snap(folder, "landing")
        logo = _mock_art("title-logo")
        if logo and self._mock:
            self._mock[0]["logo"] = logo
            self._mock[0]["progress"] = 25
            self._mock[0]["duration_ms"] = 6120000
        self._open_rows(self._mock, title="For You")
        self._snap(folder, "for-you")
        names = ("Disney", "Pixar", "Marvel", "Star Wars", "National Geographic", "The Simpsons")
        self.brand_rows = [
            {"title": name, "art": hero, "logo": _mock_art(name.lower().replace(" ", "-")), "set_id": "brand-%s" % index}
            for index, name in enumerate(names)
        ]
        self.brand_index = 4
        self._show("brands", remember=False)
        self._paint_brands()
        self._snap(folder, "disney-arc")
        studios = ("FX", "ABC", "Freeform", "Searchlight", "Hulu Originals", "National Geographic", "Onyx")
        self._open_studios(
            [
                {"title": name, "set_id": "studio-%s" % index, "art": hero, "logo": _mock_art(name.lower().replace(" ", "-"))}
                for index, name in enumerate(studios)
            ]
        )
        self._snap(folder, "hulu-studios")
        genres = ("Action/Adventure", "Comedy", "Drama", "Documentary", "Kids", "Sci-Fi", "Fantasy")
        self.genre_rows = [{"title": name, "set_id": "genre-%s" % index, "art": hero} for index, name in enumerate(genres)]
        self.genre_index = 0
        self._show("genres", remember=False)
        self._paint_genres()
        self._snap(folder, "genres")
        self._apply_hero(self._mock[0], art=hero)
        self._show("details")
        self._snap(folder, "details")
        seasons = [{"title": "Season %s" % number, "season_id": "s%s" % number, "plot": "Episodes in this season"} for number in range(1, 6)]
        self._open_seasons(self._mock[0], seasons)
        self._snap(folder, "seasons")
        episodes = []
        for index, row in enumerate(self._mock):
            item = dict(row)
            if index == 1:
                item["progress"] = 40
                item["duration_ms"] = 1500000
                item["plot"] = "The harbor lights go out one by one."
            episodes.append(item)
        self._open_episodes({"title": "Season 1", "art": hero}, episodes, None)
        self._snap(folder, "episodes")
        self._open_rows(self._mock, title="Continue watching", view="continue")
        self._snap(folder, "continue")
        self._open_rows(self._mock, title="Search", view="search")
        self._snap(folder, "search")
        self._open_settings()
        self._snap(folder, "settings")
        self.profile_rows = [{"id": "1", "name": "Scott"}, {"id": "2", "name": "Kids", "pin": False}]
        listing = self.getControl(1110)
        listing.reset()
        listing.addItem(xbmcgui.ListItem(label="Scott  ·  active"))
        listing.addItem(xbmcgui.ListItem(label="Kids"))
        self._show("profiles")
        self._snap(folder, "profiles")
        xbmc.executebuiltin("Quit")

    def _snap(self, folder, name):
        xbmc.executebuiltin("Dialog.Close(busydialog,true)")
        xbmc.sleep(600)
        xbmc.executebuiltin("TakeScreenshot(%s/%s.png,false)" % (folder, name))
        xbmc.sleep(800)

    def _capture(self):
        folder = os.environ.get("KODIDISNEY_SHOTS", "/tmp/kodidisney-shots")
        try:
            os.makedirs(folder)
        except OSError:
            pass
        for view, name in (("menu", "main-menu"), ("home", "home"), ("details", "details"), ("search", "search")):
            if view == "home":
                self._apply_hero(self._mock[0], art=_mock_art("hero"))
                self._fill_rail(self._mock)
            if view == "details":
                self._apply_hero(self._mock[0], art=_mock_art("hero"))
            self._show(view)
            _settle()
            xbmc.executebuiltin("TakeScreenshot(%s/%s.png,false)" % (folder, name))
            xbmc.sleep(500)
        continued = dict(self._mock[0])
        continued["progress"] = 42
        self._apply_hero(continued, art=_mock_art("hero"))
        self._fill_rail(self._mock)
        self._show("home")
        self.getControl(205).setVisible(True)
        self._place(205, 1606, 862, 288, 72)
        self.getControl(205).setLabel("Resume")
        self.getControl(206).setVisible(True)
        self._place(206, 1606, 952, 288, 56)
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


def _content_square(image):
    """Square crop of the picture. A dark margin or leftover glyph pixels must not ride along."""
    gray = image.convert("L")
    width, height = gray.size
    pixels = gray.load()
    step = max(1, width // 400)

    def fraction(along_row, index):
        count = hits = 0
        limit = width if along_row else height
        for position in range(0, limit, step):
            count += 1
            value = pixels[position, index] if along_row else pixels[index, position]
            if value > 36:
                hits += 1
        return hits / count if count else 0

    rows = [y for y in range(height) if fraction(True, y) >= 0.08]
    cols = [x for x in range(width) if fraction(False, x) >= 0.08]
    if not rows or not cols:
        side = min(width, height)
        left = (width - side) // 2
        top = (height - side) // 2
        return image.crop((left, top, left + side, top + side))
    cx = (cols[0] + cols[-1]) / 2.0
    cy = (rows[0] + rows[-1]) / 2.0
    side = int(min(width, height, max(cols[-1] - cols[0], rows[-1] - rows[0])))
    left = int(max(0, min(width - side, cx - side / 2.0)))
    top = int(max(0, min(height - side, cy - side / 2.0)))
    return image.crop((left, top, left + side, top + side))


def _local_image(src):
    """A file Pillow can open. https artwork is cached so the TitleOrb can be painted."""
    if not src:
        return ""
    if os.path.isfile(src):
        return src
    if not str(src).startswith("https://"):
        return ""
    import hashlib

    folder = os.environ.get("KODIDISNEY_SHOTS", "/tmp/kodidisney-shots")
    try:
        os.makedirs(folder)
    except OSError:
        pass
    dest = os.path.join(folder, hashlib.sha1(src.encode("utf-8")).hexdigest()[:20] + ".img")
    if os.path.isfile(dest) and os.path.getsize(dest) > 32:
        return dest
    try:
        data = fetch_bytes(src, timeout=8)
        if not data:
            return ""
        with open(dest, "wb") as handle:
            handle.write(data)
    except Exception:
        return ""
    return dest if os.path.isfile(dest) else ""


def _pad_circle(image, size):
    """Inset the disc so anti-aliased edges never touch the PNG frame."""
    from PIL import Image, ImageDraw

    margin = max(24, int(size) // 28)
    inner = max(8, int(size) - 2 * margin)
    art = image.resize((inner, inner), lanczos(Image)).convert("RGBA")
    big = inner * 4
    mask = Image.new("L", (big, big), 0)
    inset = 8
    ImageDraw.Draw(mask).ellipse((inset, inset, big - 1 - inset, big - 1 - inset), fill=255)
    art.putalpha(mask.resize((inner, inner), lanczos(Image)))
    canvas = Image.new("RGBA", (int(size), int(size)), (0, 0, 0, 0))
    composite(canvas, art, (margin, margin))
    return canvas


def _circle(src, title="", meta="", scrim=False):
    """One circle. The home orb gets TitleOrb's scrim; the title stays a separate control."""
    local = _local_image(src)
    if not local:
        return src
    src = local
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return src
    folder = os.environ.get("KODIDISNEY_SHOTS", "/tmp/kodidisney-shots")
    try:
        os.makedirs(folder)
    except OSError:
        pass
    dest = os.path.join(folder, "circle-%s-%s.png" % (os.path.basename(src), "orb" if title or scrim else "plain"))
    size = 1000
    image = _content_square(Image.open(src).convert("RGBA")).resize((size, size), lanczos(Image))
    if title or meta or scrim:
        shade_h = int(size * 235 / 500)
        shade = Image.new("RGBA", (size, shade_h), (0, 0, 0, 0))
        draw_shade = ImageDraw.Draw(shade)
        for y in range(shade_h):
            t = y / float(max(1, shade_h - 1))
            if t < 0.33:
                alpha = int(0x33 * (t / 0.33))
            elif t < 0.66:
                alpha = int(0x33 + (0xDD - 0x33) * ((t - 0.33) / 0.33))
            else:
                alpha = int(0xDD + (0xEE - 0xDD) * ((t - 0.66) / 0.34))
            draw_shade.line([(0, y), (size, y)], fill=(0, 0, 0, max(0, min(255, alpha))))
        composite(image, shade, (0, size - shade_h))
        font_path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "skins",
            "Default",
            "fonts",
            "NotoSerifDisplay-Regular.ttf",
        )
        draw = ImageDraw.Draw(image)
        _draw_slot(draw, title, font_path, int(69 * size / 500), int(326 * size / 500), int(362 * size / 500), int(86 * size / 500), int(34 * size / 500))
        _draw_slot(draw, meta, font_path, int(85 * size / 500), int(414 * size / 500), int(330 * size / 500), int(30 * size / 500), int(14 * size / 500))
    image = _pad_circle(image, size)
    image.save(dest)
    return dest


def _draw_slot(draw, text, font_path, x, y, width, height, size):
    from PIL import ImageFont

    text = (text or "").strip()
    if not text or not os.path.isfile(font_path):
        return
    font_size = max(12, int(size))
    font = ImageFont.truetype(font_path, font_size)
    while font_size > 12:
        bbox = text_bbox(text, font, draw)
        if bbox[2] - bbox[0] <= width - 8 and bbox[3] - bbox[1] <= height - 4:
            break
        font_size -= 1
        font = ImageFont.truetype(font_path, font_size)
    bbox = text_bbox(text, font, draw)
    tx = x + (width - (bbox[2] - bbox[0])) // 2 - bbox[0]
    ty = y + (height - (bbox[3] - bbox[1])) // 2 - bbox[1]
    draw.text((tx, ty), text, font=font, fill=(242, 237, 226, 255))


def _synopsis_font():
    for path in (
        "/usr/share/kodi/addons/skin.estuary/fonts/NotoSans-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    ):
        if os.path.isfile(path):
            return path
    return ""


def _synopsis_lines(text, width):
    """Wrap on font13 (Noto Sans 30). Width stays inside the textbox clip."""
    from PIL import ImageFont

    text = " ".join((text or "").split())
    if not text:
        return []
    path = _synopsis_font()
    if not path:
        return [text]
    font = ImageFont.truetype(path, 30)
    lines = []
    current = ""
    for word in text.split(" "):
        trial = word if not current else current + " " + word
        if text_width(trial, font) <= width:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _synopsis_block(text):
    """Return wrapped synopsis text and the textbox height.

    TvUi's description viewport is 128px on the 540 stage (256 here). Taller
    copy scrolls; the Kodi textbox autoscroll does that.
    """
    # 438px column doubled, minus the right edge the textbox clips.
    lines = _synopsis_lines(text, 876 - 64)
    line_h = 42
    content_h = line_h if not lines else len(lines) * line_h + 8
    return "\n".join(lines), min(256, max(line_h, content_h))


def _curve_plate(row, dest, rotation, color, font_px, max_width=280):
    from resources.lib.arc import genre_caption

    logo = _local_image((row or {}).get("logo") or "")
    if logo:
        try:
            return render_logo(
                logo,
                dest,
                rotation,
                color,
                max_height=max(36, int(font_px)),
                max_width=max(48, int(max_width)),
            )
        except Exception:
            xbmc.log(traceback.format_exc(), getattr(xbmc, "LOGWARNING", 2))
    return render_label(genre_caption((row or {}).get("title") or ""), dest, rotation, color, font_px)


def activate_profile(client, row, pin=""):
    """Switch the Disney profile. A protected profile waits for a PIN."""
    if not row or not row.get("id"):
        return "missing"
    if row.get("pin") and not pin:
        return "pin"
    client.switch_profile(row.get("id") or "", pin or None)
    return "switched"


def _episode_item(row, index=0):
    clock = watch_label(row.get("progress"), row.get("duration_ms") or 0)
    plot = row.get("plot") or ""
    provided = int(row.get("episode_number") or 0)
    entry = xbmcgui.ListItem(
        label=episode_label(
            row.get("title"),
            provided,
            row.get("season_number") or 0,
            None if provided else index,
        )
    )
    entry.setLabel2("  ·  ".join(part for part in (plot, clock) if part))
    art = row.get("poster") or row.get("art") or ""
    if art:
        entry.setArt({"thumb": art, "icon": art})
    return entry


def _rail_item(row):
    item = xbmcgui.ListItem(label=row.get("title") or "")
    art = row.get("poster") or row.get("art") or ""
    if art:
        item.setArt({"thumb": art, "icon": art})
    return item


def _home_titles(client):
    rails = client.home_rails()
    if not rails:
        return []
    return client.rail(rails[0]["set_id"])


def _surface(error, window=None):
    """Warning in kodi.log, a toast, and a line on the window that stays put."""
    text = " ".join((error.dialog_text() or "Disney+ request failed.").split())
    try:
        xbmc.log(error.log_line(), getattr(xbmc, "LOGWARNING", 2))
    except Exception:
        pass
    if window is not None:
        window._note(text[:140])
    try:
        xbmcgui.Dialog().notification(
            "Smooth Disney+",
            text[:90],
            xbmcgui.NOTIFICATION_ERROR,
            7000,
        )
    except Exception:
        pass


def _safe_rows(fn):
    try:
        return fn() or []
    except DisneyError as error:
        _surface(error)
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
    for ext in (".png", ".jpg"):
        path = os.path.join(root, kind + ext)
        if root and os.path.isfile(path):
            return path
    return ""


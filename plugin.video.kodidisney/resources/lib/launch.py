# -*- coding: utf-8 -*-
"""Script entry. The plugin directory call starts this after it returns."""

import os
import sys

_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _root not in sys.path:
    sys.path.insert(0, _root)

from resources.lib.plugin import launch_window

launch_window()

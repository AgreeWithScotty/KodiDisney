# -*- coding: utf-8 -*-
import sys

from resources.lib.plugin import launch_window, run

# A plugin:// directory call passes a numeric handle. RunScript does not.
if len(sys.argv) > 1 and str(sys.argv[1]).isdigit():
    run(sys.argv)
else:
    launch_window()

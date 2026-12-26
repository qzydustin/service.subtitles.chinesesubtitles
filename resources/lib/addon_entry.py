# -*- coding: utf-8 -*-
"""Entry point: Kodi's subtitle window passes a plugin handle, the buttons
in the settings (RunScript) the name of an action."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

if len(sys.argv) > 1 and not sys.argv[1].lstrip("-").isdigit():
    from kodi.actions import run
    run(sys.argv[1])
else:
    from kodi.plugin import run
    run()

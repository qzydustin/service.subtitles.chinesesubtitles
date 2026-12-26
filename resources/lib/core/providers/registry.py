# -*- coding: utf-8 -*-
"""The registry. A new site is one module here, one line below and its settings."""
from .assrt import Assrt
from .opensubtitles import OpenSubtitles
from .subhd import SubHD
from .zimuku import Zimuku

# In the default display order: sites that download without a person first.
PROVIDERS = {cls.name: cls for cls in (Zimuku, Assrt, SubHD, OpenSubtitles)}

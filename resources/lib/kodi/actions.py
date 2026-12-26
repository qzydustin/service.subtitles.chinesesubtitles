# -*- coding: utf-8 -*-
"""The buttons in the settings: health check and clearing the cache."""
import xbmc
import xbmcgui

from core.providers.registry import PROVIDERS

from . import config
from .common import L, choose, log, notify, status_text

STAGES = {"search": 30820, "detail": 30821, "auth": 30822, "download": 30823, "config": 30824}


def check_providers():
    from .plugin import make_service
    names = list(PROVIDERS)
    index = choose(L(30401), [L(30705)] + [PROVIDERS[n].label for n in names])
    if index is None:
        return
    if index:
        names = [names[index - 1]]
    notify(L(30706), 2000)
    lines = []
    for name, steps in make_service(xbmc.Monitor().abortRequested).health(names).items():
        lines.append(f"[B]{PROVIDERS[name].label}[/B]")
        for step in steps:
            log(f"health {name}/{step.stage}: {step.status} {step.reason} {step.elapsed}s")
            lines.append(f"  {L(STAGES[step.stage])}: {status_text(step.status, step.reason)}"
                         f"  {step.elapsed:.1f}s")
        lines.append("")
    xbmcgui.Dialog().textviewer(L(30401), "\n".join(lines))


def clear_cache():
    config.cache().clear()
    notify(L(30704))


def run(action):
    config.migrate()
    {"health": check_providers, "clear_cache": clear_cache}[action]()

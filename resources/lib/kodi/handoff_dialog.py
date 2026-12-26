# -*- coding: utf-8 -*-
"""The TV side of a phone-assisted download: QR code, address and state."""
import os
import shutil
import tempfile

import xbmc
import xbmcgui

from core import qr
from core.models import CANCELLED, OK, TIMEOUT

_CENTER = 2     # XBFONT_CENTER_X
_KEEP = 2       # keep the aspect ratio


def receive(session, check, strings, folder):
    """Run a HandoffSession to its end: OK, CANCELLED or TIMEOUT.

    check(DownloadedFile) returns "" to accept the file, or a reason that
    phone and TV show before the next try. strings: heading, scan, network,
    waiting, receiving, checking, remaining (with {time}) and cancel.
    folder is an existing writable directory for the images. OSError when
    the port cannot be opened.
    """
    images = tempfile.mkdtemp(dir=folder)   # new names: Kodi caches images by path
    monitor, window = xbmc.Monitor(), None
    try:
        session.start()
        window = _Window()
        window.build(session, strings, images)
        window.show()
        idle = strings["waiting"]
        while session.active:
            if window.cancelled or monitor.waitForAbort(0.25):  # runs onAction too
                return CANCELLED
            window.update(strings["receiving"] if session.receiving else idle, session.remaining())
            file = session.wait(0)
            if file:
                window.update(strings["checking"], session.remaining())
                idle = check(file)
                session.answer(idle)
                if not idle:
                    return OK
        return TIMEOUT
    finally:
        session.cancel()
        if window:
            window.close()
        shutil.rmtree(images, ignore_errors=True)


class _Window(xbmcgui.WindowDialog):
    """Without arguments or __init__, since Kodi's base class takes none."""
    cancelled = False
    _shown = None

    def build(self, session, strings, folder):
        width, unit = self.getWidth(), self.getHeight() / 720   # laid out for 720 lines
        left = (width - 1120 * unit) / 2

        def box(x, y, w, h):
            return int(left + x * unit), int(y * unit), int(w * unit), int(h * unit)

        code, white = os.path.join(folder, "qr.png"), os.path.join(folder, "white.png")
        for path, data in ((code, qr.png(qr.encode(session.url))), (white, qr.png([[False]], 1))):
            with open(path, "wb") as f:
                f.write(data)

        panel = xbmcgui.ControlImage(*box(0, 90, 1120, 540), "", colorDiffuse="0xF21B1F24")
        image = xbmcgui.ControlImage(*box(30, 150, 420, 420), "", _KEEP)
        heading = xbmcgui.ControlLabel(*box(30, 102, 1060, 40), strings["heading"],
                                       alignment=_CENTER)
        name = xbmcgui.ControlTextBox(*box(480, 150, 610, 150))
        hint = xbmcgui.ControlTextBox(*box(480, 310, 610, 160))
        self._state = xbmcgui.ControlTextBox(*box(480, 480, 610, 70), textColor="0xFFFFD54F")
        self._time = xbmcgui.ControlLabel(*box(480, 550, 610, 30), "")
        cancel = xbmcgui.ControlLabel(*box(30, 588, 1060, 30), strings["cancel"],
                                      alignment=_CENTER)
        self._remaining = strings["remaining"]
        self.addControls([panel, image, heading, name, hint, self._state, self._time, cancel])
        # not cached: Kodi would keep a copy of the code in its thumbnails
        panel.setImage(white, False)
        image.setImage(code, False)
        name.setText("\n".join([session.title, *session.details]))
        hint.setText("\n".join([strings["scan"], session.url, strings["network"]]))

    def update(self, state, seconds):
        shown = (state, "{}:{:02d}".format(*divmod(int(seconds), 60)))
        if shown != self._shown:
            self._shown = shown
            self._state.setText(state)
            self._time.setLabel(self._remaining.format(time=shown[1]))

    def onAction(self, action):
        if action.getId() in (xbmcgui.ACTION_PREVIOUS_MENU, xbmcgui.ACTION_NAV_BACK):
            self.cancelled = True

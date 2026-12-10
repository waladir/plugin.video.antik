# -*- coding: utf-8 -*-
import sys
import time

import xbmc
import xbmcaddon

from resources.lib.iptvsc import generate_epg
from resources.lib.quality import QualityPlayer
from resources.lib.archive_proxy import ArchiveProxy

addon = xbmcaddon.Addon()
monitor = xbmc.Monitor()
quality_player = QualityPlayer()

archive_proxy = ArchiveProxy()
try:
    archive_proxy.start()
except Exception as e:
    xbmc.log('Antik TV > archive proxy failed to start: ' + str(e), xbmc.LOGERROR)

xbmc.log('Antik TV > service started', xbmc.LOGINFO)

def stop_service():
    archive_proxy.stop()
    sys.exit()

if addon.getSetting('disabled_scheduler') == 'true':
    monitor.waitForAbort()
    stop_service()

if monitor.waitForAbort(60):
    stop_service()
if not addon.getSetting('epg_interval'):
    interval = 12*60*60
else:
    interval = int(addon.getSetting('epg_interval')) * 60 * 60
next = time.time() + 5*60

while not monitor.abortRequested():
    if next < time.time():
        if monitor.waitForAbort(3):
            break
        if addon.getSetting('username') and len(addon.getSetting('username')) > 0 and addon.getSetting('password') and len(addon.getSetting('password')) > 0:
            if addon.getSetting('autogen') == 'true':
                try:
                    generate_epg(show_progress = False)
                except (Exception, SystemExit) as e:
                    xbmc.log('Antik TV > chyba při generování EPG: ' + str(e), xbmc.LOGERROR)
        if not addon.getSetting('epg_interval'):
            interval = 12 * 60 * 60
        else:
            interval = int(addon.getSetting('epg_interval')) * 60 * 60
        next = time.time() + float(interval)
    if monitor.waitForAbort(1):
        break

archive_proxy.stop()
addon = None

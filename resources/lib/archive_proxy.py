# -*- coding: utf-8 -*-
# Local HTTP proxy for archive (catchup) playback.
#
# Segment URLs in the archive playlist (archive/playShow/<id>) carry a one-time
# "_auth" token - the second request for the same URL returns HTTP 401.
# InputStream Adaptive re-downloads the current segment after every seek, so
# seeking with the original playlist always fails. The proxy serves the playlist
# with segment URLs pointing to itself and for every segment request uses
# a token that has not been used yet, downloading a fresh playlist (with fresh
# tokens for all segments) when needed.
import re
import threading
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urljoin, urlsplit

import requests
import xbmc
import xbmcgui

from resources.lib.utils import get_api_url, ua

PORT_PROPERTY = 'antik.archive_proxy_port'
MAX_SHOWS = 5
CHUNK_SIZE = 64 * 1024

_PLAYLIST_PATH = re.compile(r'^/archive/([A-Za-z0-9]+)\.m3u8$')
_SEGMENT_PATH = re.compile(r'^/archive/([A-Za-z0-9]+)/(\d+)\.ts$')


def get_proxy_url(show_id):
    port = xbmcgui.Window(10000).getProperty(PORT_PROPERTY)
    if not port:
        return None
    return 'http://127.0.0.1:{0}/archive/{1}.m3u8'.format(port, show_id)


def _upstream_headers():
    from resources.lib.session import Session
    session = Session()
    cookies = '; '.join('{0}={1}'.format(name, value) for name, value in session.get_cookies().items())
    return {'Cookie': cookies, 'User-Agent': ua, 'Referer': 'https://webtv.tv'}


def _segment_key(url):
    return urlsplit(url).path


class _Show:
    def __init__(self, show_id):
        self.show_id = show_id
        self.lock = threading.Lock()
        self.keys = []      # segment index -> segment path (without token)
        self.unused = {}    # segment path -> URL with a token not used yet
        self.playlist = None

    def fetch(self):
        # must be called with self.lock held
        url = get_api_url() + 'archive/playShow/' + self.show_id
        response = requests.get(url, headers=_upstream_headers(), timeout=30)
        response.raise_for_status()
        base_url = response.url
        lines = response.text.splitlines()
        if any(line.startswith('#EXT-X-STREAM-INF') for line in lines):
            # master playlist - not expected for archive, serve unchanged
            self.playlist = response.text
            self.keys = []
            self.unused = {}
            return
        keys = []
        unused = {}
        output = []
        for line in lines:
            stripped = line.strip()
            if stripped and not stripped.startswith('#'):
                segment_url = urljoin(base_url, stripped)
                key = _segment_key(segment_url)
                unused[key] = segment_url
                output.append('/archive/{0}/{1}.ts'.format(self.show_id, len(keys)))
                keys.append(key)
            else:
                output.append(line)
        self.keys = keys
        self.unused = unused
        self.playlist = '\n'.join(output) + '\n'

    def get_playlist(self):
        with self.lock:
            self.fetch()
            return self.playlist

    def take_segment_url(self, index, refresh=False):
        with self.lock:
            if self.keys and index >= len(self.keys):
                return None
            if refresh or not self.keys or self.keys[index] not in self.unused:
                self.fetch()
            if index >= len(self.keys):
                return None
            return self.unused.pop(self.keys[index], None)


class _Shows:
    def __init__(self):
        self.lock = threading.Lock()
        self.shows = OrderedDict()

    def get(self, show_id):
        with self.lock:
            show = self.shows.pop(show_id, None)
            if show is None:
                show = _Show(show_id)
            self.shows[show_id] = show
            while len(self.shows) > MAX_SHOWS:
                self.shows.popitem(last=False)
            return show


class _Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    shows = None

    def log_message(self, format, *args):
        pass

    def _send_error(self, code):
        self.send_response(code)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_GET(self):
        try:
            path = urlsplit(self.path).path
            match = _PLAYLIST_PATH.match(path)
            if match:
                self._serve_playlist(match.group(1))
                return
            match = _SEGMENT_PATH.match(path)
            if match:
                self._serve_segment(match.group(1), int(match.group(2)))
                return
            self._send_error(404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except BaseException as e:
            xbmc.log('Antik TV > archive proxy error: {0}'.format(e), xbmc.LOGERROR)
            try:
                self._send_error(502)
            except Exception:
                pass

    def _serve_playlist(self, show_id):
        body = self.shows.get(show_id).get_playlist().encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/vnd.apple.mpegurl')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve_segment(self, show_id, index):
        show = self.shows.get(show_id)
        headers = {'User-Agent': ua, 'Referer': 'https://webtv.tv'}
        response = None
        for attempt in range(2):
            url = show.take_segment_url(index, refresh=attempt > 0)
            if url is None:
                self._send_error(404)
                return
            response = requests.get(url, headers=headers, stream=True, timeout=30)
            if response.status_code == 200:
                break
            response.close()
        if response.status_code != 200:
            xbmc.log('Antik TV > archive proxy: segment {0} returned HTTP {1}'.format(index, response.status_code), xbmc.LOGERROR)
            self._send_error(502)
            return
        with response:
            self.send_response(200)
            self.send_header('Content-Type', response.headers.get('Content-Type', 'video/mp2t'))
            length = response.headers.get('Content-Length')
            if length is not None:
                self.send_header('Content-Length', length)
            else:
                self.send_header('Connection', 'close')
                self.close_connection = True
            self.end_headers()
            for chunk in response.iter_content(CHUNK_SIZE):
                self.wfile.write(chunk)


class ArchiveProxy:
    def __init__(self):
        self.server = None
        self.thread = None

    def start(self):
        handler = type('AntikArchiveHandler', (_Handler,), {'shows': _Shows()})
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, name='AntikArchiveProxy')
        self.thread.daemon = True
        self.thread.start()
        port = self.server.server_address[1]
        xbmcgui.Window(10000).setProperty(PORT_PROPERTY, str(port))
        xbmc.log('Antik TV > archive proxy listening on port {0}'.format(port), xbmc.LOGINFO)

    def stop(self):
        xbmcgui.Window(10000).clearProperty(PORT_PROPERTY)
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

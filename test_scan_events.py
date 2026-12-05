import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from core import Config, Engine, parse_command
from scan_events import SCAN_HELP

CARD = (
    '<div class="card mb-3" data-epoch-start="1796313600">'
    '<summary class="badge tg-badge" title="Fire &amp; EMS">'
    '<a href="/event/12345">Event</a>'
    '<div class="event-snippet">Structure <b>fire</b></div></div>'
)
DETAIL = (
    '<h5 class="card-title">Summary</h5><p class="card-text">A fire.</p>'
    '<h5 class="card-title">Last update</h5><p class="card-text">Crews arrived.</p>'
    '<div class="list-group-item"><time data-epoch-full="1796313600"></time>'
    '<summary class="badge tg-badge" title="Fire &amp; EMS">'
    '<pre class="mt-2 transcript">First unit on scene.</pre></div>'
)


class ScanFixture(BaseHTTPRequestHandler):
    def do_POST(self):
        data = self.rfile.read(int(self.headers['Content-Length']))
        if self.path != '/splash/accept' or data != b'next=%2F':
            self.send_error(400)
            return
        self.send_response(303)
        self.send_header('Set-Cookie', 'accepted=1; Path=/')
        self.send_header('Location', '/')
        self.end_headers()

    def do_GET(self):
        if self.headers.get('Cookie') != 'accepted=1':
            body = '<form action="/splash/accept" method="post"></form>'
        elif self.path in ('/', '/?range=today', '/?day=2026-12-03',
                           '/?day=2026-12-03&q=structure+fire'):
            body = CARD * 12
        elif self.path == '/event/12345':
            body = DETAIL
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, format, *args):
        pass


class ScanCommandTests(unittest.TestCase):
    def test_help_and_invalid_input_do_not_fetch(self):
        with patch('scan_events.fetch_page') as fetch:
            self.assertEqual(self.execute('scan help'), SCAN_HELP)
            self.assertEqual(self.execute('help scan'), SCAN_HELP)
            self.assertIn('valid YYYY-MM-DD', self.execute('scan day 2026-02-30'))
            self.assertIn('positive integer', self.execute('scan limit=0'))
            self.assertIn('<event ID>', self.execute('scan event -4'))
            fetch.assert_not_called()

    def test_warning_cookie_and_commands(self):
        with HTTPServer(('127.0.0.1', 0), ScanFixture) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                with patch('scan_events.BASE', f'http://127.0.0.1:{server.server_port}'):
                    self.assertEqual(self.execute('!scan').count('#12345'), 5)
                    self.assertEqual(self.execute('scan limit=100').count('#12345'), 10)
                    self.assertIn('Fire & EMS | Structure fire', self.execute('scan today'))
                    self.assertEqual(self.execute('scan day 2026-12-03 limit=1').count('#12345'), 1)
                    self.assertEqual(self.execute('scan search structure fire day=2026-12-03 limit=3').count('#12345'), 3)
                    self.assertIn('Last update: Crews arrived.', self.execute('scan event 12345'))
                    transcript = self.execute('scan transcript 12345')
                    self.assertIn('EST [Fire & EMS] First unit on scene.', transcript)
                    self.assertTrue(transcript.endswith('/event/12345'))
                    self.assertIn('was not found', self.execute('scan event 12346'))
            finally:
                server.shutdown()
                thread.join()

    def execute(self, text):
        return Engine(Config()).execute(*parse_command(text))

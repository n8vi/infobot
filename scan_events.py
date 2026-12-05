"""Radio event lookups for the scan command."""
from datetime import date, datetime
from html import unescape
from http.cookiejar import CookieJar
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import (
    HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener,
)

BASE = 'https://scan.tarratt.net'
MAX_PAGE_BYTES = 5 * 1024 * 1024
SCAN_HELP = (
    'scan [today | day YYYY-MM-DD | search words]\n'
    'Lists accept limit=N (default 5, max 10). Search also accepts day=YYYY-MM-DD.\n'
    'scan event ID | scan transcript ID'
)

EVENT_CARD = re.compile(r'<div class="card mb-3"')
EVENT_LINK = re.compile(r'href="/event/([0-9]+)"')
TALKGROUP = re.compile(r'<summary class="badge[^"]*tg-badge"[^>]*title="([^"]+)"')
SNIPPET = re.compile(r'<div class="event-snippet">(.*?)</div>', re.S)
CLIP = re.compile(r'<div class="list-group-item">')
TRANSCRIPT = re.compile(r'<pre class="mt-2[^"]*"[^>]*>(.*?)</pre>', re.S)


class ScanPageError(Exception):
    """The site returned an unexpected or oversized page."""


class ScanRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith(BASE + '/'):
            raise ScanPageError('Unexpected redirect')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_page(path, timeout):
    # The worker is per command. Keep cookies across the warning form and
    # lookup within this session, and start a fresh session on the next command.
    opener = build_opener(HTTPCookieProcessor(CookieJar()), ScanRedirect())

    def request(path, data=None):
        req = Request(BASE + path, data=data, headers={'User-Agent': 'Infobot scan/1.0'})
        with opener.open(req, timeout=timeout) as response:
            body = response.read(MAX_PAGE_BYTES + 1)
        if len(body) > MAX_PAGE_BYTES:
            raise ScanPageError('Page too large')
        return body.decode('utf-8', 'replace')

    page = request('/')
    if '/splash/accept' in page:
        page = request('/splash/accept', urlencode({'next': '/'}).encode('ascii'))
    if path != '/':
        page = request(path)
    if '/splash/accept' in page:
        raise ScanPageError('Content warning still present')
    return page


def field(pattern, markup):
    match = pattern.search(markup)
    if not match:
        return ''
    return ' '.join(unescape(re.sub(r'<[^>]*>', ' ', match[1])).split())


def timestamp(markup, attribute, local):
    match = re.search(rf'{attribute}="([0-9]+)"', markup)
    if match:
        try:
            return datetime.fromtimestamp(int(match[1]), local).strftime('%m/%d %H:%M %Z')
        except (ValueError, OverflowError, OSError):
            pass
    return 'Time unknown'


def excerpt(text, length):
    return text if len(text) <= length else text[:length - 1].rstrip() + '…'


def event_list(page, limit, local):
    events = []
    for card in EVENT_CARD.split(page)[1:]:
        link = EVENT_LINK.search(card)
        if not link:
            continue
        time = timestamp(card, 'data-epoch-start', local)
        groups = ', '.join(dict.fromkeys(unescape(name) for name in TALKGROUP.findall(card[:link.start()])))
        snippet = field(SNIPPET, card)
        heading = f'#{link[1]} {time}'
        if groups:
            heading += f' | {excerpt(groups, 60)}'
        events.append(f'{heading} | {excerpt(snippet, 95)}' if snippet else heading)
        if len(events) == limit:
            break
    return '\n'.join(events) or 'No scan events found.'


def event_detail(page, event_id, mode, local):
    summary = field(re.compile(r'<h5 class="card-title">Summary</h5>\s*<p class="card-text">(.*?)</p>', re.S), page)
    update = field(re.compile(r'<h5 class="card-title">Last update</h5>\s*<p class="card-text">(.*?)</p>', re.S), page)
    clips = CLIP.split(page)[1:]
    if not (summary or update or clips):
        raise ScanPageError('Missing event details')
    link = f'{BASE}/event/{event_id}'
    if mode == 'event':
        lines = [f'#{event_id} | {len(clips)} clips', f'Summary: {excerpt(summary, 320) or "Unavailable."}']
        if update:
            lines.append(f'Last update: {excerpt(update, 160)}')
        return '\n'.join([*lines, link])

    lines = []
    for clip in clips:
        transcript = field(TRANSCRIPT, clip)
        if transcript:
            time = timestamp(clip, 'data-epoch-full', local)
            group = excerpt(field(TALKGROUP, clip), 60)
            heading = f'{time} [{group}]' if group else time
            lines.append(f'{heading} {excerpt(transcript, 160)}')
            if len(lines) == 3:
                break
    return '\n'.join([f'#{event_id}', *(lines or ['No transcript available.']), link])


def list_options(args):
    words = list(args)
    mode = words[0].lower() if words else ''
    params = {}
    limit = 5

    # Read options at the end so ordinary multiword queries need no quoting.
    seen = set()
    while words and '=' in words[-1]:
        key, _, value = words[-1].partition('=')
        key = key.lower()
        if key != 'limit' and (key != 'day' or mode != 'search'):
            break
        if key in seen:
            raise ValueError('Duplicate scan option.')
        seen.add(key)
        words.pop()
        if key == 'limit':
            if not re.fullmatch(r'[0-9]{1,9}', value) or not int(value):
                raise ValueError('Scan limit must be a positive integer.')
            limit = min(10, int(value))
        else:
            params['day'] = scan_date(value)

    if not words:
        return params, limit
    elif mode == 'today' and len(words) == 1:
        params['range'] = 'today'
        return params, limit
    elif mode == 'day' and len(words) == 2:
        params['day'] = scan_date(words[1])
        return params, limit
    elif mode == 'search' and len(words) > 1:
        params['q'] = ' '.join(words[1:])
        return params, limit
    raise ValueError('Use scan help for command syntax.')


def scan_date(value):
    if re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    raise ValueError('Scan date must be a valid YYYY-MM-DD.')


def scan_reply(args, local, timeout):
    mode = args[0].lower() if args else ''
    if mode == 'help' and len(args) == 1:
        return SCAN_HELP
    try:
        if mode in ('event', 'transcript'):
            if len(args) != 2 or not re.fullmatch(r'[1-9][0-9]{0,18}', args[1]):
                return f'Use scan {mode} <event ID>.'
            event_id = args[1]
            page = fetch_page(f'/event/{event_id}', timeout)
            return event_detail(page, event_id, mode, local)

        params, limit = list_options(args)
        path = '/?' + urlencode(params) if params else '/'
        return event_list(fetch_page(path, timeout), limit, local)
    except HTTPError as error:
        if error.code == 404 and mode in ('event', 'transcript'):
            return f'Scan event #{event_id} was not found.'
        return f'Scan site returned HTTP {error.code}.'
    except (URLError, OSError):
        return 'Could not reach the scan site. Try again later.'
    except ScanPageError:
        return 'Could not read the scan site response. Try again later.'
    except ValueError as error:
        return str(error)

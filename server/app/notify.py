"""Push notifications to a chat or webhook: Discord, Slack, Telegram, ntfy, Gotify or any JSON endpoint.
Settings: notify_url (one or more URLs, one per line), notify_kind (auto = guess from the URL), and one switch per kind of
message (notify_errors / notify_workers / notify_disk / notify_daily). Sending never blocks the caller."""
import json, re, threading, time, urllib.request, urllib.parse
from . import db

_recent = {}            # text -> time it was last sent: the same message is not repeated within 10 minutes
_lock = threading.Lock()


def targets():
    return [u.strip() for u in (db.setting('notify_url') or '').replace(',', '\n').splitlines() if u.strip()]


def kind_of(url, kind='auto'):
    if kind and kind != 'auto': return kind
    u = urllib.parse.urlparse(url); h = u.netloc.lower()
    if 'discord' in h: return 'discord'
    if 'hooks.slack.com' in h: return 'slack'
    if 'api.telegram.org' in h: return 'telegram'
    if 'ntfy' in h: return 'ntfy'
    if u.path.endswith('/message') and 'token=' in (u.query or ''): return 'gotify'
    return 'json'


def _ascii(s):
    return s.encode('ascii', 'ignore').decode() or 'MediaScan'


def post(url, title, msg, level='info', kind='auto'):
    """One delivery; raises on failure (the caller decides whether that is logged or shown)."""
    k = kind_of(url, kind); text = f'{title}\n{msg}' if msg else title
    hdr = {'User-Agent': 'MediaScan'}; data = None; target = url
    if k == 'discord':
        data, hdr['Content-Type'] = json.dumps({'content': f'**{title}**\n{msg}' if msg else f'**{title}**', 'username': 'MediaScan'}), 'application/json'
    elif k == 'slack':
        data, hdr['Content-Type'] = json.dumps({'text': f'*{title}*\n{msg}' if msg else f'*{title}*'}), 'application/json'
    elif k == 'telegram':         # https://api.telegram.org/bot<token>/sendMessage?chat_id=<id>
        u = urllib.parse.urlparse(url); q = urllib.parse.parse_qs(u.query)
        chat = (q.get('chat_id') or [''])[0]
        if not chat: raise ValueError('Telegram URL needs ?chat_id=<your chat id>')
        target = u._replace(query='').geturl()
        if not target.rstrip('/').endswith('/sendMessage'): target = target.rstrip('/') + '/sendMessage'
        data, hdr['Content-Type'] = json.dumps({'chat_id': chat, 'text': text}), 'application/json'
    elif k == 'ntfy':             # https://ntfy.sh/<topic>: the body is the message, the title goes in a header (ASCII only)
        data = msg.encode() if msg else title.encode()
        hdr.update({'Title': _ascii(title), 'Priority': 'high' if level == 'error' else 'default', 'Tags': 'warning' if level in ('error', 'warn') else 'clapper'})
    elif k == 'gotify':           # https://gotify.example/message?token=<app token>
        data, hdr['Content-Type'] = json.dumps({'title': title, 'message': msg or title, 'priority': 8 if level == 'error' else 4}), 'application/json'
    else:                         # generic JSON webhook (Home Assistant, n8n, Node-RED, ...)
        data, hdr['Content-Type'] = json.dumps({'app': 'MediaScan', 'title': title, 'message': msg, 'level': level, 'ts': int(time.time())}), 'application/json'
    if isinstance(data, str): data = data.encode()
    req = urllib.request.Request(target, data=data, headers=hdr, method='POST')
    with urllib.request.urlopen(req, timeout=15) as r:
        if r.status >= 300: raise RuntimeError(f'HTTP {r.status}')


def _deliver(urls, kind, title, msg, level):
    for u in urls:
        try: post(u, title, msg, level, kind)
        except Exception as e:
            db.event(f'Notification not delivered ({kind_of(u, kind)}): {str(e)[:160]}', 'warn')


def send(title, msg='', level='info', category=None):
    """Queue a notification. category = errors | workers | disk | daily (each has its own switch); None = always."""
    if category and not db.setting(f'notify_{category}', bool): return False
    urls = targets()
    if not urls: return False
    key = title + '|' + msg
    with _lock:
        now = time.time()
        for k in [k for k, t in _recent.items() if now - t > 600]: del _recent[k]
        if key in _recent: return False
        _recent[key] = now
    threading.Thread(target=_deliver, args=(urls, db.setting('notify_kind') or 'auto', title, msg, level), daemon=True).start()
    return True


def on_event(msg, level):
    """db.event hook: every error in the activity log is also pushed (when the Errors switch is on)."""
    if level == 'error' and not msg.startswith('Notification not delivered'):
        send('MediaScan: error', msg, 'error', 'errors')


def test(url, kind='auto'):
    """Synchronous delivery for the Test button: returns an error text or ''."""
    try: post(url, 'MediaScan test', 'Notifications work. This is where errors and reports will arrive.', 'info', kind); return ''
    except Exception as e: return re.sub(r'\s+', ' ', str(e))[:200]

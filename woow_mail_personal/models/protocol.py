"""Bounded IMAP operations. Never use sequence numbers, EXPUNGE, or insecure TLS.

RFC9051 UID+UIDVALIDITY is the identity. BODY.PEEK does not mark mail read.
UID MOVE requires server capability; no unsafe COPY/DELETE/EXPUNGE fallback.
"""
import base64
import imaplib
import re
import ssl
from contextlib import contextmanager

LIMIT = 20 * 1024 * 1024


def tls_context():
    # Uses OS CA trust, including deployment-managed private CAs.
    return ssl.create_default_context()


def wire_name(name):
    def encode(match):
        return '&' + base64.b64encode(match.group().encode('utf-16-be')).decode().rstrip('=').replace('/', ',') + '-'
    return re.sub(r'[^\x20-\x7e]+', encode, name.replace('&', '&-'))


def display_name(name):
    def decode(match):
        s = match[1]
        if not s:
            return '&'
        return base64.b64decode(s.replace(',', '/') + '=' * (-len(s) % 4)).decode('utf-16-be')
    return re.sub(r'&([^-]*)-', decode, name)


def quoted(value):
    if any(c in value for c in '\r\n\x00') or len(value) > 1024:
        raise ValueError('Invalid mailbox name')
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'


def ok(result):
    typ, data = result
    if typ != 'OK':
        # Server responses can include usernames or original message contents.
        raise RuntimeError('Mail server rejected the operation')
    return data


@contextmanager
def connect(host, port, login, password):
    client = imaplib.IMAP4_SSL(host, port, ssl_context=tls_context(), timeout=20)
    try:
        ok(client.login(login, password))
        yield client
    finally:
        try:
            client.logout()
        except Exception:
            pass


def folders(client):
    result = []
    for row in ok(client.list()) or []:
        if not row:
            continue
        # IMAP permits literal mailbox names as well as quoted names.
        literal = row[1] if isinstance(row, tuple) else None
        header = row[0] if isinstance(row, tuple) else row
        match = re.match(rb'^\(([^)]*)\) (?:"(?:[^"\\]|\\.)*"|NIL) (.+)$', header)
        if not match:
            raise ValueError('Unsupported IMAP LIST response')
        flags = match[1].lower().split()
        if b'\\noselect' in flags:
            continue
        name = literal if literal is not None else match[2]
        if name[:1] == b'"':
            name = re.sub(rb'\\(.)', rb'\1', name[1:-1])
        name = name.decode('ascii')  # IMAP4rev1 modified UTF-7, not UTF8=ACCEPT.
        role = next((r for r in ('sent', 'trash', 'drafts', 'junk', 'archive') if ('\\' + r).encode() in flags), '')
        if name.upper() == 'INBOX':
            role = 'inbox'
        result.append((name, display_name(name), role))
    if len(result) > 200:
        raise ValueError('Mailbox folder limit exceeded')
    return result


def select(client, name, readonly=True):
    ok(client.select(quoted(name), readonly=readonly))
    values = client.response('UIDVALIDITY')[1]
    if not values or not values[0] or not values[0].isdigit():
        raise ValueError('Persistent UIDVALIDITY required')
    return values[0].decode()


def uids(client):
    data = ok(client.uid('SEARCH', None, 'ALL'))
    ids = [int(x) for x in (data[0] or b'').split()]
    if len(ids) > 100000 or any(i <= 0 or i > 4294967295 for i in ids):
        raise ValueError('Mailbox message limit exceeded')
    return set(ids)


def metadata(client, ids):
    if not ids:
        return {}
    data = ok(client.uid('FETCH', ','.join(str(i) for i in sorted(ids)), '(UID FLAGS RFC822.SIZE)'))
    result = {}
    for row in data:
        if not isinstance(row, bytes):
            continue
        uid = re.search(rb'\bUID (\d+)', row)
        size = re.search(rb'RFC822.SIZE (\d+)', row)
        flags = re.search(rb'FLAGS \(([^)]*)\)', row)
        if uid and size and flags:
            result[int(uid[1])] = (int(size[1]), set(flags[1].lower().split()))
    return result


def raw_message(client, uid, expected_size=None):
    # Bound literal size even if the server lies about RFC822.SIZE.
    bound = LIMIT if expected_size is None else min(LIMIT, max(0, int(expected_size)))
    data = ok(client.uid('FETCH', str(uid), f'(UID BODY.PEEK[]<0.{bound + 1}>)'))
    for row in data:
        if isinstance(row, tuple) and re.search(rb'\bUID ' + str(uid).encode() + rb'\b', row[0]):
            if len(row[1]) > bound:
                raise ValueError('Message exceeds declared size limit')
            return row[1]
    return None  # Message expunged remotely between SEARCH and FETCH.


def check_identity(client, folder, validity, uid):
    if select(client, folder, readonly=False) != validity:
        raise ValueError('Mailbox identity changed; synchronize again')
    data = ok(client.uid('SEARCH', None, 'UID', str(uid)))
    if str(uid).encode() not in (data[0] or b'').split():
        raise ValueError('Message moved or removed; synchronize again')


def store_seen(client, uid, seen):
    ok(client.uid('STORE', str(uid), '+FLAGS.SILENT' if seen else '-FLAGS.SILENT', '(\\Seen)'))
    actual = metadata(client, [uid])
    if uid not in actual or (b'\\seen' in actual[uid][1]) != seen:
        raise ValueError('Read state could not be confirmed')


def move(client, uid, destination):
    # imaplib's cached greeting predates authentication. Dovecot advertises
    # MOVE only after LOGIN; query the current authenticated connection.
    capabilities = b' '.join(ok(client.capability()) or []).upper().split()
    if b'MOVE' not in capabilities:
        raise ValueError('Server must support UID MOVE')
    ok(client.uid('MOVE', str(uid), quoted(destination)))

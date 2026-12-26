"""Download and activate verified public catalog snapshots."""

from contextlib import contextmanager
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from tempfile import NamedTemporaryFile
from threading import Lock, Thread
from time import monotonic
from urllib.request import Request, urlopen

from catalog import open_catalog
from catalog_review import metadata

SITE = 'https://modhack2003.github.io/scopefold/'
MANIFEST = SITE + 'catalog-snapshot.json'
PACKED_LIMIT = 32 * 1024 * 1024
DATABASE_LIMIT = 256 * 1024 * 1024
CHECK_INTERVAL = 60 * 60
MAX_AGE_HOURS = 48


def utc_stamp(value):
    if not isinstance(value, str):
        raise ValueError('Missing snapshot timestamp')
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('Snapshot timestamp has no UTC offset')
    return stamp


def fetch(url, limit, dest=None):
    with urlopen(Request(url, headers={'User-Agent': 'Scopefold catalog refresh',
                                      'Cache-Control': 'no-cache'}), timeout=20) as response:
        if response.url != url:
            raise ValueError('Unexpected redirect while fetching snapshot')
        total = 0
        if dest is not None:
            digest = sha256()
            with Path(dest).open('wb') as output:
                while chunk := response.read(65536):
                    total += len(chunk)
                    if total > limit:
                        raise ValueError('Response exceeds the catalog size limit')
                    digest.update(chunk)
                    output.write(chunk)
            return digest.hexdigest(), total
        chunks = []
        while chunk := response.read(65536):
            total += len(chunk)
            if total > limit:
                raise ValueError('Response exceeds the catalog size limit')
            chunks.append(chunk)
        return b''.join(chunks)


def read_manifest():
    manifest = json.loads(fetch(MANIFEST, 64 * 1024))
    if not isinstance(manifest, dict) or manifest.get('format') != 1:
        raise ValueError('Unsupported snapshot manifest')
    digest = manifest.get('sha256', '')
    if not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest):
        raise ValueError('Invalid snapshot checksum')
    if type(manifest.get('bytes')) is not int or not 0 < manifest['bytes'] <= PACKED_LIMIT:
        raise ValueError('Invalid snapshot size')
    if manifest.get('schema_version') != '1.1.0' or type(manifest.get('program_count')) is not int:
        raise ValueError('Unsupported catalog schema')
    utc_stamp(manifest['snapshot_at'])
    return manifest


def download_snapshot(manifest):
    data = fetch(SITE + f'snapshots/{manifest["sha256"]}.sqlite3.gz', manifest['bytes'])
    if len(data) != manifest['bytes'] or sha256(data).hexdigest() != manifest['sha256']:
        raise ValueError('Snapshot checksum or length mismatch')
    return data


def download_snapshot_to_file(manifest, target):
    digest, size = fetch(SITE + f'snapshots/{manifest["sha256"]}.sqlite3.gz', manifest['bytes'], dest=target)
    if size != manifest['bytes'] or digest != manifest['sha256']:
        Path(target).unlink(missing_ok=True)
        raise ValueError('Snapshot checksum or length mismatch')
    return target


def snapshot_stamp(info):
    return utc_stamp(info.get('updated_at') or info['captured_at'])


def inspect(database):
    with open_catalog(database, use_cache=False) as conn:
        info = metadata(conn)
        if conn.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise ValueError('SQLite integrity check failed')
        conn.execute('SELECT id, name, record FROM program LIMIT 1').fetchone()
        count = conn.execute('SELECT count(*) FROM program').fetchone()[0]
    if info['schema_version'] != '1.1.0' or count != info['program_count'] or count <= 0:
        raise ValueError('Catalog version or row count mismatch')
    snapshot_stamp(info)
    return info


def unpack(packed, database):
    with gzip.open(packed, 'rb') as source, database.open('wb') as output:
        remaining = DATABASE_LIMIT
        while chunk := source.read(65536):
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError('Unpacked database exceeds the catalog size limit')
            output.write(chunk)
    return inspect(database)


def cache_file():
    env = os.environ.get('SCOPEFOLD_CACHE_DIR')
    if env:
        return Path(env) / 'catalog.sqlite3.gz'
    xdg = os.environ.get('XDG_CACHE_HOME')
    if xdg:
        return Path(xdg) / 'scopefold' / 'catalog.sqlite3.gz'
    return Path.home() / '.cache' / 'scopefold' / 'catalog.sqlite3.gz'


class SnapshotManager:
    """Keep serving the current SQLite file while a worker checks for updates."""

    def __init__(self, bundled, work, cache=None, online=True):
        self.lock = Lock()
        self.work = work
        self.online = online
        self.cache = cache if cache is not None else cache_file()
        self.path = work / 'bundled.sqlite3'
        self.info = unpack(bundled, self.path)
        self.origin = 'bundled'
        self.next_check = 0
        self.check_state = 'pending' if online else 'disabled'
        self.checked_at = None
        self.updating = False
        self.load_cache()

    def load_cache(self):
        candidate = self.work / 'cached.sqlite3'
        try:
            info = unpack(self.cache, candidate)
            if snapshot_stamp(info) >= snapshot_stamp(self.info):
                previous = self.path
                self.path, self.info, self.origin = candidate, info, 'cache'
                if previous != candidate:
                    previous.unlink(missing_ok=True)
            else:
                candidate.unlink(missing_ok=True)
        except (OSError, EOFError, ValueError, sqlite3.Error, KeyError, TypeError):
            candidate.unlink(missing_ok=True)

    def check_if_due(self):
        with self.lock:
            if not self.online or self.updating or monotonic() < self.next_check:
                return
            self.updating = True
            Thread(target=self.refresh, daemon=True).start()

    def refresh(self):
        state = 'current'
        try:
            manifest = read_manifest()
            with self.lock:
                newer = utc_stamp(manifest['snapshot_at']) > snapshot_stamp(self.info)
            if newer:
                self.activate(manifest)
                state = 'updated'
        except (OSError, EOFError, ValueError, sqlite3.Error, KeyError, TypeError):
            state = 'failed'
        finally:
            with self.lock:
                self.check_state = state
                self.checked_at = datetime.now(timezone.utc).isoformat()
                self.next_check = monotonic() + CHECK_INTERVAL
                self.updating = False

    def activate(self, manifest):
        data = download_snapshot(manifest)
        candidate = self.work / 'incoming.sqlite3'
        packed = self.work / 'incoming.gz'
        try:
            packed.write_bytes(data)
            del data
            info = unpack(packed, candidate)
            if (snapshot_stamp(info) != utc_stamp(manifest['snapshot_at'])
                    or info['program_count'] != manifest['program_count']):
                raise ValueError('Snapshot metadata does not match its manifest')
            with self.lock:
                active = self.work / 'active.sqlite3'
                previous = self.path
                candidate.replace(active)
                self.path, self.info, self.origin = active, info, 'download'
                if previous != active:
                    previous.unlink(missing_ok=True)
            self.save_cache(packed)
        finally:
            packed.unlink(missing_ok=True)
            candidate.unlink(missing_ok=True)

    def save_cache(self, packed):
        temporary = None
        try:
            self.cache.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=self.cache.parent, delete=False) as output, packed.open('rb') as source:
                temporary = Path(output.name)
                shutil.copyfileobj(source, output, length=65536)
            temporary.replace(self.cache)
        except OSError:
            # The verified snapshot is already active for this server.
            pass
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    @contextmanager
    def connection(self):
        self.check_if_due()
        with self.lock, open_catalog(self.path, use_cache=False) as conn:
            yield conn

    def status(self, info):
        # Called while connection() holds the lock so the update status and data match.
        age = (datetime.now(timezone.utc) - snapshot_stamp(info)).total_seconds() / 3600
        now = datetime.now(timezone.utc)
        overdue = [key for key, source in info.get('refresh_sources', {}).items()
                   if not source.get('last_success_at') or
                   (now - utc_stamp(source['last_success_at'])).total_seconds() >= MAX_AGE_HOURS * 3600]
        return {'origin': self.origin, 'age_hours': round(max(0, age), 1),
                'overdue_sources': overdue,
                'older_than_refresh_window': age >= MAX_AGE_HOURS,
                'check': 'checking' if self.updating else self.check_state,
                'last_checked_at': self.checked_at}

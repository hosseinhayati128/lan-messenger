"""LAN messenger: browser clients, private inboxes, and local SQLite history."""
import argparse
import hashlib
import hmac
import ipaddress
import json
import os
import pathlib
import re
import secrets
import socket
import sqlite3
import ssl
import subprocess
import threading
import time
import unicodedata
from contextlib import contextmanager
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import URLError
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from lan_platform import (
    AVAHI_ESTABLISHED, NetworkNames, device_name, detect_host, detect_network, network_neighbors, publish_mdns,
)


LEGACY_DEVICE_NAMES = {"Windows PC", "Ubuntu / Linux", "Ubuntu PC", "Android", "iPhone", "Mac", "Computer"}
ACCOUNT_SESSION_AGE = 30 * 24 * 60 * 60


def password_digest(password, salt):
    return hashlib.scrypt(password, salt=salt, n=2**15, r=8, p=3, maxmem=64 * 1024**2, dklen=32)


def account_token_hash(token):
    return "account:" + hashlib.sha256(token.encode()).hexdigest()


def web_authority(host, port, scheme):
    return host if port == (443 if scheme == "https" else 80) else f"{host}:{port}"


class Store:
    def __init__(self, path, name_lookup=None, secure=False, accounts=False):
        self.path = str(path)
        self.name_lookup = name_lookup or (lambda ip: None)
        self.token_prefix = "https:" if secure else ""
        self.accounts = accounts
        self.lock = threading.RLock()
        self.moving_to = None
        path.parent.mkdir(parents=True, exist_ok=True)
        self.uploads = path.parent / "uploads"
        self.uploads.mkdir(exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS devices(
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT UNIQUE,
                    ip TEXT NOT NULL, created REAL NOT NULL, seen REAL NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS messages(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sender TEXT NOT NULL REFERENCES devices(id),
                    recipient TEXT NOT NULL REFERENCES devices(id),
                    body TEXT NOT NULL, sent REAL NOT NULL, read_at REAL);
                CREATE INDEX IF NOT EXISTS messages_pair ON messages(sender,recipient,id);
                CREATE INDEX IF NOT EXISTS inbox ON messages(recipient,read_at,id);
                CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT);
                CREATE TABLE IF NOT EXISTS device_sessions(
                    token_hash TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES devices(id),
                    seen REAL NOT NULL, ip TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS accounts(
                    device_id TEXT PRIMARY KEY REFERENCES devices(id),
                    username TEXT NOT NULL UNIQUE,
                    salt BLOB NOT NULL, password_hash BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS device_aliases(
                    alias_id TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES devices(id));
                CREATE TABLE IF NOT EXISTS hidden_messages(
                    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
                    device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
                    PRIMARY KEY(message_id,device_id));
                CREATE TABLE IF NOT EXISTS history_revisions(
                    device_id TEXT PRIMARY KEY REFERENCES devices(id) ON DELETE CASCADE,
                    revision INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS attachment_deletions(storage_key TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS attachments(
                    message_id INTEGER PRIMARY KEY REFERENCES messages(id),
                    name TEXT NOT NULL, size INTEGER NOT NULL, storage_key TEXT NOT NULL UNIQUE);
            """)
        self.prepare_devices()
        self.cleanup_deleted_attachments()

    def name_is_automatic(self, db, row):
        saved = db.execute("SELECT value FROM metadata WHERE key=?", ("name-mode:" + row["id"],)).fetchone()
        return saved["value"] == "auto" if saved else row["name"] in LEGACY_DEVICE_NAMES

    def set_name_mode(self, db, identifier, automatic):
        db.execute("INSERT INTO metadata VALUES(?,?) ON CONFLICT(key) DO UPDATE "
                   "SET value=excluded.value WHERE metadata.value<>excluded.value",
                   ("name-mode:" + identifier, "auto" if automatic else "manual"))

    def update_default_name(self, db, row, ip=None, agent=None):
        automatic = self.name_is_automatic(db, row)
        self.set_name_mode(db, row["id"], automatic)
        if not automatic:
            return
        ip = ip or row["ip"]
        found = self.name_lookup(ip)
        if found:
            name = found
        elif row["name"] in LEGACY_DEVICE_NAMES or row["ip"] != ip or (agent and " · " in row["name"]):
            # Old databases have no user agent; infer only from their old generic label.
            name = device_name(ip, agent or row["name"].replace("Ubuntu PC", "Linux"))
        else:
            return
        if name != row["name"]:
            db.execute("UPDATE devices SET name=? WHERE id=?", (name, row["id"]))

    def prepare_devices(self):
        with self.lock, self.connect() as db:
            db.execute("INSERT OR IGNORE INTO device_sessions "
                       "SELECT token_hash,id,seen,ip,created FROM devices WHERE token_hash IS NOT NULL")
            # Imported records may have a browser session but no recorded primary token.
            db.execute("UPDATE devices SET token_hash=(SELECT token_hash FROM device_sessions "
                       "WHERE device_id=devices.id ORDER BY created,token_hash LIMIT 1) WHERE token_hash IS NULL "
                       "AND NOT EXISTS(SELECT 1 FROM accounts WHERE device_id=devices.id)")
            for row in db.execute("SELECT * FROM devices").fetchall():
                self.update_default_name(db, row)

    def resolve(self, db, identifier):
        row = db.execute("SELECT device_id FROM device_aliases WHERE alias_id=?", (identifier,)).fetchone()
        return row["device_id"] if row else identifier

    def available_peer(self, db, identifier, history=False):
        if self.accounts:
            return db.execute("SELECT 1 FROM devices WHERE id=? AND "
                              "(? OR EXISTS(SELECT 1 FROM accounts WHERE device_id=id))",
                              (identifier, history)).fetchone()
        return db.execute("SELECT 1 FROM devices WHERE id=? AND (?='' OR token_hash LIKE ?)",
                          (identifier, self.token_prefix, self.token_prefix + "%")).fetchone()

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def identity(self, token, ip, agent, mark_seen=True):
        digest = self.token_prefix + hashlib.sha256(token.encode()).hexdigest() if token else None
        with self.lock, self.connect() as db:
            row = db.execute("SELECT d.* FROM devices d JOIN device_sessions s ON s.device_id=d.id "
                             "WHERE s.token_hash=?", (digest,)).fetchone() if digest else None
            if not row:
                token = secrets.token_urlsafe(32)
                digest = self.token_prefix + hashlib.sha256(token.encode()).hexdigest()
            if not row or row["token_hash"] != digest:
                # Separate browsers previously attached to an inbox by IP.
                name = self.name_lookup(ip) or device_name(ip, agent)
                identifier = secrets.token_hex(16)
                now = time.time()
                db.execute("INSERT INTO devices VALUES(?,?,?,?,?,?)", (identifier, name, digest, ip, now, 0))
                self.set_name_mode(db, identifier, True)
                db.execute("INSERT INTO device_sessions VALUES(?,?,?,?,?) ON CONFLICT(token_hash) "
                           "DO UPDATE SET device_id=excluded.device_id,seen=0,ip=excluded.ip",
                           (digest, identifier, 0, ip, now))
                row = db.execute("SELECT * FROM devices WHERE id=?", (identifier,)).fetchone()
            self.update_default_name(db, row, ip, agent)
            if mark_seen:
                db.execute("UPDATE devices SET ip=?,seen=? WHERE id=?", (ip, time.time(), row["id"]))
                db.execute("UPDATE device_sessions SET ip=?,seen=? WHERE token_hash=?",
                           (ip, time.time(), digest))
            return row["id"], token

    def existing_inbox(self, db, token):
        if not token:
            return None
        digest = "https:" + hashlib.sha256(token.encode()).hexdigest()
        return db.execute("SELECT d.id,d.name FROM devices d JOIN device_sessions s ON s.device_id=d.id "
                          "WHERE s.token_hash=? AND d.token_hash=?", (digest, digest)).fetchone()

    def open_account(self, username, password, ip, *, signup=False, claim_token=None):
        if not isinstance(username, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{3,32}", username):
            raise ValueError("Use 3 to 32 ASCII letters, numbers, dots, underscores or hyphens.")
        if not isinstance(password, str) or not (15 if signup else 1) <= len(password) <= 128:
            raise ValueError("Use a password of 15 to 128 characters." if signup else "Enter your password.")
        username = username.lower()
        password = unicodedata.normalize("NFC", password).encode()
        with self.connect() as db:
            account = db.execute("SELECT * FROM accounts WHERE username=?", (username,)).fetchone()
        salt = account["salt"] if account and not signup else secrets.token_bytes(16)
        digest = password_digest(password, salt)
        if not signup:
            expected = account["password_hash"] if account else bytes(len(digest))
            if not hmac.compare_digest(digest, expected) or not account:
                raise PermissionError("Incorrect username or password.")
        with self.lock, self.connect() as db:
            now = time.time()
            if signup:
                self.ensure_writable()
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM accounts WHERE username=?", (username,)).fetchone():
                    raise ValueError("That username is already taken.")
                if claim_token is not None:
                    old = self.existing_inbox(db, claim_token)
                    if not old:
                        raise ValueError("This browser no longer owns that inbox. Refresh and try again.")
                    identifier = old["id"]
                    db.execute("DELETE FROM device_sessions WHERE device_id=?", (identifier,))
                    db.execute("UPDATE devices SET token_hash=NULL WHERE id=?", (identifier,))
                else:
                    identifier = secrets.token_hex(16)
                    db.execute("INSERT INTO devices VALUES(?,?,NULL,?,?,?)",
                               (identifier, username, ip, now, now))
                self.set_name_mode(db, identifier, False)
                db.execute("INSERT INTO accounts VALUES(?,?,?,?)", (identifier, username, salt, digest))
            else:
                identifier = account["device_id"]
            token = secrets.token_urlsafe(32)
            db.execute("DELETE FROM device_sessions WHERE token_hash LIKE 'account:%' AND created<=?",
                       (now - ACCOUNT_SESSION_AGE,))
            db.execute("INSERT INTO device_sessions VALUES(?,?,?,?,?)",
                       (account_token_hash(token), identifier, now, ip, now))
            return token

    def account_identity(self, token, ip, mark_seen):
        if not token:
            return None
        with self.lock, self.connect() as db:
            now = time.time()
            session = db.execute("SELECT device_id FROM device_sessions WHERE token_hash=? AND created>?",
                                 (account_token_hash(token), now - ACCOUNT_SESSION_AGE)).fetchone()
            if not session:
                return None
            identifier = session["device_id"]
            if mark_seen:
                db.execute("UPDATE devices SET ip=?,seen=? WHERE id=?", (ip, now, identifier))
            return identifier

    def close_account_session(self, token):
        with self.lock, self.connect() as db:
            db.execute("DELETE FROM device_sessions WHERE token_hash=?", (account_token_hash(token),))

    def migrate(self, legacy, host, peer):
        with self.lock, self.connect() as db:
            if db.execute("SELECT 1 FROM metadata WHERE key='legacy-imported'").fetchone():
                return
            now = time.time()
            ids = {}
            for side, name, ip in (("windows", "Windows PC", host), ("ubuntu", "Ubuntu PC", peer)):
                identifier = secrets.token_hex(16)
                ids[side] = identifier
                db.execute("INSERT INTO devices VALUES(?,?,?,?,?,?)", (identifier, name, None, ip, now, 0))
            for side in ("windows", "ubuntu"):
                entry = legacy.get(side, {})
                if entry.get("text"):
                    other = "ubuntu" if side == "windows" else "windows"
                    db.execute("INSERT INTO messages(sender,recipient,body,sent) VALUES(?,?,?,?)",
                               (ids[side], ids[other], entry["text"], now))
            db.execute("INSERT INTO metadata VALUES('legacy-imported','1')")

    def state(self, me):
        with self.lock, self.connect() as db:
            if self.accounts:
                own = db.execute("SELECT id,name,ip,username FROM devices JOIN accounts ON device_id=id WHERE id=?",
                                 (me,)).fetchone()
                peers = db.execute("SELECT id,name,ip,seen,username FROM devices LEFT JOIN accounts ON device_id=id "
                                   "WHERE id<>? AND (username IS NOT NULL OR EXISTS("
                                   "SELECT 1 FROM messages WHERE sender=? AND recipient=devices.id "
                                   "UNION ALL SELECT 1 FROM messages WHERE recipient=? AND sender=devices.id))",
                                   (me, me, me))
            else:
                for row in db.execute("SELECT * FROM devices").fetchall():
                    self.update_default_name(db, row)
                own = db.execute("SELECT id,name,ip FROM devices WHERE id=?", (me,)).fetchone()
                peers = db.execute("SELECT id,name,ip,seen FROM devices WHERE id<>? "
                                   "AND (?='' OR token_hash LIKE ?)", (me, self.token_prefix, self.token_prefix + "%"))
            contacts = []
            for row in peers:
                last = db.execute(
                    "SELECT body,sent,sender,a.name AS file_name FROM messages m "
                    "LEFT JOIN attachments a ON a.message_id=m.id WHERE "
                    "((sender=? AND recipient=?) OR (sender=? AND recipient=?)) "
                    "AND NOT EXISTS(SELECT 1 FROM hidden_messages h WHERE h.message_id=m.id AND h.device_id=?) "
                    "ORDER BY m.id DESC LIMIT 1", (me, row["id"], row["id"], me, me)).fetchone()
                archived = self.accounts and row["username"] is None
                if archived and not last:
                    continue
                unread = db.execute("SELECT COUNT(*) FROM messages m WHERE sender=? AND recipient=? AND read_at IS NULL "
                                    "AND NOT EXISTS(SELECT 1 FROM hidden_messages h WHERE h.message_id=m.id AND h.device_id=?)",
                                    (row["id"], me, me)).fetchone()[0]
                contacts.append(dict(id=row["id"], name=row["name"], ip=row["ip"],
                    online=not archived and time.time()-row["seen"] < 15, unread=unread,
                    preview=(("📎 " + last["file_name"] if last["file_name"] is not None else last["body"][:100]) if last else ""),
                    last_sent=(last["sent"] if last else 0)))
                if self.accounts:
                    contacts[-1].update(username=row["username"], archived=archived)
            saved = db.execute("SELECT body,sent,a.name AS file_name FROM messages m "
                               "LEFT JOIN attachments a ON a.message_id=m.id WHERE sender=? AND recipient=? "
                               "AND NOT EXISTS(SELECT 1 FROM hidden_messages h WHERE h.message_id=m.id AND h.device_id=?) "
                               "ORDER BY m.id DESC LIMIT 1", (me, me, me)).fetchone()
            if saved:
                contacts.append(dict(id=me, name="Saved messages", ip=own["ip"], online=True,
                    unread=0, preview=("📎 " + saved["file_name"] if saved["file_name"] is not None else saved["body"][:100]),
                    last_sent=saved["sent"], is_self=True))
            contacts.sort(key=lambda item: (-item["last_sent"], item["name"].casefold(), item["id"]))
            aliases = {row["alias_id"]: row["device_id"] for row in db.execute("SELECT * FROM device_aliases")}
            return dict(me=dict(own), devices=contacts, unread=sum(item["unread"] for item in contacts),
                        aliases=aliases, history_revision=self.history_revision(db, me))

    def history(self, me, peer, before=0):
        with self.connect() as db:
            peer = self.resolve(db, peer)
            if not self.available_peer(db, peer, history=True):
                raise ValueError("That computer is no longer available.")
            rows = db.execute(
                "SELECT m.id,sender,recipient,body,sent,read_at,a.name AS file_name,a.size AS file_size "
                "FROM messages m LEFT JOIN attachments a ON a.message_id=m.id WHERE "
                "((sender=? AND recipient=?) OR (sender=? AND recipient=?)) AND (?=0 OR id<?) "
                "AND NOT EXISTS(SELECT 1 FROM hidden_messages h WHERE h.message_id=m.id AND h.device_id=?) "
                "ORDER BY m.id DESC LIMIT 101", (me, peer, peer, me, before, before, me)).fetchall()
            more = len(rows) > 100
            messages = []
            for row in reversed(rows[:100]):
                message = dict(row)
                name, size = message.pop("file_name"), message.pop("file_size")
                if name is not None:
                    message["attachment"] = dict(name=name, size=size)
                messages.append(message)
            return dict(messages=messages, more=more)

    def attach(self, me, peer, name, size, reader):
        self.ensure_writable()
        if not isinstance(peer, str):
            raise ValueError("Choose a computer first.")
        if not isinstance(size, int) or size < 0:
            raise ValueError("The file size is missing or invalid.")
        if not isinstance(name, str):
            raise ValueError("Choose a named file.")
        name = name.replace("\\", "/").rsplit("/", 1)[-1]
        name = "".join(char for char in name if ord(char) >= 32 and ord(char) != 127)[:240]
        if not name.strip() or name in (".", ".."):
            raise ValueError("Choose a named file.")
        with self.connect() as db:
            peer = self.resolve(db, peer)
            if not self.available_peer(db, peer):
                raise ValueError("That computer is no longer available.")
        key = secrets.token_hex(24) + ".bin"
        temporary, destination = self.uploads / (key + ".part"), self.uploads / key
        committed = False
        try:
            with temporary.open("xb") as output:
                remaining = size
                while remaining:
                    chunk = reader.read(min(65536, remaining))
                    if not chunk:
                        raise ValueError("Upload was interrupted. Select Send to retry.")
                    output.write(chunk)
                    remaining -= len(chunk)
            temporary.replace(destination)
            with self.lock, self.connect() as db:
                self.ensure_writable()
                me, peer = self.resolve(db, me), self.resolve(db, peer)
                result = db.execute("INSERT INTO messages(sender,recipient,body,sent) VALUES(?,?,?,?)",
                                    (me, peer, "", time.time()))
                identifier = result.lastrowid
                db.execute("INSERT INTO attachments VALUES(?,?,?,?)", (identifier, name, size, key))
            committed = True
            return identifier
        finally:
            temporary.unlink(missing_ok=True)
            if not committed:
                destination.unlink(missing_ok=True)

    def attachment(self, me, identifier):
        with self.connect() as db:
            me = self.resolve(db, me)
            row = db.execute("SELECT a.* FROM attachments a JOIN messages m ON m.id=a.message_id "
                             "WHERE m.id=? AND (m.sender=? OR m.recipient=?) "
                             "AND NOT EXISTS(SELECT 1 FROM hidden_messages h WHERE h.message_id=m.id AND h.device_id=?)",
                             (identifier, me, me, me)).fetchone()
            if not row:
                return None
            return dict(name=row["name"], size=row["size"], path=self.uploads / row["storage_key"])

    def history_revision(self, db, me):
        row = db.execute("SELECT revision FROM history_revisions WHERE device_id=?", (me,)).fetchone()
        return row["revision"] if row else 0

    def cleanup_deleted_attachments(self):
        with self.lock, self.connect() as db:
            for row in db.execute("SELECT storage_key FROM attachment_deletions").fetchall():
                try:
                    (self.uploads / row["storage_key"]).unlink(missing_ok=True)
                except OSError:
                    continue
                db.execute("DELETE FROM attachment_deletions WHERE storage_key=?", (row["storage_key"],))

    def delete_message(self, me, identifier, scope):
        if type(identifier) is not int or identifier <= 0 or scope not in ("me", "both"):
            raise ValueError("Choose a message and how to delete it.")
        key = None
        with self.lock, self.connect() as db:
            self.ensure_writable()
            me = self.resolve(db, me)
            row = db.execute("SELECT sender,recipient FROM messages WHERE id=?", (identifier,)).fetchone()
            if not row or me not in (row["sender"], row["recipient"]):
                raise ValueError("This message is no longer available.")
            if scope == "me":
                changed = db.execute("INSERT OR IGNORE INTO hidden_messages VALUES(?,?)", (identifier, me)).rowcount
                affected = {me} if changed else set()
            else:
                file = db.execute("SELECT storage_key FROM attachments WHERE message_id=?", (identifier,)).fetchone()
                if file:
                    key = file["storage_key"]
                    db.execute("INSERT OR IGNORE INTO attachment_deletions VALUES(?)", (key,))
                db.execute("DELETE FROM attachments WHERE message_id=?", (identifier,))
                db.execute("DELETE FROM messages WHERE id=?", (identifier,))
                affected = {row["sender"], row["recipient"]}
            for owner in affected:
                db.execute("INSERT INTO history_revisions VALUES(?,1) ON CONFLICT(device_id) "
                           "DO UPDATE SET revision=revision+1", (owner,))
        # Metadata is committed first. File failures remain queued for a later delete/restart.
        if key:
            self.cleanup_deleted_attachments()
            with self.connect() as db:
                return bool(db.execute("SELECT 1 FROM attachment_deletions WHERE storage_key=?", (key,)).fetchone())
        return False

    def send(self, me, peer, text):
        if not isinstance(peer, str):
            raise ValueError("Choose another computer.")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Type or paste a message first.")
        if len(text.encode("utf-8")) > 200000:
            raise ValueError("This message is too long. Send less than 200 KB at a time.")
        with self.lock, self.connect() as db:
            self.ensure_writable()
            peer = self.resolve(db, peer)
            if not self.available_peer(db, peer):
                raise ValueError("Choose another computer.")
            result = db.execute("INSERT INTO messages(sender,recipient,body,sent) VALUES(?,?,?,?)",
                                (me, peer, text, time.time()))
            return result.lastrowid

    def read(self, me, peer, through):
        with self.lock, self.connect() as db:
            peer = self.resolve(db, peer)
            db.execute("UPDATE messages SET read_at=? WHERE sender=? AND recipient=? AND id<=? AND read_at IS NULL",
                       (time.time(), peer, me, through))

    def rename(self, me, name):
        if not isinstance(name, str):
            raise ValueError("Enter a name for this computer.")
        name = " ".join(name.split())[:48]
        if not name:
            raise ValueError("Enter a name for this computer.")
        with self.lock, self.connect() as db:
            self.ensure_writable()
            db.execute("UPDATE devices SET name=? WHERE id=?", (name, me))
            self.set_name_mode(db, me, False)

    def reset_name(self, me, agent):
        with self.lock, self.connect() as db:
            self.ensure_writable()
            row = db.execute("SELECT ip,username FROM devices LEFT JOIN accounts ON device_id=id WHERE id=?",
                             (me,)).fetchone()
            if not row:
                raise ValueError("Refresh the messenger page and retry.")
            name = row["username"] or self.name_lookup(row["ip"]) or device_name(row["ip"], agent)
            db.execute("UPDATE devices SET name=? WHERE id=?", (name, me))
            self.set_name_mode(db, me, not self.accounts)
            return name

    def ensure_writable(self):
        if self.moving_to:
            raise ValueError("This server is moving to Ubuntu. Continue at " + self.moving_to)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host")
    parser.add_argument("--hostname", default=os.environ.get("LAN_MESSENGER_HOSTNAME"),
                        help="Stable LAN DNS name for browser access and invite links")
    parser.add_argument("--tls-cert", default=os.environ.get("LAN_MESSENGER_TLS_CERT"))
    parser.add_argument("--tls-key", default=os.environ.get("LAN_MESSENGER_TLS_KEY"))
    parser.add_argument("--publish-mdns", action="store_true",
                        default=os.environ.get("LAN_MESSENGER_PUBLISH_MDNS") == "1",
                        help="Publish the configured .local hostname on the selected Ubuntu LAN interface")
    parser.add_argument("--network")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--local-port", type=int, default=8766)
    parser.add_argument("--https-port", type=int, default=os.environ.get("LAN_MESSENGER_HTTPS_PORT"),
                        help="Serve HTTPS on this additional port and use it in invite links")
    parser.add_argument("--redirect-port", type=int, default=os.environ.get("LAN_MESSENGER_REDIRECT_PORT"),
                        help="Redirect HTTP requests on this port to the HTTPS messenger")
    parser.add_argument("--data-dir", type=pathlib.Path, default=pathlib.Path(__file__).parent / "messenger-data")
    parser.add_argument("--replace-transfer", action="store_true")
    parser.add_argument("--legacy-peer", default="192.168.128.52")
    parser.add_argument("--lifetime", type=int, default=0)
    parser.add_argument("--migration-target", help="Prepare a private transfer to this Ubuntu LAN address")
    args = parser.parse_args()
    if args.hostname:
        args.hostname = args.hostname.lower()
        labels = args.hostname.split(".")
        if (len(args.hostname) > 253 or labels[-1].isdigit()
                or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)):
            parser.error("--hostname must be a DNS hostname without a port or scheme.")
    automatic_address = not args.host
    if automatic_address:
        args.host = detect_host(args.network)
    tls = None
    if args.tls_cert or args.tls_key:
        if not (args.hostname and args.tls_cert and args.tls_key):
            parser.error("HTTPS requires --hostname, --tls-cert and --tls-key.")
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        try:
            tls.load_cert_chain(args.tls_cert, args.tls_key)
        except OSError as error:
            parser.error(f"Could not load the HTTPS certificate and key: {error}")
    if args.publish_mdns and not (tls and args.hostname.endswith(".local")):
        parser.error("--publish-mdns requires HTTPS and a .local hostname.")
    extra_ports = [port for port in (args.https_port, args.redirect_port) if port is not None]
    if extra_ports and not tls:
        parser.error("The extra HTTPS and redirect ports require HTTPS.")
    all_ports = [args.port, args.local_port, *extra_ports]
    if any(not 1 <= port <= 65535 for port in all_ports) or len(set(all_ports)) != len(all_ports):
        parser.error("Use distinct ports between 1 and 65535.")
    network = ipaddress.ip_network(args.network, strict=False) if args.network else detect_network(args.host)
    site = pathlib.Path(__file__).with_name("messenger.html").read_bytes()
    names = NetworkNames(args.host)
    store = Store(args.data_dir / "history.sqlite3", name_lookup=names.get, secure=bool(tls), accounts=bool(tls))
    if not tls:
        with store.connect() as db:
            if db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone():
                parser.error("This database has user accounts. Start LAN Messenger with HTTPS.")
    stop = threading.Event()
    secret = secrets.token_bytes(32)
    scheme = "https" if tls else "http"
    public_name = args.hostname or args.host
    web_ports = [args.port] + ([args.https_port] if args.https_port else [])
    lan_hosts = {port: {web_authority(public_name, port, scheme)} for port in web_ports}
    if not tls:
        lan_hosts[args.port].add(web_authority(args.host, args.port, scheme))
    if args.redirect_port:
        lan_hosts[args.redirect_port] = {web_authority(public_name, args.redirect_port, "http")}
    origin = f"{scheme}://{web_authority(public_name, args.https_port or args.port, scheme)}"
    cookie_name = "__Host-lan_account" if tls else "lan_identity"
    cookie_attributes = "; Path=/; HttpOnly; SameSite=Strict" + ("; Secure" if tls else "")
    cookie_age = ACCOUNT_SESSION_AGE if tls else 31536000
    auth_lock = threading.Lock()
    auth_window = {"minute": None, "attempts": {}}
    password_workers = threading.BoundedSemaphore(2)
    local_host = f"127.0.0.1:{args.local_port}"
    local_origin = "http://" + local_host
    admin_token = secrets.token_urlsafe(32)
    neighbors = {"time": 0, "items": []}
    neighbor_lock = threading.Lock()
    migration = None
    if args.migration_target:
        from ubuntu_migration import Migration
        target = ipaddress.ip_address(args.migration_target)
        if target not in network or target == ipaddress.ip_address(args.host):
            parser.error("The Ubuntu migration target must be another computer on this LAN.")
        migration = Migration(store, pathlib.Path(__file__).parent, str(target), str(network), origin)

    if args.replace_transfer:
        opener = build_opener(ProxyHandler({}))
        try:
            with opener.open(local_origin + "/state", timeout=4) as response:
                old = json.load(response)
            store.migrate(old, args.host, args.legacy_peer)
            with opener.open(local_origin + "/", timeout=4) as response:
                old_page = response.read().decode("utf-8")
            token = re.search("name='token' value='([^']+)'", old_page).group(1)
            opener.open(Request(local_origin + "/stop",
                                data=urlencode({"token": token}).encode()), timeout=4).read()
        except URLError as error:
            if not isinstance(error.reason, ConnectionRefusedError):
                raise

    def discover():
        with neighbor_lock:
            if time.time() - neighbors["time"] < 30:
                return neighbors["items"]
            try:
                neighbors.update(time=time.time(), items=network_neighbors(args.host, network))
            except (OSError, ValueError, subprocess.SubprocessError):
                neighbors.update(time=time.time(), items=[])
            return neighbors["items"]

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *unused):
            pass

        def handle(self):
            try:
                super().handle()
            except ssl.SSLError:
                pass

        def allowed(self):
            try:
                address = ipaddress.ip_address(self.client_address[0])
            except ValueError:
                return False
            local = self.server.server_address[1] == args.local_port
            host = self.headers.get("Host", "").lower()
            if local:
                return address.is_loopback and host == local_host
            return address in network and host in lan_hosts[self.server.server_address[1]]

        def respond(self, code, value, content_type="application/json; charset=utf-8", cookie=None, location=None):
            if isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False).encode("utf-8")
            elif isinstance(value, str):
                value = value.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(value)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; "
                             "form-action 'self'; frame-ancestors 'none'")
            self.session_cookie(cookie)
            if location:
                self.send_header("Location", location)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(value)

        def session_cookie(self, token):
            if token is not None:
                age = cookie_age if token else 0
                self.send_header("Set-Cookie", f"{cookie_name}={token}{cookie_attributes}; Max-Age={age}")

        def cookie_value(self, name):
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
            except Exception:
                pass
            token = cookie.get(name)
            token = token.value if token else ""
            return token if len(token) <= 128 else ""

        def identity(self, mark_seen=True):
            token = self.cookie_value(cookie_name)
            ip = self.client_address[0]
            if ip == "127.0.0.1":
                ip = args.host
            if tls:
                return store.account_identity(token, ip, mark_seen), token, None
            me, current = store.identity(token, ip, self.headers.get("User-Agent", ""), mark_seen)
            return me, current, current if current != token else None

        def csrf(self, me):
            return hmac.new(secret, me.encode(), hashlib.sha256).hexdigest()

        def json_body(self, limit):
            length = int(self.headers.get("Content-Length", "0"))
            if (not 0 < length <= limit or self.headers.get("Transfer-Encoding")
                    or self.headers.get("Content-Type", "").split(";")[0] != "application/json"):
                raise ValueError("Invalid request.")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("Invalid request.")
            return data

        def authenticate(self, signup):
            if self.identity(mark_seen=False)[0]:
                self.respond(409, {"error": "Sign out before switching accounts."})
                return
            try:
                data = self.json_body(4096)
                username = data.get("username")
                ip = self.client_address[0]
                user_key = username[:32].lower() if isinstance(username, str) else ""
                with auth_lock:
                    minute = int(time.monotonic() // 60)
                    if auth_window["minute"] != minute:
                        auth_window.update(minute=minute, attempts={})
                    attempts = auth_window["attempts"]
                    limited = max(attempts.get(ip, 0), attempts.get(("user", user_key), 0)) >= 12
                    if not limited:
                        for key in (ip, ("user", user_key)):
                            attempts[key] = attempts.get(key, 0) + 1
                if limited or not password_workers.acquire(blocking=False):
                    self.respond(429, {"error": "Too many sign-in attempts. Try again in a minute."})
                    return
                try:
                    claim = self.cookie_value("__Host-lan_identity") if data.get("claim") is True else None
                    token = store.open_account(username, data.get("password"), ip, signup=signup, claim_token=claim)
                finally:
                    password_workers.release()
                self.respond(201 if signup else 200, {"ok": True}, cookie=token)
            except PermissionError as error:
                self.respond(401, {"error": str(error)})
            except ValueError as error:
                self.respond(400, {"error": str(error)})

        def download(self, me, identifier, cookie):
            item = store.attachment(me, identifier)
            if not item:
                self.respond(404, {"error": "This file is not in your conversations."}, cookie=cookie)
                return
            try:
                source = item["path"].open("rb")
            except FileNotFoundError:
                self.respond(404, {"error": "The saved file is missing from the host computer."}, cookie=cookie)
                return
            with source:
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(item["size"]))
                self.send_header("Content-Disposition", "attachment; filename=\"download\"; filename*=UTF-8''" + quote(item["name"], safe=""))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "same-origin")
                self.session_cookie(cookie)
                self.end_headers()
                try:
                    while chunk := source.read(65536):
                        self.wfile.write(chunk)
                except (ConnectionError, OSError):
                    pass

        def do_GET(self):
            if not self.allowed():
                self.respond(403, {"error": "This messenger is available on the local network only."})
                return
            local = self.server.server_address[1] == args.local_port
            if local and self.path == "/api/admin":
                self.respond(200, {"token": admin_token})
                return
            if local and self.path == "/api/admin/migration":
                self.respond(200, migration.info() if migration else {"enabled": False})
                return
            if migration and migration.handle(self):
                return
            path = urlsplit(self.path)
            if path.path == "/health":
                self.respond(200, {"status": "ok", "app": "lan-messenger"})
                return
            if local and tls:
                if path.path == "/":
                    self.respond(302, "", location=origin + "/")
                else:
                    self.respond(404, {"error": "Use the HTTPS messenger address."})
                return
            if path.path == "/":
                self.respond(200, site, "text/html; charset=utf-8")
                return
            if path.path not in ("/api/state", "/api/history", "/api/discovery", "/api/file"):
                self.respond(404, {"error": "Not found."})
                return
            me, token, cookie = self.identity(mark_seen=path.path == "/api/state")
            if me is None:
                result = {"error": "Sign in to LAN Messenger."}
                if path.path == "/api/state":
                    with store.connect() as db:
                        old = store.existing_inbox(db, self.cookie_value("__Host-lan_identity"))
                    result["existing_inbox"] = old["name"] if old else None
                self.respond(401, result)
                return
            try:
                if path.path == "/api/state":
                    data = store.state(me)
                    data.update(csrf=self.csrf(token if tls else me), url=origin + "/")
                    if tls:
                        data["me"]["ip"] = self.client_address[0]
                    if migration:
                        data["migration"] = migration.state(local, self.client_address[0])
                elif path.path == "/api/history":
                    query = parse_qs(path.query)
                    data = store.history(me, query.get("peer", [""])[0],
                                         int(query.get("before", ["0"])[0]))
                elif path.path == "/api/file":
                    identifier = int(parse_qs(path.query).get("id", ["0"])[0])
                    self.download(me, identifier, cookie)
                    return
                else:
                    data = {"addresses": discover(), "url": origin + "/"}
                self.respond(200, data, cookie=cookie)
            except ValueError as error:
                self.respond(400, {"error": str(error)}, cookie=cookie)

        def do_POST(self):
            local = self.server.server_address[1] == args.local_port
            expected_origin = (local_origin if local else
                               f"{scheme}://{self.headers.get('Host', '').lower()}")
            request_origin = self.headers.get("Origin")
            if not self.allowed() or (request_origin and request_origin != expected_origin):
                self.respond(403, {"error": "Open the main messenger page again and retry."})
                return
            if self.path == "/api/admin/stop":
                if local and hmac.compare_digest(self.headers.get("X-CSRF-Token", ""), admin_token):
                    self.respond(200, {"ok": True})
                    stop.set()
                else:
                    self.respond(403, {"error": "Local control only."})
                return
            if self.path == "/api/admin/migration/resume":
                if local and migration and hmac.compare_digest(self.headers.get("X-CSRF-Token", ""), admin_token):
                    migration.resume()
                    self.respond(200, {"ok": True})
                else:
                    self.respond(403, {"error": "Local control only."})
                return
            if local and tls:
                self.respond(404, {"error": "Use the HTTPS messenger address."})
                return
            if self.path in ("/api/signup", "/api/login"):
                if not tls:
                    self.respond(404, {"error": "Accounts require the HTTPS messenger address."})
                elif request_origin != expected_origin:
                    self.respond(403, {"error": "Open the messenger page again and retry."})
                else:
                    self.authenticate(signup=self.path == "/api/signup")
                return
            me, token, cookie = self.identity()
            if me is None:
                self.respond(401, {"error": "Sign in to LAN Messenger."})
                return
            if not hmac.compare_digest(self.headers.get("X-CSRF-Token", ""), self.csrf(token if tls else me)):
                self.respond(403, {"error": "Refresh the messenger page and retry."}, cookie=cookie)
                return
            if tls and self.path == "/api/logout":
                store.close_account_session(token)
                self.respond(200, {"ok": True}, cookie="")
                return
            path = urlsplit(self.path)
            if path.path == "/api/upload":
                try:
                    if self.headers.get("Transfer-Encoding") or self.headers.get("Content-Type") != "application/octet-stream":
                        raise ValueError("Invalid file upload.")
                    length = int(self.headers.get("Content-Length", "-1"))
                    query = parse_qs(path.query)
                    self.connection.settimeout(60)
                    identifier = store.attach(me, query.get("peer", [""])[0], query.get("name", [""])[0], length, self.rfile)
                    self.respond(200, {"ok": True, "id": identifier}, cookie=cookie)
                except ValueError as error:
                    try:
                        self.respond(400, {"error": str(error)}, cookie=cookie)
                    except OSError:
                        pass
                except (OSError, sqlite3.Error):
                    try:
                        self.respond(500, {"error": "Upload could not be saved. Check free disk space and retry."}, cookie=cookie)
                    except OSError:
                        pass
                return
            try:
                data = self.json_body(1048576)
                if self.path == "/api/send":
                    identifier = store.send(me, data.get("peer"), data.get("text"))
                    result = {"ok": True, "id": identifier}
                elif self.path == "/api/delete":
                    pending = store.delete_message(me, data.get("id"), data.get("scope"))
                    result = {"ok": True, "file_cleanup_pending": pending}
                elif self.path == "/api/read":
                    store.read(me, data.get("peer"), int(data.get("through", 0)))
                    result = {"ok": True}
                elif self.path == "/api/name":
                    store.rename(me, data.get("name"))
                    result = {"ok": True}
                elif self.path == "/api/name/reset":
                    result = {"ok": True, "name": store.reset_name(me, self.headers.get("User-Agent", ""))}
                else:
                    self.respond(404, {"error": "Not found."}, cookie=cookie)
                    return
                self.respond(200, result, cookie=cookie)
            except (ValueError, TypeError, UnicodeDecodeError) as error:
                self.respond(400, {"error": str(error)}, cookie=cookie)

    class RedirectHandler(Handler):
        def do_GET(self):
            if not self.allowed():
                self.respond(403, {"error": "This messenger is available on the local network only."})
            else:
                self.respond(308, "", location=origin + "/")

        do_HEAD = do_GET

        def do_POST(self):
            self.respond(403, {"error": "Open the HTTPS messenger address first."})

    servers = []
    for attempt in range(24):
        try:
            for port in web_ports:
                server = ThreadingHTTPServer((args.host, port), Handler)
                servers.append(server)
                if tls:
                    server.socket = tls.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
            servers.append(ThreadingHTTPServer(("127.0.0.1", args.local_port), Handler))
            if args.redirect_port:
                servers.append(ThreadingHTTPServer((args.host, args.redirect_port), RedirectHandler))
            break
        except OSError:
            for server in servers:
                server.server_close()
            servers.clear()
            if not args.replace_transfer or attempt == 23:
                raise
            time.sleep(0.25)
    active_servers = []
    try:
        registration = publish_mdns(args.hostname, args.host) if args.publish_mdns else None
        for server in servers:
            server.daemon_threads = True
            threading.Thread(target=server.serve_forever, daemon=True).start()
            active_servers.append(server)
        print(json.dumps({"url": origin + "/", "local_url": local_origin + "/",
                          "network": str(network), "history": store.path, "lifetime": args.lifetime}), flush=True)
        deadline = time.monotonic() + args.lifetime if args.lifetime > 0 else None
        while registration:
            remaining = deadline - time.monotonic() if deadline is not None else 10
            if remaining <= 0 or stop.wait(min(remaining, 10)):
                break
            if automatic_address and detect_host(args.network) != args.host:
                raise SystemExit("LAN address changed. Restarting will publish the new address.")
            if registration.GetState(timeout=3) != AVAHI_ESTABLISHED:
                raise SystemExit("The messenger hostname is no longer registered with Avahi.")
        if not registration:
            stop.wait(args.lifetime if args.lifetime > 0 else None)
    except KeyboardInterrupt:
        pass
    finally:
        for server in active_servers:
            server.shutdown()
        for server in servers:
            server.server_close()


if __name__ == "__main__":
    main()

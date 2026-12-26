"""Verify conversation isolation across changed client addresses through HTTP."""
import http.client
import json
import pathlib
import queue
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from io import BytesIO

from lan_messenger import ACCOUNT_SESSION_AGE, Store, account_token_hash


ROOT = pathlib.Path(__file__).parent


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def messenger(data_dir, address, port, local_port, *options):
    with subprocess.Popen([
        sys.executable, "-B", str(ROOT / "lan_messenger.py"), "--host", address,
        "--network", "127.0.0.0/8", "--port", str(port),
        "--local-port", str(local_port), "--data-dir", str(data_dir), *options,
    ], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as server:
        try:
            startup = queue.Queue()
            threading.Thread(target=lambda: startup.put(server.stdout.readline()), daemon=True).start()
            try:
                ready = startup.get(timeout=5)
            except queue.Empty as error:
                raise RuntimeError("The test server did not start in five seconds.") from error
            if not ready:
                raise RuntimeError(server.stderr.read())
            yield
        finally:
            server.terminate()
            server.wait(timeout=5)


class Client:
    def __init__(self, address, port, source, hostname=None, tls=None):
        self.address = address
        self.port = port
        self.source = source
        self.hostname = hostname or address
        self.tls = tls
        self.cookie = ""
        self.csrf = ""
        self.set_cookie = ""
        self.location = None

    def request(self, path, body=None, raw=None, extra_headers=None):
        host = f"{self.hostname}:{self.port}"
        scheme = "https" if self.tls else "http"
        headers = {"Host": host, "Cookie": self.cookie}
        method = "GET"
        if raw is not None or body is not None:
            method = "POST"
            headers.update({"Origin": f"{scheme}://{host}", "X-CSRF-Token": self.csrf})
            headers["Content-Type"] = "application/octet-stream" if raw is not None else "application/json"
        headers.update(extra_headers or {})
        if self.tls:
            connection = http.client.HTTPSConnection(self.hostname, self.port, timeout=3, context=self.tls,
                                                     source_address=(self.source, 0))
            # Keep certificate and Host verification while simulating DNS updates.
            connection._create_connection = lambda _, timeout, source: socket.create_connection(
                (self.address, self.port), timeout, source)
        else:
            connection = http.client.HTTPConnection(self.address, self.port, timeout=3,
                                                     source_address=(self.source, 0))
        try:
            connection.request(method, path, body=raw if raw is not None else
                               json.dumps(body) if body is not None else None, headers=headers)
            response = connection.getresponse()
            self.set_cookie = response.getheader("Set-Cookie", "")
            self.location = response.getheader("Location")
            if self.set_cookie:
                self.cookie = self.set_cookie.split(";", 1)[0]
            payload = response.read()
            if payload and response.getheader("Content-Type").startswith("application/json"):
                payload = json.loads(payload)
            return response.status, payload
        finally:
            connection.close()

    def state(self):
        status, state = self.request("/api/state")
        assert status == 200
        self.csrf = state["csrf"]
        return state["me"]

    def history(self, peer):
        status, result = self.request("/api/history?peer=" + peer)
        assert status == 200
        return result["messages"]


def verify_ip_swap():
    with tempfile.TemporaryDirectory(prefix="qa-ip-swap-") as directory:
        port, local_port = free_port(), free_port()
        while port == local_port:
            local_port = free_port()
        address = "127.0.0.1"
        with messenger(directory, address, port, local_port):
            alice = Client(address, port, "127.0.0.2")
            bob = Client(address, port, "127.0.0.3")
            alice_id = alice.state()["id"]
            bob_id = bob.state()["id"]
            assert alice_id != bob_id
            assert alice.request("/api/name", {"name": "Alice"})[0] == 200
            assert bob.request("/api/name", {"name": "Bob"})[0] == 200
            assert alice.request("/api/send", {"peer": alice_id, "text": "Alice's private note"})[0] == 200
            assert bob.request("/api/send", {"peer": bob_id, "text": "Bob's private note"})[0] == 200
            status, attached = alice.request("/api/upload?peer=" + alice_id + "&name=private.txt",
                                             raw=b"Alice's private file")
            assert status == 200
            file_url = "/api/file?id=" + str(attached["id"])
            alice.source, bob.source = bob.source, alice.source

            assert alice.state() == {"id": alice_id, "name": "Alice", "ip": alice.source}
            assert bob.state() == {"id": bob_id, "name": "Bob", "ip": bob.source}
            assert [message["body"] for message in alice.history(alice_id)] == ["Alice's private note", ""]
            assert [message["body"] for message in bob.history(bob_id)] == ["Bob's private note"]
            assert not alice.history(bob_id) and not bob.history(alice_id)
            assert alice.request(file_url) == (200, b"Alice's private file")
            assert bob.request(file_url)[0] == 404

            anonymous = Client(address, port, alice.source)
            assert anonymous.state()["id"] not in (alice_id, bob_id)
            assert not anonymous.history(alice_id) and not anonymous.history(bob_id)
            assert anonymous.request(file_url)[0] == 404


def verify_https():
    with tempfile.TemporaryDirectory(prefix="qa-https-") as directory:
        folder = pathlib.Path(directory)
        name = "messenger.test"
        certificate = folder / "cert.pem"
        key = folder / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec",
                        "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "1",
                        "-keyout", str(key), "-out", str(certificate), "-subj", "/CN=" + name,
                        "-addext", "subjectAltName=DNS:" + name], check=True, capture_output=True)
        context = ssl.create_default_context(cafile=str(certificate))
        port, local_port = free_port(), free_port()
        while port == local_port:
            local_port = free_port()
        address = "127.0.0.1"
        with messenger(folder, address, port, local_port):
            old = Client(address, port, "127.0.0.4")
            old_id = old.state()["id"]
            assert old.request("/api/send", {"peer": old_id, "text": "Old HTTP note"})[0] == 200
            assert old.request("/api/login", {"username": "alice", "password": "example"})[0] == 404

        legacy = Store(folder / "history.sqlite3", secure=True)
        alice_id, old_alice_token = legacy.identity("", "127.0.0.4", "Linux")
        bob_id, old_bob_token = legacy.identity("", "127.0.0.5", "Linux")
        legacy.rename(alice_id, "Alice laptop")
        legacy.send(alice_id, alice_id, "Previous private note")
        legacy.send(bob_id, alice_id, "Previous conversation")
        old_file = legacy.attach(bob_id, alice_id, "old.txt", 8, BytesIO(b"old file"))

        options = ("--hostname", name, "--tls-cert", str(certificate), "--tls-key", str(key))
        alice_password = "blue notebooks beside the window"
        bob_password = "a quiet morning in the garden"
        with messenger(folder, address, port, local_port, *options):
            alice = Client(address, port, "127.0.0.4", name, context)
            alice.cookie = "__Host-lan_account=" + old.cookie.split("=", 1)[1]
            assert alice.request("/api/state")[0] == 401
            assert alice.request("/api/history?peer=" + alice_id)[0] == 401
            assert alice.request("/api/file?id=" + str(old_file))[0] == 401
            alice.cookie = "__Host-lan_identity=" + old_alice_token
            assert alice.request("/api/state") == (401, {"error": "Sign in to LAN Messenger.",
                                                       "existing_inbox": "Alice laptop"})
            credentials = {"username": "Alice", "password": alice_password, "claim": True}
            assert alice.request("/api/signup", credentials, extra_headers={"Origin": "https://other.test"})[0] == 403
            assert alice.request("/api/signup", credentials)[0] == 201
            assert alice.cookie.startswith("__Host-lan_account=")
            assert {"Secure", "HttpOnly", "SameSite=Strict", "Path=/"} <= {
                item.strip() for item in alice.set_cookie.split(";")[1:]
            }
            assert alice.state()["id"] == alice_id
            contacts = alice.request("/api/state")[1]["devices"]
            assert next(item for item in contacts if item["id"] == bob_id)["archived"]
            assert [message["body"] for message in alice.history(bob_id)] == ["Previous conversation", ""]
            assert alice.request("/api/file?id=" + str(old_file)) == (200, b"old file")
            assert alice.request("/api/send", {"peer": bob_id, "text": "Wait for signup"})[0] == 400
            assert alice.request("/api/admin")[0] == 404

            second_pc = Client(address, port, "127.0.0.6", name, context)
            assert second_pc.request("/api/login", {"username": "alice", "password": "wrong password"})[0] == 401
            assert second_pc.request("/api/login", {"username": "nobody", "password": "wrong password"})[0] == 401
            assert second_pc.request("/api/signup", {"username": "ALICE", "password": alice_password})[0] == 400
            assert second_pc.request("/api/login", {"username": "ALICE", "password": alice_password})[0] == 200
            assert second_pc.state()["id"] == alice_id and second_pc.cookie != alice.cookie
            assert second_pc.history(alice_id)[0]["body"] == "Previous private note"
            assert second_pc.request("/api/file?id=" + str(old_file)) == (200, b"old file")
            assert second_pc.request("/api/send", {"peer": alice_id, "text": "From another PC"},
                                     extra_headers={"X-CSRF-Token": alice.csrf})[0] == 403
            assert second_pc.request("/api/send", {"peer": alice_id, "text": "From another PC"})[0] == 200

            bob = Client(address, port, "127.0.0.5", name, context)
            bob.cookie = "__Host-lan_identity=" + old_bob_token
            assert bob.request("/api/signup", {"username": "bob", "password": bob_password, "claim": True})[0] == 201
            assert bob.state()["id"] == bob_id
            assert alice.request("/api/send", {"peer": bob_id, "text": "Hello Bob"})[0] == 200
            status, attached = alice.request("/api/upload?peer=" + bob_id + "&name=photo.txt", raw=b"shared")
            assert status == 200
            shared_url = "/api/file?id=" + str(attached["id"])
            assert bob.request(shared_url) == (200, b"shared")
            assert second_pc.request(shared_url) == (200, b"shared")
            assert [message["body"] for message in bob.history(alice_id)] == [
                "Previous conversation", "", "Hello Bob", ""
            ]

            another = Client(address, port, "127.0.0.4", name, context)
            another.cookie = "__Host-lan_identity=" + old_alice_token
            assert another.request("/api/signup", {"username": "other", "password": bob_password, "claim": True})[0] == 400
            assert another.request("/api/state")[1]["existing_inbox"] is None
            assert another.request("/api/signup", {"username": "other", "password": bob_password})[0] == 201
            assert another.state()["id"] not in (alice_id, bob_id)
            assert not another.history(alice_id) and not another.history(bob_id)
            assert another.request(shared_url)[0] == 404
            assert another.request("/api/delete", {"id": attached["id"], "scope": "both"})[0] == 400
            with legacy.connect() as db:
                db.execute("UPDATE device_sessions SET created=? WHERE token_hash=?",
                           (time.time() - ACCOUNT_SESSION_AGE - 1, account_token_hash(another.cookie.split("=", 1)[1])))
            assert another.request("/api/state")[0] == 401

            repeated = Client(address, port, "127.0.0.7", name, context)
            for attempt in range(12):
                assert repeated.request("/api/login", {"username": "x", "password": "wrong"})[0] == 400
            assert repeated.request("/api/login", {"username": "x", "password": "wrong"})[0] == 429

            previous_cookie = second_pc.cookie
            assert second_pc.request("/api/logout", {})[0] == 200
            assert "Max-Age=0" in second_pc.set_cookie
            second_pc.cookie = previous_cookie
            assert second_pc.request(shared_url)[0] == 401
            assert alice.request(shared_url) == (200, b"shared")

            local_admin = Client("127.0.0.1", local_port, "127.0.0.1")
            assert local_admin.request("/api/admin")[0] == 200
            assert local_admin.request("/api/state")[0] == 404
            untrusted = Client(address, port, "127.0.0.4", name, ssl.create_default_context())
            try:
                untrusted.request("/health")
            except ssl.SSLCertVerificationError:
                pass
            else:
                raise AssertionError("An untrusted certificate passed verification.")

        alice.address = "127.0.0.5"
        alice.source = "127.0.0.3"
        second_pc.address = alice.address
        redirect_port = free_port()
        while redirect_port in (port, local_port):
            redirect_port = free_port()
        primary_https = free_port()
        while primary_https in (port, local_port, redirect_port):
            primary_https = free_port()
        short_url = f"https://{name}:{primary_https}/"
        with messenger(folder, alice.address, port, local_port, *options,
                       "--redirect-port", str(redirect_port), "--https-port", str(primary_https)):
            redirect = Client(alice.address, redirect_port, "127.0.0.3", name)
            assert redirect.request("/")[0] == 308 and redirect.location == short_url
            assert redirect.request("/api/login", {})[0] == 403 and not redirect.set_cookie
            assert redirect.request("/", extra_headers={"Host": "other.test"})[0] == 403
            assert alice.request("/health", extra_headers={"Host": f"{name}:{primary_https}"})[0] == 403
            assert alice.request("/api/state")[1]["url"] == short_url
            assert alice.state()["id"] == alice_id
            assert [message["body"] for message in alice.history(alice_id)] == [
                "Previous private note", "From another PC"
            ]
            assert second_pc.request("/api/login", {"username": "alice", "password": alice_password})[0] == 200
            second_pc.port = primary_https
            assert second_pc.state()["id"] == alice_id
            assert second_pc.request(shared_url) == (200, b"shared")
            assert second_pc.request("/api/read", {"peer": bob_id, "through": 0})[0] == 200

        downgrade = subprocess.run([
            sys.executable, "-B", str(ROOT / "lan_messenger.py"), "--host", address, "--network", "127.0.0.0/8",
            "--port", str(port), "--local-port", str(local_port), "--data-dir", str(folder),
        ], capture_output=True, text=True, timeout=5)
        assert downgrade.returncode == 2 and "This database has user accounts" in downgrade.stderr


if __name__ == "__main__":
    verify_ip_swap()
    print("PASS: Two clients swapped source IPs and retained their separate names, messages and attachment permissions.")
    verify_https()
    print("PASS: HTTPS accounts, private files and chats, restart, and HTTP redirect to the additional HTTPS port.")

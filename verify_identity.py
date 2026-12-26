"""Regression checks for browser identities under address changes and reuse."""
import hashlib
import pathlib
import tempfile
import time

from lan_messenger import Store


with tempfile.TemporaryDirectory(prefix="qa-identity-") as folder:
    path = pathlib.Path(folder) / "history.sqlite3"
    store = Store(path)
    a, first_token = store.identity("", "192.168.128.20", "Linux")
    b, second_token = store.identity("", "192.168.128.30", "Windows")
    store.rename(a, "First device")
    store.send(a, b, "First message")
    store.send(b, a, "Reply")
    store.send(a, a, "Saved note")

    # A and B can swap DHCP leases without joining each other's inboxes.
    assert store.identity(first_token, "192.168.128.30", "Linux")[0] == a
    assert store.identity(second_token, "192.168.128.20", "Windows")[0] == b
    new, _ = store.identity("", "192.168.128.20", "Linux")
    assert new not in (a, b)
    assert not store.history(new, a)["messages"] and not store.history(new, b)["messages"]
    assert store.state(a)["me"]["name"] == "First device"
    assert store.state(a)["me"]["ip"] == "192.168.128.30"

    # Simulate previously merged browsers and a database from before device_sessions.
    shared_token = "old-shared-session"
    shared_hash = hashlib.sha256(shared_token.encode()).hexdigest()
    imported_token = "imported-browser-session"
    imported_hash = hashlib.sha256(imported_token.encode()).hexdigest()
    old_hash = hashlib.sha256(b"older-browser-session").hexdigest()
    now = time.time()
    with store.connect() as db:
        db.execute("INSERT INTO device_sessions VALUES(?,?,?,?,?)",
                   (shared_hash, a, now, "192.168.128.30", now))
        db.execute("INSERT INTO device_aliases VALUES(?,?)", ("previous-thread", b))
        db.execute("INSERT INTO devices VALUES(?,?,?,?,?,?)",
                   ("imported", "Imported name", None, "192.168.128.20", now, 0))
        db.execute("INSERT INTO device_sessions VALUES(?,?,?,?,?)",
                   (imported_hash, "imported", now, "192.168.128.20", now))
        db.execute("INSERT INTO devices VALUES(?,?,?,?,?,?)",
                   ("older", "Older name", old_hash, "192.168.128.20", now, 0))

    store = Store(path)
    separate, token = store.identity(shared_token, "192.168.128.30", "Linux")
    assert separate not in (a, b, new) and token == shared_token
    assert not store.history(separate, b)["messages"] and not store.history(separate, a)["messages"]
    assert store.identity(imported_token, "192.168.128.40", "Linux")[0] == "imported"
    assert store.identity("older-browser-session", "192.168.128.40", "Linux")[0] == "older"
    assert store.identity(first_token, "192.168.128.40", "Linux")[0] == a
    assert [message["body"] for message in store.history(a, "previous-thread")["messages"]] == ["First message", "Reply"]
    assert store.history(a, a)["messages"][0]["body"] == "Saved note"
    assert Store(path).identity(shared_token, "192.168.128.50", "Linux")[0] == separate

print("PASS: IP swaps, new browser isolation, existing sessions and aliases, private history, and restart persistence.")

"""Clear every conversation in the selected LAN Messenger database."""
import argparse
import pathlib
import re
import sqlite3
from contextlib import closing


def clear_history(database):
    database = database.resolve()
    uploads = database.parent / "uploads"
    if not uploads.is_dir():
        raise ValueError(f"Upload directory is unavailable: {uploads}")

    with closing(sqlite3.connect(database.as_uri() + "?mode=rw", uri=True, timeout=10)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO attachment_deletions SELECT storage_key FROM attachments")
            db.execute("DELETE FROM attachments")
            deleted = db.execute("DELETE FROM messages").rowcount
            if deleted:
                # Open browsers must drop history they have already paginated.
                db.execute("INSERT INTO history_revisions SELECT id,1 FROM devices WHERE true "
                           "ON CONFLICT(device_id) DO UPDATE SET revision=revision+1")
        pending = 0
        with db:
            for (key,) in db.execute("SELECT storage_key FROM attachment_deletions").fetchall():
                if not re.fullmatch(r"[0-9a-f]{48}\.bin", key):
                    pending += 1
                    continue
                try:
                    (uploads / key).unlink(missing_ok=True)
                except OSError:
                    pending += 1
                    continue
                db.execute("DELETE FROM attachment_deletions WHERE storage_key=?", (key,))
    return deleted, pending


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=pathlib.Path)
    parser.add_argument("--confirm", action="store_true", required=True,
                        help="Permanently delete messages and their stored attachments.")
    args = parser.parse_args()
    try:
        count, pending = clear_history(args.database)
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"Could not finish clearing history: {error}\n")
    print(f"Deleted {count} messages across all conversations.")
    if pending:
        parser.exit(1, f"{pending} stored files remain queued for cleanup.\n")

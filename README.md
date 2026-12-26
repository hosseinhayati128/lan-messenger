# LAN Messenger

A browser-based messenger for computers on the same local network. It supports text, file attachments, separate conversation histories, unread messages, and automatic discovery of computers that join. Files have no application-imposed size limit and are streamed to disk.

The server runs on Ubuntu or Windows using Python's standard library. Clients only need a browser. Messages and files stay on the server; no Internet connection or cloud service is required to use the messenger.

## Run

Requires Python 3.8 or newer.

On Ubuntu:

```bash
python3 lan_messenger.py
```

On Windows, run `Start LAN Messenger.cmd`, or:

```powershell
python lan_messenger.py
```

Open the LAN address printed by the server on each computer. The server's own computer can also use `http://127.0.0.1:8766/`. Choose a computer name, select a recipient, and send text or attach files.

On the HTTPS address, choose **Create an account** with a unique username and a password of at least 15 characters. Sign in with the same account on any PC on the LAN to see the same conversations and shared files. Use **Sign out** on shared computers.

If you already have chats at the current HTTPS address, create your account from the browser that owns that inbox and select **Keep chats and files**. Older conversations stay readable while the other participant sets up their account. Existing browser-only inboxes can be claimed by the primary browser session that owns them. Manual HTTP installations without user accounts still use their original browser sessions.

**Attach files** offers **Choose files** and **Take photo**. On supported phones, Take photo opens the native camera, preferring the rear camera. Confirm the photo to add it to the conversation’s attachments, then press **Send**. You can remove it before sending. Desktop and unsupported browsers may open an image file picker instead; this option does not provide a desktop webcam preview.

## Delete messages

Each message has a Delete action, including received messages and attachments. The confirmation dialog offers **Delete for me** and **Delete for both**. Either participant may delete for both; unrelated devices cannot delete or access the message.

Delete for me hides the message and attachment download only from your inbox. Delete for both removes the message from both histories and removes the server's attachment copy. Other open browsers update on their next refresh, including messages previously loaded in older pages. Previews and unread counts follow the selected deletion scope.

There is no undo button. Files already downloaded, screenshots, and existing backups cannot be retracted. If storage temporarily prevents removing an attachment, the message and its download access are still removed; file cleanup is queued durably and retried on the next attachment deletion or server restart.

## Default computer names

New devices use their LAN hostname when the network publishes one. The hosting computer uses its own PC hostname. Otherwise, defaults include the device type and the last part of its IPv4 address, such as `Windows PC · 52`, `Android tablet · 61`, or `iPad · 63`. The complete address remains visible in the device information. Device type is inferred from the browser and may be approximate.

Network lookups run in the background and may improve the default a few seconds after joining. Results and failures are cached for five minutes, with at most four concurrent lookups; chat does not wait for name resolution. Hostname availability depends on the LAN's DNS/name-resolution setup. Browsers do not supply a person's first and last name.

Use the existing computer-name field and Save button to choose a personal name. The circular-arrow button beside Save restores the discovered PC name (or the device-and-address fallback) and switches back to automatic naming. Explicitly saved names are preserved across reconnects, IP changes, and restarts. Older generic labels are upgraded automatically; other existing names are retained. Old databases did not record whether a generic label had been manually saved, so those legacy generic labels are treated as defaults.

## Appearance

Choose **System**, **Light**, or **Dark** from the Appearance selector at the bottom of the sidebar. System follows the device theme, including changes while the page is open. Each browser remembers its own choice. If browser storage is blocked, the selector still works for the current page. The theme is applied before rendering to avoid a bright flash on reload.

## Text formatting

Use the formatting toolbar above the message box, or type Telegram-style markers:

| Style | Type / shortcut |
| --- | --- |
| Bold | `**text**` · Ctrl+B |
| Italic | `__text__` (also `*text*`) · Ctrl+I |
| Underline | Toolbar or Ctrl+U |
| Strikethrough | `~~text~~` · Ctrl+Shift+X |
| Inline code | Single backticks · Ctrl+Shift+M |
| Code block | Three backticks around the code; optionally put a language name after the opening fence |
| Quote | Triple double quotes on separate lines · Ctrl+Shift+. |
| Spoiler | `||text||` · tap the sent spoiler to reveal or hide it |

Select text before using a toolbar button or shortcut. Repeating the same format removes its markers. Without a selection, the buttons insert paired markers with the cursor between them. Ctrl+Shift+M wraps a multiline selection in a code block. Cmd can be used instead of Ctrl. Enter sends; Shift+Enter adds a new line.

Formatting appears in sent messages. Code blocks preserve indentation and have their own Copy code button. Copy message keeps the original text and formatting markers. Underline is represented as `<u>text</u>` in the plain-text draft; other HTML is displayed literally. History remains stored as text with no database migration. Existing messages containing these markers will also be formatted when viewed.

For a specific adapter or network:

```bash
python3 lan_messenger.py --host YOUR_LAN_IP --network YOUR_SUBNET/CIDR
```

If the host IP can change, configure a LAN DNS name that follows the host and pass it with `--hostname`. Use the same hostname on every client so browser cookies stay available when DNS points to a new address. The process binds the current LAN address at startup. Restart it after the host address changes.

```bash
python3 lan_messenger.py --network YOUR_SUBNET/CIDR --hostname messenger.home.arpa
```

## Ubuntu service

Install as an unprivileged service that starts at boot:

```bash
sudo python3 install_ubuntu.py --network YOUR_SUBNET/CIDR
```

The program is installed in `/opt/lan-messenger`. Chat history and the default upload directory are in `/var/lib/lan-messenger`. The installer preserves any existing database by refusing to overwrite it.

`configure_https.sh` sets up a local CA, enables HTTPS, and publishes a dedicated `.local` hostname through Avahi. Run it from the checkout used by the existing Ubuntu service. It requires Avahi, Python D-Bus bindings, and OpenSSL.

```bash
sudo bash configure_https.sh lan-messenger-h128.local
```

If you use the local CA, install the public certificate at `/etc/lan-messenger/lan-messenger-ca.crt` in the trusted certificate store of each participating device, then open `https://lan-messenger-h128.local:8765/` on the LAN. Clients need mDNS support to resolve the name. HTTPS enables account signup and login. The loopback port remains available for health checks and local service controls. If the LAN address changes, systemd restarts the mDNS HTTPS service and publishes the same hostname with the new address. Rerun the local CA setup before the server certificate expires to renew it with the same CA.

```bash
sudo systemctl status lan-messenger
sudo systemctl restart lan-messenger
sudo journalctl -u lan-messenger -n 30 --no-pager
```

If UFW is already active, the installer allows TCP port 8765 from the selected LAN subnet.

## Storage and migration

Manual runs use `messenger-data/history.sqlite3` and `messenger-data/uploads` beside the code. Keep both when backing up or moving a server. File downloads are available only to the computers in that conversation.

`configure_storage.py` contains the current deployment's drive UUID, mount path, and Ubuntu user. Review these values before using it on another machine. It moves existing attachments to the drive, verifies their bytes, and configures a private service bind mount with startup dependencies. The chat database remains in `/var/lib/lan-messenger`.

The private Ubuntu migration flow transfers the database and attachments, preserves computer identities, and pauses the source server to avoid losing newer messages. Detailed deployment and migration instructions are in [LAN Messenger README.md](LAN%20Messenger%20README.md).

This repository contains source and synthetic tests. Runtime chat databases, uploads, logs, and temporary fixtures are excluded.

## Verification

The Python checks use temporary synthetic data, without touching a running messenger:

```bash
python3 verify_identity.py
python3 verify_ip_swap.py
python3 verify_delete.py
python3 verify_names.py
python3 verify_files.py
python3 verify_ubuntu.py
python3 verify_storage.py
python3 verify_bootstrap_cleanup.py
```

`verify_files.py` checks a streamed 128 MB attachment. `verify_storage.py` also requires filesystem hard-link support.

Optional camera-control checks use Node.js and LinkeDOM (no server or browser required):

```bash
npm install --no-save linkedom
node verify_photo.cjs
node verify_formatting.cjs
node verify_theme.cjs
node verify_delete_ui.cjs
node verify_paste.cjs
```

Optional browser checks require Node.js and Playwright:

```bash
npm install --no-save playwright
npx playwright install chromium
node verify_messenger.cjs
```

Set `PYTHON` if the Python executable has a different name or location. Set `MESSENGER_BROWSER_CHANNEL=chrome` to test an installed Chrome browser. The browser checks launch their own temporary server and verify messaging, file transfers, privacy, restart persistence, and migration controls.

## Network access

This app is intended for a trusted LAN. Each source IP shares a computer inbox, including different browsers on that computer. The host stores the conversations and files. The server validates the allowed subnet, host, request origin, and mutation tokens; it does not provide encrypted transport or public Internet accounts.

Paste a screenshot or copied image into the message box (Ctrl+V, or the device’s Paste action). It appears as an unsent attachment; press Send to upload it, or remove it first. Normal text paste still works.

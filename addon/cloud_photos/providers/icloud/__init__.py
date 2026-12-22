"""iCloud provider — wraps icloudpd for sync + interactive re-auth.

icloudpd handles the actual photo download and the MFA webui (port 8080).
This module owns:

- `session_cookie_present()` — check whether a cached cookie exists
- `sync()` — run an incremental sync (no MFA prompt; fails fast if expired)
- `AuthSession` + `start_auth()` / `cancel_auth()` / `auth_status()` — drive
  the icloudpd `--auth-only --mfa-provider webui` flow that the server's
  reverse-proxy at `/icloud/*` exposes to the user.
"""
import datetime
import os
import re
import subprocess
import threading
import time

ICLOUDPD_PORT = 8080  # icloudpd's --mfa-provider webui port

# sync() return code meaning "the iCloud session has expired — re-auth needed".
# Distinct from icloudpd's generic rc=1 so the server can raise the right
# notification instead of a vague failure.
RC_AUTH_REQUIRED = 4

# Lines in icloudpd's output that mean the cached session is no longer valid.
# With a closed stdin it then tries to prompt for a password and dies with a
# long getpass/EOFError traceback; we swallow that and log one line instead.
_AUTH_REQUIRED_MARKERS = (
    "authentication required for account",
    "icloud password for",
    "two-factor authentication is required",
)


def env(k, d=""):
    return os.environ.get(k, d)


def session_cookie_present(cookie_dir, username):
    """Return True if icloudpd's cookie + session file exist for `username`.

    icloudpd names its cookie files after the alphanumeric-only form of the
    username, so a single cookie dir holds every account side by side and
    accounts never need separate directories.
    """
    if not username:
        return False
    safe = "".join(c for c in username if c.isalnum())  # icloudpd's transform
    return (os.path.exists(os.path.join(cookie_dir, safe))
            and os.path.exists(os.path.join(cookie_dir, safe + ".session")))


def _cookie_file(cookie_dir, username):
    return os.path.join(cookie_dir, "".join(c for c in (username or "") if c.isalnum()))


def session_expiry(cookie_dir, username):
    """When the cached iCloud login stops working, as an aware UTC datetime.

    icloudpd's cookie jar holds Apple's `DES<hash>` cookie on idmsa.apple.com,
    set at sign-in with a fixed 30-day lifetime and not refreshed by syncs —
    syncs start failing with "Authentication required (421)" right after it
    lapses. Returns None if the file or cookie is missing/unparseable.
    """
    try:
        with open(_cookie_file(cookie_dir, username)) as f:
            text = f.read()
    except OSError:
        return None
    found = []
    for line in text.splitlines():
        if not re.match(r"Set-Cookie3:\s*DES[0-9a-f]+=", line):
            continue
        m = re.search(r'expires="(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})Z"', line)
        if m:
            found.append(datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
                         .replace(tzinfo=datetime.timezone.utc))
    return max(found) if found else None


def _move_aside_expired_session(cookie_dir, username, log):
    """Move an expired session's cookie + session files to `*.expired`.

    Apple refuses signin/init with 400 / -900007 when it carries the stale
    cookies of a lapsed session (seen 2026-12, icloudpd 1.36.2); a sign-in
    from an empty cookie jar goes through. Only touches an expired session —
    a still-valid one is left alone so icloudpd can reuse it.
    """
    expires = session_expiry(cookie_dir, username)
    if not expires or expires > datetime.datetime.now(datetime.timezone.utc):
        return
    base = _cookie_file(cookie_dir, username)
    for path in (base, base + ".session"):
        if os.path.exists(path):
            try:
                os.replace(path, path + ".expired")
            except OSError as e:
                log(f"[auth] could not move aside {os.path.basename(path)}: {e}")
                return
    log(f"[auth] session expired {expires:%Y-%m-%d %H:%M} UTC — "
        f"moved old cookies to *.expired, signing in fresh")


def icloudpd_webui_alive():
    """Quick TCP probe to see if icloudpd's :8080 is up."""
    import socket
    try:
        with socket.create_connection(("127.0.0.1", ICLOUDPD_PORT), timeout=0.3):
            return True
    except OSError:
        return False


def sync(account, photos_root, cookie_dir, synclog):
    """Incrementally sync one account into its own subdirectory.

    Each account downloads into `photos_root/<slug>/`. Keeping accounts in
    separate directories is what makes mixing them safe: with a flat layout
    two phones would both eventually produce `IMG_0001.JPG` and one would
    silently overwrite the other.

    `synclog(line)` appends a line to the shared sync log.
    """
    u = account.username
    if not u:
        synclog("ERROR: account has no username"); return 2
    if not session_cookie_present(cookie_dir, u):
        synclog(f"ERROR: no session cookie for {u} — re-authenticate that account first")
        return 3
    expires = session_expiry(cookie_dir, u)
    if expires and expires <= datetime.datetime.now(datetime.timezone.utc):
        synclog(f"ERROR: iCloud session for {u} expired on "
                f"{expires:%Y-%m-%d %H:%M} UTC — re-authenticate (Start auth)")
        return RC_AUTH_REQUIRED
    dest = account.photos_dir(photos_root)
    os.makedirs(dest, exist_ok=True)
    os.makedirs(cookie_dir, exist_ok=True)
    cmd = [
        "icloudpd",
        "-d", dest,
        "--cookie-directory", cookie_dir,
        "--username", u,
        "--album", account.album,
        "--folder-structure", "none",
        "--size", "original",
        "--no-progress-bar",
        "--log-level", "info",
        # If the session expired, icloudpd would open its webui asking for MFA.
        # In the unattended /sync path that would hang — so set both providers
        # to console so it just fails fast instead, and the user re-auths via
        # the dedicated /auth/start flow.
        "--password-provider", "console",
        "--mfa-provider",      "console",
    ]
    # Force-fail any prompt by giving icloudpd a closed stdin.
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, stdin=subprocess.DEVNULL)
    auth_required = False
    for line in proc.stdout:
        if auth_required:
            continue  # the getpass/EOFError traceback that follows is noise
        if any(m in line.lower() for m in _AUTH_REQUIRED_MARKERS):
            auth_required = True
            synclog(f"ERROR: iCloud session for {u} has expired — "
                    f"re-authenticate (Start auth)")
            continue
        synclog(line)
    rc = proc.wait()
    return RC_AUTH_REQUIRED if auth_required else rc


class AuthSession:
    """State for the one in-flight interactive auth.

    Deliberately a singleton: icloudpd's MFA webui always binds port 8080, so
    only one account can be authenticated at a time. `username` records whose
    login the running session belongs to, so the UI can attribute the prompt
    and refuse to start a second one concurrently.
    """
    def __init__(self): self.reset()
    def reset(self):
        self.proc = None
        self.thread = None
        self.state = "idle"     # idle | starting | running | success | error
        self.error = None
        self.log = []
        self.started_at = None
        self.ended_at = None
        self.username = None


AUTH = AuthSession()
AUTH_LOCK = threading.Lock()


def _auth_reader(log, on_done=None):
    assert AUTH.proc and AUTH.proc.stdout
    for raw in AUTH.proc.stdout:
        line = raw.rstrip("\n")
        AUTH.log.append(line)
        if len(AUTH.log) > 300: del AUTH.log[:-300]
        log(f"[auth] {line}")
        low = line.lower()
        if "invalid email/password" in low or "401" in low:
            AUTH.error = AUTH.error or "invalid_credentials"
    rc = AUTH.proc.wait()
    AUTH.ended_at = time.time()
    if AUTH.error:
        AUTH.state = "error"
    elif rc == 0:
        AUTH.state = "success"
    else:
        AUTH.state = "error"
        AUTH.error = AUTH.error or f"icloudpd_exit_{rc}"
    log(f"[auth] icloudpd exited rc={rc} -> {AUTH.state}")
    if on_done:
        try: on_done(AUTH.username, AUTH.state)
        except Exception as e: log(f"!! auth on_done failed: {e}")


def start_auth(account, photos_root, cookie_dir, log, on_done=None):
    with AUTH_LOCK:
        if AUTH.proc and AUTH.proc.poll() is None:
            return False, f"already_running:{AUTH.username or '?'}"
        if account is None:
            return False, "unknown_account"
        u = account.username
        if not u:
            return False, "icloud_username_missing"
        AUTH.reset()
        AUTH.username = u
        AUTH.state = "starting"
        AUTH.started_at = time.time()
        os.makedirs(cookie_dir, exist_ok=True)
        _move_aside_expired_session(cookie_dir, u, log)
        slideshow_dir = account.photos_dir(photos_root)
        os.makedirs(slideshow_dir, exist_ok=True)
        # We do --auth-only so icloudpd just authenticates and exits; we then
        # call /sync separately to actually download. Password + MFA are read
        # from icloudpd's webui at port 8080.
        cmd = [
            "icloudpd",
            "-d", slideshow_dir,
            "--cookie-directory", cookie_dir,
            "--username", u,
            "--album", account.album,
            "--auth-only",
            "--password-provider", "webui",
            "--mfa-provider",      "webui",
            "--no-progress-bar",
            "--log-level", "info",
        ]
        # Note: no --password on the cmdline. icloudpd opens its webui and
        # waits for the user to enter it there.
        AUTH.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True,
                                     bufsize=1, stdin=subprocess.DEVNULL)
        AUTH.thread = threading.Thread(target=_auth_reader, args=(log, on_done), daemon=True,
                                       name="auth-reader")
        AUTH.thread.start()
        AUTH.state = "running"
        log(f"[auth] started icloudpd --auth-only for {u} (webui providers)")
        return True, "started"


def cancel_auth(log):
    with AUTH_LOCK:
        if AUTH.proc and AUTH.proc.poll() is None:
            try: AUTH.proc.kill()
            except Exception as e: log(f"[auth] kill failed: {e}")
        AUTH.state = "idle"
        AUTH.error = "cancelled"
        return True, "cancelled"


def auth_status(cookie_dir, username=None):
    """Status of the in-flight auth. `username` defaults to that session's."""
    who = username or AUTH.username
    return {
        "state": AUTH.state,
        "error": AUTH.error,
        "username": AUTH.username,
        "log_tail": list(AUTH.log[-30:]),
        "started_at": AUTH.started_at,
        "ended_at": AUTH.ended_at,
        "session_cookie_present": session_cookie_present(cookie_dir, who),
        "icloudpd_webui_alive": icloudpd_webui_alive(),
    }

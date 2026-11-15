"""Home Assistant persistent notifications for account auth state.

Talks to HA Core through the Supervisor proxy (`http://supervisor/core/api`),
which needs `homeassistant_api: true` in config.yaml. One notification per
account, keyed `cloud_photos_auth_<slug>`, so "expiring soon" is replaced by
"expired" in place and a successful re-auth dismisses it.

Deliberately no de-duplication: while an account needs attention every daily
sync re-posts, so dismissing the notification doesn't silence it until the
account is actually fixed.

Every call is best-effort: a notification failing must never break a sync.
"""
import json
import os
import urllib.request

CORE_API = "http://supervisor/core/api"
# Ingress panel for this add-on; HA renders markdown links in notifications.
PANEL_URL = "/hassio/ingress/local_cloud_photos"


def _call(service, data, log):
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    if not token:
        log("!! notify: no SUPERVISOR_TOKEN"); return False
    req = urllib.request.Request(
        f"{CORE_API}/services/persistent_notification/{service}",
        data=json.dumps(data).encode(),
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return 200 <= r.status < 300
    except Exception as e:
        log(f"!! notify {service} failed: {e}")
        return False


def _nid(account):
    return f"cloud_photos_auth_{account.slug}"


def auth_expired(account, log):
    if _call("create", {
        "notification_id": _nid(account),
        "title": "Cloud Photos: iCloud sign-in expired",
        "message": (
            f"The iCloud session for **{account.username}** has expired, so new "
            f"photos are no longer syncing to the slideshow.\n\n"
            f"[Open Cloud Photos]({PANEL_URL}) and click **Start auth**, then "
            f"enter the Apple ID password and the 2FA code from your iPhone."
        ),
    }, log):
        log(f"notify: posted 'expired' for {account.username}")


def auth_expiring(account, expires_at, days_left, log):
    when = "today" if days_left <= 0 else (
        "tomorrow" if days_left == 1 else f"in {days_left} days")
    if _call("create", {
        "notification_id": _nid(account),
        "title": "Cloud Photos: iCloud sign-in expires soon",
        "message": (
            f"The iCloud session for **{account.username}** expires **{when}** "
            f"({expires_at:%a %d %b %H:%M} UTC). After that, new photos stop "
            f"syncing until you sign in again.\n\n"
            f"[Open Cloud Photos]({PANEL_URL}) and click **Start auth** to renew it now."
        ),
    }, log):
        log(f"notify: posted 'expiring in {days_left}d' for {account.username}")


def auth_ok(account, log):
    _call("dismiss", {"notification_id": _nid(account)}, log)

"""Account registry — resolves the configured cloud accounts.

The add-on used to be single-account: `icloud_username` / `icloud_album` came
in as env vars set by run.sh. It is now multi-account, so the source of truth
is the `accounts` list in /data/options.json:

    "accounts": [
        {"username": "a@example.com", "album": "Slideshow"},
        {"username": "b@example.com", "album": "Family"}
    ]

Each account owns a `slug` derived from its username. The slug is used for:

    photos/<slug>/            download + thumbnail directory
    _image_list.json .owner   attribution shown in the gallery + slideshow

Slugs must stay stable across restarts — renaming one would orphan a whole
directory of photos — so the derivation is a pure function of the username
and must not be "improved" casually.

Single-account installs upgrading from <=0.3.0 still have `icloud_username`
in their options and no `accounts` list; `load()` folds that into a one-entry
list so an upgrade needs no manual config edit.
"""
import json
import os
import re

OPTIONS_PATH = "/data/options.json"
DEFAULT_ALBUM = "Slideshow"


def slugify(username):
    """Stable, filesystem-safe directory name for an account.

    Lowercased, every run of non-alphanumerics collapsed to a single
    underscore: `Avremy@Cohen.Network` -> `avremy_cohen_network`.
    """
    return re.sub(r"[^a-z0-9]+", "_", (username or "").lower()).strip("_")


def label(username):
    """Short human label for attribution — the local part of the email."""
    return (username or "").split("@", 1)[0] or username or "unknown"


class Account:
    __slots__ = ("username", "album", "slug", "label")

    def __init__(self, username, album=None, label_=None):
        self.username = username
        self.album = album or DEFAULT_ALBUM
        self.slug = slugify(username)
        self.label = label_ or label(username)

    def photos_dir(self, photos_root):
        return os.path.join(photos_root, self.slug)

    def as_dict(self, cookie_present=None):
        d = {
            "username": self.username,
            "album": self.album,
            "slug": self.slug,
            "label": self.label,
        }
        if cookie_present is not None:
            d["session_cookie_present"] = cookie_present
        return d

    def __repr__(self):
        return f"<Account {self.username} album={self.album!r} slug={self.slug}>"


def _read_options(path=OPTIONS_PATH):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def load(options=None, path=OPTIONS_PATH):
    """Return the configured accounts, de-duplicated, in config order.

    Accepts a pre-parsed options dict (tests) or reads options.json.
    """
    opts = options if options is not None else _read_options(path)

    accounts = _parse(opts.get("accounts") or [])
    if accounts:
        return accounts

    # Pre-0.4.0 single-account layout. Note this is keyed on producing *no
    # usable accounts*, not on `accounts` being absent: Supervisor merges new
    # schema defaults into existing options on upgrade, so a real upgraded
    # install has BOTH a placeholder `accounts: [{username: ""}]` and the old
    # `icloud_username`. Testing for an empty list would miss that and leave
    # the add-on with nothing configured.
    legacy_user = opts.get("icloud_username") or os.environ.get("ICLOUD_USERNAME", "")
    if legacy_user:
        return _parse([{
            "username": legacy_user,
            "album": opts.get("icloud_album") or os.environ.get("ICLOUD_ALBUM", DEFAULT_ALBUM),
        }])
    return []


def _parse(raw):
    """Turn raw option entries into Accounts, dropping blanks and duplicates."""
    accounts, seen = [], set()
    for item in raw:
        if isinstance(item, str):
            item = {"username": item}
        if not isinstance(item, dict):
            continue
        username = (item.get("username") or "").strip()
        if not username:
            continue
        slug = slugify(username)
        if not slug or slug in seen:
            # A blank or duplicate slug would collide on disk; skip it rather
            # than let two accounts write into the same photo directory.
            continue
        seen.add(slug)
        accounts.append(Account(username, (item.get("album") or "").strip() or None))
    return accounts


def find(accounts, ident):
    """Look an account up by username or slug. Returns None if absent."""
    if not ident:
        return None
    ident = ident.strip()
    for a in accounts:
        if a.username == ident or a.slug == ident:
            return a
    low = ident.lower()
    for a in accounts:
        if a.username.lower() == low:
            return a
    return None

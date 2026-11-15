"""Scan the photos dir and emit `_image_list.json` (with thumbnails).

This is the in-repo replacement for the live host's legacy
`/config/scripts/generate_slideshow_yaml.py`. The new path:

    photos    /config/www/cloud_photos/photos/
    list      /config/www/cloud_photos/_image_list.json
    thumbs    photos/<name>_thumb.jpg  (alongside originals)

Steps per run:

1. Convert any `*.HEIC` / `*.heic` to `*.jpg` (deletes the HEIC after).
2. For each image, ensure a `<name>_thumb.jpg` exists (600px wide, JPEG q85).
3. Sort by mtime descending (newest first), bucket by `YYYY-MM` for the
   gallery's date-group headers, and write `_image_list.json` with both
   `full` and `thumb` URLs plus an mtime ISO timestamp.

Public entry point is `run(photos_dir, list_path, log) -> int` (returncode).
Also runnable as `python3 -m cloud_photos.jobs.generate_image_list` for
ad-hoc invocation from the SSH add-on or a cron.
"""
import datetime
import json
import os
import sys

PHOTOS_DIR_DEFAULT = "/config/www/cloud_photos/photos"
LIST_PATH_DEFAULT  = "/config/www/cloud_photos/_image_list.json"
URL_PREFIX         = "/local/cloud_photos/photos"

IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp")
THUMB_SUFFIX = "_thumb.jpg"
THUMB_WIDTH  = 600
THUMB_QUALITY = 85


def _ensure_pillow(log):
    try:
        from PIL import Image  # noqa: F401
        return True
    except ImportError:
        log("[gen] !! Pillow not installed — thumbnails + HEIC conversion skipped")
        return False


def _ensure_heif(log):
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
        return True
    except ImportError:
        log("[gen] !! pillow-heif not installed — HEIC files will be left as-is")
        return False


def _convert_heic(photos_dir, log):
    """Convert every *.HEIC/*.heic in photos_dir to .jpg; delete the HEIC."""
    from PIL import Image
    n = 0
    for name in os.listdir(photos_dir):
        if not name.lower().endswith((".heic",)):
            continue
        src = os.path.join(photos_dir, name)
        dst = os.path.join(photos_dir, os.path.splitext(name)[0] + ".jpg")
        if os.path.exists(dst):
            try:
                os.remove(src)
            except OSError:
                pass
            continue
        try:
            with Image.open(src) as im:
                im.convert("RGB").save(dst, "JPEG", quality=90)
            os.remove(src)
            n += 1
        except Exception as e:
            log(f"[gen] !! HEIC convert {name}: {e}")
    if n:
        log(f"[gen] converted {n} HEIC -> JPG")


def _thumb_name(name):
    """Default thumb filename for an original: `<stem>_thumb.jpg`."""
    return os.path.splitext(name)[0] + THUMB_SUFFIX


def _resolve_thumb_names(names):
    """Map each original filename -> a unique thumb filename.

    Stripping the extension is not injective: `IMG_1.jpg` and `IMG_1.JPG` are
    distinct files on a case-sensitive filesystem but both reduce to
    `IMG_1_thumb.jpg`. They would then share a single thumbnail, and the mtime
    freshness check would let the second photo silently adopt the first one's
    image. Where a plain name is contested, fold the extension into the stem;
    uncontested names keep the plain form so existing thumbnails stay valid.
    """
    claimed = {}
    for name in names:
        claimed.setdefault(_thumb_name(name), []).append(name)

    resolved = {}
    for thumb, owners in claimed.items():
        if len(owners) == 1:
            resolved[owners[0]] = thumb
            continue
        for name in owners:
            stem, ext = os.path.splitext(name)
            resolved[name] = "{}_{}{}".format(stem, ext.lstrip("."), THUMB_SUFFIX)
    return resolved


def _is_thumb(name):
    return name.lower().endswith(THUMB_SUFFIX)


def _ensure_thumb(full_path, thumb, log):
    """Create the thumb if missing or stale. Returns True if a thumb now exists."""
    try:
        if os.path.exists(thumb) and os.path.getmtime(thumb) >= os.path.getmtime(full_path):
            return True
    except OSError:
        pass
    try:
        from PIL import Image
    except ImportError:
        return False
    try:
        with Image.open(full_path) as im:
            im = im.convert("RGB")
            w, h = im.size
            if w > THUMB_WIDTH:
                new_h = int(h * (THUMB_WIDTH / w))
                im = im.resize((THUMB_WIDTH, new_h), Image.LANCZOS)
            im.save(thumb, "JPEG", quality=THUMB_QUALITY, optimize=True)
        return True
    except Exception as e:
        log(f"[gen] !! thumb {os.path.basename(full_path)}: {e}")
        return False


def _owner_dirs(photos_dir):
    """Immediate subdirectories of the photos root, one per account slug.

    Loose files at the root are also returned, under the empty slug. Those
    only exist on installs that predate the per-account layout; they still
    get listed so an incomplete migration degrades to "photos show up
    unattributed" rather than "photos vanish".
    """
    dirs = []
    if any(
        not _is_thumb(n) and n.lower().endswith(IMAGE_EXTS)
        and os.path.isfile(os.path.join(photos_dir, n))
        for n in os.listdir(photos_dir)
    ):
        dirs.append(("", photos_dir))
    for name in sorted(os.listdir(photos_dir)):
        full = os.path.join(photos_dir, name)
        if os.path.isdir(full) and not name.startswith("."):
            dirs.append((name, full))
    return dirs


def _scan_dir(slug, dir_path, owner_label, have_pillow, log):
    """Build entries for one account directory."""
    if have_pillow:
        _convert_heic(dir_path, log)

    originals = [
        name for name in sorted(os.listdir(dir_path))
        if not _is_thumb(name)
        and name.lower().endswith(IMAGE_EXTS)
        and os.path.isfile(os.path.join(dir_path, name))
    ]
    thumb_names = _resolve_thumb_names(originals)

    # URLs keep the slug segment so two accounts can hold identically named
    # files (IMG_0001.JPG off two different phones) without colliding.
    url_base = f"{URL_PREFIX}/{slug}" if slug else URL_PREFIX

    entries = []
    for name in originals:
        full = os.path.join(dir_path, name)
        try:
            mtime = os.path.getmtime(full)
        except OSError:
            continue
        thumb_name = thumb_names[name]
        thumb_ok = (
            _ensure_thumb(full, os.path.join(dir_path, thumb_name), log)
            if have_pillow else False
        )
        entries.append({
            "name":  name,
            "full":  f"{url_base}/{name}",
            "thumb": f"{url_base}/{thumb_name}" if thumb_ok else f"{url_base}/{name}",
            "mtime": mtime,
            "iso":   datetime.datetime.fromtimestamp(mtime).isoformat(timespec="seconds"),
            "group": datetime.datetime.fromtimestamp(mtime).strftime("%Y-%m"),
            "owner": slug,
            "owner_label": owner_label,
        })
    return entries


def run(photos_dir=PHOTOS_DIR_DEFAULT, list_path=LIST_PATH_DEFAULT, log=print,
        accounts=None):
    """Generate `_image_list.json` across every account. Returns 0 on success.

    Photos live in `photos_dir/<slug>/`. Entries from all accounts are merged
    into one list sorted newest-first, each tagged with `owner`/`owner_label`
    so the gallery and slideshow can attribute them.
    """
    if not os.path.isdir(photos_dir):
        log(f"[gen] !! photos_dir missing: {photos_dir}")
        return 2

    have_pillow = _ensure_pillow(log)
    if have_pillow:
        _ensure_heif(log)

    labels = {a.slug: a.label for a in (accounts or [])}

    entries = []
    per_owner = {}
    for slug, dir_path in _owner_dirs(photos_dir):
        # Unknown slugs (an account removed from config, or the pre-migration
        # root) still render; we just fall back to a readable label instead of
        # dropping the photos.
        owner_label = labels.get(slug) or (slug.replace("_", " ") if slug else "unknown")
        found = _scan_dir(slug, dir_path, owner_label, have_pillow, log)
        if found or slug in labels:
            per_owner[slug or "(root)"] = len(found)
        entries.extend(found)

    # Newest first.
    entries.sort(key=lambda e: e["mtime"], reverse=True)

    # Back-compat: the old slideshow-card.js reads `data.images` as a flat list
    # of URL strings. Keep that key for the slideshow, add `photos` for the
    # new gallery.
    payload = {
        "version":   3,
        "generated": datetime.datetime.now().isoformat(timespec="seconds"),
        "count":     len(entries),
        "owners":    [
            {"slug": s, "label": labels.get(s) or s.replace("_", " "), "count": n}
            for s, n in sorted(per_owner.items(), key=lambda kv: -kv[1])
        ],
        "images":    [e["full"] for e in entries],
        "photos":    entries,
    }

    os.makedirs(os.path.dirname(list_path), exist_ok=True)
    tmp = list_path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, list_path)
    summary = ", ".join(f"{s}={n}" for s, n in per_owner.items()) or "no accounts"
    log(f"[gen] wrote {len(entries)} entries to {list_path} ({summary})")
    return 0


def main(argv):
    photos = argv[1] if len(argv) > 1 else PHOTOS_DIR_DEFAULT
    listp  = argv[2] if len(argv) > 2 else LIST_PATH_DEFAULT
    # Load accounts so an ad-hoc run still attributes photos correctly; a bare
    # run outside the add-on (no options.json) just yields slug-derived labels.
    try:
        from ..accounts import load as load_accounts
        accts = load_accounts()
    except Exception:
        accts = []
    return run(photos, listp, log=print, accounts=accts)


if __name__ == "__main__":
    sys.exit(main(sys.argv))

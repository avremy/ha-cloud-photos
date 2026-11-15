#!/command/with-contenv bash
set -e

echo "[cloud-photos] starting…"

# Token plumbing (supports both old and new supervisor naming)
if [ -z "${SUPERVISOR_TOKEN:-}" ] && [ -n "${HASSIO_TOKEN:-}" ]; then
  export SUPERVISOR_TOKEN="$HASSIO_TOKEN"
fi
[ -n "${SUPERVISOR_TOKEN:-}" ] && echo "[cloud-photos] SUPERVISOR_TOKEN: set" || echo "[cloud-photos] SUPERVISOR_TOKEN: MISSING"

# Mirror the token into /run/s6/container_environment so /config/scripts/update_all.sh
# still works unchanged.
mkdir -p /run/s6/container_environment
if [ -n "${SUPERVISOR_TOKEN:-}" ] && [ ! -s /run/s6/container_environment/SUPERVISOR_TOKEN ]; then
  printf '%s' "$SUPERVISOR_TOKEN" > /run/s6/container_environment/SUPERVISOR_TOKEN
fi

# Accounts are a list now, so they are read directly from /data/options.json by
# cloud_photos.accounts rather than flattened into env vars here. Just report
# what we can see so a misconfigured options block is obvious in the boot log.
if [ -f /data/options.json ]; then
  n_accounts="$(jq -r '(.accounts // []) | map(select(.username != null and .username != "")) | length' /data/options.json)"
  if [ "$n_accounts" = "0" ] && [ -n "$(jq -r '.icloud_username // ""' /data/options.json)" ]; then
    # Pre-0.4.0 single-account options; cloud_photos.accounts folds these in.
    echo "[cloud-photos] legacy single-account config detected — will be migrated in-process"
    export ICLOUD_USERNAME="$(jq -r '.icloud_username // ""' /data/options.json)"
    export ICLOUD_ALBUM="$(jq -r '.icloud_album // "Slideshow"' /data/options.json)"
  else
    echo "[cloud-photos] accounts configured: ${n_accounts}"
    jq -r '(.accounts // [])[] | "[cloud-photos]   - \(.username // "?") album=\(.album // "Slideshow")"' /data/options.json
  fi
fi

mkdir -p /config/www /config/.slideshow_triggers /config/www/cloud_photos /config/www/cloud_photos/photos /config/.icloudpd_config

cd /opt
exec python3 -m cloud_photos.server

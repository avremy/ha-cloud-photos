"""Cloud Photos — Home Assistant add-on that syncs photos from cloud providers
and serves them as a slideshow + gallery."""
import os

# Supervisor passes the add-on's config.yaml `version` as the BUILD_VERSION
# build arg; the Dockerfile exposes it as CLOUD_PHOTOS_VERSION.
__version__ = os.environ.get("CLOUD_PHOTOS_VERSION") or "dev"

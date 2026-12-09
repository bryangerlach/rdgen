"""RustDesk versions built from the official GitHub releases.

The version dropdown used to be a hand-maintained list, which meant every
RustDesk release needed a code change here.  It is now built from
https://github.com/rustdesk/rustdesk/releases (cached for an hour), so new
releases appear automatically.

Rules:

* only releases of 1.5.0 or newer are listed;
* entries GitHub marks as "prerelease" are labelled as pre-releases;
* "master" stays available as the nightly development build;
* the default is always the newest stable (non-prerelease) release.
"""
import logging
import re

import requests
from django.core.cache import cache

logger = logging.getLogger(__name__)

RELEASES_URL = 'https://api.github.com/repos/rustdesk/rustdesk/releases'
MASTER = 'master'
MIN_VERSION = (1, 5, 0)

CACHE_KEY = 'rustdesk_release_versions'
CACHE_TIMEOUT = 60 * 60          # refresh the list at most once an hour
FAILURE_CACHE_TIMEOUT = 5 * 60   # retry a failed refresh after five minutes
REQUEST_TIMEOUT = 5

# Used only when GitHub cannot be reached and nothing has been cached yet.
# Every tag here is still published, so these stay buildable.
FALLBACK_VERSIONS = [
    ('1.5.5', True),
    ('1.5.4', False),
    ('1.5.3', False),
    ('1.5.1', False),
    ('1.5.0', False),
]

# Release tags look like "1.5.4" or "1.5.0-beta.1"; non-version tags such as
# "nightly" and "fdroid-version" do not match.
_VERSION_RE = re.compile(r'^(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$')

# Last successful result in this process, so a GitHub outage falls back to a
# recent list instead of the hard-coded one.
_last_good = None


def _parse_version(tag):
    """Return (major, minor, patch) for a release tag, or None."""
    match = _VERSION_RE.match((tag or '').strip())
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


def _fetch_versions():
    """Fetch and filter the official releases, newest first.

    Returns a list of ``(tag, is_prerelease)`` tuples.
    """
    response = requests.get(
        RELEASES_URL,
        params={'per_page': 100},
        headers={'Accept': 'application/vnd.github+json'},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()

    versions = []
    seen = set()
    for release in response.json():
        tag = (release.get('tag_name') or '').strip()
        parsed = _parse_version(tag)
        if release.get('draft') or tag in seen:
            continue
        if parsed is None or parsed < MIN_VERSION:
            continue
        seen.add(tag)
        versions.append((tag, bool(release.get('prerelease'))))

    # Highest version first; a stable release wins over a pre-release of the
    # same base version (e.g. 1.5.0 before 1.5.0-beta.1).
    versions.sort(key=lambda item: (_parse_version(item[0]), not item[1]), reverse=True)
    return versions


def get_release_versions():
    """Return ``[(tag, is_prerelease)]`` for supported releases, newest first."""
    global _last_good

    versions = cache.get(CACHE_KEY)
    if versions:
        return versions

    try:
        versions = _fetch_versions()
        if not versions:
            raise ValueError('GitHub returned no usable release versions')
    except Exception as exc:
        logger.warning('Could not fetch RustDesk releases: %s', exc)
        versions = list(_last_good or FALLBACK_VERSIONS)
        cache.set(CACHE_KEY, versions, FAILURE_CACHE_TIMEOUT)
        return versions

    _last_good = versions
    cache.set(CACHE_KEY, versions, CACHE_TIMEOUT)
    return versions


def version_choices():
    """Choices for the version picker: master first, then releases."""
    choices = [(MASTER, 'master (nightly build)')]
    for tag, prerelease in get_release_versions():
        label = f'{tag} (pre-release)' if prerelease else tag
        choices.append((tag, label))
    return choices


def is_supported_version(value):
    """True for master or an official release tag of 1.5.0 or newer.

    This is deliberately based on the tag shape rather than the cached list,
    so a submission stays valid if the release lookup was stale or
    unavailable when the page was rendered.
    """
    if not isinstance(value, str):
        return False
    value = value.strip()
    if value == MASTER:
        return True
    parsed = _parse_version(value)
    return parsed is not None and parsed >= MIN_VERSION


def latest_release_version():
    """Newest stable release tag (never a pre-release or master)."""
    versions = get_release_versions()
    for tag, prerelease in versions:
        if not prerelease:
            return tag
    # Every known release is a pre-release; still better than no default.
    return versions[0][0] if versions else '1.5.4'

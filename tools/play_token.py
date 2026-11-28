#!/usr/bin/env python3
"""Mint a short-lived Play Developer API access token for the listing tools.

The listing tools need a bearer token scoped to `androidpublisher`. Rather than
make everyone hand-export one, this resolves the service-account key itself, in
this order:

  1. PLAY_ACCESS_TOKEN / TH_TOKEN already in the environment -> passed through
  2. PLAY_SERVICE_ACCOUNT_JSON -- the same secret CI uses. Either the JSON text
     itself or a path to it.
  3. GOOGLE_APPLICATION_CREDENTIALS. A directory is accepted and searched for a
     single *.json key, because that variable is easy to point one level off.
  4. play-service-account.json in the repo root (git-ignored), for local work.
  5. `gcloud auth print-access-token`, which works in CI where the auth action
     has already pointed gcloud at the key. Note that gcloud's --account flag
     selects an already-signed-in user; it does not impersonate a service
     account, which is why the key routes above come first.

The token goes to stdout and nothing else does, so `$(python tools/play_token.py)`
is safe to use. Diagnostics go to stderr. Exit status is 0 with a token and 2
without one, matching the "could not run" status the listing check reports.
"""
import glob
import os
import shutil
import subprocess
import sys

SCOPES = "https://www.googleapis.com/auth/androidpublisher"
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL_KEY = os.path.join(BASE, "play-service-account.json")

TOKEN_VARS = ("PLAY_ACCESS_TOKEN", "TH_TOKEN")


def _single_json_in(folder):
    """A directory is only usable if exactly one key sits in it."""
    found = sorted(glob.glob(os.path.join(folder, "*.json")))
    if not found:
        return None, "%s is a directory with no *.json key in it" % folder
    if len(found) > 1:
        names = ", ".join(os.path.basename(p) for p in found)
        return None, "%s holds several keys (%s); point at the one to use" % (folder, names)
    return found[0], None


def _key_path():
    """Return (path, inline_info, error) for the first usable credential source."""
    raw = os.environ.get("PLAY_SERVICE_ACCOUNT_JSON")
    if raw and raw.strip():
        text = raw.strip()
        if text.startswith("{"):
            return None, text, None
        if os.path.isdir(text):
            path, error = _single_json_in(text)
            return path, None, error
        if not os.path.exists(text):
            return None, None, "PLAY_SERVICE_ACCOUNT_JSON points at a missing file: %s" % text
        return text, None, None

    for candidate in (os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"), LOCAL_KEY):
        if not candidate:
            continue
        if os.path.isdir(candidate):
            # A directory here is ambiguous only if it holds more than one key;
            # otherwise the single key inside is clearly what was meant.
            path, error = _single_json_in(candidate)
            if path:
                return path, None, None
            return None, None, error
        if os.path.exists(candidate):
            return candidate, None, None

    return None, None, None


def _from_key(path, info):
    try:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account
    except ImportError:
        return None, "google-auth is not installed (pip install google-auth)"

    try:
        if info is not None:
            creds = service_account.Credentials.from_service_account_info(info, scopes=[SCOPES])
        else:
            creds = service_account.Credentials.from_service_account_file(path, scopes=[SCOPES])
        creds.refresh(Request())
    except Exception as error:  # a malformed or revoked key must not look like drift
        return None, "could not use the service-account key (%s): %s" % (
            path or "inline JSON",
            error,
        )
    if not creds.token:
        return None, "the service account returned no access token"
    return creds.token, None


def _from_gcloud():
    # shutil.which resolves gcloud.cmd on Windows; a bare name does not spawn there.
    executable = shutil.which("gcloud")
    if not executable:
        return None, "gcloud is not on PATH"
    try:
        result = subprocess.run(
            [executable, "auth", "print-access-token", "--scopes=" + SCOPES],
            capture_output=True,
            text=True,
            # Bounded: an unauthenticated gcloud can sit waiting for a login
            # prompt, and a credential lookup must never stall a release.
            timeout=45,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return None, "gcloud is unavailable (%s)" % error
    token = (result.stdout or "").strip()
    if result.returncode == 0 and token:
        return token, None
    detail = (result.stderr or "").strip().splitlines()
    return None, "gcloud returned no token" + (": " + detail[0] if detail else "")


def get_token():
    """Return (token, error). error explains why there is no token."""
    for name in TOKEN_VARS:
        value = os.environ.get(name)
        if value:
            return value.strip(), None

    path, info, error = _key_path()
    if error:
        return None, error
    if path or info is not None:
        return _from_key(path, info)

    return _from_gcloud()


def main():
    token, error = get_token()
    if not token:
        print("could not mint a Play token: " + (error or "no credential source found"), file=sys.stderr)
        print(
            "set PLAY_SERVICE_ACCOUNT_JSON to the service-account key, or leave "
            "GOOGLE_APPLICATION_CREDENTIALS pointing at it",
            file=sys.stderr,
        )
        return 2
    print(token)
    return 0


if __name__ == "__main__":
    sys.exit(main())

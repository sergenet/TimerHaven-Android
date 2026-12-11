#!/usr/bin/env python3
"""Compare the fastlane store listings with what is live on Google Play.

The generator in write_store_listings.py decides what the copy should be; this
script answers the other question: is Play still serving exactly that copy?
It opens a read-only Edit, reads each listing, and deletes the Edit again, so
nothing is changed or submitted for review.

Authentication is the same Play Developer API route the listings are published
with. The token is resolved automatically from the service-account key (see
tools/play_token.py for the search order), so normally this is just:

    python tools/check_store_listings.py

To supply a token you already hold, export it and this script uses it instead:

    export PLAY_ACCESS_TOKEN=$(python tools/play_token.py)
    python tools/check_store_listings.py

Each drifting locale lists every line that differs (repo text against live
text), capped at 12 lines per field so a full rewrite stays readable. Pass
--json for the same findings as one JSON document (every differing line, no
cap) so a script or CI summary can consume it.

Exit status is 0 when every locale matches, 1 when anything has drifted, and 2
when the check could not run at all: no token, a rejected token, or Play being
unavailable. This script is what .github/workflows/store-listings-drift.yml
runs daily, so the distinction matters: neither a rejected token nor a Play
outage may look like drift.
"""
import argparse
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request

PACKAGE = "com.sergenet.TimerHavenApp"
BASE = "https://androidpublisher.googleapis.com/androidpublisher/v3/applications/" + PACKAGE
META = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "fastlane",
    "metadata",
    "android",
)

# fastlane folder -> Play locale code
LOCALES = {
    "en-US": "en-US",
    "de": "de-DE",
    "es": "es-ES",
    "fr": "fr-FR",
    "ru": "ru-RU",
    "ar": "ar",
    "el": "el-GR",
}

FIELDS = (
    ("title", "title", "title.txt"),
    ("shortDescription", "short_description", "short_description.txt"),
    ("fullDescription", "full_description", "full_description.txt"),
)


# Play answers 503 (and the odd 429) during its own outages. A run on
# 2026-12-10 died on one and the report blamed PLAY_SERVICE_ACCOUNT_JSON, which
# was wrong: only 401/403 mean the credential is the problem. The transient
# statuses are retried a few times before the run gives up on them.
TRANSIENT_STATUS = (429, 500, 502, 503, 504)
AUTH_STATUS = (401, 403)
ATTEMPTS = 4
BACKOFF_SECONDS = (2, 5, 10)


def call(token, url, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(ATTEMPTS):
        last = attempt == ATTEMPTS - 1
        request = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request) as response:
                raw = response.read()
                return response.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as error:
            if last or error.code not in TRANSIENT_STATUS:
                raise
        except urllib.error.URLError:
            if last:
                raise
        time.sleep(BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)])


def read_expected(folder, filename):
    path = os.path.join(META, folder, filename)
    with io.open(path, encoding="utf-8") as handle:
        return handle.read().strip()


def describe_http_error(error):
    """Turn a Play API failure into one line that says what went wrong."""
    detail = ""
    try:
        payload = json.loads(error.read() or b"{}")
        detail = (payload.get("error") or {}).get("message", "")
    except (ValueError, OSError, AttributeError):
        detail = ""
    message = "Play rejected the request: HTTP %d %s" % (error.code, error.reason)
    return message + (" - " + detail if detail else "")


def resolve_token():
    """Return (token, error), using tools/play_token.py so no export is needed."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        from play_token import get_token
    except ImportError as error:
        return None, "could not load tools/play_token.py: %s" % error
    return get_token()


def report_unavailable(args, code, message):
    """Exit 2: nothing was compared, so this is not a drift result."""
    if args.json:
        print(json.dumps({"error": code, "message": message}, ensure_ascii=False))
    else:
        print("error: " + message, file=sys.stderr)
    return 2

# A whole-description rewrite would otherwise bury the report, so list the
# differing lines and say how many were left out.
MAX_DIFF_LINES = 12
LINE_WIDTH = 100


def diff_lines(expected, actual):
    """Return every line that differs, as dicts with 1-based line numbers."""
    expected_lines = expected.splitlines()
    actual_lines = actual.splitlines()
    differing = []
    for index in range(max(len(expected_lines), len(actual_lines))):
        left = expected_lines[index] if index < len(expected_lines) else "<missing>"
        right = actual_lines[index] if index < len(actual_lines) else "<missing>"
        if left != right:
            differing.append({"line": index + 1, "repo": left, "live": right})
    return differing


def check_listings(token):
    """Compare every locale against the live listing and return the findings."""
    _, edit = call(token, BASE + "/edits", method="POST", body={})
    edit_id = edit["id"]
    results = []
    try:
        for folder, locale in LOCALES.items():
            _, listing = call(token, BASE + "/edits/" + edit_id + "/listings/" + locale)
            fields = []
            for api_key, label, filename in FIELDS:
                expected = read_expected(folder, filename)
                actual = listing.get(api_key, "").strip()
                if expected == actual:
                    continue
                differing = diff_lines(expected, actual)
                fields.append(
                    {
                        "field": api_key,
                        "label": label,
                        "repo_length": len(expected),
                        "live_length": len(actual),
                        "differing_lines": len(differing),
                        "same_lines": not differing,
                        "lines": differing,
                    }
                )
            results.append(
                {
                    "locale": locale,
                    "folder": folder,
                    "status": "DRIFT" if fields else "MATCH",
                    "fields": fields,
                }
            )
    finally:
        call(token, BASE + "/edits/" + edit_id, method="DELETE")
    return results


def describe_field(field):
    """Render one drifting field for the console report."""
    if field["same_lines"]:
        return [
            "%s: same lines, text differs (%d vs %d chars)"
            % (field["label"], field["repo_length"], field["live_length"])
        ]
    lines = [
        "%s: %d differing line%s"
        % (field["label"], field["differing_lines"], "" if field["differing_lines"] == 1 else "s")
    ]
    for item in field["lines"][:MAX_DIFF_LINES]:
        lines.append("  line %d repo: %s" % (item["line"], item["repo"][:LINE_WIDTH]))
        lines.append("  line %d live: %s" % (item["line"], item["live"][:LINE_WIDTH]))
    if field["differing_lines"] > MAX_DIFF_LINES:
        lines.append("  ... and %d more differing lines" % (field["differing_lines"] - MAX_DIFF_LINES))
    return lines


def print_report(results):
    for entry in results:
        print("%-6s %-6s %s" % (entry["locale"], entry["folder"], entry["status"]))
        for field in entry["fields"]:
            for line in describe_field(field):
                print("       " + line)

    drifted = [entry["locale"] for entry in results if entry["status"] == "DRIFT"]
    if drifted:
        print("\n%d of %d listings drifted from fastlane: %s" % (len(drifted), len(results), ", ".join(drifted)))
    else:
        print("\nall %d listings match fastlane" % len(results))


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Compare the fastlane store listings with what is live on Google Play."
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the findings as a JSON document instead of the console report",
    )
    args = parser.parse_args(argv)

    token, token_error = resolve_token()
    if not token:
        return report_unavailable(
            args,
            "missing_token",
            token_error or "no Play credential available (see tools/play_token.py)",
        )

    try:
        results = check_listings(token)
    except urllib.error.HTTPError as error:
        if error.code in AUTH_STATUS:
            return report_unavailable(args, "play_rejected", describe_http_error(error))
        note = " after %d attempts" % ATTEMPTS if error.code in TRANSIENT_STATUS else ""
        return report_unavailable(args, "play_unavailable", describe_http_error(error) + note)
    except urllib.error.URLError as error:
        return report_unavailable(
            args,
            "play_unreachable",
            "cannot reach the Play API after %d attempts: %s" % (ATTEMPTS, error.reason),
        )
    drifted = [entry["locale"] for entry in results if entry["status"] == "DRIFT"]

    if args.json:
        print(
            json.dumps(
                {
                    "package": PACKAGE,
                    "checked": len(results),
                    "match": not drifted,
                    "drifted": drifted,
                    "listings": results,
                },
                ensure_ascii=False,
                indent=1,
            )
        )
    else:
        print_report(results)

    return 1 if drifted else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""build_assets.py - regenerate the Android app's asset tree from the website.

This is a thin entry point. The link and asset rules - article repointing, the
-en twin for bare tool pages, root-relative rewriting, the fetch shim, data
refresh - live in one shared generator, vendored here verbatim as
tools/app_payload.py and kept canonical in the website repo
(scripts/build_app_payload.py). The iOS payload runs the same file, so a fix to
the rules cannot land on one app and miss the other.

app/src/main/assets is a merge target, not a fresh directory: it also holds the
app's own files (native-timer.js, the app-articles pages, native shell assets),
so pages the walk does not reach are pruned while everything else is left alone.

Usage:
    python tools/build_assets.py [--dry-run] [--src PATH] [--out PATH] [--verbose]
"""

import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
OUT = os.path.join(APP, 'app', 'src', 'main', 'assets')
SHARED = os.path.join(HERE, 'app_payload.py')


def load_shared():
    if not os.path.isfile(SHARED):
        raise SystemExit('shared generator missing: %s' % SHARED)
    spec = importlib.util.spec_from_file_location('app_payload', SHARED)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def find_source(argv):
    """The website checkout, resolved relative to this file - never hardcoded."""
    for i, arg in enumerate(argv):
        if arg.startswith('--src='):
            return os.path.abspath(arg.split('=', 1)[1])
        if arg == '--src' and i + 1 < len(argv):
            return os.path.abspath(argv[i + 1])
    candidates = [
        os.path.join(os.path.dirname(os.path.dirname(APP)), 'TimerHaven-Website', 'TimerHavenWebsite'),
        os.path.join(os.path.dirname(APP), 'TimerHaven-Website', 'TimerHavenWebsite'),
    ]
    for candidate in candidates:
        if os.path.isdir(candidate):
            return candidate
    raise SystemExit('website checkout not found; pass --src=PATH')


def find_out(argv):
    for i, arg in enumerate(argv):
        if arg.startswith('--out='):
            return os.path.abspath(arg.split('=', 1)[1])
        if arg == '--out' and i + 1 < len(argv):
            return os.path.abspath(argv[i + 1])
    return OUT


def main(argv):
    module = load_shared()
    module.run('android',
               find_source(argv),
               find_out(argv),
               dry='--dry-run' in argv,
               verbose='--verbose' in argv)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

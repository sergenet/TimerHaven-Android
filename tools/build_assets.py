#!/usr/bin/env python3
"""build_assets.py - regenerate the app's HTML asset tree from the website.

app/src/main/assets has been a hand-edited copy of the website, and it rotted in
three predictable ways: pages were renamed on the site but not here (pomodoro/ ->
pomodoro-timer/), links used root-relative paths ("/assets/css/x.css") which the
WebView cannot resolve, because it serves pages from file:///android_asset/ with no
path remapping, and stray working copies ("- Copy", "- debug", "-test", ".bak")
accumulated alongside the real ones.

Rewriting those refs by hand only re-rots on the next content change, so they are
rewritten here, at generation time, exactly like scripts/build-app-bundle.js does
for the iOS payload. The walk starts at the pages the app opens - index.html, the
language homes and the 16 tools in all seven languages - and pulls in only what
those pages can reach. Blog posts, how-to articles and recommendations are never
bundled: links to them point at app-articles*.html, which explains that the
reading lives on timerhaven.com.

Only .html files are regenerated. Everything else in assets/ (native-timer.js,
world-cities.json, tool-toolbar.js and the rest of the app's own files) is left
untouched; assets the pages need are copied in when they are missing.

Usage:
    python tools/build_assets.py [--dry-run] [--src PATH] [--verbose]
"""
import os
import re
import shutil
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
OUT = os.path.join(APP, 'app', 'src', 'main', 'assets')

DRY = '--dry-run' in sys.argv
VERBOSE = '--verbose' in sys.argv

LANGS = ['ar', 'de', 'el', 'es', 'fr', 'ru']

# Tools the app offers, matching TOOL_CATALOG in ToolCatalog.kt. 'alarm' is the
# only tool whose English page is not an -en twin: alarm-en.html never existed.
TOOLS = ['alarm', 'calendar', 'clipboard-manager', 'countdown', 'currency', 'focus-music',
         'habit-tracker', 'meeting-planner', 'notes', 'password-generator', 'pomodoro',
         'stopwatch', 'timer', 'unit-converter', 'weather', 'world-clock']
NO_EN_TWIN = {'alarm'}

# Utility pages, opened from the WebView menu rather than linked from a tool.
UTILITY = ['privacy.html', 'contact.html', 'support.html', 'terms.html']

# App-only pages. They exist only in the app and are kept as checked-in files;
# article links inside bundled pages are repointed at them.
APP_ONLY = ['app-articles.html'] + ['app-articles-%s.html' % l for l in LANGS]

THIRD_PARTY_RE = re.compile(
    r'googletagmanager|googlesyndication|adsbygoogle|dataLayer|gtag\s*\(|'
    r'assets/js/consent\.js|__timerhaven_ad_client|ca-pub-\d+', re.I)
WEBSITE_ONLY_RE = re.compile(
    r'/manifests/[^"\']+|/assets/css/install\.css|/assets/js/install\.js|'
    r'/assets/icons/[^"\']+|/assets/images/(?:social-share-image|[a-z-]+-share-image|app-icon)\.webp|'
    r'/assets/css/tool-directory\.css|/assets/js/tool-directory\.js', re.I)

ATTR_RE = re.compile(r'(?P<lead>\b(?:href|src)\s*=\s*)(?P<q>["\'])(?P<url>[^"\']*)(?P=q)', re.I)
SRCSET_RE = re.compile(r'(?P<lead>\b(?:srcset|imagesrcset)\s*=\s*)(?P<q>["\'])(?P<list>[^"\']*)(?P=q)', re.I)
HREFLANG_ALT_RE = re.compile(r'<link[^>]*\bhreflang=[^>]*>\s*', re.I)
CANONICAL_RE = re.compile(r'<link[^>]*\brel=["\']canonical["\'][^>]*>\s*', re.I)

SUFFIX_RE = re.compile(r'-(ar|de|el|es|fr|ru)\.html$')


def find_source():
    """The website checkout, resolved relative to this file - never hardcoded."""
    for arg in sys.argv[1:]:
        if arg.startswith('--src='):
            return os.path.abspath(arg.split('=', 1)[1])
    candidates = [
        os.path.join(os.path.dirname(os.path.dirname(APP)), 'TimerHaven-Website', 'TimerHavenWebsite'),
        os.path.join(os.path.dirname(APP), 'TimerHaven-Website', 'TimerHavenWebsite'),
    ]
    for c in candidates:
        if os.path.isdir(c):
            return c
    raise SystemExit('website checkout not found; pass --src=PATH')


SRC = find_source()

copied = []
unresolved = []
stale = []


def lang_of(rel):
    head = rel.split('/')[0]
    if '/' in rel and head in LANGS:
        return head
    m = SUFFIX_RE.search(rel)
    if m:
        return m.group(1)
    return 'en'


def articles_page(rel):
    return 'app-articles%s.html' % ('' if lang_of(rel) == 'en' else '-' + lang_of(rel))


def is_article(target):
    """Content that belongs to the website, not the app."""
    return bool(re.search(r'(^|/)blog/', target)
                or target.startswith('recommendations/')
                or re.search(r'-(how-to|tips)\.html$', target))


def resolve(page, url):
    """Site-root-relative target for a ref on `page`, or None if not local."""
    if not url or url.startswith('#'):
        return None
    if re.match(r'^(?:[a-z]+:)?//', url, re.I):
        return None
    if re.match(r'^(?:data|mailto|tel|javascript|blob):', url, re.I):
        return None
    cut = min([i for i in (url.find('#'), url.find('?')) if i != -1], default=-1)
    pathpart = urllib.parse.unquote(url if cut == -1 else url[:cut])
    if not pathpart:
        return None
    if pathpart in ('/', ''):
        return 'index.html'          # "href=/" means the home page, not the device root
    if pathpart.startswith('/'):
        return pathpart.lstrip('/')
    return os.path.normpath(os.path.join(os.path.dirname(page), pathpart)).replace(os.sep, '/')


def tail_of(url):
    cut = min([i for i in (url.find('#'), url.find('?')) if i != -1], default=-1)
    return '' if cut == -1 else url[cut:]


def out_path(rel):
    return os.path.join(OUT, rel.replace('/', os.sep))


def src_path(rel):
    return os.path.join(SRC, rel.replace('/', os.sep))


def available(rel):
    """Will this target exist in the app after the build?"""
    return os.path.isfile(src_path(rel)) or os.path.isfile(out_path(rel))


def relative_to(page, target):
    d = os.path.dirname(page)
    return os.path.relpath(target, d if d else '.').replace(os.sep, '/')


def strip_website_only(text):
    """Drop tags that only mean something on timerhaven.com."""
    text = re.sub(r'<script\b[\s\S]*?</script>', lambda m: '' if THIRD_PARTY_RE.search(m.group(0)) else m.group(0), text, flags=re.I)
    text = re.sub(r'<ins\b[^>]*adsbygoogle[^>]*>[\s\S]*?</ins>\s*', '', text, flags=re.I)
    text = re.sub(r'<script\b[^>]*>\s*</script>', lambda m: '' if WEBSITE_ONLY_RE.search(m.group(0)) else m.group(0), text, flags=re.I)
    text = re.sub(r'<link\b[^>]*>', lambda m: '' if WEBSITE_ONLY_RE.search(m.group(0)) else m.group(0), text, flags=re.I)
    # Canonical and hreflang describe the website's URL space. Inside the app the
    # pages are local files, so the annotations would only advertise copies the
    # app does not serve.
    text = HREFLANG_ALT_RE.sub('', text)
    text = CANONICAL_RE.sub('', text)
    return text


def rewrite_refs(text, page):
    """Make every local ref app-safe: relative, and pointed at content we ship."""

    def one(url):
        target = resolve(page, url)
        if target is None:
            return None
        tail = tail_of(url)
        if is_article(target):
            return relative_to(page, articles_page(page)) + tail
        if not target.endswith('.html'):
            # Root-relative asset paths are meaningless under file:///android_asset.
            if url.startswith('/') and available(target):
                return relative_to(page, target) + tail
            return None
        if re.match(r'^(%s)/index\.html$' % '|'.join(LANGS), target):
            lang = target.split('/')[0]
            if available('index-%s.html' % lang):
                return relative_to(page, 'index-%s.html' % lang) + tail
        if url.startswith('/') and available(target):
            return relative_to(page, target) + tail
        return None

    def attr(m):
        new = one(m.group('url'))
        return m.group(0) if new is None else m.group('lead') + m.group('q') + new + m.group('q')

    def srcset(m):
        parts = []
        for part in m.group('list').split(','):
            mm = re.match(r'^(\s*)(\S+)([\s\S]*)$', part)
            if not mm:
                parts.append(part)
                continue
            new = one(mm.group(2))
            parts.append(mm.group(1) + (mm.group(2) if new is None else new) + mm.group(3))
        return m.group('lead') + m.group('q') + ','.join(parts) + m.group('q')

    text = ATTR_RE.sub(attr, text)
    return SRCSET_RE.sub(srcset, text)


def extract_refs(text):
    refs = []
    for m in ATTR_RE.finditer(text):
        refs.append(m.group('url'))
    for m in SRCSET_RE.finditer(text):
        for part in m.group('list').split(','):
            url = part.strip().split()[0] if part.strip() else ''
            if url:
                refs.append(url)
    for m in re.finditer(r'url\(\s*[\'"]?([^\'")]+)[\'"]?\s*\)', text, re.I):
        refs.append(m.group(1))
    return refs


queue = []


def want(rel):
    if rel in queue:
        return
    if not available(rel):
        unresolved.append(rel)
        return
    queue.append(rel)


def bundle(src_rel):
    """Copy one HTML page (transformed) and pull in everything it references."""
    target = PAGE_SOURCE.get(src_rel, src_rel)
    if not os.path.isfile(src_path(target)):
        return                                # app-only page (app-articles*): kept as is
    raw = open(src_path(target), encoding='utf-8', errors='replace').read()
    text = rewrite_refs(strip_website_only(raw), src_rel)
    dest = out_path(src_rel)
    if not DRY:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, 'w', encoding='utf-8', newline='') as fh:
            fh.write(text)
    copied.append(src_rel)
    for ref in extract_refs(text):
        nxt = resolve(src_rel, ref)
        if nxt is None:
            continue
        if nxt.endswith('.html'):
            if is_article(nxt):
                continue                      # repointed at app-articles already
            want(nxt)
        elif not os.path.isfile(out_path(nxt)):
            # Asset the page needs and the tree does not have yet.
            if os.path.isfile(src_path(nxt)):
                if VERBOSE:
                    print('  asset', nxt)
                if not DRY:
                    os.makedirs(os.path.dirname(out_path(nxt)), exist_ok=True)
                    shutil.copyfile(src_path(nxt), out_path(nxt))


# The app's privacy link must open a policy that describes the app, as on iOS.
PAGE_SOURCE = {}
if os.path.isfile(src_path('app-privacy.html')):
    PAGE_SOURCE['privacy.html'] = 'app-privacy.html'

entries = ['index.html']
for lang in LANGS:
    entries.append('index-%s.html' % lang)
for tool in TOOLS:
    if tool not in NO_EN_TWIN:
        entries.append('%s-en.html' % tool)
    entries.append('%s.html' % tool)
    for lang in LANGS:
        entries.append('%s-%s.html' % (tool, lang))
entries.extend(UTILITY)

available_entries = [e for e in entries if os.path.isfile(src_path(e))]
missing_entries = [e for e in entries if not os.path.isfile(src_path(e))]

for rel in available_entries:
    want(rel)

i = 0
while i < len(queue):
    bundle(queue[i])
    i += 1

keep = set(queue) | set(APP_ONLY)
for dirpath, _, filenames in os.walk(OUT):
    for name in filenames:
        if not name.endswith('.html'):
            continue
        rel = os.path.relpath(os.path.join(dirpath, name), OUT).replace(os.sep, '/')
        if rel not in keep:
            stale.append(rel)
            if not DRY:
                os.remove(os.path.join(dirpath, name))

# Emptied directories (blog/, recommendations/, ...) are pruned bottom-up so the
# tree matches the pages it actually serves.
if not DRY:
    for dirpath, _, _ in sorted(os.walk(OUT), key=lambda t: -t[0].count(os.sep)):
        if os.path.abspath(dirpath) == os.path.abspath(OUT):
            continue
        try:
            os.rmdir(dirpath)
        except OSError:
            pass

print('%sAndroid asset build' % ('[dry-run] ' if DRY else ''))
print('  source checkout            : %s' % SRC)
print('  pages generated            : %d' % len(copied))
print('  app-only pages kept        : %d' % len([p for p in APP_ONLY if os.path.isfile(out_path(p))]))
print('  stale pages removed        : %d' % len(stale))
print('  entry pages missing from site: %d %s' % (len(missing_entries), missing_entries or ''))
print('  unresolved references      : %d' % len(unresolved))
for u in sorted(set(unresolved))[:15]:
    print('    - %s' % u)
if VERBOSE:
    for s in stale:
        print('  stale', s)

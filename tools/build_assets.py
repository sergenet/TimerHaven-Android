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
import filecmp
import json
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
# Structured data is written for search engines reading timerhaven.com. In a
# local file it is inert, and it is the last place web-root-relative image paths
# survive, so it goes with the canonical and hreflang annotations.
LDJSON_RE = re.compile(r'<script\b[^>]*type=["\']application/ld\+json["\'][^>]*>[\s\S]*?</script>\s*', re.I)

# Root-relative paths written as string literals rather than attributes, e.g.
# fetch('/world-cities.json') or this.src='/assets/images/x.webp'. The attribute
# pass never sees these, and a leading slash resolves against the device root
# under file:///android_asset, so the request fails and the tool quietly falls
# back to a stub list - the city pickers in world clock, weather and meeting
# planner were all degraded this way while their markup looked clean.
LITERAL_RE = re.compile(r'(?P<q>["\'])(?P<url>/(?![/*])[^"\'<>\s]*)(?P=q)')
CSS_URL_RE = re.compile(r'url\(\s*["\']?(/[^"\')]*)["\']?\s*\)', re.I)
# Long-form guide pages in the locale folders (es/task-timer/task-timer-index.html
# and the other 100-odd of them) are articles, like blog posts: they belong on
# the website, and inside the app a link to one lands on app-articles*.html.
GUIDE_RE = re.compile(r'^(?:en|ar|de|el|es|fr|ru)/[a-z0-9-]+/[a-z0-9-]+-index\.html$')
# Guide links held in translation tables rather than attributes. They point at
# the website's articles, so they get the same in-app destination as an <a>.
ARTICLE_LITERAL_RE = re.compile(
    r'(?P<q>["\'])'
    r'(?P<url>[^"\'<>\s]*(?:/[a-z0-9-]+-index|[a-z0-9-]+-(?:how-to|tips)(?:-[a-z]{2})?)\.html)'
    r'(?P=q)')

SUFFIX_RE = re.compile(r'-(ar|de|el|es|fr|ru)\.html$')
# Relative data files the tools fetch at runtime ('world-cities.json',
# 'assets/data/cities.json'). The attribute pass never sees them and LITERAL_RE
# only matches root-relative strings, so they were copied once and never
# refreshed: the app's city list stayed at 474 entries while the site served 490.
DATA_LITERAL_RE = re.compile(r'(?P<q>["\'])(?P<url>(?!/)[^"\'<>\s]*?cities\.json)(?P=q)')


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


ROOT_FILES = set()
for _base in (SRC, OUT):
    try:
        ROOT_FILES.update(n for n in os.listdir(_base) if os.path.isfile(os.path.join(_base, n)))
    except OSError:
        pass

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
                or re.search(r'-(how-to|tips)(?:-[a-z]{2})?\.html$', target)
                or GUIDE_RE.match(target))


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


def en_twin(target):
    """The -en page the website serves for a bare tool page, if there is one.

    .htaccess 301s /weather.html to /weather-en.html. The app has no server to
    redirect, so a link left as weather.html opened a retired variant - and the
    retired variants carry curated stub city lists, which is why the weather and
    meeting planner pickers showed 36 and 33 entries instead of the full list.
    """
    if '/' in target or not target.endswith('.html') or SUFFIX_RE.search(target):
        return None
    stem = target[:-len('.html')]
    if stem not in TOOLS or stem in NO_EN_TWIN:
        return None
    twin = '%s-en.html' % stem
    return twin if available(twin) else None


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
    text = LDJSON_RE.sub('', text)
    # The newsletter form posts to a confirmation page that only exists on the
    # website. Sent to the absolute URL it still works from the app; left
    # relative it would submit to a file the bundle does not contain.
    text = re.sub(r'(<form\b[^>]*\baction\s*=\s*["\'])(?!https?:)/?([^"\']*newsletter/[^"\']*)',
                  r'\1https://timerhaven.com/\2', text, flags=re.I)
    return text


# Chromium refuses fetch() from a file:// origin, so every JSON loader in the
# tools rejected and the page quietly used its built-in fallback list - the city
# pickers showed a stub while the full data sat next to them. XHR is allowed
# (allowFileAccessFromFileURLs is on in the WebView) and returns the file, so
# local requests are routed through it. App-only: the website never sees this.
FETCH_SHIM = """<script data-timerhaven="fetch-shim">
(function () {
  if (window.__thFetchShim || typeof fetch !== 'function') return;
  var native = fetch;
  function isLocal(url) {
    return !!url && !/^(?:[a-z]+:)?\\/\\//i.test(url) && !/^(?:data|blob):/i.test(url);
  }
  window.fetch = function (input, init) {
    var url = typeof input === 'string' ? input : (input && input.url) || '';
    if (!isLocal(url)) return native.apply(window, arguments);
    return new Promise(function (resolve, reject) {
      var x = new XMLHttpRequest();
      try { x.open((init && init.method) || 'GET', url, true); }
      catch (e) { reject(e); return; }
      x.onload = function () {
        var body = x.responseText;
        resolve({
          ok: x.status >= 200 && x.status < 300,
          status: x.status,
          url: url,
          text: function () { return Promise.resolve(body); },
          json: function () { return Promise.resolve(JSON.parse(body)); }
        });
      };
      x.onerror = function () { reject(new TypeError('Failed to fetch')); };
      try { x.send((init && init.body) || null); } catch (e) { reject(e); }
    });
  };
  window.__thFetchShim = true;
})();
</script>
"""


def inject_shim(text):
    """Install the XHR-backed fetch before any page script runs."""
    if 'data-timerhaven="fetch-shim"' in text:
        return text
    i = text.lower().find('</head>')
    if i >= 0:
        return text[:i] + FETCH_SHIM + text[i:]
    i = text.lower().find('<body')
    if i >= 0:
        j = text.find('>', i)
        if j >= 0:
            return text[:j + 1] + FETCH_SHIM + text[j + 1:]
    return FETCH_SHIM + text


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
        twin = en_twin(target)
        if twin:
            return relative_to(page, twin) + tail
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

    def relative_prefix(page_rel, prefix):
        d = os.path.dirname(page_rel)
        rel = os.path.relpath('.', d if d else '.').replace(os.sep, '/')
        return ('' if rel == '.' else rel + '/') + prefix

    def literal(m):
        url = m.group('url')
        if not url.startswith('/'):
            return m.group(0)
        target = resolve(page, url)
        if target is not None and available(target):
            return m.group('q') + relative_to(page, target) + tail_of(url) + m.group('q')
        # A leading-slash *prefix*, as in '/meeting-planner-' + lang + '.html',
        # names files relative to the site root - the device root in the app, so
        # language switching sent the WebView to file:///meeting-planner-de.html.
        # Rebasing it keeps the concatenation working.
        stem = url[1:-1]
        if url.endswith('-') and any(n.startswith(stem) for n in ROOT_FILES):
            return m.group('q') + relative_prefix(page, stem + '-') + m.group('q')
        return m.group(0)

    def css_url(m):
        url = m.group(1)
        target = resolve(page, url)
        if target is None or not available(target):
            return m.group(0)
        return 'url(' + relative_to(page, target) + tail_of(url) + ')'

    def article_literal(m):
        target = resolve(page, m.group('url'))
        if target is None or not is_article(target):
            return m.group(0)
        return m.group('q') + relative_to(page, articles_page(page)) + m.group('q')

    text = ATTR_RE.sub(attr, text)
    text = SRCSET_RE.sub(srcset, text)
    text = ARTICLE_LITERAL_RE.sub(article_literal, text)
    text = CSS_URL_RE.sub(css_url, text)
    return LITERAL_RE.sub(literal, text)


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
    for m in DATA_LITERAL_RE.finditer(text):
        refs.append(m.group('url'))
    for m in LITERAL_RE.finditer(text):
        url = m.group('url')
        # Data files only: a script literal naming a page is a fallback candidate
        # in a try-list, so an absent one is expected rather than broken.
        if not url.split('#')[0].split('?')[0].endswith('.html'):
            refs.append(url)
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
    text = inject_shim(rewrite_refs(strip_website_only(raw), src_rel))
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
        elif os.path.isfile(src_path(nxt)) and (
                not os.path.isfile(out_path(nxt))
                or not filecmp.cmp(src_path(nxt), out_path(nxt), shallow=False)):
            # Asset the page needs, missing from the tree or out of date. Data
            # files used to be copied only when absent, so world-cities.json sat
            # at 474 entries in the app while the site served 490.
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
    # Only the page the website actually serves is an entry point: the -en twin
    # where one exists, and the bare page for alarm, which never had a twin.
    entries.append('%s.html' % tool if tool in NO_EN_TWIN else '%s-en.html' % tool)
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

def self_check():
    """Confirm the tree really is app-safe: no ref may point at the device root.

    Attributes and stylesheet urls are the classes that break rendering and must
    be empty. Script fallback lists are listed but not fatal: their entries are
    tried in order, and one that resolves to nothing is dead on the website too.
    """
    bad_attrs, bad_literals, bad_json = [], [], []
    for dirpath, _, filenames in os.walk(OUT):
        for name in filenames:
            # A data file that does not parse is worse than a missing one: the
            # request succeeds, json() throws, and the page silently shows a stub.
            if name.endswith('.json'):
                path = os.path.join(dirpath, name)
                try:
                    with open(path, encoding='utf-8') as fh:
                        json.load(fh)
                except Exception as e:                             # noqa: BLE001
                    bad_json.append('%s: %s'
                                    % (os.path.relpath(path, OUT).replace(os.sep, '/'), e))
                continue
            if not name.endswith('.html'):
                continue
            rel = os.path.relpath(os.path.join(dirpath, name), OUT).replace(os.sep, '/')
            with open(os.path.join(dirpath, name), encoding='utf-8', errors='replace') as fh:
                text = fh.read()
            for m in ATTR_RE.finditer(text):
                if m.group('url').startswith('/'):
                    bad_attrs.append('%s: %s' % (rel, m.group('url')[:60]))
            for m in SRCSET_RE.finditer(text):
                for part in m.group('list').split(','):
                    url = part.strip().split()[0] if part.strip() else ''
                    if url.startswith('/'):
                        bad_attrs.append('%s: %s' % (rel, url[:60]))
            for m in CSS_URL_RE.finditer(text):
                bad_attrs.append('%s: %s' % (rel, m.group(0)[:60]))
            for m in LITERAL_RE.finditer(text):
                bad_literals.append('%s: %s' % (rel, m.group('url')[:60]))
    return bad_attrs, bad_literals, bad_json


print('%sAndroid asset build' % ('[dry-run] ' if DRY else ''))
print('  source checkout            : %s' % SRC)
print('  pages generated            : %d' % len(copied))
print('  app-only pages kept        : %d' % len([p for p in APP_ONLY if os.path.isfile(out_path(p))]))
print('  stale pages removed        : %d' % len(stale))
print('  entry pages missing from site: %d %s' % (len(missing_entries), missing_entries or ''))
print('  unresolved references      : %d' % len(unresolved))
for u in sorted(set(unresolved))[:15]:
    print('    - %s' % u)
if not DRY:
    bad_attrs, bad_literals, bad_json = self_check()
    print('  root-relative refs left    : %d' % len(bad_attrs))
    for b in sorted(set(bad_attrs))[:10]:
        print('    ! %s' % b)
    print('  unparseable data files     : %d' % len(bad_json))
    for b in bad_json:
        print('    ! %s' % b)
    print('  script fallbacks left      : %d (dead outside the app too)' % len(bad_literals))
if VERBOSE:
    for s in stale:
        print('  stale', s)
if not DRY and bad_json:
    # A data file the page cannot parse is a broken tool, so the build stops here
    # rather than shipping it.
    sys.exit('unparseable data file(s): %s' % ', '.join(bad_json))

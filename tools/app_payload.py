#!/usr/bin/env python3
"""build_app_payload.py - the single generator for both app payloads.

The iOS app (TimerHavenApp) and the Android app (timerhavenNewApp-Android) both
ship a small copy of the website that a WebView loads from file://. Until now
each app had its own generator implementing the same rules twice:

    TimerHavenApp/scripts/build-app-bundle.js      (Node)
    timerhavenNewApp-Android/tools/build_assets.py (Python)

They drifted, as duplicated rules do. The Android copy learned to repoint
article links, to retarget bare tool pages at the -en twin the website serves,
and to refresh data files; the iOS copy learned to ship scripts once as
.js.asset so Metro copies them. Each fix landed on one side only, so the two
apps kept diverging in what they bundled and which links they left dead.

This file is that one implementation. It is canonical here, in the website
repo, because the website is the input both payloads are built from. Each app
repo runs a byte-identical vendored copy referenced by its own entry point:

    android: python tools/build_assets.py
    ios:     npm run build:app   ->  node scripts/build-app-bundle.js

Vendoring is deliberate: the iOS build has to work from a clone of the app repo
alone, with no website checkout beside it. To stop the copies drifting, sync
and verify them with this same file:

    python scripts/build_app_payload.py --install   # write the copies
    python scripts/build_app_payload.py --check     # fail if any copy differs

Usage:
    python scripts/build_app_payload.py --target ios|android --src DIR --out DIR
                                       [--dry-run] [--verbose]

Target differences are I/O policy, not rules - the link and asset rewriting is
shared code:

    ios      fresh output, .js as <name>.js.asset, .json as <name>.json.asset,
             a Metro require() manifest, and the whole of assets/css|js|data
    android  merge into the checked-in tree, plain .js/.json, stale .html pruned

Both apps are the sixteen tools and nothing else. The blog, the long-form
guides and the website's marketing pages stay on timerhaven.com: inside the app
a link to one resolved to a page the payload does not contain, so tapping Blog
in 1.1.6 loaded nothing and stranded the user on a dead page. Each page keeps
one small link back to the website, and every tool page carries a floating
Back/Home pill because the app has no browser chrome of its own.
"""

import filecmp
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse

# --------------------------------------------------------------------------- #
# Targets
# --------------------------------------------------------------------------- #

TARGETS = {
    'ios': {
        'label': 'iOS payload',
        'fresh': True,               # build the output tree from scratch
        'script_asset': True,        # Metro needs scripts as .js.asset
        'json_asset': True,          # ... and data files as .json.asset
        'write_manifest': True,      # register every file for Metro
        'copy_dirs': ['assets/css', 'assets/js', 'assets/data'],
        # Non-tool pages the app keeps: the policy an app store expects, plus the
        # pages that policy links to. Everything else stays on the website.
        'extra_entries': ['privacy.html', 'contact.html', 'terms.html', 'pricing.html'],
        # The promo banner and hero badges send people to a store. Inside the iOS
        # app the only store they offered was Google Play, which cannot install
        # an iOS build: the banner's sole action was a dead end and its badge
        # fetched a Play-hosted image from a WebView that cannot open Play.
        'drop_play_store': True,
        'drop_app_store': False,
        # With the banner and the Android hero gone, their translation entries
        # and stylesheet rules have nothing left to style or label.
        'dead_i18n_keys': ['app-banner-title', 'app-banner-subtitle', 'app-banner-btn',
                           'hero-title', 'hero-subtitle'],
        # .app-promo-section and .store-badge stay: they carry the App Store badge
        # this payload does keep. Everything else here styled the Play banner or
        # the Android hero, and no shipped page uses it any more.
        'dead_css_selectors': ['.app-promo-banner', '.app-promo-content', '.app-promo-icon',
                               '.app-promo-text', '.app-promo-actions', '.btn-app-store',
                               '.btn-app-store:hover',
                               '.hero-app-promo', '.hero-app-promo h2', '.hero-app-visuals',
                               '.hero-app-visuals img'],
    },
    'android': {
        'label': 'Android asset tree',
        'fresh': False,              # tree also holds the app's own files
        'script_asset': False,
        'json_asset': False,
        'write_manifest': False,
        'copy_dirs': [],
        'extra_entries': ['privacy.html', 'contact.html', 'terms.html', 'pricing.html'],
        'drop_play_store': False,
        # The mirror image of the iOS case: an App Store badge in an Android app
        # offers an install this platform cannot perform.
        'drop_app_store': True,
        'dead_i18n_keys': [],
        'dead_css_selectors': [],
    },
}

# --------------------------------------------------------------------------- #
# Site layout
# --------------------------------------------------------------------------- #

# Locale suffixes used on filenames and as folder names (fr/x/x-index.html).
LANGS = ['ar', 'de', 'el', 'es', 'fr', 'ru']

# Tools the apps offer. 'alarm' is the only tool whose English page is not an
# -en twin: alarm-en.html never existed, alarm.html is the published page.
TOOLS = ['alarm', 'calendar', 'clipboard-manager', 'countdown', 'currency', 'focus-music',
         'habit-tracker', 'meeting-planner', 'notes', 'password-generator', 'pomodoro',
         'stopwatch', 'timer', 'unit-converter', 'weather', 'world-clock']
NO_EN_TWIN = {'alarm'}

# Website pages the apps do not ship. Matched against the resolved target, so a
# link is removed whether it was written as app-articles-fr.html, /guides.html or
# ../about.html. Articles and guides are matched by Build.is_article instead.
REMOVED_PAGE_RE = re.compile(
    r'^(?:app-articles(?:-[a-z]{2})?|guides|about|contact|support|pricing|terms)\.html$',
    re.I)

# The site's own navigation. Inside the app it listed the blog, the guides and
# the marketing pages - five of its seven links led nowhere.
NAV_BLOCK_RE = re.compile(r'<nav\b[^>]*class=["\'][^"\']*\bmain-nav\b[^"\']*["\'][^>]*>', re.I)
# The site's other page bar: an inline Back/Home strip that scrolls away, plus a
# scroll-to-top circle parked in the corner the app's floating pill occupies.
PAGE_NAV_RE = re.compile(r'<nav\b[^>]*class=["\'][^"\']*\bth-page-nav\b[^"\']*["\'][^>]*>', re.I)
SCROLL_TOP_RE = re.compile(r'<button\b[^>]*\bdata-th-top\b[^>]*>[\s\S]*?</button>\s*', re.I)
# Ad placeholders the website fills with AdSense. The app serves its own banner
# natively, so in the payload these are an "Advertisement" caption over an empty
# box at whatever width the media query does not hide.
AD_SLOT_RE = re.compile(r'<div\b[^>]*class=["\'][^"\']*\bth-ad-slot\b[^"\']*["\'][^>]*>', re.I)
AD_WRAPPER_RE = re.compile(r'<div\b[^>]*class=["\'][^"\']*\bad-wrapper\b[^"\']*["\'][^>]*>', re.I)
# The "featured guides" grid: three cards whose links are all blog articles.
ARTICLES_SECTION_RE = re.compile(
    r'<(?:section|div)\b[^>]*class=["\'][^"\']*\bfeatured-articles-section\b[^"\']*["\'][^>]*>', re.I)
# The other guide promo on the launcher: "Productivity Guides & Insights", three
# cards headed by the articles-title heading and linked to guide pages.
GUIDES_SECTION_RE = re.compile(
    r'<section\b[^>]*\baria-labelledby=["\']articles-title["\'][^>]*>', re.I)
# Long-form reading material that sits beside and below every tool: the article
# card ("How to use…" plus a tip of the day), the FAQ disclosure and the SEO
# article. The app ships the tools, so these are removed outright instead of
# padding the page - on a phone the article card is hidden by CSS anyway, which
# left the FAQ and article as the only thing below the fold.
ARTICLE_CARD_RE = re.compile(
    r'<div\b[^>]*class=["\'][^"\']*\barticle-card\b[^"\']*["\'][^>]*>', re.I)
FAQ_BLOCK_RE = re.compile(
    r'<details\b[^>]*class=["\'][^"\']*\bfaq-section\b[^"\']*["\'][^>]*>', re.I)
SEO_ARTICLE_RE = re.compile(
    r'<section\b[^>]*class=["\'][^"\']*\bseo-content\b[^"\']*["\'][^>]*>', re.I)
# A "more guides" footer line left over from an older payload: the app is the
# tools plus the subscription window, so it is stripped if a page still has one.
SITE_LINK_RE = re.compile(r'<div\b[^>]*\bdata-timerhaven=["\']site-link["\'][^>]*>[\s\S]*?</div>\s*', re.I)
# The site's own "← Back to main menu" link at the top of every tool card. The
# app draws a floating Back/Home pill on the same pages, and this one pointed at
# index.html - the English launcher - from a Greek page, so it was both a
# duplicate control and a language reset.
BACK_LINK_RE = re.compile(
    r'<a\b[^>]*class=["\'][^"\']*\bback-link\b[^"\']*["\'][^>]*>', re.I)
# "Read the article": a link out to the blog guide for the tool. It leaves the
# app for a page the payload does not contain, and it sits directly under the
# title on every tool.
READ_GUIDE_RE = re.compile(r'<a\b[^>]*\bid=["\']read-guide-btn["\'][^>]*>', re.I)
EMPTY_P_RE = re.compile(r'<p\b[^>]*>\s*</p>\s*', re.I)
FOOTER_COLUMN_RE = re.compile(
    r'<div\b[^>]*class=["\'][^"\']*\bfooter-column\b[^"\']*["\'][^>]*>', re.I)
FOOTER_LINKS_RE = re.compile(
    r'<div\b[^>]*class=["\'][^"\']*\bfooter-links\b[^"\']*["\'][^>]*>', re.I)

# Inline page scripts (no src=). A tool's whole UI lives in one of these, so a
# syntax error in it is not a cosmetic defect: the page loads, every onclick
# resolves to nothing, and the tool is dead while looking fine.
INLINE_SCRIPT_RE = re.compile(r'(<script\b(?![^>]*\bsrc\s*=)[^>]*>)([\s\S]*?)</script>', re.I)
NON_JS_TYPE_RE = re.compile(r'\btype\s*=\s*["\']([^"\']+)["\']', re.I)

ANCHOR_RE = re.compile(r'<a\b[^>]*>[\s\S]*?</a\s*>', re.I)
HREF_RE = re.compile(r'\bhref\s*=\s*(["\'])(.*?)\1', re.I)
DATA_TOOL_RE = re.compile(r'\s+data-tool\s*=\s*(["\'])(?P<value>[^"\']*)\1', re.I)

# Pages whose bundled copy comes from a different source file: the app's privacy
# link must open a policy that describes the app, while timerhaven.com keeps its
# website policy at /privacy.html.
PAGE_OVERRIDES = {'privacy.html': 'app-privacy.html'}

# Website-only scripts. The site serves from timerhaven.com, where ads and
# analytics are legitimate; in the app they would run from a local file:// origin.
SKIP_FILES = {'assets/js/consent.js', 'tool-toolbar.js'}

THIRD_PARTY_RE = re.compile(
    r'googletagmanager|googlesyndication|adsbygoogle|dataLayer|gtag\s*\(|'
    r'assets/js/consent\.js|__timerhaven_ad_client|ca-pub-\d+', re.I)
WEBSITE_ONLY_RE = re.compile(
    r'/manifests/[^"\']+|/assets/css/install\.css|/assets/js/install\.js|'
    r'/assets/icons/[^"\']+|/assets/images/(?:social-share-image|[a-z-]+-share-image|app-icon)\.webp|'
    r'/assets/css/tool-directory\.css|/assets/js/tool-directory\.js|'
    # Injects a Tips / How-to / Android App chip row above every tool card, wired to
    # the guide pages - none of which the app ships, so the chips pointed nowhere
    # and advertised the app to people already inside it.
    r'(?:^|["/])tool-toolbar\.js', re.I)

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
# One character must follow the slash, so a bare '/' - a path separator in
# `origin + '/' + href`, not a reference - is not treated as one.
LITERAL_RE = re.compile(r'(?P<q>["\'])(?P<url>/(?![/*])[^"\'<> \t]+)(?P=q)')
CSS_URL_RE = re.compile(r'url\(\s*["\']?(/[^"\')]*)["\']?\s*\)', re.I)
# Long-form guide pages in the locale folders (es/task-timer/task-timer-index.html
# and the other 100-odd of them) are articles, like blog posts: they belong on
# the website, and inside the app a link to one lands on app-articles*.html.
GUIDE_RE = re.compile(r'^(?:en|ar|de|el|es|fr|ru)/[a-z0-9-]+/[a-z0-9-]+-index\.html$')
# Guide links held in translation tables rather than attributes. They point at
# the website's articles, so they get the same in-app destination as an <a>.
ARTICLE_LITERAL_RE = re.compile(
    r'(?P<q>["\'])'
    r'(?P<url>[^"\'<> \t]*(?:/[a-z0-9-]+-index|[a-z0-9-]+-(?:how-to|tips)(?:-[a-z]{2})?)\.html)'
    r'(?P=q)')

SUFFIX_RE = re.compile(r'-(ar|de|el|es|fr|ru)\.html$')
# Relative data files the tools fetch at runtime ('world-cities.json',
# 'assets/data/cities.json'). The attribute pass never sees them and LITERAL_RE
# only matches root-relative strings, so they were copied once and never
# refreshed: the app's city list stayed at 474 entries while the site served 490.
DATA_LITERAL_RE = re.compile(r'(?P<q>["\'])(?P<url>(?!/)[^"\'<> \t]*?cities\.json)(?P=q)')

# A page is inspected after its refs were rewritten, so a data file named in a
# string literal already reads 'world-cities.json.asset'. Neither LITERAL_RE (it
# wants a leading slash) nor DATA_LITERAL_RE (it wants the name to end in
# cities.json) matches that, so the file was referenced by the page and never
# copied by the walk: the request 404'd and every city picker fell back to its
# stub list. Scripts land through their src attribute, which ATTR_RE covers.
ASSET_LITERAL_RE = re.compile(r'(?P<q>["\'])(?P<url>[^"\'<> \t]*\.(?:js|json)\.asset)(?P=q)')
# The data files themselves, wherever a page names them.
DATA_NAMES_RE = re.compile(r'(?P<q>["\'])(?P<url>(?:assets/data/)?(?:world-)?cities\.json)(?P=q)')

# Server endpoints. A payload loaded from file:// has no PHP, so shipping one
# would only put an executable file in the app bundle for nothing.
SKIP_EXT = {'.mp4', '.mov', '.zip', '.jar', '.php', '.asp', '.aspx', '.cgi'}

# A payload has no PHP behind it, so a script calling fetch('/api/...') got no
# answer at all: the newsletter widget in the app failed silently while the form
# action beside it was already being made absolute. The endpoint lives on the
# website, so the call is pointed there. A page may also name the endpoint
# without the leading slash ('api/contact.php'), which resolved to a file the
# payload does not contain, so the contact form died inside the app.
ENDPOINT_RE = re.compile(r'(["\'])(/?api/[^"\'\s]*)\1')

# Store promotion, removed per target: Play from the iOS payload, the App Store
# from the Android one. Each app keeps the store that can actually install it.
PROMO_BANNER_RE = re.compile(
    r'<div\b[^>]*class=["\'][^"\']*\bapp-promo-banner\b[^"\']*["\'][^>]*>', re.I)
# The hero block is not a store link: it is copy and Android screenshots headed
# "take productivity with you ... our free Android app". Dropping the Play badge
# while leaving the block still advertises, inside the iOS build, a platform that
# package cannot install.
PROMO_HERO_RE = re.compile(
    r'<div\b[^>]*class=["\'][^"\']*\bhero-app-promo\b[^"\']*["\'][^>]*>', re.I)
PLAY_ANCHOR_RE = re.compile(
    r'<a\b[^>]*\bhref=["\']https?://play\.google\.com/[^"\']*["\'][\s\S]*?</a>\s*', re.I)
PLAY_IMAGE_RE = re.compile(
    r'<img\b[^>]*\bsrc=["\']https?://play\.google\.com/[^"\']*["\'][^>]*>\s*', re.I)
# The Play badge is an image on play.google.com. A file:// WebView cannot use
# it: Chromium withholds the cross-origin response (ERR_BLOCKED_BY_ORB), so the
# promo section drew an empty box at any width where its media query did not
# hide it. Targets that keep Play point the badge at the copy shipped inside the
# payload instead of at the network.
PLAY_BADGE_LOCAL = 'assets/images/store/google-play-badge.png'
PLAY_BADGE_RE = re.compile(
    r'https?://play\.google\.com/[^"\'\s>]*/badges/[^"\'\s>]*\.(?:webp|png)', re.I)

# The Chrome Web Store promotion: a browser extension neither app can install, so
# inside a phone app the banner and the badge are a dead end to a desktop-only
# product. The website keeps both, where they are the point.
CHROME_EXT_BANNER_RE = re.compile(
    r'<div\b[^>]*class=["\'][^"\']*\bextension-announcement-banner\b[^"\']*["\'][^>]*>', re.I)
CHROME_STORE_ANCHOR_RE = re.compile(
    r'<a\b[^>]*\bhref=["\']https?://chromewebstore\.google\.com/[^"\']*["\'][\s\S]*?</a>\s*', re.I)

APPLE_ANCHOR_RE = re.compile(
    r'<a\b[^>]*\bhref=["\']https?://apps\.apple\.com/[^"\']*["\'][\s\S]*?</a>\s*', re.I)
APPLE_IMAGE_RE = re.compile(
    r'<img\b[^>]*\bsrc=["\']https?://tools\.applemediaservices\.com/[^"\']*["\'][^>]*>\s*', re.I)

# The tip jar is a website widget: it is kept when the payload ships the script it
# loads, and dropped when it does not, so the tag never points at nothing.
KO_FI_RE = re.compile(
    r'<script\b[^>]*\bsrc=["\'][^"\']*ko-fi[^"\']*["\'][^>]*>\s*</script>\s*', re.I)

# The website's alarm tool sells a Pro tier: one free alarm, then a modal with a
# $1.99/month offer and an "Upgrade to TimerHaven Pro" card. Inside the app that
# is a paywall standing in front of a tool - and the price cannot be charged
# there (no in-app purchase is wired), so the whole upsell goes: the gate, the
# free-plan badge, the card, the modal and the code that opened it.
PRO_UPSELL_COMMENT_RE = re.compile(r'<!--[^>]*Pro Upsell Card[^>]*-->\s*', re.I)
PRO_MODAL_COMMENT_RE = re.compile(r'<!--[^>]*Pro Upgrade Modal[^>]*-->\s*', re.I)
PRO_UPSELL_RE = re.compile(
    r'<div\b[^>]*class=["\'][^"\']*\bpro-upsell-box\b[^"\']*["\'][^>]*>', re.I)
PRO_MODAL_RE = re.compile(r'<div\b[^>]*\bid=["\']proModal["\'][^>]*>', re.I)
FREE_LIMIT_RE = re.compile(r'<span\b[^>]*\bid=["\']freeLimitBadge["\'][^>]*>', re.I)
FREE_GATE_RE = re.compile(
    r'\n[ \t]*// Free plan allows 1 active alarm[^\n]*\n'
    r'[ \t]*const activeCount[^\n]*\n'
    r'[ \t]*if \(activeCount >= 1\) \{\n'
    r'[ \t]*openProModal\(\);\n'
    r'[ \t]*return;\n'
    r'[ \t]*\}\n')
PRO_MODAL_JS_RE = re.compile(
    r'\n[ \t]*// --- Pro Modal Trigger ---\n'
    r'[ \t]*let proModalInstance = null;\n')

# Floating Back/Home for every page that is not the launcher. The WebView has no
# chrome of its own, so without this a tool page was a one-way trip: a locale
# build of 1.1.6 left its testers with nothing to tap.
# The launcher inside the app: sixteen plain menu rows on one screen. The website
# keeps its coloured cards, promo banner and hero; in a 360dp-wide WebView those
# cards run past the fold, so the app gets a flat menu instead. The column count
# follows the width rather than being pinned at two: at 160dp a phone still gets
# two columns, while an iPad laid the same two out across 500dp each and the row
# borders read as a list instead of a menu.
APP_LAUNCHER_STYLE = """<style data-timerhaven="app-launcher">
  .app-promo-banner,.hero-app-promo,#header-subtitle,#header-desc,
  .tools-heading,.tools-subheading,.tool-filter-wrapper,.tool-search-box,
  .app-promo-section,.main-site-footer,.main-header h1{display:none !important}
  html,body{margin:0 !important;padding:0 !important;background:#f8fafc !important}
  .main-header{margin:0 !important;padding:0 !important;background:none !important;min-height:0 !important}
  main,#tools-section{margin:0 !important;padding:0 !important}
  .language-select{justify-content:flex-end !important;margin:6px 10px 6px !important;padding:0 !important;gap:4px !important}
  .language-select label{display:none !important}
  .language-select select{font-size:.78rem !important;padding:2px 6px !important;min-height:0 !important}
  #tools.tool-grid{display:grid !important;grid-template-columns:repeat(auto-fill,minmax(160px,1fr)) !important;gap:5px !important;max-width:none !important;margin:0 !important;padding:0 8px 8px !important}
  #tools .menu-card{min-height:0 !important;height:auto !important;padding:7px 9px !important;border-radius:8px !important;border:1px solid #e2e8f0 !important;background:#fff !important;box-shadow:none !important;text-align:left !important;display:flex !important;flex-direction:row !important;align-items:center !important;justify-content:flex-start !important;gap:8px !important}
  #tools .menu-card:hover{transform:none !important;box-shadow:none !important;border-color:#e2e8f0 !important}
  #tools .menu-card .menu-description{display:none !important}
  #tools .menu-card .menu-icon{font-size:.95rem !important;line-height:1 !important;padding:0 !important;margin:0 !important;background:none !important;color:#185a9d !important;width:18px !important;text-align:center !important}
  #tools .menu-card .menu-icon img,#tools .menu-card .menu-icon .pomodoro-emoji{display:none !important}
  #tools .menu-card .menu-title{font-size:.78rem !important;line-height:1.2 !important;margin:0 !important;color:#1e293b !important}
</style>"""

# The website orders its cards by theme (focus tools, then clocks, then
# converters). Inside the app the menu is a flat list, and a flat list is read by
# name - so the launcher sorts itself into the reader's own alphabet. Sorting at
# run time rather than in the build keeps the order right in all seven locales:
# the titles are filled in from the i18n table after load, and Greek "Ξυπνητήρι"
# only lands where Greek sorts it if the browser does the comparing.
# The alarm's hour and minute boxes are <input type="number">, which a desktop
# browser gives spinner arrows and a phone WebView does not - so the one control
# a tester reaches for to nudge the time was missing on the device and present on
# the site. These are real buttons: they wrap 12 -> 1 and 59 -> 0, and they fire
# input/change so the page's own handlers see the new value.
APP_STEPPER = """<style data-timerhaven="app-stepper">
  .th-step{display:inline-flex;flex-direction:column;align-items:center;gap:3px}
  .th-step .time-input-box{-moz-appearance:textfield;appearance:textfield}
  .th-step .time-input-box::-webkit-outer-spin-button,
  .th-step .time-input-box::-webkit-inner-spin-button{-webkit-appearance:none;margin:0}
  .th-step-btn{width:44px;height:26px;padding:0;display:flex;align-items:center;justify-content:center;
    font-size:11px;line-height:1;color:#185a9d;background:#fff;border:2px solid #cbd5e1;
    border-radius:8px;cursor:pointer;-webkit-appearance:none;appearance:none}
  .th-step-btn:active{background:#e2e8f0;border-color:#185a9d}
</style>
<script data-timerhaven="app-stepper-script">
(function () {
  var inputs = document.querySelectorAll('input.time-input-box');
  if (!inputs.length) return;
  var words = { en: ['Increase', 'Decrease'], ar: ['زيادة', 'إنقاص'], de: ['Erhöhen', 'Verringern'],
    el: ['Αύξηση', 'Μείωση'], es: ['Aumentar', 'Disminuir'], fr: ['Augmenter', 'Diminuer'],
    ru: ['Увеличить', 'Уменьшить'] };
  var lang = document.documentElement.lang || 'en';
  var w = words[lang] || words.en;
  Array.prototype.forEach.call(inputs, function (input) {
    if (input.parentNode && input.parentNode.className === 'th-step') return;
    var wrap = document.createElement('span');
    wrap.className = 'th-step';
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);
    function press(delta) {
      var min = parseInt(input.getAttribute('min'), 10);
      var max = parseInt(input.getAttribute('max'), 10);
      if (isNaN(min)) min = 0;
      if (isNaN(max)) max = 59;
      var v = parseInt(input.value, 10);
      if (isNaN(v)) v = min;
      v += delta;
      if (v > max) v = min;
      if (v < min) v = max;
      input.value = (v < 10 ? '0' : '') + v;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
    }
    function button(label, delta, glyph) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'th-step-btn';
      b.setAttribute('aria-label', label);
      b.textContent = glyph;
      b.addEventListener('click', function (e) { e.preventDefault(); press(delta); });
      return b;
    }
    var down = button(w[1], -1, '\u25BC');
    var up = button(w[0], 1, '\u25B2');
    wrap.insertBefore(up, input);
    wrap.appendChild(down);
  });
})();
</script>"""

APP_LAUNCHER_SORT = """<script data-timerhaven="app-launcher-sort">
(function () {
  var grid = document.getElementById('tools');
  if (!grid) return;
  var lang = document.documentElement.lang || 'en';
  function label(card) {
    var t = card.querySelector('.menu-title');
    return ((t && t.textContent) || '').trim();
  }
  function sort() {
    var cards = Array.prototype.slice.call(grid.querySelectorAll('.menu-card'));
    if (cards.length < 2) return;
    var ready = true;
    for (var i = 0; i < cards.length; i++) if (!label(cards[i])) { ready = false; break; }
    if (!ready) return;
    var sorted = cards.slice().sort(function (a, b) {
      return label(a).localeCompare(label(b), lang, { sensitivity: 'base', numeric: true });
    });
    var moved = false;
    for (var j = 0; j < cards.length; j++) if (sorted[j] !== cards[j]) { moved = true; break; }
    if (!moved) return;
    var frag = document.createDocumentFragment();
    sorted.forEach(function (c) { frag.appendChild(c); });
    grid.appendChild(frag);
  }
  sort();
  var tries = 0;
  var timer = setInterval(function () {
    sort();
    if (++tries > 40) clearInterval(timer);
  }, 120);
  document.addEventListener('DOMContentLoaded', sort);
  window.addEventListener('load', sort);
  // The language picker swaps the titles in place rather than reloading, so the
  // order has to follow every new set of names - English "Alarm Clock" sorts
  // under A, Greek "Ξυπνητήρι" under Ξ.
  if (window.MutationObserver) {
    var pending = null;
    new MutationObserver(function () {
      if (pending) clearTimeout(pending);
      pending = setTimeout(sort, 150);
    }).observe(grid, { childList: true, subtree: true, characterData: true });
  }
})();
</script>"""

NAV_LABELS = {
    'en': ('Back to menu', 'Home'),
    'ar': ('رجوع إلى القائمة', 'الرئيسية'),
    'de': ('Zurück zum Menü', 'Start'),
    'el': ('Επιστροφή στο μενού', 'Αρχική'),
    'es': ('Volver al menú', 'Inicio'),
    'fr': ('Retour au menu', 'Accueil'),
    'ru': ('Назад в меню', 'Домой'),
}

APP_NAV_STYLE = """<style data-timerhaven="app-nav-style">
  /* The way back to the menu is an ordinary link at the top of the page, in the
     flow, where the site already put one: a floating pill sat over the form and
     the WebView placed it mid-page rather than at the bottom edge. */
  .th-appback{display:inline-flex;align-items:center;gap:6px;margin:8px 10px 2px;padding:9px 14px;
    border:1px solid #cbd5e1;border-radius:999px;background:#fff;color:#185a9d;
    font:600 14px/1 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif;
    text-decoration:none;-webkit-tap-highlight-color:transparent}
  .th-appback:active{background:#eef2f7}
  /* The site's tool card is sized to its contents inside a page that keeps a
     2rem body padding, which is wider than a phone: the card ran off the right
     edge and the WebView zoomed the whole page out to fit it. Inside the app the
     padding goes and the card fills the screen. */
  body{padding:0 0 12px !important}
  main.container{max-width:100% !important;padding:8px 10px !important}
  .card,.tool-card{width:auto !important;max-width:100% !important;min-width:0 !important;box-sizing:border-box !important}
  /* A tool's title row pairs the heading with a "Private & offline" badge; on a
     phone the pair was wider than the card and the badge was cut off. */
  .card .d-flex,.tool-card .d-flex{flex-wrap:wrap !important;row-gap:6px !important}
  .card .badge,.tool-card .badge{font-size:.72rem !important;padding:.2rem .45rem !important;white-space:normal !important}
  .card h2,.tool-card h2{font-size:1.35rem !important}
</style>"""

MANIFEST_EXTS = {'.html', '.htm', '.css', '.asset', '.woff2', '.woff', '.ttf', '.otf',
                 '.png', '.jpg', '.jpeg', '.svg', '.webp', '.gif'}


# Chromium refuses fetch() from a file:// origin and WKWebView refuses it without
# its file-access preferences, so every JSON loader in the tools rejected and the
# page quietly used its built-in fallback list - the city pickers showed a stub
# while the full data sat next to them. XHR is allowed over the granted read
# access on both platforms, so local requests are routed through it.
# Blocks this generator injects. The build input under TimerHaven/assets/www is a
# synced copy of the Android assets, so it already carries these from the previous
# run - and each injector skips a page whose marker is present. A change to the
# launcher styling or to the fetch shim therefore never reached a payload built
# from that tree. They are stripped here and re-injected from these constants.
# The nav pill's anchor goes with its style: leaving the anchor behind made
# inject_app_nav return early and the pill lost its CSS.
INJECTED_BLOCK_RE = re.compile(
    r'<(?:style|script|a)[^>]*data-timerhaven=[^>]*>[\s\S]*?</(?:style|script|a)>\s*',
    re.I)


def strip_injected_blocks(text):
    """Remove previously injected app blocks so the current ones are used."""
    return INJECTED_BLOCK_RE.sub('', text)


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
        // A file:// read answers with status 0 in WKWebView even when the body
        // arrived, so a zero status plus a body is a hit. Judging success by the
        // status alone rejected every good read, and the city pickers in weather,
        // world clock and meeting planner dropped to their stub lists on iOS.
        var ok = (x.status >= 200 && x.status < 300) || (x.status === 0 && !!body);
        resolve({
          ok: ok,
          status: ok && !x.status ? 200 : x.status,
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


class Build:
    """One payload build: source tree -> output tree, for one target."""

    def __init__(self, target, src, out, dry=False, verbose=False):
        self.target = target
        self.cfg = TARGETS[target]
        self.src = src
        self.out = out
        self.dry = dry
        self.verbose = verbose

        self.copied = []        # pages written
        self.assets = []        # assets copied or refreshed
        self.asset_seen = set()  # assets already walked (stylesheets can cycle)
        self.unresolved = []
        self.stale = []
        self.stripped = []
        self.queue = []
        self.seen = set()
        # Pages this build ships as entry points; the chrome pass consults it so a
        # kept page (privacy and the pages it links to) is not pruned as a
        # website-only one.
        self.shipped = set()

        self.root_files = set()
        for base in (self.src, self.out):
            try:
                self.root_files.update(
                    n for n in os.listdir(base) if os.path.isfile(os.path.join(base, n)))
            except OSError:
                pass

    # -- paths ------------------------------------------------------------- #

    def src_path(self, rel):
        return os.path.join(self.src, rel.replace('/', os.sep))

    def out_path(self, rel):
        return os.path.join(self.out, rel.replace('/', os.sep))

    def out_rel(self, rel):
        """Where `rel` lands in the output: script/data files get .asset on iOS."""
        if self.cfg['script_asset'] and rel.endswith('.js'):
            return rel + '.asset'
        if self.cfg['json_asset'] and rel.endswith('.json'):
            return rel + '.asset'
        return rel

    def available(self, rel):
        """Will this site-root-relative target exist in the payload?"""
        return os.path.isfile(self.src_path(rel)) or os.path.isfile(self.out_path(rel))

    # -- language and content class ---------------------------------------- #

    def lang_of(self, rel):
        head = rel.split('/')[0]
        if '/' in rel and head in LANGS:
            return head
        if '/' in rel and head == 'en':
            return 'en'
        m = SUFFIX_RE.search(rel)
        return m.group(1) if m else 'en'

    def articles_page(self, rel):
        lang = self.lang_of(rel)
        return 'app-articles%s.html' % ('' if lang == 'en' else '-' + lang)

    @staticmethod
    def is_article(target):
        """Content that belongs to the website, not the app."""
        return bool(re.search(r'(^|/)blog/', target)
                    or target.startswith('recommendations/')
                    or re.search(r'-(?:how-to|tips)(?:-[a-z]{2})?\.html$', target)
                    or GUIDE_RE.match(target))

    def en_twin(self, target):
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
        return twin if self.available(twin) else None

    # -- reference resolution ---------------------------------------------- #

    @staticmethod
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
        if pathpart == '/':
            return 'index.html'          # "href=/" means the home page, not the device root
        if pathpart.startswith('/'):
            return pathpart.lstrip('/')
        return os.path.normpath(os.path.join(os.path.dirname(page), pathpart)).replace(os.sep, '/')

    @staticmethod
    def tail_of(url):
        cut = min([i for i in (url.find('#'), url.find('?')) if i != -1], default=-1)
        return '' if cut == -1 else url[cut:]

    @staticmethod
    def relative_to(page, target):
        d = os.path.dirname(page)
        return os.path.relpath(target, d if d else '.').replace(os.sep, '/')


# --------------------------------------------------------------------------- #
# Transforms
# --------------------------------------------------------------------------- #

# Below this size an inline block is the snippet itself rather than a page script.
TRACKER_ONLY_BODY = 600
# Inside a kept block the tracker calls stay where they are: they run against
# these no-ops instead. Editing the lines out was not safe - a catch clause shares
# a line with the call it handles often enough that removing one broke six pages.
TRACKER_STUB = ('window.dataLayer = window.dataLayer || [];'
                'window.gtag = window.gtag || function () {};'
                'window.adsbygoogle = window.adsbygoogle || [];\n')


def strip_third_party_scripts(text):
    """Remove tracker tags without deleting the page code that shares a block.

    An inline <script> can hold the page's own UI code next to one tracker line.
    A 10 kB block that defined the translations, the language switch and the
    contact form's send handler was dropped whole because a single line set the
    AdSense client id, which left the contact form dead inside the app.
    """
    def one(m):
        block = m.group(0)
        if not THIRD_PARTY_RE.search(block):
            return block
        open_end = block.find('>')
        head = block[:open_end + 1]
        if re.search(r'\bsrc\s*=', head, re.I):
            return ''                       # a file on someone else's server
        body_end = block.rfind('</script>')
        body = block[open_end + 1:body_end]
        if len(body.strip()) <= TRACKER_ONLY_BODY:
            return ''                       # the snippet itself, nothing else
        return head + TRACKER_STUB + body + block[body_end:]

    return re.sub(r'<script\b[\s\S]*?</script>', one, text, flags=re.I)


def strip_website_only(text):
    """Drop everything that only means something on timerhaven.com."""
    text = strip_third_party_scripts(text)
    text = re.sub(r'<ins\b[^>]*adsbygoogle[^>]*>[\s\S]*?</ins>\s*', '', text, flags=re.I)
    text = re.sub(r'<script\b[^>]*>\s*</script>',
                  lambda m: '' if WEBSITE_ONLY_RE.search(m.group(0)) else m.group(0), text, flags=re.I)
    text = re.sub(r'<link\b[^>]*>',
                  lambda m: '' if WEBSITE_ONLY_RE.search(m.group(0)) else m.group(0), text, flags=re.I)
    text = re.sub(r'<link\b[^>]*\brel=["\']manifest["\'][^>]*>\s*', '', text, flags=re.I)
    # Canonical and hreflang describe the website's URL space. Inside the app the
    # pages are local files, so the annotations would only advertise copies the
    # app does not serve.
    text = HREFLANG_ALT_RE.sub('', text)
    text = CANONICAL_RE.sub('', text)
    text = LDJSON_RE.sub('', text)
    # The newsletter form posts to a confirmation page that only exists on the
    # website. Sent to the absolute URL it still works from the app; left
    # relative it would submit to a file the payload does not contain.
    text = re.sub(r'(<form\b[^>]*\baction\s*=\s*["\'])(?!https?:)/?([^"\']*newsletter/[^"\']*)',
                  r'\1https://timerhaven.com/\2', text, flags=re.I)
    return text


def remove_js_function(text, name):
    """Remove `function name(...) { ... }`, counting braces to the real end.

    A lazy regex stopped at the first `}` it found, which closed the function's
    inner `if` and left the rest of the body - a leftover call and a stray brace
    that made the whole page script a SyntaxError. The alarm tool was then dead
    on load: every onclick resolved to nothing.
    """
    opener = re.compile(r'\n[ \t]*(?:async\s+)?function\s+' + re.escape(name) + r'\s*\([^)]*\)\s*\{')
    m = opener.search(text)
    if not m:
        return text
    i = text.find('{', m.start())
    depth = 0
    while i < len(text):
        ch = text[i]
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                end = text.find('\n', i)
                end = len(text) if end == -1 else end + 1
                return text[:m.start() + 1] + text[end:]
        i += 1
    return text                      # unbalanced: leave it alone


def strip_monetization(text):
    """Take the website's Pro upsell out of a tool page.

    Only the app payloads are affected: timerhaven.com keeps its free tier, its
    upsell card and its pricing. The app ships the tool, so its alarm clock takes
    as many alarms as the user wants and never opens a pay window.
    """
    text = PRO_UPSELL_COMMENT_RE.sub('', text)
    text = PRO_MODAL_COMMENT_RE.sub('', text)
    text = remove_all_elements(text, PRO_UPSELL_RE, 'div')
    text = remove_element(text, PRO_MODAL_RE, 'div')
    text = remove_element(text, FREE_LIMIT_RE, 'span')
    text = FREE_GATE_RE.sub('\n', text)
    text = PRO_MODAL_JS_RE.sub('\n', text)
    text = remove_js_function(text, 'openProModal')
    text = re.sub(r'\n[ \t]*openProModal\(\);[ \t]*(?=\n)', '', text)
    # The card's styles only matched the markup just removed.
    text = strip_css_rules(text, ['.pro-upsell-box'])
    return re.sub(r'\n{3,}', '\n\n', text)


def absolutise_endpoints(text):
    """Point /api/... calls at the website, which is the only place they exist."""
    # The path may be written with or without its leading slash, so the host and
    # the path are joined explicitly instead of assumed to line up.
    return ENDPOINT_RE.sub(
        lambda m: m.group(1) + 'https://timerhaven.com/' + m.group(2).lstrip('/') + m.group(1),
        text)


def element_span(text, opener_re, tag, start=0):
    """(start, end) of the first element `opener_re` matches, nesting counted.

    A regex cannot reliably match a nested element, so same-name tags are counted
    from the opening tag. Returns None when absent or unbalanced.
    """
    opener = opener_re.search(text, start)
    if not opener:
        return None
    tag_re = re.compile(r'</?%s\b' % tag, re.I)
    closing_prefix = '</' + tag
    depth = 0
    pos = opener.start()
    while True:
        tag_match = tag_re.search(text, pos)
        if not tag_match:
            return None                      # unbalanced: leave it alone
        closing = text[tag_match.start():tag_match.start() + len(closing_prefix)].lower() == closing_prefix
        depth += -1 if closing else 1
        pos = tag_match.end()
        if depth == 0:
            end = text.find('>', pos)
            if end == -1:
                return None
            return (opener.start(), end + 1)


def remove_element(text, opener_re, tag='div'):
    """Remove the first element an opener pattern matches, contents and all."""
    span = element_span(text, opener_re, tag)
    if span is None:
        return text
    return text[:span[0]] + text[span[1]:]


def remove_div_block(text, opener_re):
    return remove_element(text, opener_re, 'div')


def remove_all_elements(text, opener_re, tag='div'):
    """Remove every element an opener pattern matches, not just the first."""
    while True:
        trimmed = remove_element(text, opener_re, tag)
        if trimmed == text:
            return text
        text = trimmed


def drop_empty_blocks(text, opener_re, tag='div'):
    """Remove blocks that matched a class but hold no link any more.

    Pruning the Blog/Guides/Pricing links leaves the footer column that held them
    as a heading with nothing under it, so the container goes too.
    """
    while True:
        removed = False
        pos = 0
        while True:
            span = element_span(text, opener_re, tag, pos)
            if span is None:
                break
            if re.search(r'<a\b', text[span[0]:span[1]], re.I):
                pos = span[1]
                continue
            text = text[:span[0]] + text[span[1]:]
            removed = True
            break
        if not removed:
            return text


def strip_site_chrome(build, text, page):
    """Take the website's navigation and article promos out of an app page.

    The app ships the tools only, so every link that pointed at the blog, a guide
    or one of the marketing pages is removed rather than rewritten: there is no
    in-app page for it to land on, and a rewritten link to a file the payload does
    not contain is exactly what made Blog fail inside 1.1.6.
    """
    text = remove_element(text, NAV_BLOCK_RE, 'nav')
    # One nav, not three: the site's inline strip and its scroll-to-top button
    # are replaced by the floating pill injected on every page below.
    text = remove_element(text, PAGE_NAV_RE, 'nav')
    text = SCROLL_TOP_RE.sub('', text)
    text = remove_element(text, ARTICLES_SECTION_RE, 'section')
    text = remove_element(text, ARTICLES_SECTION_RE, 'div')
    text = remove_element(text, GUIDES_SECTION_RE, 'section')
    # Guides and FAQs belong on timerhaven.com; inside the app they were the whole
    # of the page below the tool.
    text = remove_all_elements(text, ARTICLE_CARD_RE, 'div')
    text = remove_all_elements(text, FAQ_BLOCK_RE, 'details')
    text = remove_all_elements(text, SEO_ARTICLE_RE, 'section')
    text = SITE_LINK_RE.sub('', text)
    text = remove_all_elements(text, AD_SLOT_RE, 'div')
    text = remove_all_elements(text, AD_WRAPPER_RE, 'div')

    def one(m):
        href = HREF_RE.search(m.group(0))
        if not href:
            return m.group(0)
        target = build.resolve(page, href.group(2))
        if target is None:
            return m.group(0)                # external, #anchor, mailto: - kept
        if REMOVED_PAGE_RE.match(target) and target not in build.shipped:
            return ''
        # Any in-page link back to the launcher is the site's own breadcrumb. The
        # app draws a floating Back/Home pill on the same page, and these links
        # point at index.html - the English launcher - even on a Greek page.
        if re.match(r'^index(?:-[a-z]{2})?\.html$', target, re.I):
            return ''
        if build.is_article(target):
            return ''
        return m.group(0)

    text = remove_all_elements(text, READ_GUIDE_RE, 'a')
    text = remove_all_elements(text, BACK_LINK_RE, 'a')
    # The removed guide link sat alone in a paragraph of its own; an empty one
    # would leave a gap under the tool's title.
    text = EMPTY_P_RE.sub('', text)
    text = ANCHOR_RE.sub(one, text)
    text = drop_non_tool_data_tools(text)
    text = drop_empty_blocks(text, FOOTER_COLUMN_RE, 'div')
    text = drop_empty_blocks(text, FOOTER_LINKS_RE, 'div')
    return text


def drop_non_tool_data_tools(text):
    """Remove data-tool from anchors that do not name a shipped tool.

    The launcher's script rebuilds every data-tool anchor as tool-<lang>.html at
    run time, so a guide value (task-timer/task-timer-index) or a blog slug became
    a filename the payload has no page for - a dead tile produced after the build,
    where no static check could see it. Dropping the attribute leaves the href the
    build already resolved, which points at a real page.
    """

    def one(m):
        stem = re.sub(r'\.html$', '', m.group('value').strip(), flags=re.I)
        stem = re.sub(r'-[a-z]{2}$', '', stem)
        return m.group(0) if stem in TOOLS else ''

    return DATA_TOOL_RE.sub(one, text)


# The editorial intro every tool page carries above its form: a paragraph of
# marketing prose, a workflow tip and an author byline with a last-updated date.
# It is written for a reader who arrived from search, and inside the app it is the
# one thing above the tool on every page - the planner's form sat below the fold.
TOOL_INTRO_RE = re.compile(r'<div[^>]*id="tool-help"[^>]*>', re.I)
# The newsletter panel: a full-width card with an envelope icon, a headline
# ("Master Remote Collaboration") and a signup form. The app does not deliver that
# newsletter, so the panel offered something it could not finish and took the
# bottom of a phone screen. One quiet line points at the website instead.
NEWSLETTER_RE = re.compile(r'<div[^>]*class="[^"]*newsletter-signup[^"]*"[^>]*>', re.I)
SUBSCRIBE_LABELS = {
    'en': 'Weekly productivity tips: subscribe at timerhaven.com',
    'ar': 'نصائح إنتاجية أسبوعية: اشترك على timerhaven.com',
    'de': 'Wöchentliche Produktivitätstipps: timerhaven.com abonnieren',
    'el': 'Εβδομαδιαίες συμβουλές παραγωγικότητας: εγγραφείτε στο timerhaven.com',
    'es': 'Consejos semanales de productividad: suscríbete en timerhaven.com',
    'fr': 'Conseils de productivité hebdomadaires : abonnez-vous sur timerhaven.com',
    'ru': 'Еженедельные советы по продуктивности: подпишитесь на timerhaven.com',
}
SUBSCRIBE_NOTE = ('<p style="margin:14px 10px 6px;font-size:.8rem;line-height:1.4;'
                  'color:#64748b;text-align:center">%s</p>')


def trim_website_prose(text, page, build):
    """Drop the editorial intro and turn the newsletter panel into a line of text."""
    text = remove_all_elements(text, TOOL_INTRO_RE, 'div')
    while True:
        span = element_span(text, NEWSLETTER_RE, 'div')
        if span is None:
            break
        lang = build.lang_of(page)
        note = SUBSCRIBE_NOTE % SUBSCRIBE_LABELS.get(lang, SUBSCRIBE_LABELS['en'])
        text = text[:span[0]] + note + text[span[1]:]
    return text


def inject_launcher_style(text, page):
    """One screen, sixteen tools, no scrolling: app-only launcher styling."""
    if 'data-timerhaven="app-launcher"' in text:
        return text
    if not re.match(r'^index(?:-[a-z]{2})?\.html$', page, re.I):
        return text
    j = text.lower().rfind('</body>')
    if j >= 0:
        text = text[:j] + APP_LAUNCHER_SORT + text[j:]
    i = text.lower().rfind('</head>')
    if i < 0:
        return text
    return text[:i] + APP_LAUNCHER_STYLE + text[i:]


def inject_app_nav(text, page, build):
    """Add the floating Back/Home pill to every page but the launcher."""
    if 'data-timerhaven="app-nav"' in text:
        return text
    if re.match(r'^index(?:-[a-z]{2})?\.html$', page, re.I):
        return text                         # the launcher is Home already
    lang = build.lang_of(page)
    back = NAV_LABELS.get(lang, NAV_LABELS['en'])[0]
    home_page = 'index-%s.html' % lang if lang != 'en' else 'index.html'
    if not build.available(home_page):
        home_page = 'index.html'
    style = APP_NAV_STYLE
    j = text.lower().rfind('</head>')
    if j >= 0:
        text = text[:j] + style + text[j:]
    bar = ('<a class="th-appback" href="' + home_page + '" data-timerhaven="app-nav">'
           '← ' + back + '</a>\n')
    m = re.search(r'<body\b[^>]*>', text, re.I)
    if m:
        text = text[:m.end()] + '\n' + bar + text[m.end():]
    else:
        text = bar + text
    if 'time-input-box' in text:
        i = text.lower().rfind('</body>')
        if i >= 0:
            text = text[:i] + APP_STEPPER + text[i:]
        else:
            text += APP_STEPPER
    return text


def fix_tool_count(text):
    """Make the "All Tools (n)" pill count the cards actually on the page.

    The label was typed by hand, so it still said 15 when the launcher showed 16.
    """
    cards = len(re.findall(r'class=["\'][^"\']*\bmenu-card\b', text))
    if not cards:
        return text
    return re.sub(r'(data-category=["\']all["\'][^>]*>)([^<]*?)\b\d+(\s*\))',
                  lambda m: m.group(1) + m.group(2) + str(cards) + m.group(3),
                  text, flags=re.I)


VIEWPORT_RE = re.compile(r'<meta[^>]+name=["\']viewport["\']', re.I)
VIEWPORT_META = '<meta name="viewport" content="width=device-width, initial-scale=1">'


def ensure_viewport(text):
    """Give the page a device-width viewport, which one page was missing.

    A page without it is laid out at 980 CSS px and scaled to fit the screen, so
    it opens zoomed out with tiny text - what "the tool opens minimized" means on
    iOS. Android's WebView leaves useWideViewPort off, so it lays such a page out
    at the device width and the tag is never needed there; that is why only the
    iPhone showed it. The page that lacked it was the English meeting planner.
    """
    if VIEWPORT_RE.search(text):
        return text
    head = re.search(r'<head[^>]*>', text, re.I)
    if not head:
        return text
    # After <meta charset>: browsers only honour a charset within the first 1024
    # bytes, so the new tag goes behind it rather than in front.
    charset = re.search(r'<meta[^>]+charset[^>]*>', text[head.end():head.end() + 1024], re.I)
    at = head.end() + (charset.end() if charset else 0)
    return text[:at] + '\n  ' + VIEWPORT_META + text[at:]


def drop_store_promos(text, cfg):
    """Remove the store promotion this app cannot honour."""
    text = remove_div_block(text, CHROME_EXT_BANNER_RE)
    text = CHROME_STORE_ANCHOR_RE.sub('', text)
    if cfg['drop_play_store']:
        text = remove_div_block(text, PROMO_BANNER_RE)
        text = remove_div_block(text, PROMO_HERO_RE)
        text = PLAY_ANCHOR_RE.sub('', text)
        text = PLAY_IMAGE_RE.sub('', text)
    else:
        # This target keeps Play, so keep its badge - but serve it from the
        # payload, not from a host the WebView cannot read.
        text = PLAY_BADGE_RE.sub(PLAY_BADGE_LOCAL, text)
    if cfg['drop_app_store']:
        text = APPLE_ANCHOR_RE.sub('', text)
        text = APPLE_IMAGE_RE.sub('', text)
    return text


def strip_i18n_keys(text, keys):
    """Drop translation entries whose markup is gone from this payload."""
    for key in keys:
        text = re.sub(
            r'[ \t]*["\']' + re.escape(key) + r'["\']\s*:\s*"(?:[^"\\]|\\.)*"\s*,?[ \t]*\r?\n?',
            '', text)
    return text


def strip_css_rules(text, selectors):
    """Drop rule blocks whose selector only matches markup this payload omits.

    The leading newline is matched and put back: consuming it (the old pattern
    started at the selector) joined the previous rule's closing brace to whatever
    followed, and removing the last rule inside a media query left "@media (...) {}"
    sitting against the brace before it.
    """
    for selector in selectors:
        text = re.sub(
            r'(?:^|\n)[ \t]*[^{}\n]*' + re.escape(selector) + r'[^{}\n]*\{[^{}]*\}',
            '\n', text)
    # A media query whose every rule was just removed has nothing left to say.
    text = re.sub(r'\n?[ \t]*@media[^{}]*\{\s*\}', '', text)
    return re.sub(r'\n{3,}', '\n\n', text)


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


def rewrite_refs(build, text, page):
    """Make every local ref app-safe: relative, and pointed at content we ship."""

    def one(url):
        target = build.resolve(page, url)
        if target is None:
            return None
        if target.endswith('.asset'):        # already rewritten by an earlier pass
            target = target[:-len('.asset')]
        tail = build.tail_of(url)
        if build.is_article(target):
            # The app ships no articles, so this one stays where it is published.
            return 'https://timerhaven.com/' + target + tail
        if not target.endswith('.html'):
            # Root-relative asset paths are meaningless under file:///android_asset.
            if url.startswith('/') and build.available(target):
                return build.relative_to(page, build.out_rel(target)) + tail
            return None
        twin = build.en_twin(target)
        if twin:
            return build.relative_to(page, twin) + tail
        if re.match(r'^(%s)/index\.html$' % '|'.join(LANGS), target):
            lang = target.split('/')[0]
            if build.available('index-%s.html' % lang):
                return build.relative_to(page, 'index-%s.html' % lang) + tail
        if url.startswith('/') and build.available(target):
            return build.relative_to(page, target) + tail
        return None

    def attr(m):
        url = m.group('url')
        new = one(url)
        if new is None and build.cfg['script_asset'] and url.endswith('.js'):
            # Metro will not copy a .js file as an asset, so a local script is
            # referenced at its .asset copy. This is what lets a vendor script
            # ship once instead of being inlined into every page that loads it.
            target = build.resolve(page, url)
            if target and not target.startswith('/') and os.path.isfile(build.src_path(target)):
                new = build.relative_to(page, target) + '.asset' + build.tail_of(url)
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
        if url == '/':
            # A bare slash in a string literal is a path separator, as in
            # `location.origin.replace(/\/$/, '') + '/' + href`. Rewriting it to
            # index.html spliced 'index.html' into every URL built that way, so a
            # localized launcher navigated to https://hostindex.htmlcalendar-fr.html.
            return m.group(0)
        target = build.resolve(page, url)
        if target is not None and build.available(target):
            return m.group('q') + build.relative_to(page, build.out_rel(target)) + build.tail_of(url) + m.group('q')
        # A leading-slash *prefix*, as in '/meeting-planner-' + lang + '.html',
        # names files relative to the site root - the device root in the app, so
        # language switching sent the WebView to file:///meeting-planner-de.html.
        # Rebasing it keeps the concatenation working.
        stem = url[1:-1]
        if url.endswith('-') and any(n.startswith(stem) for n in build.root_files):
            return m.group('q') + relative_prefix(page, stem + '-') + m.group('q')
        return m.group(0)

    def css_url(m):
        url = m.group(1)
        target = build.resolve(page, url)
        if target is None or not build.available(target):
            return m.group(0)
        return 'url(' + build.relative_to(page, build.out_rel(target)) + build.tail_of(url) + ')'

    def article_literal(m):
        target = build.resolve(page, m.group('url'))
        if target is None or not build.is_article(target):
            return m.group(0)
        return m.group('q') + 'https://timerhaven.com/' + target + m.group('q')

    def data_literal(m):
        target = build.resolve(page, m.group('url'))
        if target is None or not build.available(target):
            return m.group(0)
        return m.group('q') + build.relative_to(page, build.out_rel(target)) + m.group('q')

    text = ATTR_RE.sub(attr, text)
    text = SRCSET_RE.sub(srcset, text)
    text = ARTICLE_LITERAL_RE.sub(article_literal, text)
    text = CSS_URL_RE.sub(css_url, text)
    if build.cfg['json_asset']:
        text = DATA_NAMES_RE.sub(data_literal, text)
    return LITERAL_RE.sub(literal, text)


def extract_refs(text):
    """Every local reference in a file's text, by type."""
    refs = []
    for m in ATTR_RE.finditer(text):
        refs.append(m.group('url'))
    for m in SRCSET_RE.finditer(text):
        for part in m.group('list').split(','):
            url = part.strip().split()[0] if part.strip() else ''
            if url:
                refs.append(url)
    for m in re.finditer(r'url\(\s*["\']?([^"\')]+)["\']?\s*\)', text, re.I):
        refs.append(m.group(1))
    for m in DATA_LITERAL_RE.finditer(text):
        refs.append(m.group('url'))
    for m in ASSET_LITERAL_RE.finditer(text):
        refs.append(m.group('url'))
    for m in LITERAL_RE.finditer(text):
        url = m.group('url')
        # Data files only: a script literal naming a page is a fallback candidate
        # in a try-list, so an absent one is expected rather than broken.
        if not url.split('#')[0].split('?')[0].endswith('.html'):
            refs.append(url)
    return refs


# --------------------------------------------------------------------------- #
# The walk
# --------------------------------------------------------------------------- #

def want(build, rel):
    rel = os.path.normpath(rel).replace(os.sep, '/')
    if rel in build.seen:
        return
    build.seen.add(rel)
    if not build.available(rel):
        build.unresolved.append(rel)
        return
    build.queue.append(rel)


def copy_asset(build, rel, from_rel):
    """Copy one referenced asset, and pull in whatever it references itself."""
    base = rel[:-len('.asset')] if rel.endswith('.asset') else rel
    if base in SKIP_FILES:
        return
    # Pages are written by bundle(), which transforms them. Copying one here would
    # overwrite that with the raw source: newsletter.js and i18n.js both name
    # index.html, and the verbatim copy dropped the fetch shim from the launcher.
    if base.endswith('.html') or base.endswith('.htm'):
        return
    # Stylesheets and scripts refer to each other (a font stack, a l10n bundle),
    # so the walk needs a visited set or it recurses until the stack dies.
    if base in build.asset_seen:
        return
    build.asset_seen.add(base)
    source = build.src_path(base)
    if not os.path.isfile(source):
        return
    ext = os.path.splitext(base)[1].lower()
    if ext in SKIP_EXT:
        return

    dest_rel = build.out_rel(base)
    dest = build.out_path(dest_rel)

    # A script is rewritten on the way in, so its copy is compared as text and
    # not with filecmp.
    payload = None
    if ext == '.js':
        # newline='' keeps the file's own line endings: reading in text mode would
        # translate every CRLF to LF, so a script whose only change is one URL
        # would show up as a whole-file rewrite.
        with io.open(source, encoding='utf-8', errors='replace', newline='') as fh:
            payload = absolutise_endpoints(fh.read())
    elif ext == '.css' and build.cfg['dead_css_selectors']:
        with io.open(source, encoding='utf-8', errors='replace', newline='') as fh:
            payload = strip_css_rules(fh.read(), build.cfg['dead_css_selectors'])

    must_copy = True
    if os.path.isfile(dest):
        try:
            if payload is None:
                must_copy = not filecmp.cmp(source, dest, shallow=False)
            else:
                with io.open(dest, 'rb') as fh:
                    must_copy = fh.read() != payload.encode('utf-8')
        except OSError:
            must_copy = True
    if must_copy:
        if build.verbose:
            print('  asset', dest_rel)
        if not build.dry:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            if payload is None:
                shutil.copyfile(source, dest)
            else:
                with io.open(dest, 'w', encoding='utf-8', newline='') as fh:
                    fh.write(payload)
        build.assets.append(dest_rel)

    # A stylesheet's url() and a script's asset literals are resolved against the
    # asset's own directory, not the page that loaded it.
    if ext in ('.css', '.js'):
        if payload is not None:
            text = payload
        else:
            with io.open(source, encoding='utf-8', errors='replace') as fh:
                text = fh.read()
        for ref in extract_refs(text):
            target = build.resolve(base, ref)
            if target is None:
                continue
            if target.endswith('.asset'):
                target = target[:-len('.asset')]
            if target.endswith('.html') or target.endswith('.htm'):
                if not build.is_article(target):
                    want(build, target)
            elif build.available(target):
                copy_asset(build, target, base)
            elif ref.startswith('/') and re.search(r'\.[a-z0-9]{1,5}$', ref, re.I):
                # An absolute path inside a stylesheet or script is a website
                # root path; the payload resolves them against the device root.
                # Only real filenames are reported: a minified regex ends in
                # things like '/g,' and is not a missing asset.
                build.unresolved.append('%s -> %s (absolute path, broken in WebView)' % (base, ref))


def bundle(build, rel):
    """Write one HTML page (transformed) and pull in everything it references."""
    source_rel = PAGE_OVERRIDES.get(rel, rel)
    source = build.src_path(source_rel)
    if not os.path.isfile(source):
        # An app-only page - the privacy policy the apps ship instead of the
        # website's - has no source on the site, so it is read from the tree it
        # already sits in. Returning early left it untouched: it kept a full
        # website footer, links to pages the payload does not contain, and none of
        # the app chrome every other page gets.
        existing = build.out_path(rel)
        if not os.path.isfile(existing):
            return
        source = existing

    with io.open(source, encoding='utf-8', errors='replace') as fh:
        raw = fh.read()
    raw = strip_injected_blocks(raw)

    before = len(re.findall(r'googletagmanager|adsbygoogle|gtag\s*\(', raw, re.I))
    text = strip_website_only(raw)
    text = strip_monetization(text)
    text = drop_store_promos(text, build.cfg)
    text = trim_website_prose(text, rel, build)
    if build.cfg['dead_i18n_keys']:
        text = strip_i18n_keys(text, build.cfg['dead_i18n_keys'])
    # The tip jar is a website widget that floats over the tool grid. The app has
    # its own support flow, and its Support page is not shipped, so the widget is
    # an orphan button over the tools: dropped whether or not its script is here.
    text = KO_FI_RE.sub('', text)
    # Before the ref pass: the links the chrome carries are named the way the
    # website names them, so they are removed while their targets are still
    # recognisable rather than after being rewritten into local filenames.
    text = strip_site_chrome(build, text, rel)
    # Absolutise after the ref pass: a local /api/ path is unresolvable in the
    # payload, and rewrite_refs leaves it untouched, which is what this needs.
    text = inject_shim(absolutise_endpoints(rewrite_refs(build, text, rel)))
    text = fix_tool_count(text)
    text = ensure_viewport(text)
    # No "more guides" line: the app is the tools and the subscription window.
    text = inject_launcher_style(text, rel)
    text = inject_app_nav(text, rel, build)
    if before:
        build.stripped.append(rel)

    dest = build.out_path(rel)
    if not build.dry:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with io.open(dest, 'w', encoding='utf-8', newline='') as fh:
            fh.write(text)
    build.copied.append(rel)

    for ref in extract_refs(text):
        target = build.resolve(rel, ref)
        if target is None:
            continue
        if target.endswith('.asset'):
            target = target[:-len('.asset')]
        if target.endswith('.html'):
            if build.is_article(target):
                continue                        # repointed at app-articles already
            want(build, target)
        else:
            copy_asset(build, target, rel)


def write_manifest(build):
    """Register every payload file with Metro.

    Metro only ships files that are require()d - `assetBundlePatterns` no longer
    does anything in current SDKs - so every page and runtime file the WebView
    can reach is listed here. Without it the app shipped index.html alone and
    every tool tile opened a blank page.
    """
    files = []
    for dirpath, _, filenames in os.walk(build.out):
        for name in sorted(filenames):
            if os.path.splitext(name)[1].lower() not in MANIFEST_EXTS:
                continue
            rel = os.path.relpath(os.path.join(dirpath, name), build.out).replace(os.sep, '/')
            if rel == 'manifest.js':
                continue
            files.append(rel.replace("'", "\\'"))
    files.sort()
    body = '\n'.join("  require('./%s')," % f for f in files)
    text = ('// AUTO-GENERATED by build_app_payload.py - do not edit.\n'
            '// Metro only bundles assets that are require()d, so every page and runtime\n'
            '// file reachable from the WebView is registered here.\n'
            'module.exports = [\n' + body + '\n];\n')
    if not build.dry:
        with io.open(os.path.join(build.out, 'manifest.js'), 'w', encoding='utf-8', newline='') as fh:
            fh.write(text)
    return len(files)


# One node process compiles every inline script: two extras (subprocess,
# tempfile) and a few milliseconds, against a class of bug that shipped a page
# whose tool could not run at all.
SCRIPT_CHECK_JS = """const fs = require('fs');
const items = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const bad = [];
for (const item of items) {
  try { new Function(item.code); } catch (e) { bad.push(item.label + ': ' + e.message); }
}
process.stdout.write(JSON.stringify(bad));
"""


def find_node():
    for name in ('node', 'node.exe'):
        found = shutil.which(name)
        if found:
            return found
    return None


def check_script_syntax(scripts):
    """Compile every inline page script, returning the ones that do not parse.

    Skipped when node is not on PATH: the payload build does not need it, and
    both app repos ship their own for Metro anyway.
    """
    node = find_node()
    if not node or not scripts:
        return []
    tmp = tempfile.mkdtemp(prefix='th-scripts-')
    try:
        checker = os.path.join(tmp, 'check.js')
        payload = os.path.join(tmp, 'scripts.json')
        with io.open(checker, 'w', encoding='utf-8') as fh:
            fh.write(SCRIPT_CHECK_JS)
        with io.open(payload, 'w', encoding='utf-8') as fh:
            json.dump([{'label': l, 'code': c} for l, c in scripts], fh)
        proc = subprocess.run([node, checker, payload], capture_output=True, text=True)
        if proc.returncode != 0:
            return []                   # checker itself failed: not a page fault
        try:
            return json.loads(proc.stdout or '[]')
        except ValueError:
            return []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def self_check(build):
    """Confirm the tree really is app-safe: no ref may point at the device root.

    Attributes and stylesheet urls are the classes that break rendering and must
    be empty. Script fallback lists are listed but not fatal: their entries are
    tried in order, and one that resolves to nothing is dead on the website too.
    """
    bad_attrs, bad_literals, bad_json, dangling = [], [], [], []
    scripts = []
    for dirpath, _, filenames in os.walk(build.out):
        for name in filenames:
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, build.out).replace(os.sep, '/')
            # A data file that does not parse is worse than a missing one: the
            # request succeeds, json() throws, and the page silently shows a stub.
            if name.endswith('.json') or name.endswith('.json.asset'):
                try:
                    with io.open(path, encoding='utf-8') as fh:
                        json.load(fh)
                except Exception as e:                                  # noqa: BLE001
                    bad_json.append('%s: %s' % (rel, e))
                continue
            if not name.endswith('.html'):
                continue
            with io.open(path, encoding='utf-8', errors='replace') as fh:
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
            for m in INLINE_SCRIPT_RE.finditer(text):
                # JSON-LD and other data blocks are not JavaScript; compiling them
                # reported every article page as a broken script.
                kind = NON_JS_TYPE_RE.search(m.group(1))
                if kind and 'javascript' not in kind.group(1).lower() and kind.group(1).lower() != 'module':
                    continue
                # Tiny blocks are snippets and config, not the tool's logic.
                if len(m.group(2).strip()) > 200:
                    scripts.append((rel, m.group(2)))
            # A page link the payload cannot answer is the defect that shipped in
            # 1.1.6: the launcher offered Blog and the tap loaded nothing.
            for m in ANCHOR_RE.finditer(text):
                href = HREF_RE.search(m.group(0))
                if not href:
                    continue
                target = build.resolve(rel, href.group(2))
                if target is None or not target.endswith('.html'):
                    continue
                if not os.path.isfile(build.out_path(target)):
                    dangling.append('%s -> %s' % (rel, target))
    return bad_attrs, bad_literals, bad_json, dangling, check_script_syntax(scripts)


def rmrf(path):
    if not os.path.isdir(path):
        return
    for entry in os.listdir(path):
        p = os.path.join(path, entry)
        if os.path.isdir(p) and not os.path.islink(p):
            rmrf(p)
        else:
            try:
                os.remove(p)
            except OSError as e:
                if getattr(e, 'winerror', None) in (32, 5):
                    raise SystemExit(
                        'cannot clear %s (file in use).\n'
                        'Stop anything serving that directory - a dev server or a preview - '
                        'then build again.' % os.path.relpath(p, path))
                raise
    try:
        os.rmdir(path)
    except OSError:
        pass                                    # empty but still held open


def entries_for(build):
    entries = ['index.html']
    for lang in LANGS:
        entries.append('index-%s.html' % lang)
    for tool in TOOLS:
        # Only the page the website actually serves is an entry point: the -en
        # twin where one exists, and the bare page for alarm, which never had one.
        entries.append('%s.html' % tool if tool in NO_EN_TWIN else '%s-en.html' % tool)
        for lang in LANGS:
            entries.append('%s-%s.html' % (tool, lang))
    entries.extend(build.cfg['extra_entries'])
    return entries


def run(target, src, out, dry=False, verbose=False):
    build = Build(target, src, out, dry=dry, verbose=verbose)

    if not os.path.isdir(src):
        raise SystemExit('source not found: %s' % src)

    if build.cfg['fresh'] and not dry:
        rmrf(out)

    if not dry:
        os.makedirs(out, exist_ok=True)

    entries = entries_for(build)
    build.shipped = set(entries)
    missing = [e for e in entries if not os.path.isfile(build.src_path(e))]
    for rel in entries:
        if rel not in missing:
            want(build, rel)

    i = 0
    while i < len(build.queue):
        bundle(build, build.queue[i])
        i += 1

    # Whole directories the target ships regardless of what links to them: the
    # iOS payload relies on these being present for runtime-loaded scripts.
    for directory in build.cfg['copy_dirs']:
        abs_dir = build.src_path(directory)
        if not os.path.isdir(abs_dir):
            continue
        for name in sorted(os.listdir(abs_dir)):
            rel = directory + '/' + name
            if os.path.isfile(build.src_path(rel)):
                copy_asset(build, rel, directory)
    if build.cfg['copy_dirs']:
        # copy_asset only walks css/js refs one level; the loop above already
        # pulled every top-level file in those directories into the queue.
        pass

    # Prune pages the walk did not keep. A fresh target is rebuilt from scratch,
    # so only the merge target (which also holds the app's own files) has any.
    if not build.cfg['fresh']:
        keep = set(build.queue)
        for dirpath, _, filenames in os.walk(out):
            for name in filenames:
                if not name.endswith('.html'):
                    continue
                rel = os.path.relpath(os.path.join(dirpath, name), out).replace(os.sep, '/')
                if rel not in keep:
                    build.stale.append(rel)
                    if not dry:
                        os.remove(os.path.join(dirpath, name))
        if not dry:
            for dirpath, _, _ in sorted(os.walk(out), key=lambda t: -t[0].count(os.sep)):
                if os.path.abspath(dirpath) == os.path.abspath(out):
                    continue
                try:
                    os.rmdir(dirpath)
                except OSError:
                    pass

    registered = write_manifest(build) if build.cfg['write_manifest'] else 0

    print('%s' % ('[dry-run] ' if dry else '') + build.cfg['label'])
    print('  source                     : %s' % src)
    print('  output                     : %s' % out)
    print('  pages generated            : %d' % len(build.copied))
    print('  assets copied or refreshed : %d' % len(set(build.assets)))
    print('  stale pages removed        : %d' % len(build.stale))
    print('  entry pages missing        : %d %s' % (len(missing), missing or ''))
    print('  unresolved references      : %d' % len(build.unresolved))
    for u in sorted(set(build.unresolved))[:15]:
        print('    - %s' % u)
    if registered:
        print('  registered for Metro       : %d file(s) in manifest.js' % registered)
    if build.stripped:
        print('  ad/analytics stripped from : %d page(s)' % len(build.stripped))

    bad_attrs = bad_literals = bad_json = dangling = bad_js = []
    if not dry:
        bad_attrs, bad_literals, bad_json, dangling, bad_js = self_check(build)
        print('  root-relative refs left    : %d' % len(set(bad_attrs)))
        for b in sorted(set(bad_attrs))[:10]:
            print('    ! %s' % b)
        print('  unparseable data files     : %d' % len(bad_json))
        for b in bad_json:
            print('    ! %s' % b)
        print('  script fallbacks left      : %d (dead outside the app too)' % len(set(bad_literals)))
        print('  links to missing pages      : %d' % len(set(dangling)))
        for d in sorted(set(dangling))[:10]:
            print('    ! %s' % d)
        print('  inline scripts unparseable  : %d' % len(bad_js))
        for b in bad_js[:8]:
            print('    ! %s' % b)

    if not dry and bad_json:
        raise SystemExit('unparseable data file(s): %s' % ', '.join(bad_json))
    # A tool page whose script does not compile loads and then ignores every tap.
    if not dry and bad_js:
        raise SystemExit('inline page script(s) do not parse: %s' % '; '.join(bad_js[:6]))
    # A tap that loads nothing is worse than a missing page: it strands the user.
    if not dry and dangling:
        raise SystemExit('pages link to files the payload does not ship: %s'
                         % ', '.join(sorted(set(dangling))[:6]))
    # A missing tool page is the failure that once shipped a build with seven
    # blank tools, so it fails the build rather than warning.
    fatal = [e for e in missing if e.split('-')[0] in TOOLS or e in ('index.html',)]
    if fatal:
        raise SystemExit('entry page(s) missing from the source: %s' % ', '.join(fatal))
    return build


# --------------------------------------------------------------------------- #
# Sharing this file with the app repos
# --------------------------------------------------------------------------- #

# Where the vendored copies live, relative to a checkout of each app repo, with
# the repo root found by walking up from this file (website/ -> Projects/).
COPIES = [
    (os.path.join('TimerHaven-App', 'TimerHavenApp'), os.path.join('scripts', 'app_payload.py')),
    (os.path.join('TimerHaven-App', 'timerhavenNewApp-Android'), os.path.join('tools', 'app_payload.py')),
]

# A copy carries the hash of the canonical file it came from. CI checks one app
# repo at a time and cannot see the other checkouts, so without this a drift
# check there could only ever pass.
PIN_NAME = 'app_payload.sha256'


def projects_root():
    """The directory holding the sibling checkouts, derived from this file."""
    here = os.path.dirname(os.path.abspath(__file__))          # <site>/scripts
    site = os.path.dirname(here)                              # <site>
    return os.path.dirname(os.path.dirname(site))             # Projects


def copy_targets():
    root = projects_root()
    found = []
    for repo, rel in COPIES:
        dest = os.path.join(root, repo, rel)
        if os.path.isdir(os.path.dirname(dest)):
            found.append(dest)
    return found


def digest(path):
    """Hash the generator with its line endings normalised.

    Both app repos have autocrlf on, so checking this copy out on Windows
    rewrites it to CRLF. Hashing raw bytes made an untouched fresh clone report
    MODIFIED, which is not the drift the gate is meant to catch.
    """
    with open(path, 'rb') as fh:
        body = fh.read().replace(b'\r\n', b'\n').replace(b'\r', b'\n')
    return hashlib.sha256(body).hexdigest()


def pin_path(copy_path):
    return os.path.join(os.path.dirname(copy_path), PIN_NAME)


def read_pin(copy_path):
    path = pin_path(copy_path)
    if not os.path.isfile(path):
        return None
    with io.open(path, encoding='utf-8') as fh:
        parts = fh.read().split()
    return parts[0] if parts else None


def write_pin(copy_path, value):
    with io.open(pin_path(copy_path), 'w', encoding='utf-8', newline='\n') as fh:
        fh.write('%s  %s\n' % (value, os.path.basename(copy_path)))


def install():
    me = os.path.abspath(__file__)
    with io.open(me, encoding='utf-8') as fh:
        mine = fh.read()
    mine_digest = digest(me)
    targets = copy_targets()
    if not targets:
        raise SystemExit('no app checkout found beside %s' % projects_root())
    for dest in targets:
        if os.path.abspath(dest) == me:
            continue
        same = os.path.isfile(dest) and filecmp.cmp(me, dest, shallow=False)
        with io.open(dest, 'w', encoding='utf-8', newline='') as fh:
            fh.write(mine)
        write_pin(dest, mine_digest)
        print('%s %s' % ('unchanged' if same else 'wrote   ', dest))


def check():
    """Fail when a vendored copy is not the pinned canonical generator.

    Beside the website checkout the canonical file is the reference. On its own -
    in CI, or in a clone of a single app repo - a copy cannot see the canonical,
    so it is compared with the hash recorded when it was vendored. That is the
    drift this guards: the rules being edited here instead of in the website
    repo, or a vendored copy left behind by a sync.
    """
    me = os.path.abspath(__file__)
    mine = digest(me)
    copies = [d for d in copy_targets() if os.path.abspath(d) != me]

    if not copies:
        pinned = read_pin(me)
        if pinned is None:
            print('no %s beside %s - cannot verify this copy' % (PIN_NAME, os.path.basename(me)))
            print('Re-vendor it from the website repo: python scripts/build_app_payload.py --install')
            return 2
        if pinned == mine:
            print('in sync  %s (pinned %s)' % (os.path.basename(me), mine[:12]))
            return 0
        print('MODIFIED %s: %s, pinned %s' % (me, mine[:12], pinned[:12]))
        print('\nThis copy no longer matches the canonical generator it came from.')
        print('Edit the rules in the website repo, then re-vendor:')
        print('  python scripts/build_app_payload.py --install')
        return 2

    bad = 0
    for dest in copies:
        if not os.path.isfile(dest):
            print('MISSING  %s' % dest)
            bad += 1
            continue
        if not filecmp.cmp(me, dest, shallow=False):
            print('DIFFERS  %s' % dest)
            bad += 1
            continue
        pinned = read_pin(dest)
        if pinned != mine:
            print('PIN STALE %s (%s, expected %s)' % (dest, pinned, mine[:12]))
            bad += 1
            continue
        print('in sync  %s' % dest)

    if bad:
        print('\nA vendored generator is not the canonical copy.')
        print('Run: python scripts/build_app_payload.py --install')
        return 2
    return 0


# --------------------------------------------------------------------------- #

def main(argv):
    if '--install' in argv:
        install()
        return 0
    if '--check' in argv:
        return check()

    def opt(name, default=None):
        for i, arg in enumerate(argv):
            if arg == name and i + 1 < len(argv):
                return argv[i + 1]
            if arg.startswith(name + '='):
                return arg.split('=', 1)[1]
        return default

    target = opt('--target')
    if target not in TARGETS:
        raise SystemExit('--target must be one of: %s' % ', '.join(TARGETS))
    src = opt('--src')
    out = opt('--out')
    if not src or not out:
        raise SystemExit('--src and --out are required')
    run(target,
        os.path.abspath(src),
        os.path.abspath(out),
        dry='--dry-run' in argv,
        verbose='--verbose' in argv)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

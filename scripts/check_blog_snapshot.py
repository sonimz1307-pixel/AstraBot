"""Validate the preserved public blog without network or application services."""
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit, unquote
import hashlib
import json
import xml.etree.ElementTree as ET

REPO = Path(__file__).resolve().parents[1]
BLOG = REPO / 'web_workspace_frontend/blog'

class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.h1 = 0
        self.canonical = []
        self.links = []
        self.assets = []
        self.ids = set()
        self.in_title = False
        self.title = ''
        self.description = ''
        self.json_ld = []
        self.current_json = None

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if d.get('id'):
            self.ids.add(d['id'])
        if tag == 'h1':
            self.h1 += 1
        if tag == 'title':
            self.in_title = True
        if tag == 'link' and d.get('rel') == 'canonical':
            self.canonical.append(d.get('href'))
        if tag == 'meta' and d.get('name') == 'description':
            self.description = d.get('content', '')
        if tag == 'a' and d.get('href'):
            self.links.append(d['href'])
        if tag in ('img', 'script') and d.get('src'):
            self.assets.append(d['src'])
        if tag == 'link' and d.get('rel') == 'stylesheet':
            self.assets.append(d.get('href', ''))
        if tag == 'script' and d.get('type') == 'application/ld+json':
            self.current_json = ''

    def handle_endtag(self, tag):
        if tag == 'title':
            self.in_title = False
        if tag == 'script' and self.current_json is not None:
            self.json_ld.append(json.loads(self.current_json))
            self.current_json = None

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        if self.current_json is not None:
            self.current_json += data

def check():
    manifest = json.loads((REPO / 'docs/blog-source-manifest.json').read_text(encoding='utf-8'))
    expected = manifest['files']
    actual = {p.relative_to(BLOG).as_posix() for p in BLOG.rglob('*') if p.is_file()}
    assert actual == set(expected), f'Untracked or missing blog files: {actual ^ set(expected)}'
    for rel, info in expected.items():
        data = (BLOG / rel).read_bytes()
        assert hashlib.sha256(data).hexdigest() == info['sha256'], f'Snapshot changed: {rel}; review content and update manifest'
        assert len(data) == info['bytes'], f'Size mismatch: {rel}'

    sitemap = [n.text for n in ET.parse(REPO / 'docs/blog-live-sitemap.xml').findall('.//{*}loc')]
    assert len(sitemap) == len(set(sitemap)) == manifest['sitemap_url_count']
    assert 'Sitemap: https://nabex.ru/sitemap.xml' in (REPO / 'docs/blog-live-robots.txt').read_text()
    pages = {}
    for file in BLOG.rglob('index.html'):
        relative = file.parent.relative_to(BLOG).as_posix()
        path = '/blog/' + (relative + '/' if relative != '.' else '')
        page = Page()
        source = file.read_text(encoding='utf-8')
        page.feed(source)
        assert source.count('id="nabex-blog-theme-boot-v1"') == 1, (path, 'theme boot')
        assert source.index('id="nabex-blog-theme-boot-v1"') < source.index('rel="stylesheet"'), (path, 'theme applied too late')
        assert '/blog/blog-theme.css?v=' in source and '/blog/blog-theme.js?v=' in source, (path, 'missing shared theme')
        assert page.h1 == 1, (path, 'H1 count', page.h1)
        assert page.title.strip() and page.description.strip(), (path, 'missing metadata')
        assert page.canonical == ['https://nabex.ru' + path], (path, 'canonical')
        assert 'https://nabex.ru' + path in sitemap, (path, 'missing sitemap URL')
        pages[path] = page
    assert len(pages) - 1 == manifest['article_count']
    assert len({p.title for p in pages.values()}) == len(pages), 'Duplicate titles'

    linked_articles = set()
    for path, page in pages.items():
        for href in page.links + page.assets:
            url = urlsplit(urljoin('https://nabex.ru' + path, href))
            if url.netloc != 'nabex.ru' or not url.path.startswith('/blog/'):
                continue
            rel = unquote(url.path.removeprefix('/blog/'))
            target = BLOG / rel
            if url.path.endswith('/'):
                target /= 'index.html'
            assert target.is_file(), (path, 'broken local link', href)
            if url.fragment and url.path in pages:
                assert unquote(url.fragment) in pages[url.path].ids, (path, 'missing anchor', href)
            if path == '/blog/' and url.path in pages and url.path != '/blog/':
                linked_articles.add(url.path)
    assert len(linked_articles) == manifest['article_count'], 'Some articles are absent from blog index'
    assert 'Модель доступна на сайте и в Telegram-боте.' not in (BLOG/'happywan-standard/index.html').read_text(encoding='utf-8')
    print(f"Blog source verified: {len(pages)-1} articles, {len(expected)} files, {len(sitemap)} sitemap URLs; theme hooks, metadata, JSON-LD, local links, anchors and assets passed.")

if __name__ == '__main__':
    check()

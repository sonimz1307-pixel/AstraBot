"""Check the exact production snapshot, executable syntax, and local asset references."""
from html.parser import HTMLParser
import json
from pathlib import Path
import posixpath
import subprocess
import tempfile
from urllib.parse import unquote, urlsplit

from timeweb_site_release import RELEASE, release_data


class HTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs, self.inline = [], []
        self.code, self.module, self.active = '', False, False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'script':
            self.active = 'src' not in attrs and attrs.get('type', '') in ['', 'text/javascript', 'module']
            self.module = attrs.get('type') == 'module'
            self.code = ''
            if attrs.get('src'):
                self.refs.append(attrs['src'])
        if tag == 'link' and attrs.get('rel') in ['stylesheet', 'preload'] and attrs.get('href'):
            self.refs.append(attrs['href'])
        if tag in ['img', 'video', 'source']:
            self.refs.extend(attrs[k] for k in ['src', 'poster', 'data-showcase-src'] if attrs.get(k))

    def handle_data(self, data):
        if self.active:
            self.code += data

    def handle_endtag(self, tag):
        if tag == 'script' and self.active:
            self.inline.append((self.module, self.code))
            self.active = False


def syntax(path):
    subprocess.run(['node', '--check', str(path)], check=True, capture_output=True)


def main():
    manifest, payload = release_data()
    known = set(payload) | set(manifest['protected_files'])
    inline_count = 0
    with tempfile.TemporaryDirectory(prefix='nabex-inline-check-') as temporary:
        for name, data in payload.items():
            if Path(name).suffix in ['.js', '.mjs']:
                syntax(RELEASE / 'site' / name)
            if not name.endswith('.html'):
                continue
            parser = HTML()
            parser.feed(data.decode('utf-8'))
            for ref in parser.refs:
                url = urlsplit(ref)
                if url.scheme or url.netloc or not url.path or url.path.startswith('/api/'):
                    continue  # These URLs are served by an external host or backend proxy.
                target = posixpath.normpath(unquote(url.path).lstrip('/') if url.path.startswith('/')
                                            else posixpath.join(posixpath.dirname(name), unquote(url.path)))
                if target not in known:
                    raise ValueError('Missing local asset: ' + name + ' -> ' + ref)
            for module, code in parser.inline:
                inline_count += 1
                path = Path(temporary) / (str(inline_count) + ('.mjs' if module else '.js'))
                path.write_text(code, encoding='utf-8')
                syntax(path)
    home = payload['index.html'].decode()
    assert home.count('<video ') == 15, 'Expected all 15 preview elements'
    assert 'studio-previews-h264-compact-v1/' in home
    assert 'nabex-inline-workspace-loader-v1' in home
    assert '/blog/?v=blog-theme-20261222-v1' in home
    for name in ['index.html', 'privacy.html', 'terms.html']:
        assert b'sport022002@gmail.com' in payload[name]
        assert b'sonimz1307@gmail.com' not in payload[name]
        assert b'sport-02@mail.ru' not in payload[name].lower()
    assert len([n for n in known if n.startswith('blog/') and n.endswith('/index.html') and n != 'blog/index.html']) == 26
    print('TIMEWEB SNAPSHOT VERIFIED:', len(payload), 'files;', inline_count, 'inline scripts; 15 previews; 26 articles; contacts and dependencies valid')


if __name__ == '__main__':
    main()

"""Guarded Timeweb patch for blog HTML revalidation and the homepage Blog link."""
from pathlib import Path
import argparse
import hashlib
import os
import re
import shutil
import subprocess
import tempfile

SITE = Path('/var/www/nabex-site')
CONFIG = Path('/etc/nginx/sites-available/default')
VERSION = 'blog-theme-20261222-v1'
MARKER = '# NABEX_BLOG_HTML_REVALIDATE_V1'
LOCATION = r'''
    # NABEX_BLOG_HTML_REVALIDATE_V1
    location ~ ^/blog/(?:$|.*(?:/|\.html)$) {
        try_files $uri $uri/ =404;
        add_header Cache-Control "no-cache" always;
    }
'''

def replace(path, data, reference):
    fd, temporary = tempfile.mkstemp(prefix='.blog-cache-', dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as stream:
            stream.write(data)
        st = reference.stat()
        os.chmod(temporary,st.st_mode & 0o777)
        os.chown(temporary,st.st_uid,st.st_gid)
        os.replace(temporary,path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

def plan(home, config):
    old = 'href="/blog/"'
    new = f'href="/blog/?v={VERSION}"'
    if old in home:
        assert home.count(old) == 1, 'Unexpected homepage Blog links; review first'
        home = home.replace(old,new)
    else:
        assert home.count(new) == 1, 'Homepage Blog link not found'
    if MARKER not in config:
        assert not re.search(r'^\s*add_header\s',config,re.M), 'Review inherited headers before adding a location'
        root = 'root /var/www/nabex-site;'
        assert config.count(root) == 2, 'Unexpected Nginx virtual hosts; review first'
        config = config.replace(root,root+'\n'+LOCATION)
    else:
        assert config.count(MARKER) == 2, 'Unexpected partial cache patch'
    return home.encode(),config.encode()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    home=SITE/'index.html'
    payment=SITE/'nabex-payments.js'
    before=home.read_bytes(),CONFIG.read_bytes()
    after=plan(*(data.decode() for data in before))
    payment_hash=hashlib.sha256(payment.read_bytes()).hexdigest()
    print('BLOG CACHE PREFLIGHT OK',flush=True)
    if not args.apply or before==after:
        return
    backup=Path(tempfile.mkdtemp(prefix='nabex-blog-cache-',dir='/root'))
    saved_home=backup/'index.html';saved_config=backup/'nginx-default'
    shutil.copy2(home,saved_home);shutil.copy2(CONFIG,saved_config)
    try:
        assert CONFIG.read_bytes()==before[1], 'Concurrent Nginx edit'
        replace(CONFIG,after[1],CONFIG)
        subprocess.run(['nginx','-t'],check=True,capture_output=True)
        assert home.read_bytes()==before[0], 'Concurrent homepage edit'
        replace(home,after[0],home)
        subprocess.run(['nginx','-s','reload'],check=True,capture_output=True)
        assert hashlib.sha256(payment.read_bytes()).hexdigest()==payment_hash, 'Payment file changed'
    except Exception:
        if CONFIG.read_bytes()==after[1]:replace(CONFIG,before[1],saved_config)
        if home.read_bytes()==after[0]:replace(home,before[0],saved_home)
        subprocess.run(['nginx','-t'],check=True,capture_output=True)
        subprocess.run(['nginx','-s','reload'],check=True,capture_output=True)
        raise
    print('BLOG CACHE PUBLISHED',backup,'PAYMENT UNCHANGED',payment_hash,flush=True)

if __name__=='__main__':main()

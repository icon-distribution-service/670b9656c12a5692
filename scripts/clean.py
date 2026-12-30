"""Strip injected ads and trackers from game pages. Game SDKs are left alone, since games wait on them."""
import re
import sys

SCRIPT = re.compile(rb'<script\b([^>]*)>(.*?)</script\s*>[ \t]*(?:\r?\n)?', re.S | re.I)
INJECTED = re.compile(rb'\bdata-r\s*=\s*["\'][0-9a-f]+["\']', re.I)
SRC = re.compile(rb'(?<![\w-])src\s*=\s*["\']?\s*(?:https?:)?//([^/"\'\s>?#]+)', re.I)
BLOCKED = (b'googletagmanager.com', b'google-analytics.com', b'googlesyndication.com',
           b'cloudflareinsights.com', b'fundingchoicesmessages.google.com', b'onesignal.com',
           b'adinplay.com', b'rev.iq', b'bellnewyork.org')
TAG = re.compile(rb'\s*window\.dataLayer\s*=\s*window\.dataLayer\s*\|\|\s*\[\];\s*'
                 rb'function gtag\(\)\{dataLayer\.push\(arguments\);\}\s*'
                 rb'gtag\(\'js\',\s*new Date\(\)\);\s*'
                 rb'gtag\(\'config\',\s*\'G-L7856P3VNT\'\);\s*')


def unwanted(attrs, body):
    if INJECTED.search(attrs) or TAG.fullmatch(body):
        return True
    src = SRC.search(attrs)
    if not src:
        return False
    host = src[1].lower()
    return any(host == d or host.endswith(b'.' + d) for d in BLOCKED)


def clean(data):
    return SCRIPT.sub(lambda m: b'' if unwanted(m[1], m[2]) else m[0], data)


def clean_files(paths):
    changed = 0
    for path in paths:
        if not path.lower().endswith(('.html', '.htm', '.html-a')):
            continue
        with open(path, 'rb') as f:
            data = f.read()
        out = clean(data)
        if out != data:
            with open(path, 'wb') as f:
                f.write(out)
            changed += 1
    return changed


if __name__ == '__main__':
    print(clean_files(sys.argv[1:]), 'files cleaned')

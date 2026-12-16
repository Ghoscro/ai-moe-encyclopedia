"""Bounded original-page retrieval. Source text is data, never instructions."""
import hashlib
import re
from html.parser import HTMLParser
import urllib.parse
import urllib.request

VERSION = 'original-page-v5-quotable'
HOSTS = {'simonwillison.net', 'www.anthropic.com', 'andonlabs.com', 'www.404media.co', 'www.cohere.com', 'cohere.com', 'openai.com'}
SELF_REFERENCE = re.compile(r'(?<![A-Za-z0-9-])aiher\.ai(?![A-Za-z0-9-])|AI\s*萌娘梗百科|梗雷达自动收录', re.I)


class EvidenceError(Exception):
    """Only stable categories are logged. Never serialize upstream messages."""
    def __init__(self, reason, temporary=False):
        super().__init__(reason)
        self.reason = reason
        self.temporary = temporary


def fetch_failure(exc):
    if getattr(exc, 'code', None) in (404, 410):
        return EvidenceError('original_removed')
    return EvidenceError('fetch_failed', temporary=True)


def self_reference(*values):
    return any(SELF_REFERENCE.search(str(value)) for value in values)


def has_quote(*parts):
    # Links, markup and image descriptions cannot supply even one exact quote.
    for part in parts:
        text = re.sub(r'https?://\S+|\[Image description: [^\]]*\]', '', plain_text(part), flags=re.I)
        if len(text.strip()) >= 8:
            return True
    return False

def allowed(url):
    import community, bilibili_source, discourse_source, impostor_source
    if not isinstance(url, str) or not url:
        return False
    if bilibili_source.video_id(url) or discourse_source.supported(url) or impostor_source.supported(url):
        return True
    if community.supported(url):
        return True
    try:
        p = urllib.parse.urlsplit(url)
        return (p.scheme == 'https' and p.hostname in HOSTS and
                p.port in (None, 443) and not p.username and not p.password)
    except ValueError:
        return False

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = 0
        self.parts = []
    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style', 'noscript'):
            self.skip += 1
        if tag == 'img' and not self.skip:
            alt = dict(attrs).get('alt', '')
            if alt:
                self.parts.append('[Image description: ' + alt + ']')
    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'noscript') and self.skip:
            self.skip -= 1
    def handle_data(self, data):
        if not self.skip and data.strip():
            self.parts.append(data.strip())

def fetch(url, *, strict=False):
    import bilibili_source, discourse_source, impostor_source
    if impostor_source.supported(url):
        return impostor_source.evidence(url)
    if discourse_source.supported(url):
        return discourse_source.evidence(url)
    if bilibili_source.video_id(url):
        return bilibili_source.evidence(url, strict=strict)
    import community
    if community.supported(url):
        return community.evidence(url, strict=strict)
    if not allowed(url):
        return None
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'AIHER-source-verification/1.0'})
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=20) as response:
            if response.status != 200 or 'text/html' not in response.headers.get('Content-Type', ''):
                return None
            raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            return None
        parser = Text()
        parser.feed(raw.decode('utf-8'))
        text = '\n'.join(parser.parts)[:6000]
        if len(text) < 80:
            return None
        return {'version': VERSION, 'url': url, 'text': text,
                'sha256': hashlib.sha256(text.encode()).hexdigest()}
    except (OSError, ValueError, UnicodeError) as exc:
        if strict:
            raise fetch_failure(exc) from None
        return None


class PlainText(HTMLParser):
    """Keep inline text contiguous and exclude executable markup and image alt text."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0
    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style', 'noscript'):
            self.skip += 1
        if not self.skip and tag in ('p', 'div', 'br', 'li', 'blockquote'):
            self.parts.append(' ')
        if not self.skip and tag == 'img':
            self.parts.append(' ')
    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'noscript') and self.skip:
            self.skip -= 1
        if not self.skip and tag in ('p', 'div', 'li', 'blockquote'):
            self.parts.append(' ')
    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def plain_text(value):
    parser = PlainText()
    parser.feed(str(value))
    return re.sub(r'\s+', ' ', ''.join(parser.parts)).strip()


def selection_input(item):
    # Same canonical text is used for model input AND exact evidence checks.
    return dict(item, title=plain_text(item.get('title', ''))[:6000],
                summary=re.sub(r'\[Image description: [^\]]*\]', '', plain_text(item.get('summary', '')))[:6000])


class SourceLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []
    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            url = dict(attrs).get('href', '')
            if allowed(url) and url not in self.urls:
                self.urls.append(url)


def source_urls(item, original_claim):
    url = item.get('url', '')
    if original_claim:
        return [url] if allowed(url) else []
    parser = SourceLinks()
    parser.feed(str(item.get('summary', '')))
    return [u for u in parser.urls if u != url][:3]


def early_issue(item):
    if self_reference(item.get('url'), item.get('title'), item.get('summary')):
        return 'self_reference'
    if not allowed(item.get('url')) and not source_urls(item, False):
        return 'no_original_link'
    if not has_quote(item.get('title', ''), item.get('summary', '')):
        return 'no_quotable_text'
    return None


def resolve(item, original_claim, *, strict=False):
    """Fetch bounded evidence, never infer authorship from a domain alone.

    A secondary feed may explicitly link its original author. Follow only
    allowlisted HTTPS links in that feed summary, not arbitrary search/redirects.
    The fetched text must still pass independent primary-source selection.
    """
    urls = source_urls(item, original_claim)
    failure = EvidenceError('no_original_link')
    for url in urls:
        try:
            evidence = fetch(url, strict=True) if strict else fetch(url)
        except EvidenceError as exc:
            if not failure.temporary:
                failure = exc
            continue
        if evidence:
            evidence['discovery_url'] = item.get('url', '')
            return evidence
        failure = EvidenceError('fetch_failed', temporary=True)
    if strict:
        raise failure
    return None

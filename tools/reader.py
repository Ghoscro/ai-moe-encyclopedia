"""Static reader pages. Collection time and source dates have different meanings."""
import datetime as dt
import html
import json
import re
from urllib.parse import quote, urlparse

TZ = dt.timezone(dt.timedelta(hours=8))
e = html.escape
PLATFORMS = {
    'www.bilibili.com': '哔哩哔哩', 'www.v2ex.com': 'V2EX',
    'www.reddit.com': 'Reddit', 'news.ycombinator.com': 'Hacker News',
    'simonwillison.net': 'Simon Willison', 'www.anthropic.com': 'Anthropic',
    'www.nodeloc.com': 'NodeLoc', 'impostorbench.ai': 'ImpostorBench',
}


def timestamp(value):
    parsed = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('collected_at 须包含时区')
    return parsed.astimezone(TZ)


def collection(root):
    path = root / 'content/collected.json'
    if not path.exists():
        return {}
    if path.is_symlink() or path.stat().st_size > 200000:
        raise ValueError('Invalid collection index')
    return {key: timestamp(value) for key, value in json.loads(path.read_text('utf-8')).items()}


def recorded(row, dates):
    return dates.get(row['id']) or (timestamp(row['collected_at']) if row.get('collected_at') else None)


def ordered(rows, dates):
    def order(row):
        return (recorded(row, dates) or dt.datetime.min.replace(tzinfo=TZ), row['date'], row['id'])
    return sorted(rows, key=order, reverse=True)


def dateline(row, dates):
    stamp = recorded(row, dates)
    label = '原帖' if row.get('sources') else '创作'
    source = f'{label} {e(row["date"])}'
    if not stamp:
        return source
    day = stamp.date().isoformat()
    return f'<time datetime="{day}">{day} 收录</time> · {source}'


def route(row):
    return '/stories/' + row['id'] + '/'


def story_link(row, inner, css):
    return (f'<a href="{e(route(row))}" data-story-id="{e(row["id"])}" '
            f'class="{css}">{inner}</a>')


def outlet(source):
    host = urlparse(source['url']).hostname
    return e(PLATFORMS.get(host, host))


def preview(row, names, dates):
    stamp = recorded(row, dates)
    date = stamp.strftime('%m.%d') + ' 收录' if stamp else '往期'
    return (f'<span class="byline">{e(names[row["character"]])}<i></i>{date}</span>'
            f'<strong>{e(row["title"])}</strong>')


def feed(rows, dates, names):
    if not rows:
        return ''
    # Lead with the newest story, then broaden the cover without hiding other releases.
    picks, seen = [], set()
    stamp = recorded(rows[0], dates)
    for row in rows:
        published = recorded(row, dates)
        if stamp and (not published or published.date() != stamp.date()):
            break
        if row['character'] not in seen:
            picks.append(row)
            seen.add(row['character'])
        if len(picks) == 3:
            break
    picks.extend(r for r in rows[:3] if r not in picks)
    picks = ordered(picks[:3], dates)
    items = []
    for i, row in enumerate(picks, 1):
        inner = (f'<span class="fresh-number" aria-hidden="true">0{i}</span>'
                 f'<span class="fresh-copy">{preview(row, names, dates)}'
                 f'<span class="fresh-blurb">{e(row["summary"])}</span></span>'
                 '<span class="fresh-arrow" aria-hidden="true">↗</span>')
        items.append(story_link(row, inner, 'fresh-card'))
    return ('<section id="fresh-stories" data-fresh-feed aria-labelledby="fresh-heading">'
            '<div class="fresh-label"><h2 id="fresh-heading">刚收录的梗</h2>'
            '<a href="/stories/">近七天与往期 <span aria-hidden="true">→</span></a></div>'
            f'<div class="fresh-grid">{"".join(items)}</div></section>')


def head(title, description, image, kind='website'):
    return f"""<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)} · AIHER 梗百科</title>
<meta name="description" content="{e(description)}">
<meta property="og:type" content="{kind}"><meta property="og:site_name" content="AIHER 梗百科">
<meta property="og:title" content="{e(title)}"><meta property="og:description" content="{e(description)}">
<meta property="og:image" content="{e(image)}"><meta name="twitter:card" content="summary_large_image">
<meta name="theme-color" content="#fcf8f0">
<link rel="icon" href="/meme/editorial-v1/feather.svg" type="image/svg+xml">
<link rel="stylesheet" href="/meme/reader.css">
<script defer src="/meme/reader.js"></script>
</head><body class="reader">
<header class="reading-nav"><a href="/meme/" class="reading-logo"><img src="/meme/editorial-v1/feather.svg" alt="" width="28" height="38">AIHER <b>梗百科</b></a>
<nav aria-label="主导航"><a href="/stories/">新梗速递</a><a href="/meme/#characters">萌娘图鉴</a><a href="/meme/contribute/">投稿</a></nav></header>
"""


FOOT = """</main><footer class="reading-footer"><a href="/meme/">回到首页</a>
<span>角色与插画为二次创作，设定及对白均请以条目说明为准。</span>
<a href="https://mickerbook.com/">MickerBook ↗</a></footer></body></html>
"""


def paragraphs(row):
    """Give separately labelled panels room to breathe. Preserve free-form contributions."""
    blocks = []
    for part in re.split(r'\n\s*\n', row['body']):
        if not part.strip():
            continue
        if part.strip().startswith('原始线索：') and any(
            part.strip() == '原始线索：' + source['url'] for source in row.get('sources', [])
        ):
            continue  # The same link is rendered once as a clickable source below.
        panel = re.match(r'^(第[一二三四]格)[：:｜]\s*', part)
        if panel:
            number = '一二三四'.index(panel.group(1)[1]) + 1
            body = e(part[panel.end():]).replace('\n', '<br>')
            blocks.append(f'<p class="panel"><span aria-label="{panel.group(1)}">0{number}</span>{body}</p>')
        else:
            blocks.append('<p>' + e(part).replace('\n', '<br>') + '</p>')
    return ''.join(blocks)


def credits(row):
    links = []
    for s in row.get('sources', []):
        title = s['title'].strip()
        if title.startswith(('Original source:', 'https://')) or title == s['url']:
            title = '去看原帖'
        links.append(f'<a href="{e(s["url"])}" target="_blank" rel="noopener noreferrer">'
                     f'{outlet(s)} · {e(title)} ↗</a>')
    note = f'<p>{e(row["editor_note"])}</p>' if row.get('editor_note') else ''
    return (f'<aside class="source-box" aria-label="来源与创作说明"><h2>这篇梗从哪来</h2>'
            f'{"".join(links)}{note}<small>投稿 · {e(row["contributor"])}</small></aside>')


def story(row, other, names, kinds, dates, origin, illustrated):
    name = e(names[row['character']])
    image = '/meme/illustrations/' + row['id'] + '.webp' if illustrated else '/meme/editorial-v1/social.webp'
    art = (f'<figure><img src="{image}" alt="{e(row["title"])} · AI 二创配图" width="1024" height="585">'
           '<figcaption>AI 二创配图 · 非原事件截图</figcaption></figure>') if illustrated else ''
    links = ''.join(story_link(r, preview(r, names, dates), 'read-next') for r in other)
    more = (f'<section class="next-stories"><h2>再看一篇</h2><div>{links}</div></section>' if links else '')
    tags = ''.join(f'<a href="/meme/?q={quote(tag, safe="")}">#{e(tag)}</a>' for tag in row.get('tags', []))
    return head(row['title'], row['summary'], origin + image, 'article') + f"""
<main class="reading-page"><article data-reader-id="{e(row['id'])}">
<div class="story-kicker"><a href="/{row['character']}/#{row['id']}">{name} ↗</a>
<span>{e(kinds[row['kind']])}</span></div>
<h1>{e(row['title'])}</h1>
<div class="reading-date">{dateline(row, dates)}</div>
<p class="standfirst">{e(row['summary'])}</p>
{art}<div class="reading-body">{paragraphs(row)}</div>
<div class="reading-tags">{tags}</div>
{credits(row)}
<div class="share-bar" hidden><button type="button" data-copy>复制链接</button>
<button type="button" data-share hidden>分享这篇 ↗</button><span role="status" aria-live="polite"></span>
<input aria-label="单篇网址" readonly hidden></div>
</article>{more}
<a class="all-link" href="/stories/#all">翻看全部玩家故事 →</a>
""" + FOOT


def archive(rows, names, dates, origin):
    groups = {}
    for row in rows:
        stamp = recorded(row, dates)
        day = stamp.date().isoformat() if stamp else ''
        groups.setdefault(day, []).append(row)
    sections = []
    for day, items in groups.items():
        stories = []
        for row in items:
            inner = (f'<span>{e(names[row["character"]])}</span><strong>{e(row["title"])}</strong>'
                     '<i aria-hidden="true">↗</i>')
            stories.append(story_link(row, inner, 'index-story'))
        sections.append(f'<section class="index-day" data-date="{day}"><h2>{day or "往期"}'
                        f'<small>{len(items)} 篇</small></h2>{"".join(stories)}</section>')
    return head('新梗速递', '按本站收录日期倒序，翻一翻近七天的玩家故事和往期档案。',
                origin + '/meme/editorial-v1/social.webp') + f"""
<main class="reading-index"><h1>新梗速递</h1>
<p>按本站收录时间倒序 · 北京时间</p>
<div class="archive-switch" hidden><button type="button" data-range="week">近七天</button>
<button type="button" id="all" data-range="all">全部往期</button>
<span role="status" aria-live="polite"></span></div>
<div id="archive-days">{"".join(sections)}</div>
<a class="all-link" href="#archive-days">回到列表开头 ↑</a>
""" + FOOT


def render(output, rows, dates, names, kinds, origin):
    directory = output / 'stories'
    directory.mkdir()
    (directory / 'index.html').write_text(archive(rows, names, dates, origin), encoding='utf-8', newline='\n')
    for i, row in enumerate(rows):
        path = directory / row['id']
        path.mkdir()
        others = rows[i + 1:] + rows[:i]
        # Lead to a different story, with an alternative character when possible.
        related = others[:1]
        if len(others) > 1:
            related.append(next((r for r in others[1:] if r['character'] != others[0]['character']), others[1]))
        illustrated = (output / 'meme/illustrations' / (row['id'] + '.webp')).is_file()
        text = story(row, related, names, kinds, dates, origin, illustrated)
        (path / 'index.html').write_text(text, encoding='utf-8', newline='\n')

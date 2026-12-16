"""Build the public static encyclopedia. Python standard library only."""
import argparse
import datetime
import html
import hashlib
import json
import re
import shutil
from pathlib import Path
from urllib.parse import urlparse

try:
    from tools import reader
except ModuleNotFoundError:
    import reader  # Direct invocation from tools/ or the intake runner.

ROOT = Path(__file__).resolve().parents[1]
REPO = 'https://github.com/Ghoscro/ai-moe-encyclopedia'
SITE_ORIGIN = 'https://aiher.ai'
EDITORIAL_THEMES = {'qwen', 'gemini', 'mistral', 'minimax', 'ernie', 'muse-spark', 'hy4-preview'}
CHARACTERS = {'claude':'Claude','doubao':'豆包','gpt':'GPT 龙娘','codex':'Codex 娘','deepseek':'DeepSeek','kimi':'Kimi','glm':'GLM','grok':'Grok','qwen':'千问','gemini':'Gemini','mistral':'Mistral','minimax':'MiniMax','ernie':'文心','muse-spark':'Muse Spark','hy4-preview':'HY4 Preview','sudo':'Sudo','waifu':'AI 陪伴'}
KINDS = {'sourced':'有出处的趣事','community':'社区梗 · 出处待补','original':'原创日常 · 虚构二创'}
FIELDS = {'id','character','title','summary','body','tags','kind','sources','contributor','date','editor_note','collected_at'}

def safe_url(value):
    if not isinstance(value, str) or len(value) > 2000 or any(ord(c) < 32 for c in value):
        raise ValueError('来源链接格式错误')
    p = urlparse(value)
    if p.scheme != 'https' or not p.hostname or p.username or p.password:
        raise ValueError('来源链接必须是公开 HTTPS 地址')
    return value

def string(row, key, minimum, maximum):
    value = row.get(key)
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        raise ValueError(f'{key} 长度须为 {minimum}–{maximum} 字符')
    if any(ord(c) < 32 and c not in '\n\t' for c in value):
        raise ValueError(f'{key} 含控制字符')
    return value.strip()

def validate(row, filename=None):
    if not isinstance(row,dict) or set(row)-FIELDS:
        raise ValueError('条目含未知字段或不是对象')
    ident = string(row,'id',3,80)
    if not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*',ident):
        raise ValueError('id 仅允许小写英文、数字与连字符')
    if filename and filename != ident+'.json':
        raise ValueError('文件名须与 id 一致')
    if row.get('character') not in CHARACTERS or row.get('character')=='codex' or row.get('kind') not in KINDS:
        raise ValueError('请选择有效角色与条目类型')
    for key, low, high in [('title',2,100),('summary',2,300),('body',10,6000),('contributor',1,80)]:
        string(row,key,low,high)
    if 'editor_note' in row:
        string(row,'editor_note',0,1000)
    day = string(row,'date',10,10)
    if datetime.date.fromisoformat(day).isoformat() != day:
        raise ValueError('date 须为 YYYY-MM-DD')
    if 'collected_at' in row:
        reader.timestamp(string(row, 'collected_at', 16, 40))
    tags = row.get('tags',[])
    if not isinstance(tags,list) or len(tags)>8 or any(not isinstance(t,str) or not 1<=len(t)<=24 for t in tags):
        raise ValueError('tags 最多8项，每项1–24字符')
    sources = row.get('sources',[])
    if not isinstance(sources,list) or len(sources)>10:
        raise ValueError('sources 最多10项')
    for s in sources:
        if not isinstance(s,dict) or set(s)!={'title','url'}:
            raise ValueError('每个来源需要 title 与 url')
        string(s,'title',1,160)
        safe_url(s['url'])
    if row['kind']=='sourced' and not sources:
        raise ValueError('有出处的趣事须提供至少一个原始来源')
    return row

def baseline(root=ROOT):
    home=(root/'site/meme/index.html').read_text(encoding='utf-8')
    match=re.search(r'(<script\b[^>]*id=["\']search-data["\'][^>]*>)(.*?)(</script>)',home,re.S)
    if not match:
        raise ValueError('首页搜索索引缺失')
    data=json.loads(match.group(2))
    expected=json.loads((root/'content/baseline.json').read_text(encoding='utf-8')) if (root/'content/baseline.json').exists() else None
    if expected and sum(e.get('type')=='meme' for e in data)!=expected['indexed_memes']:
        raise ValueError('历史条目索引数量与基线不符；修订后请同步 content/baseline.json')
    return data

def entries(root=ROOT):
    rows=[]
    seen=set()
    base=baseline(root)
    legacy_ids={urlparse(e.get('href','')).fragment for e in base if e.get('type')=='meme'}
    legacy_titles={(e.get('owner'),e.get('title')) for e in base if e.get('type')=='meme'}
    for f in sorted((root/'content/memes').glob('*.json')):
        if f.is_symlink() or f.stat().st_size>40000:
            raise ValueError('条目文件过大或为符号链接')
        row=validate(json.loads(f.read_text(encoding='utf-8')),f.name)
        if row['id'] in seen or row['id'] in legacy_ids:
            raise ValueError('条目 id 重复: '+row['id'])
        key=(CHARACTERS[row['character']],row['title'])
        if key in legacy_titles:
            raise ValueError('同角色同标题条目已存在: '+row['title'])
        legacy_titles.add(key)
        seen.add(row['id'])
        rows.append(row)
    for row in rows:
        asset=root/'site/meme/illustrations'/(row['id']+'.webp')
        if not asset.exists(): continue
        if asset.is_symlink() or asset.stat().st_size>350000:raise ValueError('Invalid illustration asset')
        data=asset.read_bytes()
        if data[:4]!=b'RIFF' or data[8:12]!=b'WEBP':raise ValueError('Invalid illustration format')
        review_path=root/'content/illustration-reviews'/(row['id']+'.json')
        if review_path.is_symlink():raise ValueError('Invalid illustration review')
        receipt=json.loads(review_path.read_text(encoding='utf-8'))
        sha=hashlib.sha256(data).hexdigest()
        story_sha=hashlib.sha256(json.dumps(row,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        review=receipt.get('review',{})
        if receipt.get('sha256')!=sha or receipt.get('entry_hash')!=story_sha or review.get('decision')!='approve' or review.get('sha256')!=sha or review.get('entry_hash')!=story_sha:
            raise ValueError('Illustration requires matching visual review: '+row['id'])
    return rows

def card(row, dates=None):
    e=html.escape
    illustration=''
    ident=row.get('id','')
    if re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*',ident):
        asset=ROOT/'site'/'meme'/'illustrations'/(ident+'.webp')
        if asset.is_file() and not asset.is_symlink():
            illustration=f'<figure class="meme-illustration"><img src="/meme/illustrations/{ident}.webp" alt="{e(row["title"],quote=True)} · AI二创配图" width="1024" height="585" loading="lazy" decoding="async"><figcaption>AI二创配图 · 非原事件截图</figcaption></figure>'
    paragraphs=''.join('<p>'+e(p).replace('\n','<br>')+'</p>' for p in row['body'].split('\n\n') if p.strip())
    sources=''.join('<a href="'+e(s['url'],quote=True)+'" rel="noopener noreferrer" target="_blank">'+e(s['title'])+' ↗</a> ' for s in row.get('sources',[]))
    tags=' '.join('#'+e(t) for t in row.get('tags',[]))
    note='<p class="community-note">'+e(row.get('editor_note',''))+'</p>' if row.get('editor_note') else ''
    dates = reader.collection(ROOT) if dates is None else dates
    link = reader.story_link(row, '单篇阅读 →', 'story-permalink')
    when = reader.dateline(row, dates)
    return (f'<article class="community-entry" id="{e(row["id"])}" data-kind="{e(row["kind"])}">'
            f'<small>{KINDS[row["kind"]]} · {when}</small><h3>{e(row["title"])}</h3>'
            f'<p class="community-summary">{e(row["summary"])}</p>{link}{illustration}{paragraphs}'
            f'{note}<p>{tags}</p><div class="community-credit">投稿：{e(row["contributor"])} · {sources}</div></article>')

def strip():
    return '<aside class="community-strip" aria-label="社区投稿"><span>有新梗？来补一页。</span><a href="/meme/contribute/">投稿新梗 ↗</a><a href="'+REPO+'" target="_blank" rel="noopener noreferrer">GitHub 仓库</a></aside>'

def migrate_page(doc, path):
    """Keep encyclopedia routes local and community destinations on MickerBook."""
    def link(match):
        quote, value = match.group(1), match.group(2)
        if value.startswith('https://mickerbook.com/'):
            parsed = urlparse(value)
            if parsed.path.strip('/').split('/')[0] in {'meme', *CHARACTERS}:
                value = value.replace('https://mickerbook.com', SITE_ORIGIN, 1)
        elif value == '/' or value.startswith('/ai-test/'):
            value = 'https://mickerbook.com' + value
        if value in ('/meme/', '/meme/index.html') or value.startswith('/meme/#') or value.startswith('/meme/?'):
            value = value.replace('/meme/index.html', '/', 1).replace('/meme/', '/', 1)
        if value == SITE_ORIGIN + '/meme/':
            value = SITE_ORIGIN + '/'
        return 'href=' + quote + value + quote
    doc = re.sub(r'''href=(["'])(.*?)\1''', link, doc)
    doc = doc.replace('https://mickerbook.com/meme/', SITE_ORIGIN + '/meme/')
    doc = re.sub(r'''<link\b[^>]*rel=["']canonical["'][^>]*>''', '', doc, flags=re.I)
    doc = re.sub(r'''<meta\b[^>]*property=["']og:url["'][^>]*>''', '', doc, flags=re.I)
    route = '/' if path == 'meme/index.html' else '/' + path.removesuffix('index.html')
    canonical = SITE_ORIGIN + route
    doc = doc.replace('</head>', '<link rel="canonical" href="'+canonical+'"><meta property="og:url" content="'+canonical+'"></head>', 1)
    # The self-contained cafe has no analytics API dependency.
    if path == 'cafe/index.html':
        return doc
    counter = '<aside class="pageviews" data-pageviews aria-label="页面浏览统计"><span>累计浏览 <b data-count="total">—</b></span><span>今日浏览 <b data-count="today">—</b></span><span>本页浏览 <b data-count="page">—</b></span><small data-stats-note>页面浏览次数 · 今日按北京时间计算</small></aside>'
    doc = doc.replace('</head>', '<link rel="stylesheet" href="/meme/pageviews.css"><script defer src="/meme/pageviews.js?v=reader1"></script></head>', 1)
    notice = ('<details class="reading-privacy"><summary>统计说明与选择</summary>'
              '<p>浏览次数包含刷新。本站按天汇总新梗卡片展示、点击、打开、续读和分享操作。'
              '同一标签页在半小时无操作或北京午夜后重新计次。阅读统计不上传单篇阅读顺序。'
              '浏览器在本地记住最近到访日和七天内是否来过，用于估算回访。'
              '本标签页可以暂停统计，也可用浏览器的拒绝跟踪选项。</p>'
              '<a href="?stats=off">暂停本标签页统计</a> · <a href="?stats=on">恢复统计</a></details>')
    counter = counter.replace('</aside>', notice + '</aside>')
    doc = doc.replace('</body>', counter + '</body>', 1)
    return doc

def build(root=ROOT, output=None):
    allowed={'.html','.css','.js','.json','.svg','.webp','.png','.jpg','.jpeg','.woff2','.txt','.ico'}
    for f in (root/'site').rglob('*'):
        if f.is_symlink() or (f.is_file() and (f.suffix.lower() not in allowed or f.stat().st_size>10_000_000)):
            raise ValueError('非法静态文件: '+str(f.relative_to(root)))
    output=Path(output or root/'dist').resolve()
    if output==root.resolve() or root.resolve() not in output.parents:
        raise ValueError('输出目录必须是项目子目录')
    if output.exists():
        if output.is_symlink():
            raise ValueError('输出目录不可为符号链接')
        shutil.rmtree(output)
    shutil.copytree(root/'site',output)
    rows=entries(root)
    base=baseline(root)
    dates = reader.collection(root)
    rows = reader.ordered(rows, dates)
    reader.render(output, rows, dates, CHARACTERS, KINDS, SITE_ORIGIN)
    for slug in ('meme',*CHARACTERS):
        p=output/slug/'index.html'
        doc=p.read_text(encoding='utf-8')
        doc=doc.replace('</head>','<link rel="stylesheet" href="/meme/community.css"></head>',1)
        own=[r for r in rows if r['character']==slug]
        section=''
        if own:
            section='<section class="community-submissions" aria-labelledby="community-title"><h2 id="community-title">玩家故事</h2>'+''.join(card(r, dates) for r in own)+'</section>'
            doc=doc.replace('</head>', '<link rel="stylesheet" href="/meme/reader-roles.css"></head>', 1)
            doc=doc.replace('</body>', '<script defer src="/meme/reader-roles.js"></script></body>', 1)
        if slug in EDITORIAL_THEMES:
            doc=re.sub(r'<body\b',lambda m:m.group(0)+' data-editorial-theme="'+slug+'"',doc,count=1)
            doc=doc.replace('</main>',strip()+section+'</main>',1)
        elif slug != 'meme':
            doc=re.sub(r'(<main\b[^>]*>)',lambda m:m.group(1)+strip(),doc,count=1)
            if own:
                doc=re.sub(r'(<main\b[^>]*>.*?</aside>)',lambda m:m.group(1)+section,doc,count=1,flags=re.S)
        if slug=='meme':
            doc=doc.replace('<!-- fresh-feed -->', reader.feed(rows, dates, CHARACTERS))
            doc=doc.replace('</main>',strip()+'</main>',1)
            additions=[{'type':'meme','owner':CHARACTERS[r['character']],'title':r['title'],'text':r['summary']+' '+r['body'],'href':reader.route(r),'keywords':' '.join(r.get('tags',[]))} for r in rows]
            # Escape < so user text can never terminate the application/json script.
            data=json.dumps(additions+base,ensure_ascii=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
            doc=re.sub(r'(<script\b[^>]*id=["\']search-data["\'][^>]*>).*?(</script>)',lambda m:m.group(1)+data+m.group(2),doc,count=1,flags=re.S)
        p.write_text(doc,encoding='utf-8',newline='\n')
    total=sum(e.get('type')=='meme' for e in base)+len(rows)
    (output/'meme/community-manifest.json').write_text(json.dumps({'legacy_entries':total-len(rows),'community_entries':len(rows),'total_entries':total},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    for page in output.rglob('*.html'):
        page.write_text(migrate_page(page.read_text(encoding='utf-8'), page.relative_to(output).as_posix()), encoding='utf-8', newline='\n')
    shutil.copyfile(output/'meme/index.html', output/'index.html')
    urls = ['https://aiher.ai/'] + [SITE_ORIGIN+'/'+slug+'/' for slug in CHARACTERS] + [SITE_ORIGIN+'/meme/contribute/', SITE_ORIGIN+'/cafe/']
    urls += [SITE_ORIGIN + '/stories/'] + [SITE_ORIGIN + reader.route(row) for row in rows]
    (output/'sitemap.xml').write_text('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'+''.join('<url><loc>'+u+'</loc></url>' for u in urls)+'</urlset>\n', encoding='utf-8')
    (output/'robots.txt').write_text('User-agent: *\nAllow: /\nSitemap: https://aiher.ai/sitemap.xml\n', encoding='utf-8')
    print(f'Built {total} entries ({len(rows)} community submissions) into {output.name}')
    return output

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--check',action='store_true')
    args=parser.parse_args()
    if args.check:
        print(f'Content valid: {len(entries())} community submissions')
    else:
        build()

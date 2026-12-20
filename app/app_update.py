"""检查软件本身有没有新版本（电脑版和安卓版共用）。

看 GitHub 上最新的发布（Release）。电脑版和安卓版不一定同时更新（比如 v2.1.1 只有安卓版变了），
所以不看发布的标签，而是看附件文件名里的版本号：
  LinkDownloader-2.1.1-android.apk / LinkDownloader-2.1.0-windows-setup.exe / LinkDownloader-2.1.0-windows.zip

发布说明的格式约定（使用文档/开发说明.md「发布流程」里也写了）：

    ## 更新内容
    ### 新功能
    - 一条一行，可以用 **粗体** 和 `行内代码`
    - [电脑版] 只适用于电脑版的条目加这个前缀
    - [安卓版] 只适用于安卓版的
    ### 改进
    - …
    ### 修复
    - …

更新窗口按「新功能 / 改进 / 修复」分组显示，各端只显示自己的和通用的条目。格式不符时退回显示普通列表。
"""
import http.client
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import APP_VERSION, fsutil

REPO = 'MoyerZhang-Claude/link-downloader'
RELEASES_PAGE = f'https://github.com/{REPO}/releases/latest'
# 下载镜像：发布正式版时 GitHub 会自动把安装包同步过去（.github/workflows/r2-release.yml），文件名一样。
# 只有完整的文件地址能打开；刚发布的几分钟里可能还没有新版本
MIRROR = 'https://dl.moyerzhang.com/'
# GitHub 加速下载：感谢 https://github.akams.cn/ 提供的免费公益加速服务。
# 这个站点本身是选节点的网页，实际下载走它列出的加速节点：把完整的 GitHub 文件地址接在节点域名后面。
# 节点列表从它给的地址取（会变），下载前和 GitHub 官方地址一起测速，谁快用谁，安装包仍然核对 GitHub 给的 sha256。
AKAMS = 'https://github.akams.cn/'
NODES_URL = 'https://hubp.tbedu.top/nodes.json'
# 接口打不开时用的兜底节点
AKAMS_NODES = ('gh.dpik.top', 'gh-proxy.com')
# 节点有几十个，下载时不能每个都试：测速后只留最快的几个
NODE_COUNT = 5
NODES_TTL = 6 * 3600
# 测速用的文件：GitHub 上一个一直有的小文件（接口给的节点都能代理 raw 地址）
_TEST_FILE = 'https://raw.githubusercontent.com/octocat/Hello-World/master/README'
_nodes_lock = threading.Lock()
_nodes_cache = [0.0, ()]
_API = f'https://api.github.com/repos/{REPO}/releases/latest'

_ASSET = {
    'windows': re.compile(r'^LinkDownloader-(\d+(?:\.\d+)*)-windows(?:-setup\.exe|\.zip)$'),
    'android': re.compile(r'^LinkDownloader-(\d+(?:\.\d+)*)-android\.apk$'),
}
_PLATFORM_TAGS = {'windows': ('电脑版', 'Windows', 'PC', '桌面版'), 'android': ('安卓版', 'Android', '手机版')}
GROUPS = ('新功能', '改进', '修复')


def _norm(v):
    return tuple(int(x) for x in re.findall(r'\d+', v or ''))


def accelerated_urls(url):
    """GitHub 上的文件地址 → akams 公益加速节点的地址（先测速，只给最快的几个）。不是 GitHub 的地址返回 []。"""
    if not isinstance(url, str) or not url.startswith(('https://github.com/', 'https://raw.githubusercontent.com/')):
        return []
    return [f'https://{node}/{url}' for node in node_hosts(url)]


def parse_notes(body, platform):
    """发布说明 → [{'title': '新功能', 'items': ['…', …]}, …]，只留这个平台的和通用的条目。
    没有按约定分组时返回一组没有标题的普通列表；什么都没有返回 []。"""
    lines = [line.rstrip() for line in (body or '').replace('\r\n', '\n').split('\n')]
    # 只看「## 更新内容」这一节（没有这一节就看全文）
    start = next((i for i, line in enumerate(lines) if re.match(r'##\s*更新内容', line.strip())), None)
    if start is not None:
        end = next((i for i in range(start + 1, len(lines)) if re.match(r'##\s+\S', lines[i].strip())
                    and not lines[i].strip().startswith('###')), len(lines))
        lines = lines[start + 1:end]
    mine = _PLATFORM_TAGS.get(platform, ())
    others = [t for p, tags in _PLATFORM_TAGS.items() if p != platform for t in tags]
    groups, plain = [], []
    cur = None
    skipping = False
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        m = re.match(r'###\s*(.+?)\s*#*$', line)
        if m:
            cur = {'title': m.group(1).strip(), 'items': []}
            groups.append(cur)
            skipping = False
            continue
        if re.match(r'#{1,2}\s', line):
            continue
        m = re.match(r'(?:[-*+•]|\d+[.、])\s+(.*)$', line)
        bullet = bool(m)
        text = (m.group(1) if m else line).strip()
        tag = re.match(r'[\[【(（]\s*([^\]】)）]{1,12})\s*[\]】)）]\s*[:：]?\s*(.*)$', text)
        if not bullet and skipping:
            continue                                # 被跳过的那一条的续行
        skipping = bool(tag and tag.group(1).strip() in others)
        if skipping:
            continue                                # 只适用于另一端的
        if tag and tag.group(1).strip() in mine:
            text = tag.group(2).strip()
        if not text:
            continue
        target = cur['items'] if cur is not None else plain
        if bullet or not target:
            target.append(text)
        else:
            target[-1] += ' ' + text                # 上一条的续行
    groups = [g for g in groups if g['items']]
    if groups:
        order = {t: i for i, t in enumerate(GROUPS)}
        groups.sort(key=lambda g: order.get(g['title'], len(order)))
        if plain:
            groups.insert(0, {'title': '', 'items': plain})
        return groups
    return [{'title': '', 'items': plain}] if plain else []


def parse_release(data, platform, current=APP_VERSION):
    """从 GitHub API 返回的发布信息里找这个平台比 current 新的版本。没有新版返回 None。
    返回 {'version', 'page', 'download', 'notes', 'sections', 'published', 'size', 'digest', 'name', 'mirror', 'mirror_zip',
    'accelerated', 'accelerated_zip'}：
    sections 是分好组的更新内容（见 parse_notes），published 发布时间（ISO 格式），
    size 安装包字节数，digest 安装包的 sha256（GitHub 给的，没有就是空），name 安装包文件名，
    mirror 镜像上同一个安装包的地址，mirror_zip 镜像上免安装版的地址（这次发布没有免安装版就是空），
    accelerated github.akams.cn 的加速地址（自动测速，可以有好几个），accelerated_zip 免安装版的加速地址。"""
    rx = _ASSET[platform]
    best, asset = None, None
    digests, downloads = {}, {}
    for a in data.get('assets') or []:
        name = a.get('name') or ''
        digests[name] = a.get('digest') or ''
        downloads[name] = a.get('browser_download_url') or ''
        m = rx.match(name)
        if not m:
            continue
        v = m.group(1)
        # 同一版本有安装包和压缩包时，优先给安装包
        if best is None or _norm(v) > _norm(best) or (v == best and a['name'].endswith('-setup.exe')):
            best, asset = v, a
    if not best or _norm(best) <= _norm(current):
        return None
    def sha256(value):
        if isinstance(value, str) and re.fullmatch(r'sha256:[0-9A-Fa-f]{64}', value):
            return value[7:].lower()
        return ''
    digest = asset.get('digest') or ''
    body = data.get('body') or ''
    zip_name = f'LinkDownloader-{best}-windows.zip'
    zip_digest = digests.get(zip_name, '') if platform == 'windows' else ''
    download = asset.get('browser_download_url') or ''
    zip_url = downloads.get(zip_name, '') if platform == 'windows' and zip_name in digests else ''
    return {'version': best, 'page': data.get('html_url') or RELEASES_PAGE,
            'download': download, 'notes': body[:4000],
            'sections': parse_notes(body, platform), 'published': data.get('published_at') or '',
            'size': int(asset.get('size') or 0), 'digest': sha256(digest),
            'name': asset['name'], 'mirror': MIRROR + asset['name'],
            'zip_digest': sha256(zip_digest),
            'mirror_zip': MIRROR + zip_name if platform == 'windows' and zip_name in digests else '',
            'accelerated': accelerated_urls(download),
            'accelerated_zip': accelerated_urls(zip_url)}


def _opener(proxy=''):
    """设置里填了 http(s) 代理就用它；没填（或者是 urllib 不支持的 socks 代理）跟随系统代理。"""
    if proxy and proxy.lower().startswith(('http://', 'https://')):
        return urllib.request.build_opener(urllib.request.ProxyHandler({'http': proxy, 'https': proxy}))
    return urllib.request.build_opener()


def fetch_nodes(timeout=8, proxy=''):
    """从 akams 的接口取节点列表（只留域名合法的；中文域名这种没法直接请求的不要）"""
    req = urllib.request.Request(NODES_URL, headers={'User-Agent': 'LinkDownloader-nodes'})
    with _opener(proxy).open(req, timeout=timeout) as r:
        data = json.load(r)
    hosts = data.get('data') if isinstance(data, dict) else data
    out = []
    for host in hosts if isinstance(hosts, list) else ():
        host = str(host or '').strip().lower()
        if host and host not in out and re.fullmatch(r'(?:[a-z0-9-]+\.)+[a-z]{2,24}', host):
            out.append(host)
    return out


def _probe_node(host, opener, url, timeout):
    """一个加速节点下载 url 开头一小段的速度（字节/秒）；连不上、不是文件都算 0"""
    req = urllib.request.Request(f'https://{host}/{url}', headers={'User-Agent': 'LinkDownloader-nodes',
                                                                  'Range': 'bytes=0-2047'})
    start = time.monotonic()
    try:
        with opener.open(req, timeout=timeout) as r:
            if r.status not in (200, 206):
                return 0.0
            data = r.read(2048)
    except Exception:  # noqa: BLE001 - 这个节点连不上：当成最慢
        return 0.0
    return len(data) / max(time.monotonic() - start, 0.001) if data else 0.0


def rank_nodes(hosts, url=None, timeout=1.2, keep=NODE_COUNT, proxy=''):
    """并行测每个节点的速度，从快到慢返回前 keep 个（都连不上就返回空的）。
    url 是实际要下的文件：用它测最准；没给就用 GitHub 上一个固定的小文件。"""
    hosts = list(dict.fromkeys(h for h in hosts if h))
    if not hosts:
        return []
    opener, target = _opener(proxy), url or _TEST_FILE
    with ThreadPoolExecutor(max_workers=min(64, len(hosts))) as pool:
        speeds = list(pool.map(lambda h: _probe_node(h, opener, target, timeout), hosts))
    usable = [(speed, host) for speed, host in zip(speeds, hosts) if speed > 0]
    usable.sort(key=lambda item: -item[0])
    return [host for _, host in usable[:keep]]


def node_hosts(url=None, proxy=''):
    """akams 的加速节点：从接口取列表 → 自行测速 → 返回最快的几个。缓存 6 小时。
    接口打不开（或者一个节点都不通）时用兜底节点，保证还能加速。"""
    with _nodes_lock:
        at, cached = _nodes_cache
        if cached and time.time() - at < NODES_TTL:
            return list(cached)
    try:
        hosts = fetch_nodes(proxy=proxy)
    except Exception:  # noqa: BLE001 - 取不到列表就先用兜底的
        hosts = []
    hosts = rank_nodes(hosts, url, proxy=proxy) if hosts else []
    if not hosts:
        hosts = list(AKAMS_NODES)
    with _nodes_lock:
        _nodes_cache[:] = [time.time(), tuple(hosts)]
    return list(hosts)


def check(platform, current=APP_VERSION, timeout=10, proxy=''):
    """联网检查。有新版返回 dict（见 parse_release），没有返回 None；网络错误会抛异常，调用方自己决定要不要提示。"""
    req = urllib.request.Request(_API, headers={'User-Agent': 'LinkDownloader-update-check',
                                                'Accept': 'application/vnd.github+json'})
    with _opener(proxy).open(req, timeout=timeout) as r:
        data = json.load(r)
    return parse_release(data, platform, current)


class BadPackage(RuntimeError):
    """下载的安装包和 GitHub 给的校验值对不上"""


def source_urls(rel, mirror=True):
    """一个安装包的全部候选地址：GitHub 官方、github.akams.cn 的加速节点、作者自己的镜像。
    mirror=False：只从 GitHub 官方下（上次核对没通过时不再碰镜像）。"""
    urls = [rel.get('download')]
    if mirror:
        urls += list(rel.get('accelerated') or [])
        urls.append(rel.get('mirror'))
    return list(dict.fromkeys(u for u in urls if isinstance(u, str) and u))


def download_installer(rel, folder, progress=None, cancelled=None, timeout=60, proxy=''):
    """电脑版应用内更新：把安装包下载到 folder，核对 GitHub 给出的 sha256，返回文件路径。
    GitHub 官方和 github.akams.cn 的加速节点先自动测速，从快的那个下；没有校验值、或者校验不通过，
    一律抛异常并删掉文件——来路说不清的安装包绝不运行。
    之前已经下载好、校验也对得上的（下载完选了「稍后安装」）直接用，不重新下载。取消时抛 InterruptedError。"""
    if not rel.get('download') or not rel.get('name', '').endswith('-setup.exe'):
        raise RuntimeError('这个版本没有可以直接安装的安装包，请到下载页下载')
    if not rel.get('digest'):
        raise RuntimeError('GitHub 没有给出这个安装包的校验值，为安全起见不自动安装，请到下载页下载')
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, re.sub(r'[^\w.\-]', '_', rel['name']))
    try:
        if os.path.exists(path) and fsutil.sha256(path) == rel['digest']:
            if progress:
                progress(1.0)
            return path
    except OSError:
        pass
    # 每次下载各写各的文件：取消以后线程可能还卡在连接那一步，这时换个地方重新下，两次不能互相清空、互相删掉
    part = f'{path}.{time.time_ns()}.part'
    headers = {'User-Agent': 'LinkDownloader-update'}
    opener = _opener(proxy)
    urls = source_urls(rel)
    if cancelled and cancelled():
        raise InterruptedError('已取消')
    if len(urls) > 1:                       # 先各下一小段，挑最快的（连不上的排在最后）
        from . import fastdl
        urls = fastdl.rank_urls(urls, headers,
                                lambda url, h: opener.open(urllib.request.Request(url, headers=h), timeout=timeout),
                                is_cancelled=cancelled)
    req = urllib.request.Request(urls[0], headers=headers)

    def check_cancel():
        if cancelled and cancelled():
            raise InterruptedError('已取消')
    try:
        with opener.open(req, timeout=timeout) as r:
            check_cancel()
            with open(part, 'wb') as f:
                total = int(r.headers.get('Content-Length') or 0) or rel.get('size') or 0
                done = shown = 0
                while chunk := r.read1(256 * 1024):     # read1：来了多少先给多少，网速很慢时取消也能马上停
                    check_cancel()
                    f.write(chunk)
                    done += len(chunk)
                    if progress and total and (done - shown >= total / 1000 or done >= total):
                        shown = done
                        progress(min(1.0, done / total))
        if fsutil.sha256(part) != rel['digest']:              # 从磁盘上读回来核对：要运行的就是这个文件
            raise RuntimeError('下载的安装包校验不通过（可能没下完整，或者被改动过），已经删除、没有运行。可以重试，或到下载页下载')
        os.replace(part, path)
    except BaseException:
        try:
            os.remove(part)
        except OSError:
            pass
        raise
    return path


RETRY_WAITS = (3, 6, 12, 20)       # 网络断了：隔这么多秒接着下；连着这几次都没有进展，才算失败
RETRY_GOT = 256 * 1024             # 两次之间又下到这么多，就算有进展


def _offline(e):
    """是不是没连上、断了（等一下再试有用）。地址不对、存储空间不够这些，等多久都一样"""
    from . import fastdl
    if isinstance(e, urllib.error.HTTPError):
        return e.code >= 500
    return isinstance(e, (urllib.error.URLError, ConnectionError, TimeoutError, ssl.SSLError, http.client.HTTPException, fastdl.Broken))


def download_package(rel, folder, progress=None, cancelled=None, note=None, mirror=True, proxy='', timeout=20, connections=4):
    """安卓版应用内更新：把安装包下载到 folder，核对 GitHub 给出的 sha256，返回文件路径。没有校验值的不下。

    GitHub 官方、github.akams.cn 的加速节点和镜像先测一下速，从快的那个下；下着下着慢了、断了就换另一个，
    从断的地方接着下。上次没下完的（点了取消、断网、软件被系统关掉）也接着下；已经下好、校验也对得上的直接用。
    校验不通过抛 BadPackage，文件删掉，重试时从头下。
    progress(已下, 总共, 每秒)；note(话)：现在在做什么；mirror=False：只从 GitHub 下。取消时抛 InterruptedError。"""
    from . import fastdl
    name = rel.get('name') or ''
    if not rel.get('download') or not name.endswith('.apk'):
        raise RuntimeError('这个版本没有可以直接下载的安装包，请到 GitHub 上看看')
    if not rel.get('digest'):
        raise RuntimeError('GitHub 没有给出这个安装包的校验值，没法核对有没有下坏，请用浏览器下载')
    say = note or (lambda text: None)
    report = progress or (lambda done, total, speed: None)
    stop = cancelled or (lambda: False)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, re.sub(r'[^\w.\-]', '_', name))
    part, state = path + '.part', path + '.part.vdstate'
    try:
        if os.path.exists(path) and fsutil.sha256(path) == rel['digest']:
            report(os.path.getsize(path), os.path.getsize(path), 0)
            return path
    except OSError:
        pass
    done, total = fastdl.saved_progress(part, state)
    if done:
        report(done, total, 0)          # 接着下：还没连上之前，进度也从原来的地方开始显示
    opener = _opener(proxy)

    def urlopen(url, headers):
        return opener.open(urllib.request.Request(url, headers=headers), timeout=timeout)
    headers = {'User-Agent': 'LinkDownloader-update', 'Accept-Encoding': 'identity'}
    urls = source_urls(rel, mirror=mirror)
    waits = list(RETRY_WAITS)
    while True:
        had = fastdl.saved_progress(part, state)[0]
        try:
            if len(urls) > 1:
                say('正在挑快的下载地址')
                urls = fastdl.rank_urls(urls, headers, urlopen, is_cancelled=stop)
                if stop():
                    raise InterruptedError('已取消')
            say('正在连接')
            fastdl.FastDownloader(list(urls), headers, part, urlopen, on_progress=report, is_cancelled=stop,
                                  connections=connections, total_hint=rel.get('size') or 0, state_path=state, spread=1,
                                  expected_digest=rel['digest'],
                                  on_stall=lambda: say('网络没有反应，正在重新连接')).run()
            break
        except fastdl.Cancelled:
            raise InterruptedError('已取消') from None
        except Exception as e:  # noqa: BLE001
            moved = fastdl.saved_progress(part, state)[0] - had >= RETRY_GOT
            if moved:
                waits = list(RETRY_WAITS)       # 有进展：次数重新算（一路上断断续续的也能下完）
            # 下到了东西以后才说 403、404：多半是 GitHub 跳转过去的临时地址过期了，重新要一个就能接着下
            if not waits or not (_offline(e) or moved and isinstance(e, urllib.error.HTTPError)):
                raise
        say('网络断了，等一下接着下')
        until = time.monotonic() + waits.pop(0)
        while time.monotonic() < until:
            if stop():
                raise InterruptedError('已取消')
            time.sleep(0.1)
    say('正在核对')
    if fsutil.sha256(part) != rel['digest']:          # 从磁盘上读回来核对：要安装的就是这个文件
        for p in (part, state):
            try:
                os.remove(p)
            except OSError:
                pass
        raise BadPackage('下载的安装包核对不通过（没下完整，或者中途被改动过），已经删掉。请重试，会从头下载')
    os.replace(part, path)
    return path

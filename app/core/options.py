"""参数"""
import os
import re
import shutil
import time
from .. import runtime_update, core
from ..config import ROOT, ffmpeg_dir


_ALREADY_RE = re.compile(r'\[download\] (.+) has already been downloaded')
_FRAG_FILE_RE = re.compile(r'\.part-Frag\d+ has already been downloaded')     # 接着下时已经下好、还没合并的分片
_RETRY_RE = re.compile(r'Retrying(?: fragments?(?: \d+)?)? \((\d+)/(\d+)\)')


class _Logger:
    def __init__(self, sink=None, prefix='', stream_ids=()):
        self.sink, self.prefix = sink, prefix
        self.on_retry = None            # (报错, 第几次, 一共几次)：yt-dlp 在重试一片 / 一条连接（下载卡片上显示「正在重试」）
        self.already_downloaded = False
        self.locked_formats = ''
        self.warnings = []              # 内核的警告（最多留几条）：解析失败时和原始报错一起写进日志
        # 分开下载再合并的视频，每一路先存成「标题.f编号.mp4」。暂停后继续时，已经下完的那一路 yt-dlp 也会说
        # 「has already been downloaded」：那不是整个视频本来就有，不能因此显示「已存在」
        ids = sorted({x for x in stream_ids if x}, key=len, reverse=True)
        self._stream_re = re.compile(r'\.f(?:%s)\.\w+$' % '|'.join(map(re.escape, ids))) if ids else None

    def _emit(self, level, msg):
        if 'has already been downloaded' in msg:
            if _FRAG_FILE_RE.search(msg):       # 不是「视频本来就有」；几千片的视频每片写一行，日志也没法看
                return
            m = _ALREADY_RE.search(msg)
            if not (m and self._stream_re and self._stream_re.search(m.group(1).strip())):
                self.already_downloaded = True
        if self.on_retry and 'Retrying' in msg:
            m = _RETRY_RE.search(msg)
            if m:
                self.on_retry(msg, int(m.group(1)), int(m.group(2)))
        m = re.search(r'Format\(s\) (.+?) are missing; you have to become a premium member', msg)
        if m:
            self.locked_formats = m.group(1)
        if self.sink:
            self.sink(level, f'{self.prefix}{msg}')

    def debug(self, msg):
        if not msg.startswith('[debug] '):
            self._emit('info', msg)

    def info(self, msg):
        self._emit('info', msg)

    def warning(self, msg):
        if len(self.warnings) < 12:
            self.warnings.append(msg)
        self._emit('warning', msg)

    def error(self, msg):
        self._emit('error', msg)


def _find_js_runtimes(verify=True):
    """电脑上能用的 JS 运行时（YouTube 的验证要用）。优先级：数据目录里按需下载的 Deno > 程序目录 > 系统 PATH。
    verify=False：只看有没有，不核对 deno.exe 的哈希（界面线程里显示状态用，核对要读 100 多 MB）。"""
    runtimes = {}
    deno = None
    if runtime_update.supported():
        deno = runtime_update.deno_path() if verify else (os.path.isfile(runtime_update.DENO) and runtime_update.DENO)
    if deno:
        runtimes['deno'] = {'path': deno}
    for name in ('deno', 'node', 'bun'):
        if name in runtimes:
            continue
        bundled = os.path.join(ROOT, 'runtime', f'{name}.exe')
        if os.path.isfile(bundled):
            runtimes[name] = {'path': bundled}
        elif shutil.which(name):
            runtimes[name] = {}
    return runtimes


def _js_runtimes():
    return _find_js_runtimes() or {'deno': {}}


_NEEDS_JS_RE = re.compile(r'https?://(?:[\w-]+\.)*(?:youtube\.com|youtu\.be|youtube-nocookie\.com)/', re.I)
JS_RUNTIME_TEXT = '正在准备 YouTube 组件（约 40MB，只需一次）'


def ensure_js_runtime(url, settings, status=None, log=None):
    """解析 YouTube 之前：电脑上没有任何 JS 运行时就先下载 Deno（只有第一次需要）。
    下载失败不拦着解析（只是可能少清晰度），原因写进日志。"""
    if not _NEEDS_JS_RE.match(url or '') or not runtime_update.supported() or _find_js_runtimes():
        return
    if status:
        status(JS_RUNTIME_TEXT)
    last = [0.0]

    def progress(p):
        now = time.monotonic()
        if status and (now - last[0] >= 0.3 or p >= 1):
            last[0] = now
            status(f'{JS_RUNTIME_TEXT} {p * 100:.0f}%')
    try:
        runtime_update.ensure(progress, (settings.proxy or '').strip())
    except Exception as e:  # noqa: BLE001
        if log:
            log('warning', f'YouTube 组件（Deno）下载失败：{e}。这次先不用它解析，YouTube 可能缺清晰度或失败；'
                           '可以检查网络 / 代理后重新解析')
    if status:
        status('')


def _retry_sleep(n):
    """下载断了以后第 n+1 次重试前等几秒：1、2、4、8，之后每次 10 秒（10 次重试共等 75 秒）。
    以前不等、立刻连试 10 次：电脑刚从睡眠中醒来、Wi-Fi 还没连上时一两秒就试完了，任务直接变成「失败」。
    最多等 10 秒：等的时候点「暂停」要等这一下过去才生效。"""
    return min(10, 2 ** n)


# 下载完把「xxx.part」改成正式文件名、删掉临时文件时，Windows 上常被杀毒软件 / 搜索索引 / 资源管理器生成缩略图
# 短暂占着（WinError 32）。yt-dlp 默认只是立刻再试 3 次（中间不等），一下就失败了：改成等一会儿再试，一共十秒左右
_FILE_RETRY_WAIT = (0.3, 0.7, 1.5, 3, 5)


def _file_retry_sleep(n):
    return core._FILE_RETRY_WAIT[min(n, len(core._FILE_RETRY_WAIT) - 1)]


def base_options(settings, logger):
    opts = {
        'quiet': True,
        'no_warnings': False,
        'noprogress': True,
        'logger': logger,
        'color': {'stdout': 'no_color', 'stderr': 'no_color'},
        'noplaylist': True,
        'playlistend': 200,
        'socket_timeout': 20,
        'retries': 10,
        'fragment_retries': 10,
        'retry_sleep_functions': {'http': core._retry_sleep, 'fragment': core._retry_sleep},
        'extractor_retries': 2,
        'js_runtimes': _js_runtimes(),
        'windowsfilenames': True,
        'vd_github_accel': bool(getattr(settings, 'github_accel', True)),
    }
    if os.name == 'nt':      # 手机上「没有权限」是真的没权限，等也没用
        opts['file_access_retries'] = len(core._FILE_RETRY_WAIT)
        opts['retry_sleep_functions']['file_access'] = _file_retry_sleep
    ff = ffmpeg_dir()
    if ff:
        opts['ffmpeg_location'] = ff
        # yt-dlp 的片段下载只在 PATH 里找 ffmpeg（不认 ffmpeg_location），把自带的加到本进程 PATH 前面
        if ff not in os.environ.get('PATH', '').split(os.pathsep):
            os.environ['PATH'] = ff + os.pathsep + os.environ.get('PATH', '')
    if settings.proxy.strip():
        opts['proxy'] = settings.proxy.strip()
    if settings.cookie_mode == 'browser' and settings.cookie_browser:
        # 不把 cookiesfrombrowser 交给 yt-dlp：那样每创建一个 YoutubeDL（解析、下载、字幕、过期重试各一个）
        # 都要重新读一遍浏览器的 Cookie 数据库，又慢，浏览器开着时还常被锁。改成读一次缓存 10 分钟（new_ydl 里加进去）。
        opts[core._BROWSER_KEY] = (settings.cookie_browser, logger)
    elif settings.cookie_mode == 'file' and settings.cookie_file and os.path.isfile(settings.cookie_file):
        opts['cookiefile'] = settings.cookie_file
    return opts

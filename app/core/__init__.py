"""解析与下载核心（与界面无关，通过回调汇报状态）。"""
import base64
import collections
import copy
import errno
import glob
import html
import logging
import os
import re
import shutil
import sys
import threading
import time
import traceback
import types
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .. import bilibili, clip, collection, core_update, danmaku, explain, fastdl, fragfix, login_check, runtime_update, secure_store
from ..config import DATA, ROOT, ffmpeg_dir

from . import (
    links as _links, errors as _errors, options as _options, cookies as _cookies, session as _session,
    extractors_api as _extractors_api, quality as _quality, subtitles as _subtitles, parser as _parser,
    tasks as _tasks, gallery as _gallery, manager as _manager,
)

# yt-dlp 首次导入较慢（冷启动可达数秒），延迟到第一次使用或后台预加载时再导入，让窗口先显示出来
_task_log = logging.getLogger(__name__ + '.download')
_task_log.addHandler(logging.NullHandler())  # 没启用电脑版文件日志时，不能把原始报错打到标准错误
_yt = None
_yt_lock = threading.Lock()
startup_log = []        # 界面还没接上日志时产生的消息：[(级别, 文字)]，界面启动后取走


def yt():
    global _yt
    if _yt is None:
        with _yt_lock:
            if _yt is None:
                # 在线更新过的内核：导入前先核对文件（坏了就自动回到内置版本）
                core_update.verify_override(lambda level, msg: startup_log.append((level, msg)))
                import yt_dlp
                from yt_dlp.utils import DownloadCancelled, DownloadError

                from .. import extractors
                _yt = types.SimpleNamespace(YoutubeDL=yt_dlp.YoutubeDL, DownloadCancelled=DownloadCancelled,
                                            DownloadError=DownloadError, extractors=extractors)
    return _yt


def preload():
    yt()


# 安卓和电脑版沿用同一个入口，运行时替换的回调和目录都从这里读取。
_URL_RE = _links._URL_RE
_LINK_RE = _links._LINK_RE
extract_urls = _links.extract_urls
_WRAPPED_RE = _links._WRAPPED_RE
_BTIH = _links._BTIH
_BARE_HASH_RE = _links._BARE_HASH_RE
_MAGNET_HEAD_RE = _links._MAGNET_HEAD_RE
_URN_RE = _links._URN_RE
_unwrap = _links._unwrap
unwrap_links = _links.unwrap_links
no_link_reason = _links.no_link_reason
PLATFORM_NAMES = _links.PLATFORM_NAMES
platform_name = _links.platform_name

FORMAT_GONE = _errors.FORMAT_GONE
FILE_LOCKED = _errors.FILE_LOCKED
NO_WRITE_ACCESS = _errors.NO_WRITE_ACCESS
YT_BLOCK = _errors.YT_BLOCK
DISK_FULL = _errors.DISK_FULL
FILE_TOO_BIG = _errors.FILE_TOO_BIG
DISK_ERROR = _errors.DISK_ERROR
_ERROR_HINTS = _errors._ERROR_HINTS
NETWORK_FAIL = _errors.NETWORK_FAIL
NEED_PROXY = _errors.NEED_PROXY
_PROXY_HOST_RE = _errors._PROXY_HOST_RE
X_SENSITIVE = _errors.X_SENSITIVE
_X_HOST_RE = _errors._X_HOST_RE
_X_HIDDEN_RE = _errors._X_HIDDEN_RE
HINTS = _errors.HINTS
_url_host = _errors._url_host
YUANBAO_PAGE = _errors.YUANBAO_PAGE
_LOGIN_RE = _errors._LOGIN_RE
needs_login = _errors.needs_login
site_cookies_fresh = _errors.site_cookies_fresh
site_logged_in = _errors.site_logged_in
login_saved = _errors.login_saved
friendly_error = _errors.friendly_error
worth_retry = _errors.worth_retry
retry_reason = _errors.retry_reason
OUTDATED_TEXT = _errors.OUTDATED_TEXT
OUTDATED_LATEST_TEXT = _errors.OUTDATED_LATEST_TEXT
parse_message = _errors.parse_message

_ALREADY_RE = _options._ALREADY_RE
_FRAG_FILE_RE = _options._FRAG_FILE_RE
_RETRY_RE = _options._RETRY_RE
_Logger = _options._Logger
_find_js_runtimes = _options._find_js_runtimes
_js_runtimes = _options._js_runtimes
_NEEDS_JS_RE = _options._NEEDS_JS_RE
JS_RUNTIME_TEXT = _options.JS_RUNTIME_TEXT
ensure_js_runtime = _options.ensure_js_runtime
_OUTDATED_RE = _errors._OUTDATED_RE
looks_outdated = _errors.looks_outdated
_retry_sleep = _options._retry_sleep
_FILE_RETRY_WAIT = _options._FILE_RETRY_WAIT
_file_retry_sleep = _options._file_retry_sleep
base_options = _options.base_options

_BROWSER_KEY = _cookies._BROWSER_KEY
_browser_cookies = _cookies._browser_cookies
_browser_lock = _cookies._browser_lock
BROWSER_COOKIE_TTL = _cookies.BROWSER_COOKIE_TTL
browser_mode_cookies = _cookies.browser_mode_cookies
COOKIE_DIR = _cookies.COOKIE_DIR
imported_plain = _cookies.imported_plain
_not_cookies = _cookies._not_cookies
_encrypt_plain_cookies = _cookies._encrypt_plain_cookies
folder_cookies = _cookies.folder_cookies
cookie_file_names = _cookies.cookie_file_names
SITE_PREFIX = _cookies.SITE_PREFIX
adopt_stray_cookie_files = _cookies.adopt_stray_cookie_files

ydl_opener = _session.ydl_opener
pick_fast_urls = _session.pick_fast_urls
page_fetch = _session.page_fetch
new_ydl = _session.new_ydl
_old_tls = _session._old_tls
_FRAG_TIMEOUTS = _session._FRAG_TIMEOUTS
_patch_urlopen = _session._patch_urlopen

_NO_LOGIN_KEY = _extractors_api._NO_LOGIN_KEY
_YT_LOGIN = _extractors_api._YT_LOGIN
_NO_PICTURE_RE = _extractors_api._NO_PICTURE_RE
_site_cookies = _extractors_api._site_cookies
_endless = _extractors_api._endless
tidy_live = _extractors_api.tidy_live
name_hls_audio = _extractors_api.name_hls_audio
_AUDIO_CODECS = _extractors_api._AUDIO_CODECS
one_list = _extractors_api.one_list
_BOT_RE = _extractors_api._BOT_RE
_BOT_WAIT = _extractors_api._BOT_WAIT
_BOT_HOPELESS = _extractors_api._BOT_HOPELESS
_BOT_FORGET = _extractors_api._BOT_FORGET
_bot_blocks = _extractors_api._bot_blocks
past_bot_check = _extractors_api.past_bot_check
extract = _extractors_api.extract
_extract = _extractors_api._extract

QualityOption = _quality.QualityOption
_STD_RES = _quality._STD_RES
_CODEC_FAMILY = _quality._CODEC_FAMILY
_CODEC_LABEL = _quality._CODEC_LABEL
_CODEC_RANK = _quality._CODEC_RANK
CODEC_PREFS = _quality.CODEC_PREFS
codec_family = _quality.codec_family
_HINT_VCODEC = _quality._HINT_VCODEC
_apply_sniff_hint = _quality._apply_sniff_hint
short_side = _quality.short_side
fmt_size = _quality.fmt_size
_size = _quality._size
_is_video = _quality._is_video
_has_audio = _quality._has_audio
_is_audio = _quality._is_audio
_special_audio = _quality._special_audio
_audio_name = _quality._audio_name
_rate = _quality._rate
fmt_rate = _quality.fmt_rate
_proto_rank = _quality._proto_rank
_fair_rate = _quality._fair_rate
pick_format = _quality.pick_format
HDR_ONLY_MSG = _quality.HDR_ONLY_MSG
hdr_only = _quality.hdr_only
_res_name = _quality._res_name
GALLERY_TAG = _quality.GALLERY_TAG
is_gallery = _quality.is_gallery
gallery_summary = _quality.gallery_summary
is_files = _quality.is_files
files_summary = _quality.files_summary
short_summary = _quality.short_summary
gallery_options = _quality.gallery_options
GIF_LIMIT = _quality.GIF_LIMIT
gif_options = _quality.gif_options
build_options = _quality.build_options

SUB_ZH = _subtitles.SUB_ZH
SUB_NAMES = _subtitles.SUB_NAMES
_ALL_SUBS = _subtitles._ALL_SUBS
_lang_key = _subtitles._lang_key
_zh_sub = _subtitles._zh_sub
sub_name = _subtitles.sub_name
_orig_lang = _subtitles._orig_lang
pick_subtitles = _subtitles.pick_subtitles
_CUE_RE = _subtitles._CUE_RE
_hls_srt = _subtitles._hls_srt
fix_hls_subs = _subtitles.fix_hls_subs
BURNED_MARK = _subtitles.BURNED_MARK
has_danmaku = _subtitles.has_danmaku

ParsedVideo = _parser.ParsedVideo
needs_queue = _parser.needs_queue
Parser = _parser.Parser

QUEUED = _tasks.QUEUED
RUNNING = _tasks.RUNNING
MERGING = _tasks.MERGING
PAUSED = _tasks.PAUSED
DONE = _tasks.DONE
EXISTS = _tasks.EXISTS
FAILED = _tasks.FAILED
CANCELED = _tasks.CANCELED
STATUS_TEXT = _tasks.STATUS_TEXT
_now_name = _tasks._now_name
DownloadTask = _tasks.DownloadTask

gallery_items = _gallery.gallery_items
picked_label = _gallery.picked_label
gallery_files = _gallery.gallery_files
gallery_paths = _gallery.gallery_paths
IMAGE_EXTS = _gallery.IMAGE_EXTS
VIDEO_EXTS = _gallery.VIDEO_EXTS
sniff_ext = _gallery.sniff_ext
existing_variant = _gallery.existing_variant
fetch_file = _gallery.fetch_file

LIVE_CUT = _manager.LIVE_CUT
LIVE_REFUSED = _manager.LIVE_REFUSED
_EMBED_EXTS = _manager._EMBED_EXTS
_IDENTITY_KEYS = _manager._IDENTITY_KEYS
_stream_ids = _manager._stream_ids
_file_size = _manager._file_size
_sniffed = _manager._sniffed
_final_ext = _manager._final_ext
_Stopped = _manager._Stopped
DownloadManager = _manager.DownloadManager

__all__ = (
    'base64', 'collections', 'copy', 'errno', 'glob', 'html', 'logging', 'os', 're', 'shutil', 'sys', 'threading',
    'time', 'traceback', 'types', 'urllib', 'ThreadPoolExecutor', 'dataclass', 'field', 'bilibili', 'clip',
    'collection', 'core_update', 'danmaku', 'explain', 'fastdl', 'fragfix', 'login_check', 'runtime_update',
    'secure_store', 'DATA', 'ROOT', 'ffmpeg_dir', 'startup_log', 'yt', 'preload', 'extract_urls', 'unwrap_links',
    'no_link_reason', 'PLATFORM_NAMES', 'platform_name', 'FORMAT_GONE', 'FILE_LOCKED', 'NO_WRITE_ACCESS',
    'YT_BLOCK', 'DISK_FULL', 'FILE_TOO_BIG', 'DISK_ERROR', 'NETWORK_FAIL', 'NEED_PROXY', 'X_SENSITIVE', 'HINTS',
    'YUANBAO_PAGE', 'needs_login', 'site_cookies_fresh', 'site_logged_in', 'login_saved', 'friendly_error',
    'worth_retry', 'retry_reason', 'OUTDATED_TEXT', 'OUTDATED_LATEST_TEXT', 'parse_message', 'JS_RUNTIME_TEXT',
    'ensure_js_runtime', 'looks_outdated', 'base_options', 'BROWSER_COOKIE_TTL', 'browser_mode_cookies',
    'COOKIE_DIR', 'imported_plain', 'folder_cookies', 'cookie_file_names', 'SITE_PREFIX',
    'adopt_stray_cookie_files', 'ydl_opener', 'pick_fast_urls', 'page_fetch', 'new_ydl', 'tidy_live',
    'name_hls_audio', 'one_list', 'past_bot_check', 'extract', 'QualityOption', 'CODEC_PREFS', 'codec_family',
    'short_side', 'fmt_size', 'fmt_rate', 'pick_format', 'HDR_ONLY_MSG', 'hdr_only', 'GALLERY_TAG', 'is_gallery',
    'gallery_summary', 'is_files', 'files_summary', 'short_summary', 'gallery_options', 'GIF_LIMIT', 'gif_options',
    'build_options', 'SUB_ZH', 'SUB_NAMES', 'sub_name', 'pick_subtitles', 'fix_hls_subs', 'BURNED_MARK', 'has_danmaku', 'ParsedVideo',
    'needs_queue', 'Parser', 'QUEUED', 'RUNNING', 'MERGING', 'PAUSED', 'DONE', 'EXISTS', 'FAILED', 'CANCELED',
    'STATUS_TEXT', 'DownloadTask', 'gallery_items', 'picked_label', 'gallery_files', 'gallery_paths', 'IMAGE_EXTS',
    'VIDEO_EXTS', 'sniff_ext', 'existing_variant', 'fetch_file', 'LIVE_CUT', 'LIVE_REFUSED', 'DownloadManager',
)

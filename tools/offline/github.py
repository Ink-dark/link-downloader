"""GitHub 文件下载：解析、加速节点、文件类选项和文件名。"""
import os
import types
import unittest
from unittest import mock
from app import core
from app.config import Settings

FRAGMENT = '''
<div class="Box Box--condensed">
  <ul>
    <li class="Box-row">
      <a href="/owner/repo/releases/download/v1.0.0/setup-1.0.0.exe" rel="nofollow"><span class="text-bold">setup-1.0.0.exe</span></a>
      <span>2 GB</span>
    </li>
    <li class="Box-row">
      <a href="/owner/repo/releases/download/v1.0.0/tool-1.0.tar.gz" rel="nofollow"><span class="text-bold">tool-1.0.tar.gz</span></a>
      <span>1.5 MB</span>
    </li>
    <li class="Box-row">
      <a href="/owner/repo/releases/download/v1.0.0/yt-dlp" rel="nofollow"><span class="text-bold">yt-dlp</span></a>
      <span>566 Bytes</span>
    </li>
  </ul>
</div>
'''

class GithubUrlTest(unittest.TestCase):
    def test_suitable(self):
        from app.extractors import GithubIE
        yes = ['https://github.com/o/r', 'https://github.com/o/r/', 'https://github.com/o/r/releases',
               'https://github.com/o/r/releases/latest', 'https://github.com/o/r/releases/tag/v1.0',
               'https://github.com/o/r/releases/download/v1.0/a.zip',
               'https://github.com/o/r/archive/refs/heads/main.zip', 'https://github.com/o/r/raw/main/a.py',
               'https://github.com/o/r/blob/main/a.py', 'https://raw.githubusercontent.com/o/r/main/a.py']
        for url in yes:
            self.assertTrue(GithubIE.suitable(url), url)
        for url in ('https://github.com/o/r/issues/1', 'https://github.com/o/r/tree/main', 'https://github.com/o',
                    'https://example.com/o/r', 'https://github.com/o/r/actions'):
            self.assertFalse(GithubIE.suitable(url), url)

    def test_archive_name(self):
        from app.extractors import _archive_name
        self.assertEqual(_archive_name('repo', 'archive/refs/heads/main.zip'), 'repo-main.zip')
        self.assertEqual(_archive_name('repo', 'archive/refs/tags/v1.0.tar.gz'), 'repo-v1.0.tar.gz')
        self.assertEqual(_archive_name('repo', 'archive/HEAD.zip'), 'repo-HEAD.zip')


class GithubExtractTest(unittest.TestCase):
    def setUp(self):
        from app import app_update, extractors
        # 节点列表和测速要联网：这里用固定的兜底节点，只验证候选地址怎么拼
        self.enterContext(mock.patch.object(app_update, 'node_hosts',
                                            return_value=list(app_update.AKAMS_NODES)))
        # 接口要联网、还有次数限制：默认当作接口用不了，走网页兜底（个别测试再自己替换）
        self.enterContext(mock.patch.object(extractors.GithubIE, '_download_json', return_value=None))
        self.ydl_ctx = core.new_ydl({'quiet': True, 'logger': core._Logger()})
        self.ydl = self.ydl_ctx.__enter__()
        self.addCleanup(self.ydl_ctx.__exit__, None, None, None)

    def test_repo_root_archive(self):
        from app.extractors import GithubIE
        ie = GithubIE(self.ydl)
        with mock.patch.object(GithubIE, '_download_webpage', return_value=''):
            info = ie._real_extract('https://github.com/o/r')
        self.assertEqual((info['title'], info['uploader'], info['webpage_url']), ('r', 'o', 'https://github.com/o/r'))
        self.assertEqual(info['vd_files'], ['r-HEAD.tar.gz', 'r-HEAD.zip'])
        fmt = info['formats'][0]
        self.assertEqual((fmt['ext'], fmt['format_id']), ('tar.gz', 'file1'))
        self.assertIsNone(fmt['filesize'])
        self.assertEqual(fmt['url'], 'https://github.com/o/r/archive/HEAD.tar.gz')
        self.assertEqual(fmt['url_candidates'], ['https://github.com/o/r/archive/HEAD.tar.gz',
                                                 'https://gh.dpik.top/https://github.com/o/r/archive/HEAD.tar.gz',
                                                 'https://gh-proxy.com/https://github.com/o/r/archive/HEAD.tar.gz'])
        self.assertEqual(core.platform_name({'extractor_key': GithubIE.ie_key()}), 'GitHub')

    def test_release_page(self):
        from app.extractors import GithubIE
        ie = GithubIE(self.ydl)

        def page(url, *args, **kwargs):
            return '<a href="/owner/repo/releases/expanded_assets/v1.0.0">' if 'latest' in url else FRAGMENT
        with mock.patch.object(GithubIE, '_download_webpage', side_effect=page):
            info = ie._real_extract('https://github.com/owner/repo/releases/latest')
        self.assertEqual(info['title'], 'repo v1.0.0')
        self.assertEqual(info['vd_files'], ['repo-v1.0.0.tar.gz', 'repo-v1.0.0.zip',
                                            'setup-1.0.0.exe', 'tool-1.0.tar.gz', 'yt-dlp'])
        fmts = {f['vd_name']: f for f in info['formats']}
        self.assertEqual((fmts['tool-1.0.tar.gz']['ext'], fmts['tool-1.0.tar.gz']['filesize']), ('tar.gz', 1572864))
        self.assertEqual((fmts['yt-dlp']['ext'], fmts['yt-dlp']['vd_stem']), ('bin', 'yt-dlp'))
        self.assertEqual(fmts['setup-1.0.0.exe']['filesize'], 2 * 1024 ** 3)
        self.assertEqual([o.format for o in core.build_options(info)], ['file1', 'file2', 'file3', 'file4', 'file5'])

        options = core.build_options(info)
        self.assertEqual({o.kind for o in options}, {'file'})
        self.assertEqual([o.tag for o in options], ['repo-v1.0.0.tar.gz', 'repo-v1.0.0.zip',
                                                    'setup-1.0.0.exe', 'tool-1.0.tar.gz', 'yt-dlp'])
        self.assertEqual(core.short_summary(info, options), '5 个文件')

        s = Settings()
        task = types.SimpleNamespace(option=options[3], tag=options[3].tag, live=False, began='',
                                     video=types.SimpleNamespace(platform='GitHub', info=info), out_dir='/dl')
        from app import task_files
        self.assertEqual(task_files.output_template(task, s, lambda: ''), os.path.join('/dl', 'tool-1.0.tar.gz'))

    def test_release_api_sha(self):
        from app.extractors import GithubIE
        ie = GithubIE(self.ydl)
        sha = 'a' * 64
        api = {'tag_name': 'v2.0', 'assets': [
            {'name': 'only.zip', 'size': 12345, 'digest': f'sha256:{sha}',
             'browser_download_url': 'https://github.com/owner/repo/releases/download/v2.0/only.zip'}]}
        with mock.patch.object(GithubIE, '_download_json', return_value=api) as downloaded, \
                mock.patch.object(GithubIE, '_download_webpage') as page:
            info = ie._real_extract('https://github.com/owner/repo/releases/tag/v2.0')
        self.assertIn('/releases/tags/v2.0', downloaded.call_args[0][0])
        self.assertFalse(page.called, '接口拿到文件列表就不用再读网页')
        self.assertEqual(info['vd_files'], ['only.zip', 'repo-v2.0.tar.gz', 'repo-v2.0.zip'])
        fmt = next(f for f in info['formats'] if f['vd_name'] == 'only.zip')
        self.assertEqual((fmt['filesize'], fmt['vd_sha256']), (12345, sha))
        option = next(o for o in core.build_options(info) if o.tag == 'only.zip')
        self.assertEqual((option.sha256, option.label), (sha, f'only.zip · 12 KB · SHA {sha[:8]}'))

    def test_direct_file(self):
        from app.extractors import GithubIE
        ie = GithubIE(self.ydl)
        url = 'https://github.com/o/r/releases/download/v1/app%20setup.exe'
        info = ie._real_extract(url)
        self.assertEqual((info['title'], info['vd_files']), ('app setup.exe', ['app setup.exe']))
        self.assertEqual((info['formats'][0]['ext'], info['formats'][0]['filesize']), ('exe', None))
        self.assertEqual(info['formats'][0]['url_candidates'][0], url)

    def test_blob_becomes_raw(self):
        from app.extractors import GithubIE
        ie = GithubIE(self.ydl)
        info = ie._real_extract('https://github.com/o/r/blob/main/src/app.py')
        self.assertEqual(info['formats'][0]['url'], 'https://github.com/o/r/raw/main/src/app.py')
        self.assertEqual((info['title'], info['formats'][0]['ext']), ('app.py', 'py'))

    def test_acceleration_can_be_turned_off(self):
        from app.extractors import GithubIE
        with core.new_ydl({'quiet': True, 'logger': core._Logger(), 'vd_github_accel': False}) as ydl:
            with mock.patch.object(GithubIE, '_download_webpage', return_value=''):
                info = GithubIE(ydl)._real_extract('https://github.com/o/r')
        self.assertEqual(info['formats'][0]['url_candidates'], ['https://github.com/o/r/archive/HEAD.tar.gz'])

    def test_section_and_platform(self):
        from app import history
        self.assertEqual(history.PLATFORM_KEYS['GitHub'], 'github')
        self.assertIn(('github', 'GitHub', 'brand_github', history.VIDEO), history.BUILTIN_SECTIONS)


if __name__ == '__main__':
    unittest.main()

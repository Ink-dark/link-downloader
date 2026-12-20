"""共享 Python 核心（电脑版、手机版都用）的离线回归测试：不联网、不碰真实账号，外部服务用本地服务器或替身代替。

运行：.venv\\Scripts\\python.exe tools\\test_core_offline.py
"""
import unittest

from offline import (comments, tasks, fast, login, errors, media, render, sites, ui, phone, fragments, ffmpeg, packing,
                     updates, boundaries, github)

# 保留原命令的按类名、方法名和 -k 筛选。只登记每个文件自己定义的测试。


def _register(module):
    for name, cls in vars(module).items():
        if isinstance(cls, type) and cls.__module__ == module.__name__ and issubclass(cls, unittest.TestCase):
            if name in globals():
                raise ValueError(f'测试类重名：{name}')
            globals()[name] = cls


for module in (comments, tasks, fast, login, errors, media, render, sites, ui, phone, fragments, ffmpeg, packing, updates, boundaries, github):
    _register(module)

if __name__ == '__main__':
    from testkit import CheckedRunner
    unittest.main(testRunner=CheckedRunner)

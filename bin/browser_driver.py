"""Use a compatible local ChromeDriver before asking Selenium to go online."""
import os
import re
from pathlib import Path


def chrome_version():
    try:
        import winreg
    except ImportError:
        return None
    for hive in (winreg.HKEY_CURRENT_USER,winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive,r'Software\Google\Chrome\BLBeacon') as key:
                value=winreg.QueryValueEx(key,'version')[0]
            if re.fullmatch(r'\d+(?:\.\d+){3}',str(value)):return str(value)
        except OSError:pass
    return None


def cached_chromedriver(version=None,cache=None):
    version=version or chrome_version()
    if not version:return None
    major=version.split('.')[0]
    root=Path(cache or os.environ.get('SE_CACHE_PATH') or Path.home()/'.cache'/'selenium')
    candidates=[]
    for file in (root/'chromedriver').glob('*/'+major+'.*/chromedriver.exe'):
        if file.is_file() and re.fullmatch(r'\d+(?:\.\d+){3}',file.parent.name):
            candidates.append(file)
    return max(candidates,key=lambda p:tuple(map(int,p.parent.name.split('.')))) if candidates else None

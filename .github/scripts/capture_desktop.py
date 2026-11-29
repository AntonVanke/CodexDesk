from pathlib import Path
import subprocess
import sys
from time import time
from unittest.mock import patch

from PySide6.QtCore import QRect
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'codex_status'))
from desktop_app import Window, app_icon


def capture(window, filename):
    if sys.platform=='darwin':
        bounds=window.frameGeometry().intersected(window.screen().geometry())
        region=','.join(str(n) for n in bounds.getRect())
        subprocess.run(['/usr/sbin/screencapture','-x','-R'+region,str(filename)],check=True)
    else:
        from PIL import ImageGrab
        from ctypes import byref, c_void_p, sizeof, windll
        from ctypes.wintypes import RECT
        rect=RECT()
        hwnd=int(window.winId())
        result=windll.dwmapi.DwmGetWindowAttribute(c_void_p(hwnd),9,byref(rect),sizeof(rect))
        if result==0 and windll.user32.GetForegroundWindow()==hwnd:
            ImageGrab.grab((rect.left,rect.top,rect.right,rect.bottom),all_screens=True).save(filename)
        else:
            ImageGrab.grab(window=hwnd).save(filename)


app = QApplication([])
with patch('desktop_app.DesktopBridge.start'), patch('desktop_app.ReleaseCheck.start'):
    window = Window(app_icon())

now = int(time())
def profile(name, email, space, plan, remaining):
    return dict(name=name, email=email, space=space, plan=plan, recorded=True, signed=True,allowed=remaining>0,
                updated=now, available=1, subscriptionUntil='2026-12-28T09:00:00+00:00',
                windows=[dict(bucket='codex', slot='primary', minutes=10080,
                              remaining=remaining, reset=now + 3 * 86400)])

window.home.tasks = [dict(title='调整桌面工作台布局', activity='处理中',active=True),
                     dict(title='整理发版记录', activity='有新消息',unread=True)]
window.workspace_updated(dict(active='personal', pending=None, jobs=[], accounts={
    'personal': profile('个人账号', 'personal@example.com', '个人空间', 'pro', 82),
    'studio': profile('设计工作室', 'studio@example.com', '工作区', 'business', 64),
}))
area = window.screen().availableGeometry()
frame = QRect(window.rect())
frame.moveCenter(area.center())
window.move(frame.topLeft())
window.show()
if sys.platform=='darwin':
    from AppKit import NSApplication
    NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
window.raise_()
window.activateWindow()
QTest.qWait(650)
if window.glass:
    print('Native material:', window.glass.layer.className(), 'reduced transparency:', window.glass.opaque, flush=True)
    assert window.glass.layer.window() and window.glass.layer.frame().size.width > 0
platform='macOS' if sys.platform=='darwin' else 'Windows'
out = Path('dist')
out.mkdir(exist_ok=True)
capture(window,out/f'CodexDesk-{platform}-overview.png')
window.open_settings()
QTest.qWait(250)
capture(window.preferences,out/f'CodexDesk-{platform}-settings.png')
window.preferences.close()

accounts = window.home.list
accounts.customContextMenuRequested.emit(accounts.visualItemRect(accounts.item(1)).center())
QTest.qWait(350)
assert isinstance(app.activePopupWidget(), QMenu)
if sys.platform=='darwin':capture(window,out/'CodexDesk-macOS-context-menu.png')
app.activePopupWidget().close()
data=dict(window.home.data)
data['accounts']=dict(data['accounts'])
data['accounts']['personal']=profile('个人账号','personal@example.com','个人空间','pro',0)
window.workspace_updated(data)
window.show_quick_panel()
QTest.qWait(300)
capture(window.quick,out/f'CodexDesk-{platform}-accounts.png')
window.quick.hide()

from pathlib import Path
import subprocess
import sys
from time import time
from unittest.mock import patch

from AppKit import NSApplication
from PySide6.QtCore import QRect
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'codex_status'))
from desktop_app import STYLE, UI_FONT, Window, app_icon


def capture(window, filename):
    bounds = window.frameGeometry().adjusted(-8, -8, 8, 8).intersected(window.screen().geometry())
    region = ','.join(str(n) for n in bounds.getRect())
    subprocess.run(['/usr/sbin/screencapture', '-x', '-R' + region, str(filename)], check=True)


app = QApplication([])
app.setStyle('Fusion')
app.setStyleSheet(STYLE)
app.setFont(QFont(UI_FONT, 10))
with patch('desktop_app.DesktopBridge.start'), patch('desktop_app.ReleaseCheck.start'):
    window = Window(app_icon())

now = int(time())
def profile(name, email, space, plan, remaining):
    return dict(name=name, email=email, space=space, plan=plan, recorded=True, signed=True,allowed=remaining>0,
                updated=now, available=1, subscriptionUntil='2026-12-28T09:00:00+00:00',
                windows=[dict(bucket='codex', slot='primary', minutes=10080,
                              remaining=remaining, reset=now + 3 * 86400)])

window.home.tasks = [dict(title='调整桌面工作台布局', activity='处理中'),
                     dict(title='整理发版记录', activity='有新消息')]
window.workspace_updated(dict(active='personal', pending=None, jobs=[], accounts={
    'personal': profile('个人账号', 'personal@example.com', '个人空间', 'pro', 82),
    'studio': profile('设计工作室', 'studio@example.com', '工作区', 'business', 64),
}))
area = window.screen().availableGeometry()
frame = QRect(window.rect())
frame.moveCenter(area.center())
window.move(frame.topLeft())
window.show()
NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
window.raise_()
window.activateWindow()
QTest.qWait(650)
print('Native material:', window.glass.layer.className(), 'reduced transparency:', window.glass.opaque, flush=True)
assert window.glass.layer.window() and window.glass.layer.frame().size.width > 0
out = Path('dist')
out.mkdir(exist_ok=True)
capture(window, out / 'CodexDesk-macOS-overview.png')

accounts = window.home.list
accounts.customContextMenuRequested.emit(accounts.visualItemRect(accounts.item(1)).center())
QTest.qWait(350)
assert isinstance(app.activePopupWidget(), QMenu)
capture(window, out / 'CodexDesk-macOS-context-menu.png')
app.activePopupWidget().close()
data=dict(window.home.data)
data['accounts']=dict(data['accounts'])
data['accounts']['personal']=profile('个人账号','personal@example.com','个人空间','pro',0)
window.workspace_updated(data)
window.show_quick_panel()
QTest.qWait(300)
capture(window.quick,out/'CodexDesk-macOS-accounts.png')
window.quick.hide()

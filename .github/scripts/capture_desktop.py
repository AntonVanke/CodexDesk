from pathlib import Path
from datetime import datetime
import subprocess
import sys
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
        from ctypes import byref, c_void_p, sizeof, windll
        from ctypes.wintypes import RECT
        from PySide6.QtGui import QImage
        hwnd=c_void_p(int(window.winId()))
        user,gdi=windll.user32,windll.gdi32
        user.GetWindowDC.restype=gdi.CreateCompatibleDC.restype=gdi.CreateCompatibleBitmap.restype=gdi.SelectObject.restype=c_void_p
        rect=RECT()
        user.GetWindowRect(hwnd,byref(rect))
        dc=c_void_p(user.GetWindowDC(hwnd))
        memory=c_void_p(gdi.CreateCompatibleDC(dc))
        bitmap=c_void_p(gdi.CreateCompatibleBitmap(dc,rect.right-rect.left,rect.bottom-rect.top))
        previous=c_void_p(gdi.SelectObject(memory,bitmap))
        try:
            if not user.PrintWindow(hwnd,memory,2):raise OSError('PrintWindow failed')
            gdi.SelectObject(memory,previous)
            image=QImage.fromHBITMAP(bitmap.value)
            frame=RECT()
            if windll.dwmapi.DwmGetWindowAttribute(hwnd,9,byref(frame),sizeof(frame))==0:
                image=image.copy(frame.left-rect.left,frame.top-rect.top,frame.right-frame.left,frame.bottom-frame.top)
            if not image.save(str(filename)):raise OSError(str(filename))
        finally:
            gdi.SelectObject(memory,previous)
            gdi.DeleteObject(bitmap)
            gdi.DeleteDC(memory)
            user.ReleaseDC(hwnd,dc)


app = QApplication([])
with patch('desktop_app.DesktopBridge.start'), patch('desktop_app.ReleaseCheck.start'):
    window = Window(app_icon())

now = int(datetime(2026,11,29,15,30).timestamp())
def profile(name, email, space, plan, remaining):
    return dict(name=name, email=email, space=space, plan=plan, recorded=True, signed=True,allowed=remaining>0,
                updated=now, available=1, subscriptionUntil=datetime(2026,12,28,9).astimezone().isoformat(),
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
    import objc
    from ctypes import c_void_p
    from AppKit import NSWindowCloseButton, NSWindowMiniaturizeButton, NSWindowZoomButton, NSWindowTitleHidden
    native=objc.objc_object(c_void_p=c_void_p(int(window.winId()))).window()
    assert native.titleVisibility()==NSWindowTitleHidden and native.titlebarAppearsTransparent()
    assert all(not native.standardWindowButton_(kind).isHidden() for kind in
               (NSWindowCloseButton,NSWindowMiniaturizeButton,NSWindowZoomButton))
    for surface,layer in window.glass.layers:
        print(surface.objectName(),layer.className(),layer.frame(),flush=True)
        assert layer.window() and abs(layer.frame().size.width-surface.width())<1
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
if sys.platform=='darwin':
    native.performClose_(None)
    QTest.qWait(150)
    assert not window.isVisible()
    window.restore()
    QTest.qWait(150)
    assert window.isVisible() and window.tray.isVisible()

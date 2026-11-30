from pathlib import Path
from datetime import datetime
import subprocess
import sys
from unittest.mock import patch

from PySide6.QtCore import QPoint, QRect, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFrame, QMenu, QPushButton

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
personal=window.home.data['accounts']['personal']
personal['projects']=[
    dict(name='桌面工作台',roots=[{'path':'/Users/studio/Projects/CodexDesk'}],threads=['layout','release']),
    dict(name='小屏固件',roots=[{'path':'/Users/studio/Projects/DeskDisplay'}],threads=['firmware'])]
personal['projectChanges']=['项目 · 小屏固件','对话 · 整理发版记录']
question=dict(title='确认发布截图',status='waiting',recipient='personal',reason='等待回复',
              question='发布页使用哪一组截图？',summary='工作台和菜单栏面板已完成截图。',messageId='preview')
window.home.data.update(jobs=[dict(source='studio',target='personal',items=[
    question,dict(title='整理版本记录',status='resumed',recipient='personal')])],
    pools={'default':'个人账号','studio':'设计工作室'},activePool='default')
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
def shot(name,widget=window):
    QTest.qWait(300)
    capture(widget,out/f'CodexDesk-{platform}-{name}.png')

def modal(name,open_dialog):
    errors=[]
    def take():
        dialog=app.activeModalWidget()
        try:
            shot(name,dialog)
        except Exception as error:
            errors.append(error)
        finally:
            dialog.reject()
    QTimer.singleShot(450,take)
    open_dialog()
    if errors:raise errors[0]

if sys.platform=='darwin':
    window.home.tab(1)
    window.home.toggle_history()
    shot('projects')
    project=window.home.scroll.widget().findChild(QFrame,'listRow')
    project.customContextMenuRequested.emit(QPoint(24,14))
    shot('project-menu')
    app.activePopupWidget().close()
    window.home.tab(2)
    shot('handovers')
    modal('reply',lambda:window.home.answer(question))
    window.home.tab(0)
    window.home.list.setCurrentRow(1)
    window.home.show_login_link('https://example.invalid/')
    assert window.home.switch.isEnabled() and window.home.add_pool.text()=='取消登录'
    shot('login')
    window.home.show_login_link(None)
    menu=window.home.edit.menu()
    menu.popup(window.home.edit.mapToGlobal(QPoint(0,window.home.edit.height())))
    shot('manage')
    menu.close()
    modal('account-settings',lambda:window.home.edit_account('studio'))
    modal('remove-account',lambda:window.home.remove_account('studio'))
    window.home.list.setCurrentRow(0)
window.open_settings()
QTest.qWait(250)
capture(window.preferences,out/f'CodexDesk-{platform}-settings.png')
if sys.platform=='darwin':
    window.preferences.findChild(QPushButton,'disclosure').click()
    window.preferences.resize(424,min(area.height()-30,670))
    window.open_settings()
    shot('pairing',window.preferences)
    window.address='sample'
    window.device_id='DE5C01'
    window.refresh_pairing_ui()
    window.ready()
    window.connection_changed('已连接',window.address)
    window.firmware_changed('1.6.0')
    shot('accessory',window.preferences)
    modal('screen-style',window.edit_screen_style)
    firmware=window.upgrade_button.menu()
    firmware.popup(window.upgrade_button.mapToGlobal(QPoint(0,window.upgrade_button.height())))
    shot('firmware-menu',window.preferences)
    firmware.close()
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
    window.tray_menu.popup(window.mapToGlobal(QPoint(220,60)))
    shot('status-menu',window.tray_menu)
    window.populate_pools()
    window.pool_menu.popup(window.tray_menu.mapToGlobal(
        window.tray_menu.actionGeometry(window.pool_menu.menuAction()).topRight()))
    shot('slot-menu',window.pool_menu)
    window.pool_menu.close()
    window.tray_menu.close()
    with patch.object(window.bridge,'reply'):
        modal('task-question',lambda:window.native_request('sample','item/tool/requestUserInput',{
            'questions':[{'id':'sample','question':'下一步要检查哪个平台？',
                          'options':[{'label':'macOS'},{'label':'Windows'}]}]}))
        modal('task-approval',lambda:window.native_request('sample','item/commandExecution/requestApproval',
                                                         {'cwd':'/Users/studio/Projects/CodexDesk','command':'python -m unittest'}))
    native.performClose_(None)
    QTest.qWait(150)
    assert not window.isVisible()
    window.restore()
    QTest.qWait(150)
    assert window.isVisible() and window.tray.isVisible()

import os
import plistlib
from pathlib import Path
import subprocess
import sys
import time
import re
from datetime import datetime, timezone, timedelta

from PySide6.QtCore import QObject, Signal, QSettings, QTimer, Qt, QSize, QUrl, QLockFile, QStandardPaths
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap, QAction, QImage, QFontMetrics, QDesktopServices, QCursor
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame,
    QPushButton, QComboBox, QSpinBox, QCheckBox, QProgressBar,
    QSystemTrayIcon, QMenu, QFileDialog, QDialog, QLineEdit, QSlider, QScrollArea,
)
from desktop_bridge import DesktopBridge
from workbench_ui import Workbench
from quick_panel import QuickPanel, suggestion_text
from quota_policy import recommendation
from appearance import desktop_style, accent_color
from window_chrome import DeskDialog, WindowChrome
from PySide6.QtWidgets import QInputDialog, QMessageBox
from release_check import ReleaseCheck
from version import APP_VERSION, FIRMWARE_VERSION, version_tuple

ASSETS = (Path(sys._MEIPASS) if getattr(sys,'frozen',False) else Path(__file__).resolve().parent)/'assets'
UI_FONT='PingFang SC' if sys.platform=='darwin' else 'Microsoft YaHei UI'
LOGIN_AGENT=Path.home()/'Library/LaunchAgents/io.github.antonvanke.codexdesk.plist'


class Events(QObject):
    workspace = Signal(object)
    stage = Signal(str)
    working = Signal(bool)
    reload_needed = Signal(bool)
    login_link = Signal(object)
    request = Signal(str,str,object)
    ready = Signal()
    connection = Signal(str, str)
    busy = Signal(bool)
    updated = Signal(dict)
    devices = Signal(list)
    scanned = Signal()
    error = Signal(str, str)
    scheduled = Signal(float)
    firmware = Signal(str)
    upgrade_progress = Signal(int, str)
    upgrade_done = Signal(bool, str)
    profile_applied = Signal()
    tasks = Signal(dict)
    account = Signal(object)
    paired = Signal(str,str)
    contact = Signal(float)
    stopped = Signal()


def app_icon():
    pixmap = QPixmap(128, 128)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor('#241b31'))
    painter.drawRoundedRect(4, 4, 120, 120, 30, 30)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor('#d8a5f1'), 12, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawArc(29, 29, 70, 70, 42 * 16, 276 * 16)
    painter.setPen(QPen(QColor('#f4e8ff'), 8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawLine(68, 64, 87, 64)
    painter.end()
    return QIcon(pixmap)


def status_item_icon():
    pixmap=QPixmap(44,44)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter=QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(Qt.GlobalColor.black,4.5,Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap))
    painter.drawArc(7,7,30,30,42*16,276*16)
    painter.drawLine(24,22,34,22)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    icon=QIcon(pixmap)
    icon.setIsMask(True)
    return icon


def label(text, name=None):
    result = QLabel(text)
    if name:
        result.setObjectName(name)
    return result


class Window(QWidget):
    def __init__(self, icon):
        flags=WindowChrome.flags(Qt.WindowType.Window,Qt.WindowType.WindowTitleHint|Qt.WindowType.WindowSystemMenuHint|
                                 Qt.WindowType.WindowMinMaxButtonsHint|Qt.WindowType.WindowCloseButtonHint)
        super().__init__(None,flags)
        self.chrome=WindowChrome(self)
        if sys.platform=='win32':
            font=QApplication.font()
            font.setFamilies([font.family(),'Microsoft YaHei UI'])
            QApplication.setFont(font)
        self.setObjectName('window')
        self.setWindowTitle('Codex Desk')
        self.setWindowIcon(icon)
        if sys.platform=='darwin':self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMinimumSize(790,540)
        self.resize(960,656)
        self.settings = QSettings('CodexDesk', 'Desktop')
        if sys.platform=='win32':
            self.startup = QSettings(r'HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run', QSettings.Format.NativeFormat)
        self.address = self.settings.value('device/address', '')
        self.device_name = self.settings.value('device/name', 'CodexDesk')
        self.device_id = self.settings.value('device/id', '')
        self.username = self.settings.value('screen/username','Codex')
        self.name_mode = int(self.settings.value('screen/name_mode',0))
        self.current_account = None
        if self.name_mode==0:self.username='Codex'
        self.screen_theme = int(self.settings.value('screen/theme',2))
        self.brightness = int(self.settings.value('screen/brightness',100))
        self.screen_accent = int(self.settings.value('screen/accent',0))
        self.screen_layout = int(self.settings.value('screen/layout',1))
        self.next_sync = 0
        self.reset_at = 0
        self.last_success = False
        self.quitting = False
        self.upgrading = False
        self.last_contact = 0
        self.task_counts = {'running':0,'waiting':0,'unread':0}
        self.status_kind = 'muted'
        self.device_version = None
        self.release = None
        self.suggestion=None
        self.notice_action=self.open_release
        self.glass=None
        self.build_ui()
        self.events = Events()
        self.bridge = DesktopBridge(self.events, self.address, self.screen_profile())
        self.events.workspace.connect(self.workspace_updated)
        self.events.stage.connect(self.operation_status)
        self.events.working.connect(self.operation_busy)
        self.events.reload_needed.connect(self.reopen_workspace.setVisible)
        self.events.login_link.connect(self.home.show_login_link)
        self.events.request.connect(self.native_request)
        self.home.action.connect(self.bridge.desk_action)
        self.activate_check.toggled.connect(lambda on:self.bridge.desk_action('auto_activate',on))
        self.events.ready.connect(self.ready)
        self.events.connection.connect(self.connection_changed)
        self.events.busy.connect(self.set_busy)
        self.events.updated.connect(self.update_quota)
        self.events.error.connect(self.show_error)
        self.events.scheduled.connect(self.schedule)
        self.events.firmware.connect(self.firmware_changed)
        self.events.upgrade_progress.connect(self.upgrade_progress)
        self.events.upgrade_done.connect(self.upgrade_done)
        self.events.profile_applied.connect(lambda:self.device_address.setToolTip('屏幕样式已发送'))
        self.events.tasks.connect(self.update_tasks)
        self.events.account.connect(self.account_changed)
        self.events.paired.connect(self.paired)
        self.events.contact.connect(self.contacted)
        self.events.stopped.connect(self.finish_quit)
        self.pair_button.clicked.connect(self.pair_clicked)
        self.unpair_button.clicked.connect(self.forget_device)
        self.pair_input.returnPressed.connect(self.pair_clicked)
        self.brightness_slider.valueChanged.connect(self.change_brightness)
        self.startup_check.toggled.connect(self.change_startup)
        self.sync_button.clicked.connect(self.manual_sync)
        self.tray = QSystemTrayIcon(status_item_icon() if sys.platform=='darwin' else icon,self)
        self.tray.setToolTip('Codex Desk · 账号工作台')
        self.tray_menu=menu=QMenu(self)
        menu.addSection('快速切换账号')
        self.account_separator=menu.addSeparator()
        self.pool_menu=menu.addMenu('切换账号槽')
        self.pool_menu.aboutToShow.connect(self.populate_pools)
        self.tray_accounts={}
        self.switch_from_tray=False
        menu.addAction('打开 Codex Desk', self.restore)
        menu.addAction('手动同步', self.manual_sync)
        self.release_action=menu.addAction('查看更新',self.open_release)
        self.release_action.setEnabled(False)
        menu.addSeparator()
        self.quit_action=menu.addAction('退出应用', self.quit)
        self.quick=QuickPanel(self)
        self.quick.switch.connect(self.quick_switch)
        self.quick.refresh.connect(lambda:self.bridge.desk_action('refresh'))
        self.quick.record.connect(lambda:self.bridge.desk_action('record',self.home.data['active']))
        self.quick.open_desk.connect(self.restore)
        self.refresh_tray_accounts()
        self.tray.activated.connect(self.tray_activated)
        self.tray.messageClicked.connect(lambda:self.notice_action())
        self.tray.show()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)
        if sys.platform=='darwin':
            from mac_glass import GlassWindow
            self.glass=GlassWindow(self)
        hints=QApplication.styleHints()
        hints.colorSchemeChanged.connect(self.apply_theme,Qt.ConnectionType.QueuedConnection)
        if hasattr(hints,'accentColorChanged'):hints.accentColorChanged.connect(self.apply_theme)
        self.apply_theme()
        self.bridge.start()
        self.update_check=ReleaseCheck(self)
        self.update_check.checking.connect(self.checking_updates)
        self.update_check.found.connect(self.updates_found)
        self.update_check.failed.connect(self.update_check_failed)
        self.check_button.clicked.connect(self.update_check.check)
        self.update_check.start()

    def nativeEvent(self,event_type,message):
        if sys.platform=='win32':
            from ctypes import wintypes
            msg=wintypes.MSG.from_address(int(message))
            if msg.message==0x84 and not self.isMaximized():
                from ctypes import byref, c_short, windll
                rect=wintypes.RECT()
                windll.user32.GetWindowRect(wintypes.HWND(msg.hWnd),byref(rect))
                x,y=c_short(msg.lParam).value,c_short(msg.lParam>>16).value
                edge=round(6*self.devicePixelRatioF())
                left,right=x<rect.left+edge,x>=rect.right-edge
                top,bottom=y<rect.top+edge,y>=rect.bottom-edge
                if top:return True,13 if left else 14 if right else 12
                if bottom:return True,16 if left else 17 if right else 15
                if left or right:return True,10 if left else 11
        return super().nativeEvent(event_type,message)

    def build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(0)
        self.home=Workbench()
        self.chrome.add_buttons(self.home.title_row)
        self.reopen_workspace=QPushButton('重新打开原 Codex 工作区')
        self.reopen_workspace.setToolTip('当前窗口尚未载入已选账号')
        self.reopen_workspace.hide()
        self.reopen_workspace.clicked.connect(lambda:self.bridge.desk_action('reload_desktop',self.home.data.get('active')))
        self.home.notices.addWidget(self.reopen_workspace)
        self.home.name.installEventFilter(self.chrome)
        self.home.identity.installEventFilter(self.chrome)
        layout.addWidget(self.home,1)
        self.badge = label('准备连接', 'badge')
        self.badge.hide()
        self.accessory_dot=QLabel()
        self.accessory_dot.setFixedSize(8,8)
        self.accessory_dot.setAccessibleName('蓝牙小屏同步状态')
        self.accessory_dot.setToolTip('小屏 · 未连接')
        self.home.sidebar_footer.addWidget(self.accessory_dot)
        self.settings_button=QPushButton('设置')
        self.settings_button.setObjectName('quiet')
        self.settings_button.clicked.connect(self.open_settings)
        self.home.sidebar_footer.addWidget(self.settings_button)
        self.advice=QPushButton()
        self.advice.setObjectName('suggestion')
        self.advice.hide()
        self.advice.clicked.connect(self.follow_suggestion)
        self.home.notices.addWidget(self.advice)
        self.update_banner=QPushButton()
        self.update_banner.setObjectName('suggestion')
        self.update_banner.clicked.connect(self.open_release)
        self.update_banner.hide()
        self.home.notices.addWidget(self.update_banner)
        self.pair_card=QFrame()
        self.pair_card.setObjectName('pairing')
        pairing=QVBoxLayout(self.pair_card)
        pairing.setContentsMargins(17,15,17,15);pairing.setSpacing(10)
        pairing.addWidget(label('连接屏幕','section'))
        device_row=QHBoxLayout()
        self.pair_input=QLineEdit()
        self.pair_input.setObjectName('pairCode')
        self.pair_input.setInputMask('>HHHHHH-999999;·')
        self.pair_input.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pair_input.setAccessibleName('屏幕配对码')
        code_font=self.pair_input.font();code_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,1.5)
        self.pair_input.setFont(code_font)
        self.pair_button=QPushButton('连接')
        self.pair_button.setFixedHeight(44)
        self.pair_button.setEnabled(False)
        device_row.addWidget(self.pair_input,1);device_row.addWidget(self.pair_button)
        pairing.addLayout(device_row)
        pairing.addWidget(label('输入屏幕二维码下方的配对码','muted'))


        self.sync_button = QPushButton('手动同步')
        self.sync_button.setObjectName('primary')
        self.sync_button.setEnabled(False)
        self.sync_button.hide()
        self.status = label('', 'muted')
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status.hide()
        self.home.notices.addWidget(self.status)

        self.preferences=DeskDialog(self,'设置')
        self.preferences.setMinimumWidth(375)
        self.preferences.resize(424,414)
        outer=QVBoxLayout(self.preferences.body);outer.setContentsMargins(0,0,0,0)
        settings = QFrame()
        settings.setObjectName('settings')
        scroll=QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(settings)
        outer.addWidget(scroll)
        controls = QVBoxLayout(settings)
        controls.setContentsMargins(22,20,22,20)
        controls.setSpacing(12)
        controls.addWidget(label('通用','brand'))
        self.startup_check=QCheckBox('登录时启动')
        self.startup_check.setChecked(LOGIN_AGENT.is_file() if sys.platform=='darwin' else self.startup.contains('CodexDesk'))
        controls.addWidget(self.startup_check)
        self.activate_check=QCheckBox('额度重置后发送一条激活消息')
        self.activate_check.setChecked(True)
        controls.addWidget(self.activate_check)
        self.sync_button.setText('刷新当前账号')
        self.sync_button.setObjectName('secondary')
        controls.addWidget(self.sync_button,alignment=Qt.AlignmentFlag.AlignLeft)
        self.sync_button.show()
        accessory=QPushButton('蓝牙小屏  ›')
        accessory.setObjectName('disclosure')
        accessory.setCheckable(True)
        controls.addWidget(accessory)
        attachment=QWidget();attachment.hide()
        controls.addWidget(attachment)
        accessory.toggled.connect(attachment.setVisible)
        accessory.toggled.connect(lambda on:accessory.setText('蓝牙小屏  ⌄' if on else '蓝牙小屏  ›'))
        general=controls
        controls=QVBoxLayout(attachment)
        controls.setContentsMargins(0,0,0,0)
        controls.addWidget(self.pair_card)
        controls.addWidget(self.badge);self.badge.show()
        device=QHBoxLayout()
        self.bound_device=label('','section');device.addWidget(self.bound_device);device.addStretch()
        self.unpair_button=QPushButton('解除配对');self.unpair_button.setObjectName('unpair')
        device.addWidget(self.unpair_button);controls.addLayout(device)
        self.device_address = label('已保存配对' if self.address else '配对码显示在屏幕二维码下方', 'muted')
        controls.addWidget(self.device_address)
        divider = QFrame()
        divider.setObjectName('divider')
        divider.setFixedHeight(1)
        controls.addWidget(divider)
        speed_row = QHBoxLayout()
        speed_row.addWidget(label('画面亮度', 'section'))
        speed_row.addStretch()
        self.brightness_slider = QSlider(Qt.Orientation.Horizontal)
        self.brightness_slider.setRange(5,100)
        self.brightness_slider.setValue(self.brightness)
        self.brightness_slider.setFixedWidth(144)
        self.brightness_slider.setEnabled(False)
        self.brightness_label = label(f'{self.brightness}%', 'muted')
        self.brightness_label.setFixedWidth(36)
        speed_row.addWidget(self.brightness_slider)
        speed_row.addWidget(self.brightness_label)
        controls.addLayout(speed_row)
        preferences_row=QHBoxLayout()
        preferences_row.addStretch()
        self.style_button=QPushButton('屏幕样式')
        self.style_button.setEnabled(False)
        self.style_button.clicked.connect(self.edit_screen_style)
        preferences_row.addWidget(self.style_button)
        controls.addLayout(preferences_row)
        firmware_row=QHBoxLayout()
        firmware_row.addWidget(label('屏幕固件','section'))
        self.firmware_label=label('连接后读取','muted')
        firmware_row.addWidget(self.firmware_label)
        firmware_row.addStretch()
        self.upgrade_button=QPushButton('升级')
        self.upgrade_button.setProperty('hasMenu',True)
        self.upgrade_button.setEnabled(False)
        firmware_menu=QMenu(self)
        self.builtin_upgrade=firmware_menu.addAction('升级到内置版本 v'+FIRMWARE_VERSION,self.upgrade_builtin)
        firmware_menu.addAction('选择固件文件…',self.choose_firmware)
        self.upgrade_button.setMenu(firmware_menu)
        firmware_row.addWidget(self.upgrade_button)
        controls.addLayout(firmware_row)
        controls=general
        divider=QFrame();divider.setObjectName('divider');divider.setFixedHeight(1);controls.addWidget(divider)
        controls.addWidget(label('软件更新','brand'))
        updates_row=QHBoxLayout()
        updates_row.addWidget(label('应用 v'+APP_VERSION,'section'));updates_row.addStretch()
        self.check_button=QPushButton('检查更新');updates_row.addWidget(self.check_button)
        controls.addLayout(updates_row)
        self.update_info=label('启动后自动检查 GitHub 更新','muted')
        self.update_info.setWordWrap(True);controls.addWidget(self.update_info)
        self.release_button=QPushButton('前往 GitHub 下载')
        self.release_button.clicked.connect(self.open_release)
        self.release_button.hide();controls.addWidget(self.release_button)
        controls.addStretch()
        self.refresh_pairing_ui()

    def workspace_updated(self,data):
        self.home.show_state(data)
        if data['active'] and data['active']==data.get('windowAccount') and not self.reopen_workspace.isHidden():
            self.reopen_workspace.hide()
            if self.status.text()=='Codex 窗口尚未确认切换':self.operation_status('')
        self.activate_check.blockSignals(True)
        self.activate_check.setChecked(data.get('autoActivate',True))
        self.activate_check.blockSignals(False)
        self.update_advice()
        self.refresh_tray_accounts()

    def update_advice(self):
        hint=recommendation(self.home.data)
        if hint!=self.suggestion:
            prior=self.suggestion
            self.suggestion=hint
            self.advice.setVisible(bool(hint))
            if hint:
                text=suggestion_text(hint,self.home.data['accounts'])
                self.advice.setText(text+('  ›' if hint[1] or hint[0]=='check' else ''))
                self.advice.setEnabled(bool(hint[1]) or hint[0]=='check')
                if not self.isVisible() and (not prior or prior[:2]!=hint[:2]):
                    self.notice_action=self.show_quick_panel
                    self.tray.showMessage('当前账号额度已尽',text)
        if self.quick.isVisible():self.quick.update_accounts(self.home,hint)

    def follow_suggestion(self):
        if not self.suggestion:return
        kind,key,_=self.suggestion
        if kind in ('switch','login'):
            self.home.switch_to(key)
        elif kind=='check' and not self.home.busy:
            self.bridge.desk_action('verify')
        elif key is not None:
            for index in range(self.home.list.count()):
                item=self.home.list.item(index)
                if item.data(Qt.ItemDataRole.UserRole)==key:
                    self.home.list.setCurrentItem(item)
                    self.home.tab(0)
                    break

    def show_quick_panel(self):
        self.update_advice()
        self.quick.update_accounts(self.home,self.suggestion)
        self.quick.present(self.tray.geometry())

    def quick_switch(self,key):
        self.quick.hide()
        self.tray_switch(key)

    def populate_pools(self):
        self.pool_menu.clear()
        data=self.home.data
        for key,name in data.get('pools',{}).items():
            action=self.pool_menu.addAction(name.replace('&','&&'))
            action.setCheckable(True)
            action.setChecked(key==data.get('activePool','default'))
            action.setEnabled(not action.isChecked() and not self.home.busy and not data.get('pending'))
            action.triggered.connect(lambda checked=False,k=key:self.bridge.desk_action('pool_switch',k))

    def refresh_tray_accounts(self):
        menu=self.tray_menu
        data=self.home.data
        accounts=data['accounts']
        keys=list(accounts) or [None]
        for key in self.tray_accounts.keys()-set(keys):
            old=self.tray_accounts.pop(key)
            menu.removeAction(old)
            old.deleteLater()
        for key in keys:
            action=self.tray_accounts.get(key)
            if action is None:
                action=QAction(menu)
                action.setCheckable(key is not None)
                action.triggered.connect(lambda checked=False,k=key:self.tray_switch(k))
                menu.insertAction(self.account_separator,action)
                self.tray_accounts[key]=action
            if key is None:
                action.setText('暂无记录账号')
                action.setEnabled(False)
                continue
            account=accounts[key]
            current=key==data.get('windowAccount',data['active'])
            identity=account.get('email') or account['name']
            parts=[identity,account.get('space')]
            if data.get('pending')==key:parts.append('继续切换')
            elif self.home.account_badge(key)=='待载入':parts.append('重启并载入')
            elif account.get('signed') is False:parts.append('需要登录')
            action.setText(' · '.join(filter(None,parts)).replace('&','&&'))
            action.setChecked(current)
            action.setEnabled(self.home.can_switch(key))

    def tray_switch(self,key):
        if self.home.can_switch(key) and not self.switch_from_tray:
            self.switch_from_tray=True
            self.home.switch_to(key)

    def operation_busy(self,busy):
        self.home.busy=busy
        self.home.details()
        self.refresh_tray_accounts()
        if self.quick.isVisible():self.quick.update_accounts(self.home,self.suggestion)
        if not busy and self.switch_from_tray:
            self.switch_from_tray=False
            if self.status.text() not in ('账号切换完成','正在确认 Codex 窗口'):
                self.restore()

    def operation_status(self,text):
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def native_request(self,token,method,params):
        result=None
        if method=='item/tool/requestUserInput':
            answers={}
            for q in params['questions']:
                choices=[v['label'] for v in q.get('options') or []]
                if choices:
                    answer,ok=QInputDialog.getItem(self,'接续对话',q['question'],choices,0,True)
                else:
                    answer,ok=QInputDialog.getMultiLineText(self,'接续对话',q['question'])
                if not ok:break
                answers[q['id']]={'answers':[answer]}
            if len(answers)==len(params['questions']):result={'answers':answers}
        elif method in ('item/commandExecution/requestApproval','item/fileChange/requestApproval'):
            text='\n'.join(str(params[k]) for k in ('threadId','cwd','command','grantRoot','reason') if params.get(k))
            consent=QMessageBox.question(self,'批准本次操作',text,QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
            result={'decision':'accept' if consent==QMessageBox.StandardButton.Yes else 'decline'}
        self.bridge.reply(token,{'result':result} if result is not None else
            {'error':{'code':-32601,'message':'未在此客户端处理该请求'}})

    def open_settings(self):
        self.preferences.move(self.geometry().center()-self.preferences.rect().center())
        self.preferences.show()
        self.preferences.raise_()
        self.preferences.activateWindow()

    def refresh_pairing_ui(self):
        self.pair_card.setVisible(not bool(self.address))
        self.bound_device.setText('CodexDesk · '+self.device_id if self.address else '未配对屏幕')
        self.unpair_button.setEnabled(bool(self.address) and not self.upgrading)


    def ready(self):
        self.pair_button.setEnabled(True)
        self.brightness_slider.setEnabled(True)
        self.style_button.setEnabled(True)

    def screen_profile(self):
        image=QImage(168,24,QImage.Format.Format_Mono)
        image.setColor(0,0xff000000);image.setColor(1,0xffffffff);image.fill(0)
        font=QFont(UI_FONT);font.setPixelSize(20)
        font.setStyleStrategy(QFont.StyleStrategy.NoAntialias)
        painter=QPainter(image);painter.setFont(font);painter.setPen(Qt.GlobalColor.white)
        name=QFontMetrics(font).elidedText(self.username,Qt.TextElideMode.ElideRight,168)
        painter.drawText(image.rect(),Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter,name)
        painter.end()
        data=bytes(image.constBits());stride=image.bytesPerLine()
        bitmap=b''.join(data[y*stride:y*stride+21] for y in range(24))
        return self.effective_theme(),self.screen_accent,bitmap,self.screen_layout,self.brightness

    def effective_theme(self):
        if self.screen_theme == 2:
            return int(QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark)
        return self.screen_theme

    def apply_theme(self, *_):
        self.dark=QApplication.styleHints().colorScheme()==Qt.ColorScheme.Dark
        reduced=bool(self.glass and self.glass.opaque)
        if sys.platform=='win32':
            personalization=QSettings(r'HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize',QSettings.Format.NativeFormat)
            reduced=not personalization.value('EnableTransparency',1,type=int)
        self.home.set_material(self.dark,self.glass is not None,reduced)
        if self.glass:self.glass.sync_material()
        style=desktop_style(ASSETS,self.dark,accent_color())
        app=QApplication.instance()
        if app.styleSheet()!=style:app.setStyleSheet(style)
        if sys.platform=='win32':
            from ctypes import byref, c_int, c_void_p, sizeof, windll
            dark=c_int(self.dark)
            windll.dwmapi.DwmSetWindowAttribute(c_void_p(int(self.winId())),20,byref(dark),sizeof(dark))
        self.refresh_state_colors()
        self.update()
        if hasattr(self.bridge,'loop'):
            self.bridge.set_profile(self.screen_profile())

    def edit_screen_style(self):
        dialog=DeskDialog(self.preferences,'屏幕样式')
        dialog.setFixedWidth(360)
        outer=QVBoxLayout(dialog.body);outer.setContentsMargins(0,0,0,0)
        panel=QFrame();panel.setObjectName('settings');outer.addWidget(panel)
        layout=QVBoxLayout(panel);layout.setContentsMargins(22,20,22,20);layout.setSpacing(12)
        layout.addWidget(label('用户名','section'))
        name=QLineEdit(self.username);name.setObjectName('screenUsername');name.setMaxLength(32)
        layout.addWidget(name)
        follow=QCheckBox('跟随 Codex 登录账号');follow.setChecked(self.name_mode==0)
        name.setEnabled(self.name_mode!=0);follow.toggled.connect(lambda checked:name.setEnabled(not checked))
        layout.addWidget(follow)
        for title,items,current,key in [('界面',['基础样式','任务动态'],self.screen_layout,'screenLayout'),
                                         ('主题',['白天','黑夜','跟随系统'],self.screen_theme,'screenTheme'),
                                         ('强调色',['青绿','蓝色','暖橙'],self.screen_accent,'screenAccent')]:
            row=QHBoxLayout();row.addWidget(label(title,'section'));row.addStretch()
            combo=QComboBox();combo.setObjectName(key);combo.addItems(items);combo.setCurrentIndex(current)
            combo.setMinimumWidth(180);row.addWidget(combo);layout.addLayout(row)
        apply=QPushButton('应用到屏幕');apply.setObjectName('primary');apply.clicked.connect(dialog.accept)
        layout.addSpacing(4);layout.addWidget(apply)
        if dialog.exec()==QDialog.DialogCode.Accepted:
            self.name_mode=0 if follow.isChecked() else 1
            self.username=(self.current_account or {}).get('name','Codex') if self.name_mode==0 else name.text()
            self.screen_theme=dialog.findChild(QComboBox,'screenTheme').currentIndex()
            self.screen_accent=dialog.findChild(QComboBox,'screenAccent').currentIndex()
            self.screen_layout=dialog.findChild(QComboBox,'screenLayout').currentIndex()
            for key,value in [('username',self.username),('name_mode',self.name_mode),('theme',self.screen_theme),('accent',self.screen_accent),('layout',self.screen_layout)]:
                self.settings.setValue('screen/'+key,value)
            self.apply_theme()

    def connection_changed(self, state, address):
        self.badge.setText(state)
        self.accessory_dot.setToolTip('小屏 · '+state)
        self.device_address.setText(('已连接 · '+self.device_id) if state=='已连接' and self.device_id else state if address else '配对码显示在屏幕二维码下方')
        self.pair_button.setEnabled(state!='配对中' and not self.upgrading)
        self.pair_input.setEnabled(state!='配对中' and not self.upgrading)
        self.unpair_button.setEnabled(bool(self.address) and not self.upgrading)
        self.sync_button.setEnabled(bool(self.current_account) and not self.upgrading)
        self.upgrade_button.setEnabled(state in ('已连接','请升级固件') and not self.upgrading)
        if state=='已连接':
            self.last_contact=time.time()
        self.refresh_state_colors()

    def update_tasks(self, data):
        self.home.tasks=data['tasks']
        if self.home.page==0 and self.home.selected==self.home.data['active']:self.home.details()
        self.task_counts={key:data[key] for key in ('running','waiting','unread')}
        self.refresh_state_colors()

    def refresh_state_colors(self):
        colors = {'success':'#81d6ae','waiting':'#ffc278','unread':'#91bdff','error':'#ff969e','muted':'#9aaa9f'} if self.dark else {
            'success':'#27815c','waiting':'#b4730b','unread':'#3475c6','error':'#c04450','muted':'#71827b'}
        state={'已连接':'success','正在连接':'unread','配对中':'unread','请升级固件':'waiting','升级中':'waiting'}.get(self.badge.text(),'muted')
        color=colors[state]
        self.accessory_dot.setStyleSheet('background:'+color+';border-radius:4px;')
        self.badge.setStyleSheet(f'color:{color};background:rgba({QColor(color).red()},{QColor(color).green()},{QColor(color).blue()},24);')
        self.status.setStyleSheet(f'color:{colors[self.status_kind]};')

    def set_status(self, text, kind='muted'):
        self.device_address.setText(text)
        self.accessory_dot.setToolTip('小屏 · '+text)
        self.refresh_state_colors()

    def account_changed(self, account):
        previous=self.current_account
        self.current_account=account
        if previous!=account:
            self.reset_at=0
            self.home.tasks=[]
        if self.name_mode==0:
            self.username=account['name'] if account else '未登录'
            self.bridge.set_profile(self.screen_profile())
        self.sync_button.setEnabled(bool(account) and not self.upgrading)

    def manual_sync(self):
        if self.sync_button.isEnabled():
            self.set_busy(True)
            self.bridge.refresh()

    def pair_clicked(self):
        code=re.sub(r'[\s-]','',self.pair_input.text()).upper()
        if not re.fullmatch(r'[0-9A-F]{6}[0-9]{6}',code):
            self.set_status('请输入完整的屏幕配对码','waiting')
            return
        self.pair_button.setEnabled(False)
        self.pair_input.setEnabled(False)
        self.bridge.connect_code(code)

    def forget_device(self):
        self.unpair_button.setEnabled(False)
        self.bridge.forget()

    def paired(self,address,identifier):
        if self.address!=address:
            self.device_version=None
            if self.release:self.show_available_updates()
        self.address=address;self.device_id=identifier
        self.settings.setValue('device/address',address);self.settings.setValue('device/id',identifier)
        self.pair_input.clear()
        self.pair_button.setEnabled(True)
        self.pair_input.setEnabled(True)
        self.refresh_pairing_ui()
        if not address:
            self.preferences.accept()
            self.pair_input.setFocus()
        self.set_status('配对已保存' if address else '已解除配对','success')

    def set_busy(self, busy):
        self.sync_button.setEnabled(not busy and not self.upgrading and bool(self.current_account))
        self.sync_button.setText('正在刷新…' if busy else '刷新当前账号')

    def update_quota(self, data):
        self.last_success = True
        self.reset_at=data['reset']
        reset=datetime.fromtimestamp(self.reset_at)
        self.tray.setToolTip(f"Codex Desk · 剩余 {data['remaining']}%\n{reset:%m月%d日 %H:%M} 重置")
        self.tick()

    def schedule(self, when):
        self.next_sync = when
        self.tick()

    def tick(self):
        if self.badge.text()=='已连接' and self.last_contact and time.time()-self.last_contact>=180:
            self.connection_changed('离线',self.address)
    def upgrade_builtin(self):
        root=Path(sys._MEIPASS) if getattr(sys,'frozen',False) else Path(__file__).resolve().parent
        self.start_upgrade(root/'build'/'codex_status.img')

    def firmware_changed(self,version):
        self.device_version=version
        self.firmware_label.setText('v'+version)
        newer=version_tuple(FIRMWARE_VERSION)>version_tuple(version)
        self.builtin_upgrade.setEnabled(newer)
        self.builtin_upgrade.setText('升级到内置版本 v'+FIRMWARE_VERSION if newer else '内置固件 v'+FIRMWARE_VERSION)
        if self.release:
            self.show_available_updates()

    def checking_updates(self):
        self.check_button.setEnabled(False)
        self.update_info.setText('正在检查 GitHub…')
        self.update_info.setToolTip('')

    def updates_found(self, release):
        self.release=release
        self.check_button.setEnabled(True)
        self.show_available_updates()

    def show_available_updates(self):
        latest=self.release
        app_new=version_tuple(latest['app']['version'])>version_tuple(APP_VERSION)
        firmware_new=bool(self.device_version and version_tuple(latest['firmware']['version'])>version_tuple(self.device_version))
        lines=['APP v'+(latest['app']['version'] if app_new else APP_VERSION)+(' 可用' if app_new else ' · 已是最新')]
        lines.append('固件 v'+(latest['firmware']['version'] if firmware_new or not self.device_version else self.device_version)+(' 可用' if firmware_new else ' · 已是最新' if self.device_version else ' · 连接后比较'))
        self.update_info.setText('\n'.join(lines))
        available=app_new or firmware_new
        versions=[]
        if app_new:versions.append('Codex Desk v'+latest['app']['version'])
        if firmware_new:versions.append('小屏固件 v'+latest['firmware']['version'])
        if available:self.update_banner.setText('、'.join(versions)+' 可用　查看更新 ›')
        self.update_banner.setVisible(available)
        self.release_button.setVisible(available)
        self.release_action.setEnabled(available)
        self.settings_button.setToolTip('设置 · 有可用更新' if available else '设置')
        notice='|'.join([latest['tag'],str(app_new),str(firmware_new)])
        if available and self.settings.value('updates/notified','')!=notice:
            self.notice_action=self.open_release
            self.tray.showMessage('Codex Desk 有可用更新','\n'.join(lines)+'\n点击查看下载，安装由你手动进行。')
            self.settings.setValue('updates/notified',notice)

    def update_check_failed(self, detail):
        self.check_button.setEnabled(True)
        self.update_info.setText('暂时无法检查更新，点击重试')
        self.update_info.setToolTip(detail)

    def open_release(self):
        QDesktopServices.openUrl(QUrl(self.release['url']))

    def choose_firmware(self):
        path,_=QFileDialog.getOpenFileName(self,'选择屏幕固件','','屏幕固件 (*.img)')
        if path:
            self.start_upgrade(Path(path))

    def start_upgrade(self,path):
        self.upgrading=True
        self.next_sync=0
        for control in (self.pair_input,self.pair_button,self.unpair_button,self.brightness_slider,self.upgrade_button,self.sync_button,self.style_button):
            control.setEnabled(False)
        self.preferences.accept()
        self.set_status('准备升级屏幕…','waiting')
        self.bridge.upgrade(path)

    def upgrade_progress(self,percent,stage):
        self.badge.setText('升级中')
        self.sync_button.setText(f'{stage} · {percent}%')
        self.set_status('升级后自动恢复额度同步','waiting')

    def upgrade_done(self,success,detail):
        self.upgrading=False
        for control in (self.pair_input,self.pair_button,self.brightness_slider,self.upgrade_button,self.sync_button,self.style_button):
            control.setEnabled(True)
        self.sync_button.setText('手动同步')
        self.unpair_button.setEnabled(bool(self.address))
        self.set_status('升级完成 · v'+detail if success else '升级未完成','success' if success else 'error')
        self.device_address.setToolTip('' if success else detail)

    def contacted(self, when):
        self.last_contact=when
        if self.badge.text()=='离线':
            self.connection_changed('已连接',self.address)
        self.accessory_dot.setToolTip('小屏 · 最近同步 '+datetime.fromtimestamp(when).strftime('%H:%M:%S'))

    def change_brightness(self, value):
        self.brightness=value
        self.brightness_label.setText(f'{value}%')
        self.settings.setValue('screen/brightness',value)
        self.bridge.set_profile(self.screen_profile())

    def change_startup(self, enabled):
        if sys.platform=='darwin':
            if enabled:
                command=[sys.executable]
                if not getattr(sys,'frozen',False):command.append(str(Path(__file__).resolve()))
                LOGIN_AGENT.parent.mkdir(parents=True,exist_ok=True)
                LOGIN_AGENT.write_bytes(plistlib.dumps({'Label':'io.github.antonvanke.codexdesk',
                    'ProgramArguments':command+['--background'],'RunAtLoad':True}))
            else:
                LOGIN_AGENT.unlink(missing_ok=True)
            return
        if enabled:
            command = [os.environ.get('CODEXDESK_LAUNCHER',sys.executable), '--background'] if getattr(sys, 'frozen', False) else [
                str(Path(sys.executable).with_name('pythonw.exe')), str(Path(__file__).resolve()), '--background']
            self.startup.setValue('CodexDesk', subprocess.list2cmdline(command))
        else:
            self.startup.remove('CodexDesk')
        self.startup.sync()

    def show_error(self, message, detail):
        self.last_success = False
        self.pair_button.setEnabled(True)
        self.unpair_button.setEnabled(bool(self.address) and not self.upgrading)
        self.set_status(message,'error')
        self.device_address.setToolTip(detail)
        self.accessory_dot.setToolTip('小屏 · '+message+'\n'+detail)

    def tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            if self.quick.isVisible():self.quick.hide()
            else:self.show_quick_panel()
        elif reason==QSystemTrayIcon.ActivationReason.Context:
            self.quick.hide()
            self.tray_menu.popup(QCursor.pos())
        elif reason==QSystemTrayIcon.ActivationReason.DoubleClick:
            self.restore()

    def restore(self):
        self.quick.hide()
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        if self.quitting:
            event.accept()
        else:
            event.ignore()
            self.hide()

    def quit(self):
        if self.quitting:
            return
        self.quitting = True
        self.quit_action.setEnabled(False)
        self.timer.stop()
        self.update_check.stop()
        self.preferences.reject()
        self.hide()
        self.bridge.stop()

    def finish_quit(self):
        self.tray.hide()
        QApplication.instance().quit()


def instance_server_name():
    if sys.platform=='win32':
        import ctypes
        name=ctypes.create_unicode_buffer(257)
        size=ctypes.c_ulong(len(name))
        if not ctypes.windll.advapi32.GetUserNameW(name,ctypes.byref(size)):raise ctypes.WinError()
        username=name.value
    else:
        import pwd
        username=pwd.getpwuid(os.getuid()).pw_name
    return 'CodexDesk-2-'+username


def forward_launch(server_name,background):
    existing = QLocalSocket()
    existing.connectToServer(server_name)
    if not existing.waitForConnected(100):return False
    existing.write(b'background' if background else b'show')
    if existing.bytesToWrite():
        existing.waitForBytesWritten(200)
    existing.disconnectFromServer()
    return True


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    background='--background' in sys.argv
    server_name=instance_server_name()
    directory=Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation))/'CodexDesk'
    directory.mkdir(parents=True,exist_ok=True)
    lock=QLockFile(str(directory/'desktop.lock'))
    lock.setStaleLockTime(0)
    for _ in range(40):
        if lock.tryLock(0):break
        if forward_launch(server_name,background):return
        time.sleep(.05)
    else:return
    if forward_launch(server_name,background):return
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if not server.listen(server_name):
        if sys.platform=='win32' or not QLocalServer.removeServer(server_name) or not server.listen(server_name):return
    icon = app_icon()
    app.setWindowIcon(icon)
    window = Window(icon)
    def receive(connection):
        request=bytearray()
        def read():
            request.extend(bytes(connection.readAll()))
        def disconnected():
            read()
            if request!=b'background' and not window.quitting:window.restore()
            connection.deleteLater()
        connection.readyRead.connect(read)
        connection.disconnected.connect(disconnected)
        if connection.state()==QLocalSocket.LocalSocketState.UnconnectedState:disconnected()
        else:read()
    def activate():
        while server.hasPendingConnections():receive(server.nextPendingConnection())
    server.newConnection.connect(activate)
    if not background:window.show()
    try:
        app.exec()
    finally:
        server.close()
        lock.unlock()


if __name__ == '__main__':
    main()

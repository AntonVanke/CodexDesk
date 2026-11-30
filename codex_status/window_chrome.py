import sys

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget


class WindowChrome(QObject):
    def __init__(self,window):
        super().__init__(window)
        self.window=window
        flags=window.windowFlags()
        if sys.platform=='win32':
            flags|=Qt.WindowType.FramelessWindowHint
        else:
            flags|=Qt.WindowType.ExpandedClientAreaHint|Qt.WindowType.NoTitleBarBackgroundHint
        window.setWindowFlags(flags)
        window.setAttribute(Qt.WidgetAttribute.WA_ContentsMarginsRespectsSafeArea,False)
        window.installEventFilter(self)

    def eventFilter(self,widget,event):
        if widget is self.window:
            if sys.platform=='darwin' and event.type()==QEvent.Type.Show:
                QTimer.singleShot(0,self,self.hide_caption)
        elif event.type()==QEvent.Type.MouseButtonDblClick and event.button()==Qt.MouseButton.LeftButton:
            if self.window.windowFlags() & Qt.WindowType.WindowMaximizeButtonHint:
                if self.window.isMaximized():self.window.showNormal()
                else:self.window.showMaximized()
                return True
        elif event.type()==QEvent.Type.MouseButtonPress and event.button()==Qt.MouseButton.LeftButton:
            return self.window.windowHandle().startSystemMove()
        return False

    def add_buttons(self,layout,dialog=False):
        if sys.platform!='win32':return
        actions=[('关闭','×',self.window.close)]
        if not dialog:
            def maximize():
                if self.window.isMaximized():self.window.showNormal()
                else:self.window.showMaximized()
            actions[:0]=[('最小化','−',self.window.showMinimized),('最大化或还原','□',maximize)]
        for name,glyph,action in actions:
            button=QToolButton()
            button.setObjectName('captionClose' if name=='关闭' else 'captionButton')
            button.setAccessibleName(name)
            button.setToolTip(name)
            button.setText(glyph)
            button.setFixedSize(36,26)
            button.clicked.connect(action)
            layout.addWidget(button)

    def hide_caption(self):
        if sys.platform=='darwin':
            import objc
            from ctypes import c_void_p
            from AppKit import NSWindowTitleHidden
            view=objc.objc_object(c_void_p=c_void_p(int(self.window.winId())))
            view.window().setTitleVisibility_(NSWindowTitleHidden)
            view.window().setTitlebarAppearsTransparent_(True)


class DeskDialog(QDialog):
    def __init__(self,parent,title):
        flags=Qt.WindowType.Dialog|Qt.WindowType.CustomizeWindowHint|Qt.WindowType.WindowCloseButtonHint
        super().__init__(parent,flags)
        self.setWindowTitle(title)
        self.chrome=WindowChrome(self)
        layout=QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(0)
        heading=QLabel(title)
        heading.setObjectName('brand')
        heading.setContentsMargins(80 if sys.platform=='darwin' else 22,10,54,3)
        heading.installEventFilter(self.chrome)
        bar=QHBoxLayout()
        bar.addWidget(heading,1)
        self.chrome.add_buttons(bar,dialog=True)
        layout.addLayout(bar)
        self.body=QWidget()
        layout.addWidget(self.body,1)

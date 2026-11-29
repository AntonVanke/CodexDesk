from ctypes import c_void_p
import objc
from AppKit import (
    NSColor, NSViewHeightSizable, NSViewWidthSizable, NSVisualEffectBlendingModeBehindWindow,
    NSVisualEffectMaterialSidebar, NSVisualEffectStateActive, NSVisualEffectView,
    NSWindowBelow, NSWorkspace, NSView, NSImage, NSImageView, NSImageScaleAxesIndependently,
)
from Foundation import NSData
from PySide6.QtCore import QBuffer, QEvent, QIODevice, QObject, QPoint, QTimer


class GlassWindow(QObject):
    def __init__(self,window):
        super().__init__(window)
        self.window=window
        self.system=NSWorkspace.sharedWorkspace()
        view=objc.objc_object(c_void_p=c_void_p(int(window.winId())))
        native=view.window()
        native.setOpaque_(False)
        native.setBackgroundColor_(NSColor.clearColor())
        content=native.contentView()
        self.container=NSView.alloc().initWithFrame_(content.frame())
        self.container.setAutoresizingMask_(NSViewWidthSizable|NSViewHeightSizable)
        content.superview().addSubview_positioned_relativeTo_(self.container,NSWindowBelow,content)
        self.background=NSImageView.alloc().initWithFrame_(self.container.bounds())
        self.background.setImageScaling_(NSImageScaleAxesIndependently)
        self.background.setAutoresizingMask_(NSViewWidthSizable|NSViewHeightSizable)
        self.background.setAlphaValue_(.93)
        self.container.addSubview_(self.background)
        self.texture_key=None
        try:
            glass=objc.lookUpClass('NSGlassEffectView')
        except objc.nosuchclass_error:
            glass=None
        self.layers=[]
        self.layout_timer=QTimer(self)
        self.layout_timer.setSingleShot(True)
        self.layout_timer.timeout.connect(self.sync_frames)
        self.window.installEventFilter(self)
        for surface in window.home.surfaces:
            if glass:
                layer=glass.alloc().initWithFrame_(self.container.bounds())
                layer.setCornerRadius_(surface.radius)
            else:
                layer=NSVisualEffectView.alloc().initWithFrame_(self.container.bounds())
                layer.setBlendingMode_(NSVisualEffectBlendingModeBehindWindow)
                layer.setMaterial_(NSVisualEffectMaterialSidebar)
                layer.setState_(NSVisualEffectStateActive)
                layer.setWantsLayer_(True)
                layer.layer().setCornerRadius_(surface.radius)
                layer.layer().setMasksToBounds_(True)
            self.container.addSubview_(layer)
            self.layers.append((surface,layer))
            surface.installEventFilter(self)
        self.opaque=bool(self.system.accessibilityDisplayShouldReduceTransparency())
        self.observer=self.system.notificationCenter().addObserverForName_object_queue_usingBlock_(
            'NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification',None,None,lambda _:self.settings_changed())

    def sync_material(self):
        self.container.setHidden_(self.opaque)
        image=self.window.home.texture
        if not self.opaque and self.texture_key!=image.cacheKey():
            buffer=QBuffer()
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            image.save(buffer,'PNG')
            data=buffer.data().data()
            native_image=NSImage.alloc().initWithData_(NSData.dataWithBytes_length_(data,len(data)))
            self.background.setImage_(native_image)
            self.texture_key=image.cacheKey()
        self.layout_timer.start(0)

    def eventFilter(self,watched,event):
        if event.type() in (QEvent.Type.Show,QEvent.Type.Move,QEvent.Type.Resize):
            self.layout_timer.start(0)
        return False

    def sync_frames(self):
        height=self.container.bounds().size.height
        for surface,layer in self.layers:
            pos=surface.mapTo(self.window,QPoint())
            layer.setFrame_(((pos.x(),height-pos.y()-surface.height()),(surface.width(),surface.height())))

    def settings_changed(self):
        self.opaque=bool(self.system.accessibilityDisplayShouldReduceTransparency())
        self.window.apply_theme()

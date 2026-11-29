from ctypes import c_void_p

import objc
from AppKit import (
    NSColor, NSViewHeightSizable, NSViewWidthSizable, NSVisualEffectBlendingModeBehindWindow,
    NSVisualEffectMaterialSidebar, NSVisualEffectStateActive, NSVisualEffectView,
    NSWindowBelow, NSWorkspace,
)
from PySide6.QtCore import QObject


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
        try:
            glass=objc.lookUpClass('NSGlassEffectView')
        except objc.nosuchclass_error:
            glass=None
        if glass:
            layer=glass.alloc().initWithFrame_(content.frame())
            layer.setCornerRadius_(0)
        else:
            layer=NSVisualEffectView.alloc().initWithFrame_(content.frame())
            layer.setBlendingMode_(NSVisualEffectBlendingModeBehindWindow)
            layer.setMaterial_(NSVisualEffectMaterialSidebar)
            layer.setState_(NSVisualEffectStateActive)
        layer.setAutoresizingMask_(NSViewWidthSizable|NSViewHeightSizable)
        content.superview().addSubview_positioned_relativeTo_(layer,NSWindowBelow,content)
        self.layer=layer
        self.opaque=bool(self.system.accessibilityDisplayShouldReduceTransparency())
        self.layer.setHidden_(self.opaque)
        self.observer=self.system.notificationCenter().addObserverForName_object_queue_usingBlock_(
            'NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification',None,None,lambda _:self.settings_changed())

    def settings_changed(self):
        self.opaque=bool(self.system.accessibilityDisplayShouldReduceTransparency())
        self.layer.setHidden_(self.opaque)
        self.window.apply_theme()

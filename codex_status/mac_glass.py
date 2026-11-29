from ctypes import c_void_p

import objc
from AppKit import (
    NSColor, NSViewHeightSizable, NSViewWidthSizable, NSVisualEffectBlendingModeBehindWindow,
    NSVisualEffectMaterialSidebar, NSVisualEffectStateActive, NSVisualEffectView,
    NSWindowBelow, NSWorkspace, NSWindowTitleHidden, NSAppearance, NSAppearanceNameDarkAqua,
)
from PySide6.QtCore import QObject, QEvent, QVariantAnimation, QEasingCurve


class GlassWindow(QObject):
    def __init__(self,window):
        super().__init__(window)
        self.window=window
        self.system=NSWorkspace.sharedWorkspace()
        view=objc.objc_object(c_void_p=c_void_p(int(window.winId())))
        native=view.window()
        native.setTitleVisibility_(NSWindowTitleHidden)
        native.setTitlebarAppearsTransparent_(True)
        native.setAppearance_(NSAppearance.appearanceNamed_(NSAppearanceNameDarkAqua))
        native.setOpaque_(False)
        native.setBackgroundColor_(NSColor.clearColor())
        content=native.contentView()
        try:
            glass=objc.lookUpClass('NSGlassEffectView')
        except objc.nosuchclass_error:
            glass=None
        if glass:
            layer=glass.alloc().initWithFrame_(content.frame())
            layer.setCornerRadius_(20)
        else:
            layer=NSVisualEffectView.alloc().initWithFrame_(content.frame())
            layer.setBlendingMode_(NSVisualEffectBlendingModeBehindWindow)
            layer.setMaterial_(NSVisualEffectMaterialSidebar)
            layer.setState_(NSVisualEffectStateActive)
        layer.setWantsLayer_(True)
        layer.layer().setCornerRadius_(20)
        layer.layer().setMasksToBounds_(True)
        layer.setAutoresizingMask_(NSViewWidthSizable|NSViewHeightSizable)
        content.superview().addSubview_positioned_relativeTo_(layer,NSWindowBelow,content)
        self.layer=layer
        self.glint=0.0
        self.animation=QVariantAnimation(self)
        self.animation.setDuration(190)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.valueChanged.connect(self.animate)
        self.settings_changed()
        self.observer=self.system.notificationCenter().addObserverForName_object_queue_usingBlock_(
            'NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification',None,None,lambda _:self.settings_changed())
        self.window.installEventFilter(self)

    def settings_changed(self):
        self.opaque=bool(self.system.accessibilityDisplayShouldReduceTransparency())
        self.reduced_motion=bool(self.system.accessibilityDisplayShouldReduceMotion())
        self.layer.setHidden_(self.opaque)
        if self.reduced_motion:
            self.animation.stop()
            self.glint=0.0
        self.window.apply_theme()

    def eventFilter(self,obj,event):
        if event.type() in (QEvent.Type.Enter,QEvent.Type.Leave) and not self.reduced_motion and not self.opaque:
            self.animation.stop()
            self.animation.setStartValue(self.glint)
            self.animation.setEndValue(1.0 if event.type()==QEvent.Type.Enter else 0.0)
            self.animation.start()
        return False

    def animate(self,value):
        self.glint=float(value)
        self.window.update()

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication


def accent_color():
    hints=QApplication.styleHints()
    if hasattr(hints,'accentColor') and hints.accentColor().isValid():
        return hints.accentColor()
    return QApplication.palette().color(QPalette.ColorRole.Accent)


def desktop_style(assets,dark,accent,glass):
    # Keep the reading surface solid. Only the Mac sidebar reveals the native material.
    tones={
        'canvas':('#ffffff','#1c1c1e'), 'sidebar':('#f2f4f7','#26272a'),
        'group':('#f5f6f8','#27282b'), 'control':('#eceef1','#393a3e'),
        'hover':('#e2e5e9','#444549'), 'field':('#ffffff','#232427'),
        'text':('#1d1d1f','#f4f4f6'), 'muted':('#585e67','#b5b7bf'),
        'disabled':('#696e77','#a6a8ae'), 'line':('#d9dce1','#424348'),
        'thumb':('#a5a9b0','#676a72'), 'selected':('#ffffff','#55565b'),
        'green':('#166444','#a0e8bd'), 'greenBg':('#d8efe2','#244536'),
        'blue':('#174d86','#a9d5ff'), 'blueBg':('#daeafb','#263f5c'),
        'amber':('#795117','#f2d199'), 'amberBg':('#f7eacb','#50412d'),
        'danger':('#a82b34','#ffa3a8')
    }
    colors={key:pair[int(dark)] for key,pair in tones.items()}
    rgb=accent.toRgb()
    colors['accent']=rgb.name()
    channels=[c/12.92 if c<=.04045 else ((c+.055)/1.055)**2.4 for c in rgb.getRgbF()[:3]]
    luminance=sum(c*w for c,w in zip(channels,(.2126,.7152,.0722)))
    colors['ink']='#101114' if luminance>.20 else '#ffffff'
    colors['checkFill']=rgb.darker(150).name() if luminance>.20 else rgb.name()
    base=QColor(colors['sidebar'])
    mix=.28 if dark else .17
    selected=QColor(*(round(a*mix+b*(1-mix)) for a,b in zip(rgb.getRgb()[:3],base.getRgb()[:3])))
    colors['tint']=selected.name()
    if glass:
        colors['sidebar']='rgba(37,38,40,175)' if dark else 'rgba(245,247,249,170)'
    colors['check']=(assets/'check.svg').as_posix()
    style=(assets/'desktop.qss').read_text(encoding='utf8')
    for name,value in colors.items():style=style.replace('@'+name+'@',value)
    return style

from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import QFrame, QWidget


def rounded(rect,radius):
    path=QPainterPath()
    path.addRoundedRect(rect,radius,radius)
    return path


def gradient(x1,y1,x2,y2,stops):
    brush=QLinearGradient(x1,y1,x2,y2)
    for pos,color in stops:brush.setColorAt(pos,QColor(color))
    return brush


def backdrop_image(dark):
    image=QImage(1000,700,QImage.Format.Format_RGB32)
    painter=QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    base=('#202b42','#485370','#283e51') if dark else ('#a3badc','#ede1d8','#acc5d1')
    painter.fillRect(image.rect(),gradient(0,0,1000,455,[(0,base[0]),(.58,base[1]),(1,base[2])]))
    # Two broad folds cross the navigation surfaces, so their displacement is visible at the glass rim.
    upper=QPainterPath()
    upper.moveTo(-35,330)
    upper.cubicTo(115,320,202,171,354,136)
    upper.cubicTo(540,87,710,130,1090,-54)
    upper.lineTo(1090,780)
    upper.lineTo(-70,780)
    upper.closeSubpath()
    fold=('#45546e','#34344f','#183148') if dark else ('#899fc0','#b2adc9','#a7c4cc')
    painter.fillPath(upper,gradient(60,310,505,70,[(0,fold[0]),(.62,fold[1]),(1,fold[2])]))
    painter.setClipPath(upper)
    for width in range(64,0,-4):
        painter.setPen(QPen(QColor(35,46,77,2),width))
        painter.drawPath(upper)
    painter.setClipping(False)
    painter.setPen(QPen(QColor(235,246,255,150 if dark else 220),2))
    painter.drawPath(upper)
    lower=QPainterPath()
    lower.moveTo(-30,615)
    lower.cubicTo(98,527,176,584,285,439)
    lower.cubicTo(407,272,686,344,1030,116)
    lower.lineTo(1030,730)
    lower.lineTo(-30,730)
    lower.closeSubpath()
    fold=('#314a51','#403b51','#293647') if dark else ('#a8c7c4','#c8bad1','#b7c1dc')
    painter.fillPath(lower,gradient(10,615,625,235,[(0,fold[0]),(.55,fold[1]),(1,fold[2])]))
    painter.setPen(QPen(QColor(245,247,255,95 if dark else 174),1.6))
    painter.drawPath(lower)
    glow=QRadialGradient(615,0,520)
    glow.setColorAt(0,QColor(198,157,118,52) if dark else QColor(255,233,202,110))
    glow.setColorAt(1,Qt.GlobalColor.transparent)
    painter.fillRect(image.rect(),glow)
    painter.end()
    return image


class GlassBackdrop(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.dark=False
        self.native=False
        self.reduced=False
        self.texture=backdrop_image(False)
        self.soft=self.texture.scaled(100,70,Qt.AspectRatioMode.IgnoreAspectRatio,Qt.TransformationMode.SmoothTransformation)
        self.surfaces=[]

    def set_material(self,dark,native,reduced):
        if self.dark!=dark:
            self.texture=backdrop_image(dark)
            self.soft=self.texture.scaled(100,70,Qt.AspectRatioMode.IgnoreAspectRatio,Qt.TransformationMode.SmoothTransformation)
        self.dark,self.native,self.reduced=dark,native,reduced
        self.update()
        for surface in self.surfaces:surface.update()

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
        if self.reduced:
            p.fillRect(self.rect(),QColor('#292b30' if self.dark else '#e5e8ed'))
        else:
            if self.native:
                # The transparent cutouts expose the two AppKit views beneath the Qt backing store.
                field=QPainterPath()
                field.addRect(QRectF(self.rect()))
                for surface in self.surfaces:
                    if surface.isVisibleTo(self):
                        rect=QRectF(surface.rect()).translated(surface.mapTo(self,QPoint()))
                        field=field.subtracted(rounded(rect,surface.radius))
                p.setClipPath(field)
            p.drawImage(self.rect(),self.texture)
            p.setClipping(False)
        for surface in self.surfaces:
            if not surface.isVisibleTo(self):continue
            rect=QRectF(surface.rect()).translated(surface.mapTo(self,QPoint()))
            outside=rounded(rect,surface.radius)
            for spread,alpha in ((8,3),(6,5),(4,9),(2,14),(1,18)):
                shadow=rounded(rect.adjusted(-spread,-spread,spread,spread).translated(0,2),surface.radius+spread)
                p.fillPath(shadow.subtracted(outside),QColor(17,28,51,alpha))


class GlassSurface(QFrame):
    def __init__(self,scene,radius):
        super().__init__()
        self.scene=scene
        self.radius=radius
        scene.surfaces.append(self)

    def paintEvent(self,event):
        scene=self.scene
        p=QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
        rect=QRectF(self.rect()).adjusted(.6,.6,-.6,-.6)
        outline=rounded(rect,self.radius)
        if scene.reduced:
            p.fillPath(outline,QColor('#303238' if scene.dark else '#f0f2f5'))
        else:
            point=self.mapTo(scene,QPoint())
            crop=QRectF(point.x(),point.y(),self.width(),self.height())
            crop.translate(crop.width()*.022,crop.height()*.015)
            crop.setSize(crop.size()*.95)
            p.setClipPath(outline)
            if scene.native:p.setOpacity(.52)
            sx=scene.soft.width()/scene.width()
            sy=scene.soft.height()/scene.height()
            p.drawImage(rect,scene.soft,QRectF(crop.x()*sx,crop.y()*sy,crop.width()*sx,crop.height()*sy))
            # The curved edge samples farther from the centre than the frosted face.
            if scene.native:p.setOpacity(.74)
            for width,shift in ((5,5),(2,11)):
                inner=rounded(rect.adjusted(width,width,-width,-width),self.radius-width)
                p.setClipPath(outline.subtracted(inner))
                source=crop.adjusted(-shift,-shift,shift,shift)
                sx=scene.texture.width()/scene.width()
                sy=scene.texture.height()/scene.height()
                p.drawImage(rect,scene.texture,QRectF(source.x()*sx,source.y()*sy,source.width()*sx,source.height()*sy))
            p.setClipping(False)
            p.setOpacity(1)
            if scene.dark:film=['#582b3447','#38262b38','#62212a38']
            elif scene.native:film=['#54ffffff','#20fcfdff','#38f1f7ff']
            else:film=['#94ffffff','#4ffcfdff','#68f1f7ff']
            p.fillPath(outline,gradient(0,0,rect.width(),rect.height(),[(0,film[0]),(.52,film[1]),(1,film[2])]))
        edge=gradient(0,0,rect.width(),rect.height(),[(0,'#f8ffffff'),(.38,'#94ffffff'),(.66,'#63748398'),(1,'#d1ffffff')])
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(edge,1.35))
        p.drawPath(outline)
        if not scene.reduced:
            lip=gradient(0,0,0,rect.height(),[(0,'#aaffffff'),(.14,'#20ffffff'),(.83,'#14ffffff'),(1,'#65657791')])
            p.setPen(QPen(lip,1.25))
            p.drawPath(rounded(rect.adjusted(1.5,1.5,-1.5,-1.5),self.radius-1.5))

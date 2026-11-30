from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QHeaderView, QLabel, QPushButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QAbstractItemView, QWidget, QProgressBar)
from quota_policy import codex_windows, limits
from workbench_ui import remaining_color, stamp


def suggestion_text(suggestion,accounts):
    if not suggestion:return ''
    kind,key,reason=suggestion
    if key is None:return '当前额度已尽 · '+reason
    action={'switch':'推荐切换','login':'登录后使用','reset':'推荐重置','wait':'最早恢复'}[kind]
    return f"{action} · {accounts[key]['name']}   {reason}"


class QuickPanel(QFrame):
    switch=Signal(str)
    open_desk=Signal()
    refresh=Signal()
    record=Signal()

    def __init__(self,parent):
        super().__init__(parent,Qt.WindowType.Popup|Qt.WindowType.FramelessWindowHint)
        self.setObjectName('quickPanel')
        body=QVBoxLayout(self)
        body.setContentsMargins(16,14,16,12)
        body.setSpacing(10)
        head=QHBoxLayout()
        self.title=QLabel('账号面板')
        self.title.setObjectName('brand')
        head.addWidget(self.title,1)
        self.add=QPushButton('记录当前')
        self.add.clicked.connect(self.record)
        self.reload=QPushButton('刷新当前')
        self.reload.clicked.connect(self.refresh)
        head.addWidget(self.add)
        head.addWidget(self.reload)
        body.addLayout(head)
        self.hint=QLabel()
        self.hint.setObjectName('suggestion')
        self.hint.setWordWrap(True)
        body.addWidget(self.hint)
        self.table=QTableWidget(0,5)
        self.table.setHorizontalHeaderLabels(['账号 / 工作区','剩余额度','重置时间','重置卡',''])
        self.table.verticalHeader().hide()
        self.table.setFrameShape(QFrame.Shape.NoFrame)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        header=self.table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)
        header.setHighlightSections(False)
        header.setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        for i,width in enumerate((85,105,70,88),1):self.table.setColumnWidth(i,width)
        self.table.verticalHeader().setDefaultSectionSize(50)
        body.addWidget(self.table,1)
        foot=QHBoxLayout()
        self.count=QLabel()
        self.count.setObjectName('muted')
        foot.addWidget(self.count,1)
        open_button=QPushButton('打开工作台')
        open_button.clicked.connect(self.open_desk)
        foot.addWidget(open_button)
        body.addLayout(foot)
        self.signature=None

    def update_accounts(self,home,suggestion):
        data=home.data
        accounts=data['accounts']
        active=data['active']
        title=suggestion_text(suggestion,accounts)
        self.hint.setText(title)
        self.hint.setVisible(bool(title))
        self.add.setEnabled(not home.busy and active in accounts and not accounts[active].get('recorded'))
        self.reload.setEnabled(not home.busy and active in accounts)
        rows=[]
        for key,a in accounts.items():
            window=min(codex_windows(a),key=lambda w:w['remaining'],default={})
            rows.append((key,a.get('email') or a['name'],a.get('space',''),limits(a),window.get('reset'),
                         a.get('available'),a.get('updated'),a.get('signed'),home.can_switch(key)))
        sig=(rows,active,data.get('windowAccount'),data.get('pending'))
        if self.signature==sig:return
        self.signature=sig
        self.count.setText(f'{len(rows)} 个账号' if rows else '在 Codex 登录后可记录账号')
        self.table.setRowCount(len(rows))
        for i,(key,name,space,left,reset,cards,updated,signed,can_switch) in enumerate(rows):
            values=(name+'\n'+space,'—' if left is None else f'{left}%',stamp(reset) if reset else '—',
                    '—' if cards is None else str(cards))
            for j,value in enumerate(values):
                cell=QTableWidgetItem(value)
                cell.setToolTip(name+' · '+space+'\n最近读取 '+stamp(updated))
                if j==0:cell.setTextAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)
                if j==1 and left is not None:cell.setText('')
                self.table.setItem(i,j,cell)
            if left is not None:
                meter=QWidget()
                layout=QVBoxLayout(meter)
                layout.setContentsMargins(7,3,15,7)
                layout.setSpacing(2)
                layout.addWidget(QLabel(f'{left}%'))
                bar=QProgressBar()
                bar.setValue(left)
                bar.setTextVisible(False)
                bar.setFixedHeight(4)
                bar.setStyleSheet('QProgressBar::chunk {background:'+remaining_color(left)+';border-radius:2px}')
                layout.addWidget(bar)
                meter.setToolTip('最近读取 '+stamp(updated))
                self.table.setCellWidget(i,1,meter)
            else:self.table.removeCellWidget(i,1)
            text=('继续切换' if key==data.get('pending') else '重启并载入' if home.account_badge(key)=='待载入' else home.account_badge(key) if key==active else
                  '登录' if signed is False else '切换')
            container=QWidget()
            actions=QHBoxLayout(container)
            actions.setContentsMargins(2,0,4,0)
            if can_switch or key==data.get('pending'):
                action=QPushButton(text)
                action.setEnabled(can_switch)
                action.clicked.connect(lambda checked=False,k=key:self.switch.emit(k))
            else:
                action=QLabel(text)
                action.setObjectName('currentPill' if key==active else 'muted')
            actions.addWidget(action,0,Qt.AlignmentFlag.AlignCenter)
            self.table.setCellWidget(i,4,container)

    def present(self,anchor):
        point=anchor.center() if anchor.isValid() else QCursor.pos()
        screen=QApplication.screenAt(point) or QApplication.primaryScreen()
        area=screen.availableGeometry()
        self.resize(min(675,area.width()-12),min(area.height()-12,147+min(7,max(2,self.table.rowCount()))*50+
                                             (37 if not self.hint.isHidden() else 0)))
        x=max(area.left()+4,min(point.x()-self.width()//2,area.right()-self.width()-4))
        y=anchor.bottom()+3 if anchor.isValid() else point.y()
        if y+self.height()>area.bottom():y=(anchor.top() if anchor.isValid() else point.y())-self.height()-3
        self.move(x,max(area.top()+3,min(y,area.bottom()-self.height()-3)))
        self.show()
        self.raise_()
        self.activateWindow()

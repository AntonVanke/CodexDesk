import ctypes
from datetime import date, datetime
from PySide6.QtCore import Qt, Signal, QPropertyAnimation, QEasingCurve, QRect, QSize
from PySide6.QtWidgets import (
    QWidget,QHBoxLayout,QVBoxLayout,QLabel,QPushButton,QListWidget,QListWidgetItem,
    QFrame,QScrollArea,QProgressBar,QDialog,QDialogButtonBox,QLineEdit,
    QFormLayout,QMessageBox,QPlainTextEdit
)


def plain(text='',role=None):
    label=QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    if role:label.setObjectName(role)
    return label


def stamp(value):
    return datetime.fromtimestamp(value).strftime('%m/%d %H:%M') if value else '未提供'


def remaining_color(percent):
    return '#23a973' if percent>70 else '#d3a416' if percent>=50 else '#e87c2d' if percent>=20 else '#de4c55'


def main_window(row):
    windows=[w for w in row.get('windows',[]) if w['bucket']=='codex']
    return max(windows,key=lambda w:w['minutes'] or 0,default={})


class Workbench(QWidget):
    action=Signal(str,object)

    def __init__(self,parent=None):
        super().__init__(parent)
        self.data={'accounts':{},'active':None,'jobs':[]}
        self.tasks=[]
        self.selected=None
        self.busy=False
        self.list_sig=None
        root=QHBoxLayout(self);root.setContentsMargins(0,0,0,0);root.setSpacing(18)
        sidebar=QFrame();sidebar.setObjectName('settings');sidebar.setFixedWidth(254)
        left=QVBoxLayout(sidebar);left.setContentsMargins(12,16,12,12)
        left.addWidget(plain('账号','section'))
        self.list=QListWidget();self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setStyleSheet('QListWidget {background:transparent;outline:0} QListWidget::item {padding:9px 14px;border-radius:8px} QListWidget::item:selected {background:rgba(103,162,135,48);color:palette(text)}')
        self.list.currentItemChanged.connect(self.choose)
        self.mark=QFrame(self.list.viewport());self.mark.setStyleSheet('background:#42a97b;border-radius:2px')
        self.mark.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.slide=QPropertyAnimation(self.mark,b'geometry',self);self.slide.setDuration(160)
        self.slide.setEasingCurve(QEasingCurve.Type.OutCubic);self.mark.hide()
        self.list.verticalScrollBar().valueChanged.connect(lambda:self.indicate(False))
        left.addWidget(self.list)
        self.record=QPushButton('＋  记录当前账号')
        self.record.clicked.connect(lambda:self.action.emit('record',None));left.addWidget(self.record)
        root.addWidget(sidebar)
        right=QVBoxLayout();root.addLayout(right,1)
        self.name=plain('账号工作台','title');right.addWidget(self.name)
        self.identity=plain('','muted');right.addWidget(self.identity)
        bar=QHBoxLayout();self.tabs=[]
        for i,text in enumerate(('概览','项目','交接')):
            btn=QPushButton(text);btn.setCheckable(True);btn.clicked.connect(lambda _,i=i:self.tab(i))
            bar.addWidget(btn);self.tabs.append(btn)
        bar.addStretch()
        self.edit=QPushButton('编辑');self.edit.clicked.connect(self.edit_account);bar.addWidget(self.edit)
        self.switch=QPushButton('切换到此账号');self.switch.setObjectName('primary')
        self.switch.clicked.connect(lambda:self.action.emit('switch',self.selected));bar.addWidget(self.switch)
        right.addLayout(bar)
        self.scroll=QScrollArea();self.scroll.setWidgetResizable(True);self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setStyleSheet('QScrollArea, QScrollArea > QWidget > QWidget {background:transparent}')
        right.addWidget(self.scroll,1);self.page=0;self.tab(0)

    def tab(self,index):
        self.page=index
        for i,b in enumerate(self.tabs):b.setChecked(i==index)
        self.details()

    def choose(self,item,previous):
        if item:
            self.selected=item.data(Qt.ItemDataRole.UserRole)
            self.indicate(True);self.details()

    def indicate(self,animate):
        item=self.list.currentItem()
        if not item:return
        rect=self.list.visualItemRect(item)
        end=QRect(1,rect.top()+7,3,max(6,rect.height()-14))
        self.slide.stop()
        motion=ctypes.c_int()
        ctypes.windll.user32.SystemParametersInfoW(0x1042,0,ctypes.byref(motion),0)
        if animate and self.mark.isVisible() and motion.value:
            self.slide.setStartValue(self.mark.geometry());self.slide.setEndValue(end);self.slide.start()
        else:self.mark.setGeometry(end)
        self.mark.show()

    def show_state(self,data):
        if data==self.data:return
        previous=self.data.get('active')
        self.data=data
        if self.selected not in data['accounts'] or previous!=data['active']:
            self.selected=data['active'] or next(iter(data['accounts']),None)
        sig=[]
        for key,a in data['accounts'].items():
            q=main_window(a).get('remaining')
            sig.append((key,('●  ' if key==data['active'] else '')+a['name']+'  ·  '+a['space']+'\n'+
                (a.get('plan') or '—')+('   '+str(q)+'%' if q is not None else '')+'   '+(stamp(a['updated']) if a.get('updated') else '待读取')))
        layout_sig=(sig,self.busy,data.get('pending'),tuple(a.get('signed') for a in data['accounts'].values()))
        if layout_sig!=self.list_sig:
            self.list_sig=layout_sig;self.list.blockSignals(True);self.list.clear()
            for key,title in sig:
                item=QListWidgetItem();item.setData(Qt.ItemDataRole.UserRole,key);item.setSizeHint(QSize(220,65))
                self.list.addItem(item)
                row=QWidget();line=QHBoxLayout(row);line.setContentsMargins(10,2,3,2)
                info=plain(title);info.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents);line.addWidget(info,1)
                if key!=data['active'] and data['accounts'][key].get('signed'):
                    button=QPushButton('切换');button.setToolTip('切换到此账号')
                    button.setEnabled(not self.busy and data.get('pending') in (None,key))
                    button.clicked.connect(lambda _,k=key:self.action.emit('switch',k));line.addWidget(button)
                self.list.setItemWidget(item,row)
                if key==self.selected:self.list.setCurrentItem(item)
            self.list.blockSignals(False);self.indicate(False)
        self.details()

    def details(self):
        old=self.scroll.takeWidget()
        if old:old.deleteLater()
        panel=QWidget();box=QVBoxLayout(panel);box.setContentsMargins(2,10,6,6);box.setSpacing(10)
        self.scroll.setWidget(panel)
        a=self.data['accounts'].get(self.selected,{})
        current=bool(self.selected and self.selected==self.data['active'])
        self.name.setText(a.get('name','账号工作台'))
        self.identity.setText('   ·   '.join(x for x in (a.get('email'),a.get('space'),
            ('当前账号' if current else '待核对' if a.get('signed') is None else '已登录' if a['signed'] else '需登录') if a else '') if x))
        pending=self.data.get('pending')
        self.switch.setVisible(bool(a) and (not current or pending==self.selected))
        self.switch.setText('继续切换' if pending==self.selected else '切换到此账号')
        self.switch.setEnabled(not self.busy and bool(a.get('signed')) and pending in (None,self.selected))
        self.record.setEnabled(not self.busy and bool(self.data['active']))
        self.edit.setEnabled(not self.busy and bool(a.get('recorded')))
        self.record.setEnabled(not self.busy and bool(self.data['active']))
        if not a:
            box.addWidget(plain('在 Codex 登录后，点击「记录当前账号」。'))
            login=QPushButton('打开 Codex');login.clicked.connect(lambda:self.action.emit('login',None));box.addWidget(login);box.addStretch();return
        if not current and a.get('signed') is False:
            login=QPushButton('在 Codex 重新登录');login.clicked.connect(lambda:self.action.emit('login',None));box.addWidget(login)
        if pending and current and not self.busy:
            cancel=QPushButton('结束本次交接');cancel.clicked.connect(lambda:self.action.emit('cancel',None));box.addWidget(cancel)
        if self.page==0:
            hero=QFrame();hero.setObjectName('hero');card=QVBoxLayout(hero);card.setContentsMargins(16,12,16,14)
            line=QHBoxLayout();line.addWidget(plain(a.get('plan') or '订阅等级待读取','section'));line.addStretch()
            line.addWidget(plain('更新 '+stamp(a.get('updated')),'muted'));card.addLayout(line)
            for w in a.get('windows',[]):
                minutes=w['minutes'];period={300:'5 小时',10080:'7 天'}.get(minutes,f'{minutes} 分钟' if minutes else w['slot'])
                line=QHBoxLayout();line.addWidget(plain(f"{w['bucket']} · {period}"));line.addStretch()
                line.addWidget(plain(str(w['remaining'])+'%','section'));card.addLayout(line)
                pb=QProgressBar();pb.setRange(0,100);pb.setValue(w['remaining']);pb.setTextVisible(False);pb.setFixedHeight(5)
                pb.setStyleSheet('QProgressBar::chunk {background:'+remaining_color(w['remaining'])+';border-radius:2px}')
                card.addWidget(pb);card.addWidget(plain(stamp(w['reset'])+' 重置','muted'))
            box.addWidget(hero)
            box.addWidget(plain('订阅到期   '+(a['expiry']+'（手动）' if a.get('expiry') else '未提供')))
            n=a.get('available');box.addWidget(plain('重置卡   '+(f'{n} 张可用' if n is not None else '未提供'),'section'))
            states={'available':'可用','consumed':'已使用','used':'已使用','expired':'已过期','redeemed':'已兑换'}
            for c in a.get('credits',[]):
                box.addWidget(plain((c.get('title') or '重置卡')+'  ·  '+states.get(c['status'],c['status'])+
                    ('  ·  '+stamp(c['expiresAt'])+' 到期' if c.get('expiresAt') else '')))
            if current:
                box.addWidget(plain('当前对话','section'))
                for t in self.tasks:
                    box.addWidget(plain(t['title']+'  ·  '+t['activity']))
                if not self.tasks:box.addWidget(plain('暂无进行中或未读对话','muted'))
        elif self.page==1:
            if current:
                btn=QPushButton('补齐缺失项目');btn.setEnabled(not self.busy)
                btn.clicked.connect(lambda:self.action.emit('projects',None));box.addWidget(btn)
            for text in a.get('projectChanges',[]):box.addWidget(plain('已补齐  '+text))
            for p in a.get('projects',[]):
                box.addWidget(plain(p['name'],'section'))
                box.addWidget(plain('  ·  '.join(r['path'] for r in p['roots']),'muted'))
            if not a.get('projects'):box.addWidget(plain('暂无本机项目记录','muted'))
        else:
            count=0
            for job in reversed(self.data.get('jobs',[])):
                if self.selected not in (job['source'],job['target']):continue
                for item in job['items']:
                    count+=1
                    states={'saved':'已保存','held':'待切回','prepared':'待接续','starting':'正在创建','submitting':'正在接续','waiting':'等待处理','review':'需要核实','resumed':'已接续'}
                    box.addWidget(plain(item['title']+'  ·  '+states.get(item['status'],item['status']),'section'))
                    if item.get('reason'):box.addWidget(plain(item.get('question') or item['reason']))
                    if current and item.get('recipient')==self.selected:
                        if item.get('target'):
                            btn=QPushButton('打开对话');btn.clicked.connect(lambda _,tid=item['target']:self.action.emit('open',tid));box.addWidget(btn)
                        if item['status'] in ('waiting','review'):
                            btn=QPushButton('查看并回复');btn.clicked.connect(lambda _,i=item:self.answer(i));box.addWidget(btn)
            if not count:box.addWidget(plain('暂无对话交接','muted'))
        box.addStretch()

    def answer(self,item):
        dlg=QDialog(self);dlg.setWindowTitle('接续对话');layout=QVBoxLayout(dlg)
        text=QPlainTextEdit(item.get('summary',''));text.setReadOnly(True);layout.addWidget(text)
        reply=QPlainTextEdit();reply.setPlaceholderText('输入答复或核实结果');layout.addWidget(reply)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept);buttons.rejected.connect(dlg.reject);layout.addWidget(buttons)
        if dlg.exec() and reply.toPlainText().strip():self.action.emit('answer',(item['messageId'],reply.toPlainText().strip()))

    def edit_account(self):
        a=self.data['accounts'][self.selected]
        dlg=QDialog(self);dlg.setWindowTitle('账号设置');form=QFormLayout(dlg)
        group=QLineEdit(a.get('group',''));group.setPlaceholderText('同组账号可共享项目和交接摘要')
        expiry=QLineEdit(a.get('expiry',''));expiry.setPlaceholderText('YYYY-MM-DD')
        form.addRow('共享组',group);form.addRow('订阅到期（手动）',expiry)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept);buttons.rejected.connect(dlg.reject);form.addRow(buttons)
        if dlg.exec():
            try:
                if expiry.text():date.fromisoformat(expiry.text())
            except ValueError:
                QMessageBox.information(self,'订阅到期','请输入 YYYY-MM-DD 格式的日期');return
            self.action.emit('configure',(self.selected,group.text(),expiry.text()))


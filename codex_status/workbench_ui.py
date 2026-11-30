from datetime import date, datetime
from pathlib import Path
import sys
from glass_material import GlassBackdrop, GlassSurface
from window_chrome import DeskDialog
from PySide6.QtCore import Qt, Signal, QSize, QTimer
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QWidget, QHBoxLayout, QVBoxLayout, QLabel, QPushButton, QListWidget, QListWidgetItem,
    QFrame, QScrollArea, QProgressBar, QDialogButtonBox, QLineEdit, QSizePolicy,
    QFormLayout, QMessageBox, QPlainTextEdit, QMenu, QScroller, QAbstractItemView, QComboBox, QInputDialog,
)

VALIDATION = {'online':'在线有效', 'present':'本机有会话，待在线验证', 'login':'需要登录', 'unknown':'暂未验证'}
BILLING = 'https://chatgpt.com/#settings/Billing'


def plain(text='', role=None):
    label=QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    if role:label.setObjectName(role)
    return label


class ElidedLabel(QLabel):
    def __init__(self, text='', role=None):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        if role:self.setObjectName(role)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.set_full_text(text)

    def set_full_text(self, text):
        self.full_text=text
        self.setToolTip(text)
        self.setAccessibleName(text)
        self.setText(self.fontMetrics().elidedText(text,Qt.TextElideMode.ElideRight,self.contentsRect().width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.set_full_text(self.full_text)


def stamp(value):
    return datetime.fromtimestamp(value).strftime('%m/%d %H:%M') if value else '待读取'


def remaining_color(percent):
    return '#23a973' if percent>70 else '#d3a416' if percent>=50 else '#e87c2d' if percent>=20 else '#de4c55'


def main_window(row):
    windows=[w for w in row.get('windows',[]) if w['bucket']=='codex' and w.get('remaining') is not None]
    return min(windows,key=lambda w:(w['remaining'],-(w['minutes'] or 0)),default={})


def pill(text,role):
    label=plain(text,role)
    label.setWordWrap(False)
    label.setSizePolicy(QSizePolicy.Policy.Maximum,QSizePolicy.Policy.Fixed)
    return label


def card(box,role='surface'):
    frame=QFrame()
    frame.setObjectName(role)
    layout=QVBoxLayout(frame)
    margins=(0,4,0,4) if role=='listRow' else (16,12,16,14)
    layout.setContentsMargins(*margins)
    layout.setSpacing(7)
    box.addWidget(frame)
    return layout


def divider(box):
    rule=QFrame()
    rule.setObjectName('divider')
    rule.setFixedHeight(1)
    box.addWidget(rule)


def row(box,title,value='',role='section',value_role='muted'):
    line=QHBoxLayout()
    line.addWidget(ElidedLabel(title,role),1)
    if value:
        trailing=plain(value,value_role)
        trailing.setWordWrap(False)
        line.addWidget(trailing)
    box.addLayout(line)


def subscription(row):
    until=row.get('subscriptionUntil')
    if until:
        try:
            return datetime.fromisoformat(until).astimezone().strftime('%Y-%m-%d %H:%M'), 'Codex 登录信息'
        except (ValueError,TypeError):
            pass
    if row.get('expiry'):return row['expiry'],'手动记录'
    return '查看订阅',''


class Workbench(GlassBackdrop):
    action=Signal(str,object)

    def __init__(self,parent=None):
        super().__init__(parent)
        self.data={'accounts':{},'active':None,'jobs':[]}
        self.tasks=[]
        self.selected=None
        self.busy=False
        self.list_sig=None
        self.detail_sig=None
        self.page_key=None
        self.positions={}
        self.expanded=set()
        root=QHBoxLayout(self)
        mac=sys.platform=='darwin'
        root.setContentsMargins(4 if mac else 12,3 if mac else 12,12,12)
        root.setSpacing(14)
        sidebar=GlassSurface(self,21)
        sidebar.setObjectName('sidebar')
        sidebar.setFixedWidth(226)
        left=QVBoxLayout(sidebar)
        left.setContentsMargins(12,36 if mac else 24,12,11)
        left.setSpacing(10)
        head=QHBoxLayout()
        head.setContentsMargins(7,0,0,0)
        head.addWidget(plain('账号','brand'),1)
        self.verify=QPushButton('验证账号')
        self.verify.setObjectName('quiet')
        self.verify.setToolTip('检查全部记录账号')
        self.verify.clicked.connect(lambda:self.action.emit('verify',None))
        head.addWidget(self.verify)
        left.addLayout(head)
        pool_row=QHBoxLayout()
        self.pool_picker=QComboBox()
        self.pool_picker.setObjectName('poolPicker')
        self.pool_picker.setAccessibleName('切换账号池')
        self.pool_picker.setToolTip('在当前 Codex 工作区切换账号池')
        self.pool_picker.activated.connect(self.choose_pool)
        self.pool_picker.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        pool_row.addWidget(self.pool_picker,1)
        self.add_pool=QPushButton('新建池')
        self.add_pool.setToolTip('新建账号池')
        self.add_pool.clicked.connect(self.create_pool)
        pool_row.addWidget(self.add_pool)
        left.addLayout(pool_row)
        self.list=QListWidget()
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setSpacing(2)
        self.list.currentItemChanged.connect(self.choose)
        self.list.itemDoubleClicked.connect(lambda item:self.switch_to(item.data(Qt.ItemDataRole.UserRole)))
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.show_account_menu)
        left.addWidget(self.list,1)
        self.cancel_handoff=QPushButton('结束上次交接')
        self.cancel_handoff.clicked.connect(lambda:self.action.emit('cancel',None))
        left.addWidget(self.cancel_handoff)
        self.record=QPushButton('＋  记录当前账号')
        self.record.clicked.connect(lambda:self.action.emit('record',None))
        left.addWidget(self.record)
        self.sidebar_footer=QHBoxLayout()
        self.sidebar_footer.setContentsMargins(7,5,0,0)
        self.sidebar_footer.addStretch()
        left.addLayout(self.sidebar_footer)
        root.addWidget(sidebar)
        workspace=QFrame()
        workspace.setObjectName('workspacePanel')
        right=QVBoxLayout(workspace)
        right.setContentsMargins(0,12 if mac else 3,0,0)
        right.setSpacing(7)
        root.addWidget(workspace,1)
        bar=QHBoxLayout()
        self.switch=QPushButton('切换账号')
        self.switch.setObjectName('primary')
        self.switch.clicked.connect(lambda:self.switch_to(self.selected))
        self.edit=QPushButton('管理')
        self.edit.setObjectName('toolbarAction')
        self.edit.setProperty('hasMenu',True)
        menu=QMenu(self.edit)
        menu.aboutToShow.connect(lambda:self.fill_account_menu(menu,self.selected))
        self.edit.setMenu(menu)
        self.name=ElidedLabel('账号工作台','title')
        title_row=self.title_row=QHBoxLayout()
        title_row.addWidget(self.name,1)
        title_row.setContentsMargins(12,0,8 if mac else 0,0)
        right.addLayout(title_row)
        self.identity=ElidedLabel('','muted')
        self.identity.setContentsMargins(12,0,0,0)
        right.addWidget(self.identity)
        segments=GlassSurface(self,19)
        segments.setObjectName('segments')
        group=QHBoxLayout(segments)
        group.setContentsMargins(5,4,5,4)
        group.setSpacing(2)
        self.tabs=[]
        for i,title in enumerate(('概览','项目','交接')):
            button=QPushButton(title)
            button.setObjectName('tab')
            button.setCheckable(True)
            button.clicked.connect(lambda _,i=i:self.tab(i))
            group.addWidget(button)
            self.tabs.append(button)
        self.action_divider=QFrame()
        self.action_divider.setObjectName('toolbarDivider')
        self.action_divider.setFixedSize(1,16)
        group.addWidget(self.action_divider)
        group.addWidget(self.switch)
        group.addWidget(self.edit)
        bar.setContentsMargins(10,2,0,4)
        bar.addWidget(segments)
        bar.addStretch()
        right.addLayout(bar)
        sheet=QFrame()
        sheet.setObjectName('readingPane')
        right.addWidget(sheet,1)
        reading=QVBoxLayout(sheet)
        reading.setContentsMargins(16,11,12,9)
        reading.setSpacing(4)
        self.notices=QVBoxLayout()
        self.notices.setContentsMargins(0,0,0,0)
        reading.addLayout(self.notices)
        self.scroll=QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        QScroller.grabGesture(self.scroll.viewport(),QScroller.ScrollerGestureType.TouchGesture)
        reading.addWidget(self.scroll,1)
        self.page=0
        self.tab(0)

    def tab(self,index):
        self.page=index
        for i,button in enumerate(self.tabs):button.setChecked(i==index)
        self.details()

    def choose(self,item,_previous):
        if item:
            self.selected=item.data(Qt.ItemDataRole.UserRole)
            self.details()

    def create_pool(self):
        name,ok=QInputDialog.getText(self,'新建账号池','账号池名称')
        if ok and name.strip():self.action.emit('pool_create',name.strip())

    def choose_pool(self,index):
        key=self.pool_picker.itemData(index)
        active=self.data.get('activePool','default')
        self.pool_picker.setCurrentIndex(self.pool_picker.findData(active))
        self.action.emit('pool_switch',key)

    def show_state(self,data):
        previous=self.data['active']
        previous_pool=self.data.get('activePool')
        self.data=data
        pools=data.get('pools',{'default':'默认账号池'})
        if list(pools.items())!=[(self.pool_picker.itemData(i),self.pool_picker.itemText(i)) for i in range(self.pool_picker.count())]:
            self.pool_picker.clear()
            for pid,name in pools.items():self.pool_picker.addItem(name,pid)
        self.pool_picker.setCurrentIndex(self.pool_picker.findData(data.get('activePool','default')))
        if self.selected not in data['accounts'] or previous!=data['active'] or previous_pool!=data.get('activePool'):
            self.selected=data['active']
        signature=[(key,a['name'],a.get('plan'),main_window(a).get('remaining'),a['recorded'],
                    self.account_badge(key),a.get('space'),a.get('validation',{}).get('state')) for key,a in data['accounts'].items()]
        if signature!=self.list_sig:
            self.list_sig=signature
            self.list.blockSignals(True)
            self.list.clear()
            for key,name,plan,remaining,recorded,badge,space,valid in signature:
                tile=QWidget()
                tile.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                entry=QHBoxLayout(tile)
                entry.setContentsMargins(8,9,8,9)
                entry.setSpacing(8)
                avatar=plain((name[:1] or '·').upper(),'avatar')
                avatar.setAccessibleName(name)
                avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
                avatar.setFixedSize(30,30)
                entry.addWidget(avatar,0,Qt.AlignmentFlag.AlignTop)
                body=QVBoxLayout()
                entry.addLayout(body,1)
                body.setSpacing(4)
                body.addWidget(ElidedLabel(name,'section'))
                badges=QHBoxLayout()
                badges.setSpacing(4)
                if badge:badges.addWidget(pill(badge,'tempPill' if badge=='待载入' else 'currentPill'))
                badges.addWidget(pill('已记录' if recorded else '临时','savedPill' if recorded else 'tempPill'))
                badges.addStretch()
                body.addLayout(badges)
                meta='  ·  '.join(x for x in ((plan or '').upper(),f'{remaining}%' if remaining is not None else '',space) if x)
                body.addWidget(ElidedLabel(meta,'muted'))
                if valid:body.addWidget(ElidedLabel(VALIDATION[valid],'muted'))
                item=QListWidgetItem()
                item.setData(Qt.ItemDataRole.UserRole,key)
                item.setTextAlignment(Qt.AlignmentFlag.AlignLeft)
                item.setSizeHint(QSize(1,tile.sizeHint().height()+4))
                self.list.addItem(item)
                self.list.setItemWidget(item,tile)
                if key==self.selected:self.list.setCurrentItem(item)
            self.list.blockSignals(False)
        self.details()

    def account_badge(self,key):
        if not key:return ''
        active=self.data['active']
        if key==self.data.get('windowAccount',active):
            return '当前' if key==active else '窗口当前'
        return '待载入' if key==active else ''

    def can_switch(self,key):
        account=self.data['accounts'].get(key,{})
        pending=self.data.get('pending')
        return (not self.busy and bool(account) and account.get('signed') is not None
                and pending in (None,key) and (self.account_badge(key)!='当前' or pending==key))

    def switch_to(self,key,action='switch'):
        if self.can_switch(key):
            self.action.emit('pool_login' if self.data['accounts'][key].get('signed') is False else action,key)

    def fill_account_menu(self,menu,key):
        menu.clear()
        account=self.data['accounts'].get(key)
        if not account:return
        current=key==self.data['active']
        if self.account_badge(key)!='当前' or self.data.get('pending')==key:
            text='继续切换' if self.data.get('pending')==key else '切换到此账号'
            if account.get('signed') is False:text='关联登录并切换'
            menu.addAction(text,lambda:self.switch_to(key)).setEnabled(self.can_switch(key))
        if not current and account.get('signed'):
            menu.addAction('切换并在线验证',lambda:self.switch_to(key,'switch_verify')).setEnabled(self.can_switch(key))
        if current and not account.get('recorded'):
            menu.addAction('记录当前账号',lambda:self.action.emit('record',key) if self.data['active']==key else None).setEnabled(not self.busy)
        if account.get('email'):
            menu.addAction('复制邮箱',lambda:QGuiApplication.clipboard().setText(account['email']))
        if account.get('recorded'):
            menu.addSeparator()
            menu.addAction('编辑账号',lambda:self.edit_account(key)).setEnabled(not self.busy)
            menu.addAction('从列表移除',lambda:self.remove_account(key)).setEnabled(not self.busy)

    def show_account_menu(self,point):
        item=self.list.itemAt(point)
        if not item:return
        self.list.setCurrentItem(item)
        menu=QMenu(self.list)
        self.fill_account_menu(menu,item.data(Qt.ItemDataRole.UserRole))
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(self.list.viewport().mapToGlobal(point))

    def remove_account(self,key):
        a=self.data['accounts'].get(key)
        if not a or not a.get('recorded'):return
        if QMessageBox.question(self,'从列表移除',f'移除 {a["name"]}？项目、对话和账号记录会保留，再次记录即可恢复。')==QMessageBox.StandardButton.Yes:
            self.action.emit('remove',key)

    def details(self):
        a=self.data['accounts'].get(self.selected,{})
        current=bool(self.selected and self.selected==self.data['active'])
        badge=self.account_badge(self.selected)
        pending=self.data.get('pending')
        self.name.set_full_text(a.get('name','账号工作台'))
        email=a.get('email') if a.get('email')!=a.get('name') else ''
        self.identity.set_full_text('   ·   '.join(x for x in (email,a.get('space'),
            '当前账号' if badge=='当前' else badge or (VALIDATION['login'] if a.get('validation',{}).get('rejected') else '')) if x))
        self.switch.setVisible(bool(a) and (badge!='当前' or pending==self.selected))
        self.switch.setText('继续切换' if pending and pending==self.selected else '重启并载入' if badge=='待载入' else '切换账号')
        if a.get('signed') is False:self.switch.setText('切换并登录')
        self.switch.setEnabled(self.can_switch(self.selected))
        active=self.data['accounts'].get(self.data['active'],{})
        self.record.setEnabled(not self.busy and bool(active) and not active.get('recorded'))
        self.record.setText('当前账号已记录' if active.get('recorded') else '＋  记录当前账号')
        self.verify.setEnabled(not self.busy and any(r.get('recorded') for r in self.data['accounts'].values()))
        self.pool_picker.setEnabled(not self.busy and not pending)
        self.add_pool.setEnabled(not self.busy)
        self.cancel_handoff.setVisible(bool(pending))
        self.cancel_handoff.setEnabled(not self.busy)
        self.edit.setVisible(bool(a.get('recorded')))
        self.action_divider.setVisible(not self.edit.isHidden() or not self.switch.isHidden())
        self.edit.setEnabled(not self.busy)
        key=(self.selected,self.page)
        signature=(key,current,a,self.busy,pending,self.tasks if current and self.page==0 else None,
                   self.data.get('jobs') if self.page==2 else None,self.selected in self.expanded)
        if signature==self.detail_sig:return
        self.detail_sig=signature
        if self.page_key:self.positions[self.page_key]=self.scroll.verticalScrollBar().value()
        self.page_key=key
        old=self.scroll.takeWidget()
        if old:old.deleteLater()
        panel=QWidget()
        panel.setObjectName('scrollContent')
        box=QVBoxLayout(panel)
        box.setContentsMargins(0,3,4,6)
        box.setSpacing(9)
        if not a:
            pool_name=self.pool_picker.currentText()
            box.addWidget(plain(f'在「{pool_name}」中登录 Codex。' if pool_name else '登录 Codex 后即可记录账号。','muted'))
            login=QPushButton('打开 Codex')
            login.clicked.connect(lambda:self.action.emit('login',None))
            box.addWidget(login)
        else:
            if self.page==0:self.overview(box,a,current)
            elif self.page==1:self.projects(box,a,current)
            else:self.handovers(box,current)
        box.addStretch()
        self.scroll.setWidget(panel)
        value=self.positions.get(key,0)
        self.scroll.verticalScrollBar().setValue(value)
        QTimer.singleShot(0,panel,lambda:self.scroll.verticalScrollBar().setValue(value))

    def overview(self,box,a,current):
        row(box,'用量','更新 '+stamp(a.get('updated')))
        hero=card(box,'hero')
        plan=(a.get('plan') or '').upper()
        for w in a.get('windows',[]):
            minutes=w['minutes']
            period={300:'5 小时',10080:'7 天'}.get(minutes,f'{minutes} 分钟' if minutes else w['slot'])
            line=QHBoxLayout()
            line.addWidget(plain(f"{w['remaining']}%",'metric'))
            line.addWidget(plain('剩余','muted'),1,Qt.AlignmentFlag.AlignVCenter)
            scope=plain('  ·  '.join(part for part in (plan,w['bucket'],period) if part),'muted')
            scope.setWordWrap(False)
            line.addWidget(scope)
            hero.addLayout(line)
            progress=QProgressBar()
            progress.setRange(0,100)
            progress.setValue(w['remaining'])
            progress.setTextVisible(False)
            progress.setFixedHeight(5)
            progress.setStyleSheet('QProgressBar::chunk {background:'+remaining_color(w['remaining'])+';border-radius:2px}')
            hero.addWidget(progress)
            hero.addWidget(plain(stamp(w['reset'])+' 重置','muted'))
        if not a.get('windows'):
            hero.addWidget(plain('等待读取用量'+('  ·  '+plan if plan else ''),'muted'))
        box.addSpacing(4)
        row(box,'订阅与重置')
        details=card(box)
        value,source=subscription(a)
        line=QHBoxLayout()
        line.addWidget(plain('本期订阅有效至','section'),1)
        if source:
            label=plain(value)
            label.setToolTip(source+(' · '+str(a['subscriptionChecked']) if source=='Codex 登录信息' and a.get('subscriptionChecked') else ''))
            line.addWidget(label)
            line.addWidget(pill('登录信息' if source=='Codex 登录信息' else '手动','savedPill'))
        else:
            billing=QPushButton('查看订阅 ↗')
            billing.setToolTip('打开 ChatGPT 账号设置')
            billing.clicked.connect(lambda:QDesktopServices.openUrl(QUrl(BILLING)))
            line.addWidget(billing)
        details.addLayout(line)
        divider(details)
        n=a.get('available')
        row(details,'重置卡',f'{n} 张可用' if n is not None else '待读取')
        states={'available':'可用','consumed':'已使用','used':'已使用','expired':'已过期','redeemed':'已兑换'}
        for c in a.get('credits',[]):
            row(details,(c.get('title') or '重置卡')+' · '+states.get(c['status'],c['status']),
                stamp(c['expiresAt'])+' 到期' if c.get('expiresAt') else '','muted')
        if a.get('validation'):
            v=a['validation']
            row(details,VALIDATION[v['state']],stamp(v['at']))
        if a.get('resetActivation'):
            event=a['resetActivation']
            states={'pending':'等待激活','sending':'发送中','submitted':'已发送','done':'已收到回复',
                    'failed':'激活失败','uncertain':'发送结果待核对','skipped':'已跳过'}
            row(details,'重置激活 · '+states[event['status']],stamp(event['at']))
        if current:
            box.addSpacing(4)
            row(box,'当前对话',str(len(self.tasks)))
            threads=card(box)
            for t in self.tasks:
                tint='waiting' if t.get('questions') else 'running' if t.get('active') else 'unread' if t.get('unread') else 'muted'
                row(threads,t['title'],t['activity'],'normal',tint)
            if not self.tasks:threads.addWidget(plain('暂无进行中或未读对话','muted'))

    def projects(self,box,a,current):
        projects=a.get('projects',[])
        header=QHBoxLayout()
        header.addWidget(plain(f'本机项目  {len(projects)}','section'),1)
        if current:
            button=QPushButton('补齐缺失项目')
            button.setEnabled(not self.busy)
            button.clicked.connect(lambda:self.action.emit('projects',None))
            header.addWidget(button)
        box.addLayout(header)
        listing=card(box) if projects else None
        for index,p in enumerate(projects):
            if index:divider(listing)
            item=card(listing,'listRow')
            row(item,p['name'],f"{len(p.get('threads',[]))} 个对话")
            for root in p['roots']:item.addWidget(ElidedLabel(root['path'],'muted'))
            frame=item.parentWidget()
            frame.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            frame.customContextMenuRequested.connect(lambda pos,f=frame,roots=p['roots']:self.project_menu(f,pos,roots))
        if not projects:box.addWidget(plain('暂无本机项目记录','muted'))
        changes=a.get('projectChanges',[])
        if changes:
            expanded=self.selected in self.expanded
            history=QPushButton(('收起' if expanded else '展开')+f'同步记录 · {len(changes)} 项')
            history.clicked.connect(self.toggle_history)
            box.addWidget(history)
            if expanded:
                log=card(box)
                for text in changes:log.addWidget(ElidedLabel(text,'muted'))

    def toggle_history(self):
        self.expanded.symmetric_difference_update({self.selected})
        self.details()

    def project_menu(self,frame,pos,roots):
        menu=QMenu(frame)
        for root in roots:
            path=root['path']
            group=menu if len(roots)==1 else menu.addMenu(path.replace('&','&&'))
            group.addAction('打开项目文件夹',lambda checked=False,p=path:QDesktopServices.openUrl(QUrl.fromLocalFile(p))).setEnabled(Path(path).is_dir())
            group.addAction('复制项目路径',lambda checked=False,p=path:QGuiApplication.clipboard().setText(p))
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(frame.mapToGlobal(pos))

    def handovers(self,box,current):
        row(box,'对话交接')
        listing=None
        count=0
        for job in reversed(self.data.get('jobs',[])):
            if self.selected not in (job['source'],job['target']):continue
            for item in job['items']:
                count+=1
                if listing is None:listing=card(box)
                else:divider(listing)
                detail=card(listing,'listRow')
                states={'saved':'已保存','held':'待切回','prepared':'待接续','starting':'正在创建','submitting':'正在接续','waiting':'等待处理','review':'需要核实','resumed':'已接续'}
                row(detail,item['title'],states.get(item['status'],item['status']))
                if item.get('reason'):detail.addWidget(plain(item.get('question') or item['reason']))
                if current and item.get('recipient')==self.selected:
                    if item.get('target'):
                        button=QPushButton('打开对话')
                        button.clicked.connect(lambda _,tid=item['target']:self.action.emit('open',tid))
                        detail.addWidget(button)
                    if item['status'] in ('waiting','review'):
                        button=QPushButton('查看并回复')
                        button.clicked.connect(lambda _,i=item:self.answer(i))
                        detail.addWidget(button)
        if not count:card(box).addWidget(plain('暂无对话交接','muted'))


    def answer(self,item):
        dlg=DeskDialog(self,'接续对话');layout=QVBoxLayout(dlg.body)
        text=QPlainTextEdit(item.get('summary',''));text.setReadOnly(True);layout.addWidget(text)
        reply=QPlainTextEdit();reply.setPlaceholderText('输入答复或核实结果');layout.addWidget(reply)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept);buttons.rejected.connect(dlg.reject);layout.addWidget(buttons)
        if dlg.exec() and reply.toPlainText().strip():self.action.emit('answer',(item['messageId'],reply.toPlainText().strip()))

    def edit_account(self,key):
        a=self.data['accounts'].get(key)
        if not a or not a.get('recorded'):return
        dlg=DeskDialog(self,'账号设置');form=QFormLayout(dlg.body)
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
            self.action.emit('configure',(key,group.text(),expiry.text()))


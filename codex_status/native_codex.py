import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import plistlib
import re
import sqlite3
import webbrowser
import time
import uuid
from version import APP_VERSION
import xml.etree.ElementTree as ET
from functools import cache, lru_cache
from contextlib import closing
import psutil
from account import CODEX_HOME
import hashlib


@cache
def desktop_paths():
    if sys.platform=='darwin':
        for bundle in (Path('/Applications/Codex.app'),Path.home()/'Applications/Codex.app'):
            info=bundle/'Contents/Info.plist'
            if info.is_file():
                config=plistlib.loads(info.read_bytes())
                for cli in (bundle/'Contents/Resources/codex', bundle/'Contents/Resources/bin/codex'):
                    if cli.is_file():
                        return cli,bundle,config['CFBundleIdentifier']
        raise RuntimeError('请先将 Codex.app 安装到“应用程序”')
    command = "(Get-AppxPackage OpenAI.Codex | Select-Object -First 1) | Select-Object InstallLocation,PackageFamilyName | ConvertTo-Json -Compress"
    result = subprocess.check_output(['powershell.exe', '-NoProfile', '-Command', command],
                                     creationflags=subprocess.CREATE_NO_WINDOW, timeout=12)
    if not result.strip():
        raise RuntimeError('请先安装 Codex 桌面版')
    package = json.loads(result)
    root = Path(package['InstallLocation'])
    app = next(x for x in ET.parse(root/'AppxManifest.xml').iter() if x.tag.endswith('}Application') and x.get('Id') == 'App')
    return root/'app/resources/codex.exe', root/app.get('Executable'), package['PackageFamilyName']+'!App'


def belongs_to_pool(pid,home):
    expected=home.parent/'desktop' if home else os.environ.get('CODEX_ELECTRON_USER_DATA_PATH')
    actual=psutil.Process(pid).environ().get('CODEX_ELECTRON_USER_DATA_PATH')
    return Path(actual)==Path(expected) if actual and expected else not actual and not expected


async def close_desktop(home=None):
    _, executable, appid = await asyncio.to_thread(desktop_paths)
    if sys.platform=='darwin':
        from AppKit import NSRunningApplication
        apps=NSRunningApplication.runningApplicationsWithBundleIdentifier_(appid)
        apps=[app for app in apps if belongs_to_pool(app.processIdentifier(),home)]
        for app in apps:
            if not app.terminate():
                raise RuntimeError('Codex 未接受退出请求')
        async with asyncio.timeout(30):
            while any(not app.isTerminated() for app in apps):
                await asyncio.sleep(.25)
        return
    targets = [p.pid for p in psutil.process_iter(['exe', 'cmdline'])
               if p.info['exe'] and Path(p.info['exe']) == executable and
               not any(a.startswith('--type=') for a in (p.info['cmdline'] or []))]
    targets=[pid for pid in targets if belongs_to_pool(pid,home)]
    for pid in targets:
        await asyncio.to_thread(close_process, pid)


def close_process(pid):
    import ctypes
    from ctypes import wintypes
    process=psutil.Process(pid)
    user=ctypes.WinDLL('user32')
    windows=[]
    @ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    def collect(hwnd,_):
        owner=wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd,ctypes.byref(owner))
        if owner.value==pid:
            name=ctypes.create_unicode_buffer(128)
            user.GetClassNameW(hwnd,name,len(name))
            if name.value=='Chrome_WidgetWin_1':windows.append(hwnd)
        return True
    user.EnumWindows(collect,0)
    if windows:
        hwnd=next((h for h in windows if user.IsWindowVisible(h)),windows[0])
        if not user.IsWindowVisible(hwnd) or user.IsIconic(hwnd):user.ShowWindowAsync(hwnd,9)
        user.SetForegroundWindow(hwnd)
        # Electron's Windows application menu binds Quit to Ctrl+Q; closing a window can leave its tray host running.
        foreground=wintypes.DWORD()
        for _ in range(6):
            user.GetWindowThreadProcessId(user.GetForegroundWindow(),ctypes.byref(foreground))
            if foreground.value==pid:break
            time.sleep(.04)
        if foreground.value==pid and not any(user.GetAsyncKeyState(k)&0x8000 for k in (16,17,18,91,92)):
            class Key(ctypes.Structure):
                _fields_=[('vk',wintypes.WORD),('scan',wintypes.WORD),('flags',wintypes.DWORD),
                          ('time',wintypes.DWORD),('extra',wintypes.WPARAM)]
            class Payload(ctypes.Union):
                _fields_=[('key',Key),('mouse',ctypes.c_byte*(32 if ctypes.sizeof(ctypes.c_void_p)==8 else 24))]
            class Input(ctypes.Structure):
                _fields_=[('kind',wintypes.DWORD),('data',Payload)]
            keys=(Input*4)(*(Input(1,Payload(key=Key(k,0,flags,0,0))) for k,flags in ((17,0),(81,0),(81,2),(17,2))))
            if user.SendInput(4,keys,ctypes.sizeof(Input))==4:
                try:
                    process.wait(timeout=8)
                    return
                except psutil.TimeoutExpired:pass
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    manager=ctypes.WinDLL('rstrtmgr')
    class Instance(ctypes.Structure):
        _fields_=[('pid',wintypes.DWORD),('started',wintypes.FILETIME)]
    kernel.OpenProcess.restype=wintypes.HANDLE
    handle=kernel.OpenProcess(0x1000,False,pid)
    if not handle:
        if not psutil.pid_exists(pid):return
        raise ctypes.WinError(ctypes.get_last_error())
    instance=Instance(pid)
    try:
        times=[wintypes.FILETIME() for _ in range(3)]
        if not kernel.GetProcessTimes(wintypes.HANDLE(handle),ctypes.byref(instance.started),
                                      *(ctypes.byref(t) for t in times)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))
    session=wintypes.DWORD()
    def check(code):
        if code:raise ctypes.WinError(code)
    check(manager.RmStartSession(ctypes.byref(session),0,ctypes.create_unicode_buffer(33)))
    try:
        check(manager.RmRegisterResources(session,0,None,1,ctypes.byref(instance),0,None))
        check(manager.RmShutdown(session,0,None))
    finally:
        manager.RmEndSession(session)
    if psutil.pid_exists(pid):
        psutil.Process(pid).wait(timeout=12)



def pool_environment(home):
    return dict(os.environ,CODEX_HOME=str(home),CODEX_SQLITE_HOME=str(home))


@lru_cache(maxsize=1)
def legacy_desktop_owner(path,mtime):
    return json.loads(path.read_bytes()).get('electron-renderer-content-owner')


def desktop_owner():
    database=CODEX_HOME/'.codex-global-state.sqlite'
    try:
        if database.is_file():
            with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True,timeout=.1)) as db:
                row=db.execute("SELECT value FROM settings WHERE scope='global' AND key='electron-renderer-content-owner'").fetchone()
            return json.loads(row[0]) if row else None
        path=CODEX_HOME/'.codex-global-state.json'
        return legacy_desktop_owner(path,path.stat().st_mtime_ns)
    except (OSError,ValueError,sqlite3.Error):
        return None


def account_owner_id(profile):
    if not profile or not profile.get('user') or not profile.get('workspace'):return None
    identity=json.dumps([profile['user'],profile['workspace']],separators=(',',':'),ensure_ascii=False)
    return hashlib.sha256(identity.encode()).hexdigest()


def desktop_account_matches(profile):
    expected=account_owner_id(profile)
    owner=desktop_owner()
    return owner==expected if owner and expected else None


CONFLICT_TITLES=('已在另一个应用中打开','This is open in another app','已在另一個應用程式中開啟')
RETRY_LABELS=('重试','Retry','重試')


def window_route(*,retry_thread=None):
    if retry_thread:retry_thread=str(uuid.UUID(retry_thread))
    _,bundle,appid=desktop_paths()
    if sys.platform=='darwin':
        from AppKit import NSRunningApplication
        from ApplicationServices import AXIsProcessTrusted, AXUIElementCreateApplication, AXUIElementCopyAttributeValue, AXUIElementPerformAction
        if not AXIsProcessTrusted():return 'unavailable' if retry_thread else ''
        def attr(element,key):
            error,value=AXUIElementCopyAttributeValue(element,key,None)
            return value if not error else None
        def descendants(element):
            nodes=[element]
            while nodes:
                node=nodes.pop()
                yield node
                nodes.extend(attr(node,'AXChildren') or [])
        for app in NSRunningApplication.runningApplicationsWithBundleIdentifier_(appid):
            if not belongs_to_pool(app.processIdentifier(),None):continue
            if retry_thread and not app.isActive():continue
            window=attr(AXUIElementCreateApplication(app.processIdentifier()),'AXFocusedWindow')
            if not window:continue
            for node in descendants(window):
                if attr(node,'AXRole')=='AXWebArea':
                    route=str(attr(node,'AXURL') or '')
                    if not retry_thread:return route
                    if re.search(r'/threads?/[0-9a-f-]{36}',route,re.I) and retry_thread not in route:return ''
                    for label in descendants(node):
                        if attr(label,'AXRole')!='AXStaticText' or attr(label,'AXValue') not in CONFLICT_TITLES:continue
                        group=label
                        for _ in range(5):
                            group=attr(group,'AXParent')
                            if not group or group==node:break
                            for button in descendants(group):
                                if attr(button,'AXRole')=='AXButton' and attr(button,'AXTitle') in RETRY_LABELS:
                                    if AXUIElementPerformAction(button,'AXPress')==0:return 'retried'
                    return ''
        return ''
    pids=[str(p.pid) for p in psutil.process_iter(['exe','cmdline']) if p.info['exe'] and
          Path(p.info['exe'])==bundle and not any(a.startswith('--type=') for a in p.info['cmdline'] or [])
          and belongs_to_pool(p.pid,None)]
    if not pids:return ''
    script=r'''
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$a=[System.Windows.Automation.AutomationElement]
$scope=[System.Windows.Automation.TreeScope]
$document=[System.Windows.Automation.PropertyCondition]::new($a::ControlTypeProperty,[System.Windows.Automation.ControlType]::Document)
foreach($w in $a::RootElement.FindAll($scope::Children,[System.Windows.Automation.Condition]::TrueCondition)){
    if ($w.Current.ProcessId -notin @(PIDS) -or $w.Current.IsOffscreen){continue}
    $doc=$w.FindFirst($scope::Descendants,$document)
    $value=$null
    if(!$doc){continue}
    $route=if($doc.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern,[ref]$value)){$value.Current.Value}
    if('THREAD_ID' -eq ''){$route;break}
    if($a::FocusedElement.Current.ProcessId -ne $w.Current.ProcessId){continue}
    if($route -match '/threads?/[0-9a-f-]{36}' -and $route -notlike '*THREAD_ID*'){continue}
    $walker=[System.Windows.Automation.TreeWalker]::ControlViewWalker
    foreach($title in @(CONFLICT_TITLES)){
        $label=$doc.FindFirst($scope::Descendants,[System.Windows.Automation.PropertyCondition]::new($a::NameProperty,$title))
        if(!$label -or $label.Current.IsOffscreen){continue}
        $group=$label
        for($i=0;$i -lt 5;$i++){
            $group=$walker.GetParent($group)
            if(!$group -or $group -eq $doc){break}
            foreach($name in @(RETRY_LABELS)){
                $button=$group.FindFirst($scope::Descendants,[System.Windows.Automation.PropertyCondition]::new($a::NameProperty,$name))
                $invoke=$null
                if($button -and !$button.Current.IsOffscreen -and $button.Current.IsEnabled -and
                   $button.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern,[ref]$invoke)){
                    $invoke.Invoke()
                    'retried'
                    return
                }
            }
        }
    }
    break
}'''.replace('PIDS',','.join(pids))
    script=script.replace('THREAD_ID',retry_thread or '')
    script=script.replace('CONFLICT_TITLES',','.join(map(repr,CONFLICT_TITLES)))
    script=script.replace('RETRY_LABELS',','.join(map(repr,RETRY_LABELS)))
    return subprocess.check_output(['powershell.exe','-NoProfile','-NonInteractive','-Command',script],
                                   creationflags=subprocess.CREATE_NO_WINDOW,timeout=4,text=True)


def preferred_thread(profile,owned,items):
    try:
        route=window_route()
        for tid in re.findall(r'(?i)[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',route):
            if tid in owned:return tid
    except (OSError,subprocess.SubprocessError,RuntimeError,psutil.Error):
        pass
    candidates={item['original'] for item in items}
    try:
        path=CODEX_HOME/'.codex-global-state.sqlite'
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=.1)) as db:
            row=db.execute("SELECT value FROM settings WHERE scope=? AND key='thread-user-activity-times-v1'",
                           ('electron-owner-atoms:'+account_owner_id(profile),)).fetchone()
        if row:
            for address,_ in sorted(json.loads(row[0]).items(),key=lambda pair:pair[1],reverse=True):
                host,tid=json.loads(address)
                if host=='local' and tid in (candidates or owned):return tid
    except (sqlite3.Error,ValueError):
        pass
    return next((tid for tid in owned if tid in candidates),None)


def desktop_window(bundle,appid,activate=False):
    if sys.platform=='darwin':
        from AppKit import NSRunningApplication, NSApplicationActivateIgnoringOtherApps
        for app in NSRunningApplication.runningApplicationsWithBundleIdentifier_(appid):
            if belongs_to_pool(app.processIdentifier(),None):
                if activate:app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
                return bool(app.isFinishedLaunching())
        return False
    import ctypes
    from ctypes import wintypes
    user=ctypes.windll.user32
    pids={p.pid for p in psutil.process_iter(['exe','cmdline']) if p.info['exe'] and
          Path(p.info['exe'])==bundle and not any(a.startswith('--type=') for a in p.info['cmdline'] or []) and
          belongs_to_pool(p.pid,None)}
    windows=[]
    @ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    def collect(hwnd,_):
        pid=wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd,ctypes.byref(pid))
        if pid.value in pids and user.IsWindowVisible(hwnd):
            name=ctypes.create_unicode_buffer(128)
            user.GetClassNameW(hwnd,name,len(name))
            if name.value=='Chrome_WidgetWin_1':windows.append(hwnd)
        return True
    user.EnumWindows(collect,0)
    if not windows:return False
    if not activate:return True
    hwnd=wintypes.HWND(windows[0])
    if user.IsIconic(hwnd):user.ShowWindowAsync(hwnd,9)
    user.SetForegroundWindow(hwnd)
    return True


async def open_desktop(url=None):
    _, bundle, appid = await asyncio.to_thread(desktop_paths)
    if url:
        open_url(url)
    elif await asyncio.to_thread(desktop_window,bundle,appid,True):
        return
    elif sys.platform=='darwin':
        await asyncio.to_thread(subprocess.run,['/usr/bin/open','-a',str(bundle)],check=True)
    else:
        os.startfile('shell:AppsFolder\\'+appid)


async def open_thread(tid):
    await open_desktop('codex://threads/'+str(uuid.UUID(tid)))


async def return_to_thread(tid):
    await open_thread(tid)
    for delay in (.5,1,2):
        await asyncio.sleep(delay)
        try:
            status=await asyncio.to_thread(window_route,retry_thread=tid)
        except (OSError,subprocess.SubprocessError,psutil.Error):
            return
        if status.strip() in ('retried','unavailable'):return


def window_confirms_account(profile):
    if desktop_account_matches(profile) is not True:return False
    _,bundle,appid=desktop_paths()
    return desktop_window(bundle,appid)


def open_url(url):
    if sys.platform=='darwin':
        subprocess.run(['/usr/bin/open',url],check=True)
    else:
        os.startfile(url)


class RPCError(RuntimeError):
    pass


class RPC:
    def __init__(self, on_request=None,home=None):
        self.home=home
        self.on_request = on_request
        self.seq = 0
        self.pending = {}
        self.logins = {}
        self.turn_watchers = {}
        self.handoff_events = None

    def watch_turn(self,thread):
        self.turn_watchers[thread]=asyncio.get_running_loop().create_future()
        return self.turn_watchers[thread]

    async def __aenter__(self):
        exe, _, _ = await asyncio.to_thread(desktop_paths)
        self.proc = await asyncio.create_subprocess_exec(str(exe), 'app-server', '--stdio',
            env=pool_environment(self.home) if self.home else None,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=64*1024*1024)
        self.reader = asyncio.create_task(self.read())
        try:
            await self.call('initialize', {'clientInfo': {'name':'codex_desk','version':APP_VERSION},
                                           'capabilities': {'experimentalApi': True}})
            await self.send({'method':'initialized'})
        except BaseException:
            await self.__aexit__(None,None,None)
            raise
        return self

    async def __aexit__(self, *args):
        self.proc.stdin.close()
        try:
            await asyncio.wait_for(self.proc.wait(), 3)
        except TimeoutError:
            self.proc.kill()
            await self.proc.wait()
        await self.reader

    async def send(self, data):
        self.proc.stdin.write(json.dumps(data,ensure_ascii=False).encode()+b'\n')
        await self.proc.stdin.drain()

    async def read(self):
        try:
            while line := await self.proc.stdout.readline():
                msg = json.loads(line)
                if 'method' in msg:
                    if 'id' in msg:
                        if self.on_request:
                            self.on_request(self,msg)
                        else:
                            await self.send({'id':msg['id'],'error':{'code':-32601,'message':'No interactive client'}})
                    elif msg['method']=='account/login/completed':
                        params=msg['params']
                        self.logins[params.get('loginId')]=params
                    elif msg['method']=='turn/completed':
                        params=msg['params']
                        if self.handoff_events is not None:self.handoff_events.put_nowait(params)
                        done=self.turn_watchers.pop(params['threadId'],None)
                        if done is not None and not done.done():done.set_result(params['turn'])
                elif (future := self.pending.get(msg.get('id'))) is not None and not future.done():
                    if 'error' in msg:
                        future.set_exception(RPCError(msg['error']['message']))
                    else:
                        future.set_result(msg['result'])
        finally:
            if self.handoff_events is not None:self.handoff_events.put_nowait(None)
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(ConnectionError('Codex 接口已关闭'))

    async def call(self, method, params=None):
        self.seq += 1
        number = self.seq
        future = self.pending[number] = asyncio.get_running_loop().create_future()
        try:
            await self.send({'id':number,'method':method,'params':params or {}})
            return await asyncio.wait_for(future,45)
        finally:
            self.pending.pop(number,None)

    async def pages(self, method, **params):
        rows, cursor = [], None
        while True:
            page = await self.call(method,dict(params,limit=100,cursor=cursor))
            rows.extend(page['data'])
            cursor = page.get('nextCursor')
            if not cursor:
                return rows

    async def login(self, result, show_link=None):
        from urllib.parse import urlsplit
        url=result['authUrl']
        if urlsplit(url).scheme!='https':
            raise ValueError('登录地址必须使用 HTTPS')
        if show_link is None:webbrowser.open(url)
        else:show_link(url)
        async with asyncio.timeout(300):
            while result['loginId'] not in self.logins:
                await asyncio.sleep(.25)
        reply=self.logins.pop(result['loginId'])
        if not reply['success']:
            raise RuntimeError(reply.get('error') or '登录未完成')


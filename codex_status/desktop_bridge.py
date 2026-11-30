import asyncio
from contextlib import asynccontextmanager, suppress
import threading
import time
import os
import sys
import uuid
import struct

from bleak import BleakClient, BleakScanner
from send_usage import PACKET, CHARACTERISTIC
from upgrade import upload_firmware, REVISION
from pathlib import Path
from datetime import datetime
from codex_tasks import CodexTasks
from account import CODEX_HOME
from task_screen import TaskCarousel, pack_bitmap, render_model
from workspace import Workspace
from native_codex import close_desktop, open_desktop, open_thread, return_to_thread, window_confirms_account
from version import version_tuple

TASK_CHARACTERISTIC = 'cdc00003-7a2b-4f3d-9a10-145850000001'


@asynccontextmanager
async def initial_connection(address):
    if sys.platform=='win32':
        from winrt.windows.devices.bluetooth import BluetoothLEDevice, BluetoothAddressType, BluetoothLEPreferredConnectionParameters
        with await BluetoothLEDevice.from_bluetooth_address_with_bluetooth_address_type_async(
                int(address.replace(':',''),16),BluetoothAddressType.RANDOM) as device:
            with device.request_preferred_connection_parameters(BluetoothLEPreferredConnectionParameters.throughput_optimized):
                yield
    else:
        yield


class DesktopBridge:
    def __init__(self, events, address, profile):
        self.events = events
        self.address = address
        self.sequence = int(time.time()) & 0xffff
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.firmware_path = None
        self.expected_revision = None
        self.upgrading = False
        self.profile = profile
        self.client = None
        self.last_frame = None
        self.account = None
        self.snapshot = {'tasks': [], 'running': 0, 'waiting': 0, 'unread': 0}
        self.manual_requested = False
        self.quota = None
        self.quota_checked = 0
        self.sent_quota = None
        self.sent_profile = None
        self.sent_model = None
        self.sent_alerts = None
        app_data=Path.home()/'Library/Application Support' if sys.platform=='darwin' else Path(os.environ['LOCALAPPDATA'])
        self.desk=Workspace(app_data/'CodexDesk', self.events.workspace.emit,
            self.events.stage.emit,self.server_request,lambda:self.usage_wake.set())
        self.task_pool=self.desk.pool
        self.tasks=CodexTasks(self.desk.pool_home())
        self.desk.current_tasks=lambda profile:CodexTasks(self.desk.pool_home()).snapshot({'id':profile['workspace'],'user_id':profile['user']})['tasks']
        self.pending_requests={}
        self.window_check=None
        self.login_task=None

    async def check_window_account(self,key):
        for attempt in range(60):
            await asyncio.sleep(.7 if attempt<10 else 5)
            if self.desk.active!=key:return
            if await asyncio.to_thread(window_confirms_account,self.desk.live):
                self.desk.emit()
                self.events.reload_needed.emit(False)
                focus=self.desk.focus_thread
                if focus and focus[0]==key:
                    try:
                        if focus in self.desk.writers:
                            self.events.stage.emit('正在接续原对话')
                            await self.desk.wait_for_writer(focus)
                            if self.desk.focus_thread!=focus or self.desk.active!=key:return
                            if not await asyncio.to_thread(window_confirms_account,self.desk.live):continue
                        await return_to_thread(focus[1])
                    except (OSError,RuntimeError,ValueError) as error:
                        self.events.stage.emit(f'已切换账号，打开对话失败：{error}')
                        return
                    self.desk.focus_thread=None
                self.events.stage.emit('账号切换完成')
                return
            if attempt==9:
                self.events.reload_needed.emit(True)
                self.events.stage.emit('Codex 窗口尚未确认切换')

    def server_request(self,rpc,message):
        token=uuid.uuid4().hex
        self.pending_requests[token]=(rpc,message['id'])
        self.events.request.emit(token,message['method'],message.get('params') or {})

    def reply(self,token,result):
        async def send():
            rpc,number=self.pending_requests.pop(token)
            await rpc.send({'id':number,**result})
        asyncio.run_coroutine_threadsafe(send(),self.loop)

    def desk_action(self,action,args=None):
        asyncio.run_coroutine_threadsafe(self.handle_action(action,args),self.loop)

    async def handle_action(self,action,args):
        if action=='pool_cancel':
            if self.login_task and not self.login_task.cancelling():self.login_task.cancel()
            return
        if action=='pool_create':
            if self.login_task:return
            self.login_task=asyncio.current_task()
            self.events.login_link.emit('')
            try:
                await self.desk.add_slot(self.events.login_link.emit)
            except TimeoutError:
                self.events.stage.emit('登录链接已超时')
            except Exception as error:
                self.events.stage.emit(str(error))
            finally:
                self.login_task=None
                self.events.login_link.emit(None)
            return
        async with self.desk.lock:
            self.events.working.emit(True)
            try:
                switching=action in ('reload_desktop','pool_switch','pool_login','switch','switch_verify')
                if switching and action!='reload_desktop':self.desk.focus_thread=None
                if switching and self.window_check:
                    self.window_check.cancel()
                    self.events.reload_needed.emit(False)
                if action=='configure':
                    await self.desk.configure(*args)
                elif action=='auto_activate':
                    self.desk.set_auto_activate(bool(args))
                elif action=='remove':
                    self.desk.remove(args)
                elif action=='open':
                    focus=(self.desk.active,args)
                    if focus in self.desk.writers:
                        if self.window_check:self.window_check.cancel()
                        self.desk.focus_thread=focus
                        self.window_check=asyncio.create_task(self.check_window_account(self.desk.active))
                        return
                    await open_thread(args)
                elif action=='reload_desktop':
                    if args!=self.desk.active:return
                    await close_desktop()
                    await open_desktop()
                elif action=='login':
                    await open_desktop()
                else:
                    async with self.desk.rpc() as rpc:
                        if action=='pool_switch':
                            await self.desk.switch_pool(rpc,args)
                        elif action=='pool_login':
                            await self.desk.login_pool(rpc,args)
                        elif action=='switch':
                            await self.desk.switch(rpc,args)
                        elif action=='switch_verify':
                            await self.desk.switch(rpc,args)
                            async with self.desk.rpc() as current_rpc:
                                await self.desk.verify(current_rpc)
                        elif action=='verify':
                            await self.desk.verify(rpc)
                        elif action=='cancel':
                            await self.desk.cancel(rpc)
                        elif action=='answer':
                            await self.desk.answer(rpc,*args)
                        elif action=='projects':
                            await self.desk.projects(rpc)
                        else:
                            await self.desk.refresh(rpc,record=action=='record',expected=args)
                    self.publish_quota()
                self.events.stage.emit({'projects':'项目清单已同步','switch':'正在确认 Codex 窗口','record':'当前账号已记录',
                                        'configure':'账号设置已保存','refresh':'账号清单已更新',
                                        'remove':'已从列表移除，账号数据已保留','verify':'账号检查完成',
                                        'switch_verify':'正在确认 Codex 窗口',
                                        'pool_switch':'正在确认 Codex 窗口','pool_login':'正在确认 Codex 窗口'}.get(action,''))
                if switching:
                    self.events.reload_needed.emit(False)
                    self.window_check=asyncio.create_task(self.check_window_account(self.desk.active))
                    self.usage_wake.set()
            except Exception as error:
                self.events.stage.emit(str(error))
            finally:
                self.desk.emit()
                self.events.working.emit(False)

    def publish_quota(self):
        row=self.desk.live or {}
        windows=[w for w in row.get('windows',[]) if w['bucket']=='codex' and w['reset'] and w['minutes']]
        if windows and self.account and row['workspace']==self.account['id'] and row['user']==self.account['user_id']:
            window=max(windows,key=lambda w:w['minutes'])
            self.quota_checked=row['updated']
            self.quota=dict(identity=self.desk.active,remaining=window['remaining'],reset=window['reset'],window_minutes=window['minutes'],
                            resets=row.get('available'),plan=row.get('plan') or '',synced_at=row['updated'],address=self.address)
            self.events.updated.emit(self.quota)
            self.wake.set()

    def set_profile(self, profile):
        def update():
            self.profile = profile
            if self.client and self.client.is_connected and not self.upgrading:
                self.loop.create_task(self.apply_profile(self.client))
        self.loop.call_soon_threadsafe(update)

    async def apply_profile(self, client):
        profile = self.profile
        theme, accent, name, layout, brightness = profile
        try:
            async with self.io:
                previous = self.sent_profile
                if previous is None or profile[:3] != previous[:3]:
                    if previous is None or profile[:2] != previous[:2]:
                        await client.write_gatt_char(CHARACTERISTIC, b'CS'+bytes((theme,accent)), response=True)
                    if previous is None or name != previous[2]:
                        for offset in range(0,len(name),16):
                            await client.write_gatt_char(CHARACTERISTIC,b'CN'+struct.pack('<H',offset)+name[offset:offset+16],response=True)
                    await client.write_gatt_char(CHARACTERISTIC,b'CA',response=True)
                if previous is None or layout != previous[3]:
                    await client.write_gatt_char(CHARACTERISTIC,b'CL'+bytes((layout,)),response=True)
                if previous is None or brightness != previous[4]:
                    await client.write_gatt_char(CHARACTERISTIC,b'CB'+bytes((brightness,)),response=True)
                self.sent_profile = profile
            self.panel_wake.set()
            self.events.profile_applied.emit()
        except Exception as error:
            self.events.error.emit('屏幕样式未发送',str(error))

    def upgrade(self, path):
        def start():
            self.firmware_path = path
            self.wake.set()
        self.loop.call_soon_threadsafe(start)

    def start(self):
        self.thread.start()

    def run(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.wake = asyncio.Event()
        self.usage_wake = asyncio.Event()
        self.panel_wake = asyncio.Event()
        self.io = asyncio.Lock()
        self.task = self.loop.create_task(self.monitor())
        self.observer = self.loop.create_task(self.observe())
        self.usage_reader = self.loop.create_task(self.collect_usage())
        self.events.ready.emit()
        self.loop.run_forever()

    def refresh(self):
        def request():
            self.manual_requested=True
            self.usage_wake.set()
        self.loop.call_soon_threadsafe(request)

    def connect_code(self, code):
        asyncio.run_coroutine_threadsafe(self.pair_code(code), self.loop)

    async def pair_code(self, code):
        self.task.cancel()
        with suppress(asyncio.CancelledError): await self.task
        self.address=''
        self.events.connection.emit('配对中', '')
        try:
            identifier, pin = code[:6], code[6:]
            device = await BleakScanner.find_device_by_filter(
                lambda _, adv: adv.manufacturer_data.get(0xffff, b'')[:3].hex().upper()==identifier,
                timeout=15)
            if device is None:
                raise RuntimeError('未找到对应屏幕')
            if sys.platform=='darwin':
                # CoreBluetooth shows the system PIN sheet on authenticated GATT access.
                async with BleakClient(device,timeout=60) as client:
                    await asyncio.wait_for(client.read_gatt_char(CHARACTERISTIC),90)
            else:
                from pair_device import pair_with_pin
                await pair_with_pin(device.address,pin)
            self.address=device.address
            self.events.paired.emit(device.address,identifier)
        except Exception as error:
            self.events.error.emit('配对未完成',str(error))
            self.events.connection.emit('未配对','')
        self.task=self.loop.create_task(self.monitor())

    def forget(self):
        asyncio.run_coroutine_threadsafe(self.forget_current(),self.loop)

    async def forget_current(self):
        try:
            address=self.address
            if self.client and self.client.is_connected:
                async with self.io:
                    await self.client.write_gatt_char(CHARACTERISTIC,b'CF',response=True)
            self.task.cancel()
            with suppress(asyncio.CancelledError):await self.task
            if sys.platform=='win32':
                from pair_device import unpair
                await unpair(address)
            self.address=''
            self.events.paired.emit('','')
            self.task=self.loop.create_task(self.monitor())
        except Exception as error:
            self.events.error.emit('解除配对未完成',str(error))

    async def observe(self):
        auth_stamp=None
        while True:
            if not self.desk.active:
                path=(self.desk.pool_home() or CODEX_HOME)/'auth.json'
                try:stamp=(path,path.stat().st_mtime_ns)
                except FileNotFoundError:stamp=(path,None)
                if stamp!=auth_stamp:
                    auth_stamp=stamp
                    self.usage_wake.set()
            row=self.desk.live
            account={'id':row['workspace'],'user_id':row['user'],'name':row['name'],'email':row['email']} if row else None
            pool=self.desk.pool
            if account != self.account or pool!=self.task_pool:
                self.account = account
                self.task_pool=pool
                self.tasks = CodexTasks(self.desk.pool_home())
                self.snapshot = {'tasks': [], 'running': 0, 'waiting': 0, 'unread': 0}
                self.last_frame = None
                self.quota = None
                self.sent_quota = None
                self.usage_wake.set()
                self.quota_checked = 0
                self.events.tasks.emit(self.snapshot)
                self.events.account.emit(account)
                self.publish_quota()
                if self.client and self.client.is_connected and not self.upgrading:
                    async with self.io:
                        await self.client.write_gatt_char(CHARACTERISTIC,b'CC',response=True)
                self.wake.set()
            snapshot = (await asyncio.to_thread(self.tasks.snapshot, account) if account else
                        {'tasks': [], 'running': 0, 'waiting': 0, 'unread': 0})
            if pool!=self.desk.pool or (self.desk.live or {}).get('workspace')!=(account or {}).get('id') or (self.desk.live or {}).get('user')!=(account or {}).get('user_id'):
                continue
            if snapshot != self.snapshot:
                before = {t['id'] for t in self.snapshot['tasks'] if t['active']}
                after = {t['id'] for t in snapshot['tasks'] if t['active']}
                if before - after:
                    self.usage_wake.set()
                self.snapshot = snapshot
                self.events.tasks.emit(snapshot)
                self.panel_wake.set()
                self.wake.set()
            usage = self.tasks.latest_usage()
            if usage and datetime.fromisoformat(usage[0]).timestamp() > self.quota_checked:
                stamp, bucket = usage
                windows = [w for w in (bucket.get('primary'),bucket.get('secondary')) if w]
                if bucket.get('limit_id') == 'codex' and windows:
                    window = max(windows,key=lambda w:w['window_minutes'])
                    self.quota = {'remaining': round(100-window['used_percent']), 'reset': window['resets_at'],
                        'window_minutes': window['window_minutes'], 'resets': self.quota['resets'] if self.quota else None,
                        'identity':self.desk.active,'plan': bucket.get('plan_type') or '', 'synced_at': time.time(), 'address': self.address}
                    self.quota_checked = datetime.fromisoformat(stamp).timestamp()
                    for observed in windows:
                        left=100-observed['used_percent']
                        prior=next((w['remaining'] for w in (self.desk.live or {}).get('windows',[])
                                    if w['bucket']=='codex' and w['minutes']==observed['window_minutes']),None)
                        if prior is not None and (prior==0)!=(left==0):self.usage_wake.set()
                        self.desk.update_window(self.desk.active,dict(self.quota,remaining=left,
                            reset=observed['resets_at'],window_minutes=observed['window_minutes']))
                    self.events.updated.emit(self.quota)
                    self.wake.set()
            await asyncio.sleep(0.5)

    async def collect_usage(self):
        self.desk.emit()
        self.usage_wake.set()
        recheck=any(row.get('validation',{}).get('state')=='login' and 'rejected' not in row['validation']
                    for row in self.desk.state['accounts'].values())
        next_detail=0
        while True:
            try:
                await asyncio.wait_for(self.usage_wake.wait(),timeout=30)
            except TimeoutError:
                pass
            requested=self.usage_wake.is_set()
            self.usage_wake.clear()
            manual,self.manual_requested=self.manual_requested,False
            if manual:self.events.busy.emit(True)
            try:
                async with self.desk.lock:
                    detail=requested or time.monotonic()>=next_detail
                    async with self.desk.rpc() as rpc:
                        await self.desk.refresh(rpc,detail=detail)
                        if recheck:
                            recheck=False
                            await self.desk.verify(rpc)
                    if detail:
                        next_detail=time.monotonic()+300
                        for w in (self.desk.live or {}).get('windows',[]):
                            if w['bucket']=='codex' and w['remaining']==0 and w.get('reset'):
                                next_detail=min(next_detail,time.monotonic()+max(28,w['reset']-time.time()+1))
                        self.publish_quota()
            except Exception as error:
                self.events.stage.emit(str(error))
            finally:
                if manual:self.events.busy.emit(False)

    def set_device(self, address):
        asyncio.run_coroutine_threadsafe(self.switch_device(address), self.loop)

    async def switch_device(self, address):
        self.task.cancel()
        with suppress(asyncio.CancelledError):
            await self.task
        self.address = address
        self.task = self.loop.create_task(self.monitor())

    def scan(self):
        asyncio.run_coroutine_threadsafe(self.scan_devices(), self.loop)

    async def scan_devices(self):
        try:
            found = await BleakScanner.discover(timeout=6, return_adv=True)
            devices = [{'name': adv.local_name, 'address': device.address, 'rssi': adv.rssi}
                       for device, adv in found.values() if adv.local_name]
            devices.sort(key=lambda d: (not d['name'].startswith('CodexDesk'), -d['rssi']))
            self.events.devices.emit(devices)
        except Exception as error:
            self.events.error.emit('蓝牙搜索失败', str(error))
        finally:
            self.events.scanned.emit()

    async def wait(self, seconds):
        self.events.scheduled.emit(time.time() + seconds)
        try:
            await asyncio.wait_for(self.wake.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass
        self.wake.clear()

    async def sync(self, client):
        data = self.quota
        if data is None:
            return
        quota = (data['remaining'],255 if data['resets'] is None else min(254,data['resets']),
                 data['reset'],data['window_minutes'])
        if quota==self.sent_quota:
            return
        self.sequence=(self.sequence+1)&0xffff
        sequence=self.sequence
        packet=struct.pack('<2sBBIIH',b'CQ',*quota,sequence)
        async with self.io:
            await client.write_gatt_char(CHARACTERISTIC,packet,response=True)
            async with asyncio.timeout(15):
                while True:
                    await asyncio.sleep(0.2)
                    ack=PACKET.unpack(bytes(await client.read_gatt_char(CHARACTERISTIC)))
                    if ack[-1]==sequence and ack[4]&0x80:
                        break
        self.sent_quota=quota

    async def send_frame(self, client, frame):
        bitmap, kind, waiting, choices = frame
        if self.last_frame is not None:
            bitmap = bytes(a^b for a,b in zip(bitmap,self.last_frame[0]))
            kind |= 0x80
        packed = pack_bitmap(bitmap)
        self.sequence = (self.sequence+1) & 0xffff
        sequence = self.sequence
        async with self.io:
            await client.write_gatt_char(TASK_CHARACTERISTIC, struct.pack('<cHHBBB', b'B', sequence, len(packed), kind, waiting, choices), response=True)
            chunk = min(244, client.mtu_size-3)-3
            for offset in range(0, len(packed), chunk):
                await client.write_gatt_char(TASK_CHARACTERISTIC, b'D'+struct.pack('<H', offset)+packed[offset:offset+chunk], response=True)
            await client.write_gatt_char(TASK_CHARACTERISTIC, b'E', response=True)
            async with asyncio.timeout(15):
                while True:
                    ack_sequence, ready, _ = struct.unpack('<HBB', bytes(await client.read_gatt_char(TASK_CHARACTERISTIC)))
                    if ack_sequence == sequence and ready:
                        if ready != 1:
                            raise RuntimeError('屏幕任务帧传输不完整')
                        return
                    await asyncio.sleep(0.1)

    async def sync_panel(self, client, carousel):
        snapshot = self.snapshot
        alerts = int(any(t['completed_unread'] for t in snapshot['tasks'])) | (2 if snapshot['waiting'] else 0)
        deadline = carousel.deadline
        frame = carousel.frame(snapshot, time.monotonic())
        selected = carousel.selected if self.profile[3] else snapshot['tasks'][int(time.monotonic()/5)%len(snapshot['tasks'])] if snapshot['tasks'] else None
        model = render_model(selected)
        if self.profile[3] and frame != self.last_frame:
            started = time.monotonic()
            await self.send_frame(client, frame)
            if carousel.deadline != deadline:
                carousel.deadline += time.monotonic()-started
            self.last_frame = frame
        async with self.io:
            if alerts != self.sent_alerts:
                await client.write_gatt_char(CHARACTERISTIC,b'CE'+bytes((alerts,)),response=True)
                self.sent_alerts = alerts
            if model != self.sent_model:
                for offset in range(0,len(model),16):
                    if self.sent_model is None or model[offset:offset+16] != self.sent_model[offset:offset+16]:
                        await client.write_gatt_char(CHARACTERISTIC,b'CM'+struct.pack('<H',offset)+model[offset:offset+16],response=True)
                await client.write_gatt_char(CHARACTERISTIC,b'CZ',response=True)
                self.sent_model = model

    async def sync_initial(self, client, carousel):
        self.sent_profile = self.sent_quota = self.sent_model = self.sent_alerts = None
        self.last_frame = None
        async with initial_connection(client.address):
            async with self.io:
                await client.write_gatt_char(CHARACTERISTIC,b'CT'+struct.pack('<I',int(time.time())),response=True)
                await client.write_gatt_char(CHARACTERISTIC,b'CH',response=True)
                self.events.contact.emit(time.time())
            await self.sync(client)
            await self.apply_profile(client)
            if client.services.get_characteristic(TASK_CHARACTERISTIC):
                await self.sync_panel(client, carousel)
            await self.sync(client)

    async def task_updates(self, client, carousel):
        try:
            while client.is_connected:
                self.panel_wake.clear()
                await self.sync_panel(client, carousel)
                timeout = max(0.1,min(5,carousel.deadline-time.monotonic())) if self.profile[3] else 5
                try:
                    await asyncio.wait_for(self.panel_wake.wait(), timeout)
                except asyncio.TimeoutError:
                    pass
        except Exception as error:
            self.wake.set()
            self.events.error.emit('任务同步失败', str(error))
            raise

    async def monitor(self):
        while True:
            try:
                if not self.address:
                    self.events.connection.emit('未配对','')
                    await self.wait(3600)
                    continue
                self.events.connection.emit('正在连接', self.address)
                async with BleakClient(self.address, timeout=20,
                                       **({'winrt':{'use_cached_services':False}} if sys.platform=='win32' else {}),
                                       disconnected_callback=lambda _: self.loop.call_soon_threadsafe(self.wake.set)) as client:
                    self.client=client
                    self.events.connection.emit('已连接', self.address)
                    revision=bytes(await client.read_gatt_char(REVISION)).decode().rstrip('\0')
                    self.events.firmware.emit(revision)
                    if self.expected_revision:
                        if revision!=self.expected_revision:
                            raise RuntimeError(f'重启后固件版本为 {revision}')
                        self.expected_revision=None
                        self.upgrading=False
                        self.events.upgrade_done.emit(True,revision)
                    if self.firmware_path is None and version_tuple(revision)<(1,6,0):
                        self.events.connection.emit('请升级固件', self.address)
                        while client.is_connected and self.firmware_path is None:
                            await self.wait(3600)
                    carousel = TaskCarousel()
                    initialized_at = time.monotonic()
                    await self.sync_initial(client, carousel)
                    clock_at, heartbeat_at = initialized_at+3600, initialized_at+60
                    panel = self.loop.create_task(self.task_updates(client, carousel)) if client.services.get_characteristic(TASK_CHARACTERISTIC) else None
                    try:
                        while client.is_connected:
                            self.wake.clear()
                            if self.firmware_path:
                                if panel:
                                    panel.cancel()
                                    with suppress(asyncio.CancelledError): await panel
                                    panel=None
                                path,self.firmware_path=self.firmware_path,None
                                self.upgrading=True
                                self.expected_revision=Path(path).read_bytes()[12:28].split(b'\0')[0].decode()
                                async with self.io:
                                    await upload_firmware(client,path,self.events.upgrade_progress.emit)
                                break
                            if panel and panel.done():
                                panel.result()
                            if self.observer.done():
                                self.observer.result()
                            now = time.monotonic()
                            async with self.io:
                                if now >= clock_at:
                                    await client.write_gatt_char(CHARACTERISTIC,b'CT'+struct.pack('<I',int(time.time())),response=True)
                                    clock_at = now+3600
                                if now >= heartbeat_at:
                                    await client.write_gatt_char(CHARACTERISTIC,b'CH',response=True)
                                    heartbeat_at = now+60
                                    self.events.contact.emit(time.time())
                            await self.sync(client)
                            if self.firmware_path is None:
                                delay = min(heartbeat_at,clock_at)-time.monotonic()
                                await self.wait(max(0.1,delay))
                    finally:
                        if panel:
                            panel.cancel()
                            with suppress(asyncio.CancelledError): await panel
                        self.client=None
            except Exception as error:
                if self.upgrading and self.expected_revision:
                    self.upgrading=False
                    self.expected_revision=None
                    self.events.upgrade_done.emit(False,str(error))
                self.events.connection.emit('离线', self.address)
                self.events.error.emit('同步未完成，稍后重试', str(error))
                await self.wait(10)

    async def close(self):
        self.observer.cancel()
        self.usage_reader.cancel()
        self.task.cancel()
        with suppress(asyncio.CancelledError):
            await self.observer
        with suppress(asyncio.CancelledError):
            await self.usage_reader
        with suppress(asyncio.CancelledError):
            await self.task
        await self.desk.stop_runner()
        pending=[task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending,return_exceptions=True)

    def stop(self):
        async def shutdown():
            try:
                await self.close()
            finally:
                self.loop.call_soon(self.loop.stop)
                self.events.stopped.emit()
        asyncio.run_coroutine_threadsafe(shutdown(),self.loop)

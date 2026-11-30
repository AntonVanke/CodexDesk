import asyncio
import copy
from contextlib import asynccontextmanager, nullcontext
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import uuid

from native_codex import RPC, RPCError, account_owner_id, close_desktop, desktop_account_matches, desktop_owner, open_desktop, preferred_thread
from account import CODEX_HOME, read_account
from quota_policy import reset_snapshot, reset_detected


def roots_key(roots):
    return tuple(sorted({os.path.normcase(os.path.abspath(r['path'])) for r in roots}))


def copy_login(source,target):
    if source==target:return
    target.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (source/'auth.json').open('rb') as incoming:
        fd,name=tempfile.mkstemp(dir=target)
        temp=Path(name)
        try:
            with os.fdopen(fd,'wb') as outgoing:
                shutil.copyfileobj(incoming,outgoing)
                outgoing.flush()
                os.fsync(outgoing.fileno())
            temp.replace(target/'auth.json')
        finally:
            temp.unlink(missing_ok=True)


def membership(result):
    profiles = {}
    active = None
    for session in result['sessions']:
        for workspace in session['workspaces']:
            wid = workspace['accountId']
            key = (session.get('userId') or session['sessionId']) + '/' + wid
            profiles[key] = dict(key=key, session=session['sessionId'], workspace=wid,
                user=session.get('userId'), name=session.get('displayName') or session.get('email') or 'Codex',
                email=session.get('email') or '', space=workspace.get('name') or ('个人空间' if workspace.get('kind')=='personal' else '工作区'))
            if session['sessionId']==result['activeSessionId'] and wid==session.get('selectedWorkspaceAccountId'):
                active=key
    return active, profiles


async def identities(rpc):
    return membership(await rpc.call('accountSession/list',{'refreshWorkspaceMetadata':False}))


async def quota_details(rpc, profile):
    who=await rpc.call('account/read')
    if not who.get('account'):
        raise RPCError('401 · 需要登录')
    result=await rpc.call('account/rateLimits/read')
    routed=(who.get('workspaceRouting') or {}).get('chatgptAccountId')
    if any(value and value!=profile['workspace'] for value in (routed,result.get('accountId'))) or (
            who.get('userId') and profile['user'] and who['userId']!=profile['user']):
        raise RuntimeError('账号已变化，请重新刷新')
    buckets=result.get('rateLimitsByLimitId') or {'codex':result.get('rateLimits') or {}}
    windows=[]
    for name,bucket in buckets.items():
        for slot in ('primary','secondary'):
            win=bucket.get(slot)
            if win and win.get('usedPercent') is not None:
                windows.append(dict(bucket=name, slot=slot, minutes=win.get('windowDurationMins'),
                    remaining=round(100-win['usedPercent']), reset=win.get('resetsAt')))
    cards=result.get('rateLimitResetCredits') or {}
    details=dict(plan=(who.get('account') or {}).get('planType'),windows=windows,allowed=result.get('ordinaryUsageAllowed'),
                 available=cards.get('availableCount'),credits=cards.get('credits') or [],updated=time.time())
    local=await asyncio.to_thread(read_account,getattr(rpc,'home',None))
    if local and (local['id'],local['user_id'])==(profile['workspace'],profile['user']):
        details.update(subscriptionUntil=local.get('subscriptionUntil'),subscriptionChecked=local.get('subscriptionChecked'))
    return details


class HandoffWriter:
    def __init__(self,client):
        self.client=client
        self.events=client.handoff_events=asyncio.Queue()
        self.thread=None
        self.turn=None

    async def start_turn(self,tid,message_id,text):
        try:
            result=await self.client.call('turn/start',dict(threadId=tid,clientUserMessageId=message_id,
                input=[{'type':'text','text':text}]))
        except TimeoutError:
            thread=(await self.client.call('thread/read',{'threadId':tid}))['thread']
            if thread['status']['type']=='active':self.thread=tid
            raise
        self.thread,self.turn=tid,result['turn']['id']

    async def finish(self):
        try:
            while (event:=await self.events.get()) is not None:
                if event['threadId']==self.thread and (self.turn is None or event['turn']['id']==self.turn):
                    break
        finally:
            await self.client.__aexit__(None,None,None)


class Workspace:
    def __init__(self, root, notify, progress, requests, after_activation=None):
        self.root=Path(root)
        self.path=self.root/'workspace.json'
        self.state=json.loads(self.path.read_bytes()) if self.path.exists() else {'accounts':{},'jobs':[]}
        self.pools=self.state.setdefault('pools',{'default':{'name':'待登录','members':[]}})
        self.pool=self.state.get('activePool','default')
        self.shared=self.state.get('sharedDesktop',False)
        transition=self.state.get('poolTransition')
        if transition:
            login=read_account()
            actual=(login['user_id']+'/'+login['id']) if login else None
            if actual and actual==transition['account']:
                self.pool=self.state['activePool']=transition['target']
                self.shared=self.state['sharedDesktop']=True
                handoff=transition.get('handoff')
                if handoff and handoff['items']:self.state['jobs'].append(handoff)
            self.state.pop('poolTransition')
            self.save()
        self.removed=self.state.setdefault('removedAccounts',{})
        for pid,slot in self.pools.items():
            if 'loginAccount' in slot:continue
            members=slot['members']
            key=members[0] if len(members)==1 else None
            profile=self.state['accounts'].get(key) or self.removed.get(key)
            if members and not profile:
                login=read_account(self.pool_home(pid))
                if login:
                    key=login['user_id']+'/'+login['id']
                    profile=self.state['accounts'].get(key) or login
            slot.update(loginAccount=key,name=(profile or {}).get('name') or (profile or {}).get('email') or '待登录')
        self.active=None
        self.sessions={}
        self.focus_thread=None
        self.checked=False
        self.live=None
        self.notify=notify
        self.progress=progress
        self.requests=requests
        self.lock=asyncio.Lock()
        self.writers={}
        self.current_tasks=lambda profile: []
        self.activation_task=None
        self.after_activation=after_activation
        for entry in self.state.get('quotaCycles',{}).values():
            event=entry.get('event')
            if event and event['status']=='sending':event['status']='uncertain'

    def save(self):
        self.root.mkdir(parents=True,exist_ok=True)
        tmp=self.path.with_suffix('.tmp')
        with tmp.open('w',encoding='utf8') as f:
            json.dump(self.state,f,ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp,self.path)

    def saved_home(self,key):
        return self.root/'pools'/('default' if key=='default' else str(uuid.UUID(key)))/'home'

    def pool_home(self,pool=None):
        key=self.pool if pool is None else pool
        if key==(self.pool if self.shared else 'default'):return None
        return self.saved_home(key)

    def rpc(self,*args,pool=None):
        home=self.pool_home(pool)
        return RPC(*args,home=home) if home else RPC(*args)

    def create_pool(self,*,expected=None):
        for pid,slot in self.pools.items():
            if pid!=self.pool and slot.get('firstLogin') and not slot['members'] and slot.get('expected')==expected:
                return pid
        key=str(uuid.uuid4())
        home=self.pool_home(key)
        home.mkdir(mode=0o700,parents=True)
        (home/'config.toml').write_text('cli_auth_credentials_store = "file"\n',encoding='utf8')
        self.pools[key]={'name':'待登录','loginAccount':None,'members':[],'firstLogin':True}
        if expected:self.pools[key]['expected']=expected
        self.save()
        self.emit()
        return key

    def update_slot(self,pid,active,sessions):
        slot=self.pools[pid]
        fields=dict(members=sorted(sessions),loginAccount=active,name=sessions[active]['name'] if active else '待登录')
        if all(slot.get(k)==v for k,v in fields.items()):return False
        slot.update(fields)
        return True

    async def add_slot(self,show_link):
        self.root.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='login-',dir=self.root) as folder:
            home=Path(folder)
            (home/'config.toml').write_text('cli_auth_credentials_store = "file"\n',encoding='utf8')
            async with RPC(home=home) as client:
                result=await client.call('account/login/start',{'type':'chatgpt'})
                await client.login(result,show_link)
                active,sessions=await identities(client)
                if not active:raise RuntimeError('账号槽尚未完成登录')
                try:
                    quota=await quota_details(client,sessions[active])
                except (RPCError,ConnectionError,TimeoutError):
                    quota=None
            async with self.lock:
                pid=self.create_pool()
                copy_login(home,self.saved_home(pid))
                self.update_slot(pid,active,sessions)
                self.pools[pid].pop('firstLogin',None)
                accounts=self.state['accounts']
                if active not in accounts:accounts[active]=self.removed.pop(active,{})
                row=accounts[active]
                row.update(sessions[active],validation={'state':'present','at':time.time()})
                if quota:row.update(quota,validation={'state':'online','at':quota['updated']})
                self.save()
                self.emit()

    def other_pool(self,key):
        return next((pid for pid,p in self.pools.items() if pid!=self.pool and key in p['members']),None)

    def view(self):
        accounts=copy.deepcopy(self.state['accounts'])
        if self.active and self.live:
            accounts.setdefault(self.active,{}).update(self.live)
        for key,row in accounts.items():
            row['recorded']=key in self.state['accounts']
            elsewhere=self.other_pool(key)
            row['pool']=self.pool if key in self.sessions else elsewhere
            row['signed']=True if elsewhere else key in self.sessions if self.checked else None
            validation=row.get('validation',{})
            if row['signed'] and validation.get('state')=='login' and not validation.get('rejected'):
                row['validation']=dict(validation,state='present')
        jobs=[{k:v for k,v in job.items() if k!='items'} | {'items':[
            {k:v for k,v in item.items() if k in ('title','status','original','target','recipient','wait','reason','question','summary','messageId')}
            for item in job['items']]} for job in self.state['jobs'] if job['source']==self.active or self.shares_handoff(job,self.active)]
        for key,row in accounts.items():
            event=self.state.get('quotaCycles',{}).get(key,{}).get('event')
            if event:row['resetActivation']={'status':event['status'],'at':event['at']}
        owner=desktop_owner()
        window_account=next((key for key,row in accounts.items() if account_owner_id(row)==owner),None) if owner else None
        return {'active':self.active,'windowAccount':window_account,'accounts':accounts,'jobs':jobs,'activePool':self.pool,
                'pools':{k:p['name'] for k,p in self.pools.items()},'autoActivate':self.state.get('autoActivate',True),
                'pending':next((j['target'] for j in self.state['jobs'] if not j.get('finished')),None)}

    def update_window(self,key,detail):
        if not key or key!=self.active or not self.live:return
        for window in self.live.get('windows',[]):
            if window['bucket']=='codex' and window['minutes']==detail['window_minutes']:
                if (window['remaining'],window['reset'])==(detail['remaining'],detail['reset']):return
                window.update(remaining=detail['remaining'],reset=detail['reset'])
                self.live['updated']=detail['synced_at']
                stored=self.state['accounts'].get(key)
                if stored is not None:
                    stored.update(windows=self.live['windows'],updated=self.live['updated'])
                    self.save()
                self.emit()
                break

    def emit(self):
        self.notify(self.view())

    async def refresh(self, rpc, record=False, detail=True,expected=None):
        active,sessions=await identities(rpc)
        if record and expected is not None and expected!=active:
            raise RuntimeError('当前账号已变化，请重新选择')
        changed=active!=self.active
        self.sessions=sessions
        pool=self.pools[self.pool]
        if self.update_slot(self.pool,active,sessions):
            self.save()
        if active and pool.get('firstLogin') and (not pool.get('expected') or pool['expected']==active):
            pool.pop('firstLogin')
            pool.pop('expected',None)
            record=True
        self.checked=True
        self.active=active
        self.live=(dict(sessions[active]) if changed or not self.live else self.live|sessions[active]) if active else None
        if not active:
            self.emit()
            return
        accounts=self.state['accounts']
        if record:
            if active not in accounts:
                accounts[active]=self.removed.pop(active,{})
        if changed and active in accounts and accounts[active].get('validation',{}).get('state')=='login':
            accounts[active]['validation']={'state':'present','at':time.time()}
        for key in sessions.keys() & accounts.keys():
            accounts[key].update(sessions[key])
        if active in accounts:
            accounts[active].update(self.live)
            if changed or record:self.save()
        self.emit()
        if detail or changed:
            quota=await quota_details(rpc,self.live)
            if (await identities(rpc))[0]!=active:
                raise RuntimeError('刷新期间账号已变化')
            self.live.update(quota)
            self.live['validation']={'state':'online','at':quota['updated']}
            if active in accounts:
                accounts[active].update(quota,validation=self.live['validation'])
                self.save()
            self.observe_reset(active,quota)
            self.emit()
            if changed or record:
                await self.projects(rpc)

    def set_auto_activate(self,enabled):
        self.state['autoActivate']=enabled
        if not enabled:
            for entry in self.state.get('quotaCycles',{}).values():
                if entry.get('event',{}).get('status')=='pending':entry['event']['status']='skipped'
        self.save()
        self.emit()

    def observe_reset(self,key,quota):
        entry=self.state.setdefault('quotaCycles',{}).setdefault(key,{})
        previous=entry.get('snapshot')
        snapshot=reset_snapshot(quota)
        event=entry.get('event')
        if previous!=snapshot:
            if self.state.get('autoActivate',True) and reset_detected(previous,snapshot,quota['updated']):
                same_window=event and event.get('windows')=={k:v[1] for k,v in snapshot['windows'].items()}
                late_receipt=same_window and previous['allowed']==snapshot['allowed'] and previous['windows']==snapshot['windows']
                if not late_receipt and not (event and event['status']=='pending'):
                    event=entry['event']=dict(id=str(uuid.uuid4()),at=quota['updated'],status='pending',
                        windows={k:v[1] for k,v in snapshot['windows'].items()})
            if snapshot['allowed'] is None and previous:snapshot['allowed']=previous['allowed']
            entry['snapshot']=snapshot
            self.save()
        if (event and event['status']=='pending' and quota.get('allowed') is True and
                all(v[0]>0 for v in snapshot['windows'].values()) and self.state.get('autoActivate',True)
                and (not self.activation_task or self.activation_task.done())):
            self.activation_task=asyncio.create_task(self.activate_reset(key,event))

    async def activate_reset(self,key,event):
        try:
            async with self.rpc() as rpc:
                async with self.lock:
                    if (self.active!=key or event['status']!='pending' or not self.state.get('autoActivate',True)
                            or (await identities(rpc))[0]!=key):return
                    folder=self.root/'activation'
                    folder.mkdir(parents=True,exist_ok=True)
                    result=await rpc.call('thread/start',dict(cwd=str(folder),ephemeral=True,sandbox='read-only',
                                          approvalPolicy='never',developerInstructions='只回复 OK，无需使用任何工具。'))
                    thread=result['thread']['id']
                    if (await identities(rpc))[0]!=key:return
                    finished=rpc.watch_turn(thread)
                    event['status']='sending'
                    self.save()
                    self.emit()
                    result=await rpc.call('turn/start',dict(threadId=thread,clientUserMessageId=event['id'],
                                          input=[{'type':'text','text':'请只回复 OK。'}]))
                    event['status']='submitted'
                    self.save()
                turn=await asyncio.wait_for(finished,120)
                event['status']='done' if turn['id']==result['turn']['id'] and turn['status']=='completed' else 'failed'
        except RPCError:
            if event['status']=='pending':return
            event['status']='failed'
        except (OSError,RuntimeError,TimeoutError):
            if event['status']=='pending':return
            event['status']='uncertain' if event['status']=='sending' else 'submitted'
        finally:
            self.save()
            self.emit()
            if self.after_activation and event['status'] in ('submitted','done'):self.after_activation()

    async def owned_threads(self,rpc):
        return {t['id']:t for t in await rpc.pages('thread/list',currentAccountOnly=True,archived=False)
                if not t.get('attachedToThreadId')}

    async def projects(self,rpc):
        active=self.active
        if not active or (await identities(rpc))[0]!=active:
            raise RuntimeError('当前账号已变化')
        row=self.state['accounts'].get(active,self.live)
        projects=await rpc.pages('project/list')
        owned=await self.owned_threads(rpc)
        index={roots_key(p['roots']):p for p in projects if p.get('roots')}
        changes=[]
        for peer in self.state['accounts'].values():
            for other in peer.get('projects',[]):
                roots=other['roots']
                ident=roots_key(roots)
                if not ident or not all(Path(p).is_dir() for p in ident):
                    continue
                matches=[t for t in other.get('threads',[]) if t in owned]
                if ident not in index:
                    if (await identities(rpc))[0]!=active:raise RuntimeError('项目同步期间账号已变化')
                    token=hashlib.sha256(json.dumps([active,ident]).encode()).hexdigest()
                    res=await rpc.call('project/import',dict(idempotencyKey=token,name=other['name'],roots=roots,threads=[t for t in matches if not owned[t].get('projectId')]))
                    index[ident]=res['project']
                    changes.append('项目 · '+other['name'])
                for tid in matches:
                    thread=owned[tid]
                    if not thread.get('projectId'):
                        if (await identities(rpc))[0]!=active:raise RuntimeError('项目同步期间账号已变化')
                        await rpc.call('thread/metadata/update',{'threadId':tid,'projectId':index[ident]['id']})
                        thread['projectId']=index[ident]['id']
                        changes.append('对话 · '+(thread.get('name') or tid))
        catalog=[]
        for ident,p in index.items():
            catalog.append(dict(name=p['name'],id=p['id'],roots=p['roots'],threads=[
                t['id'] for t in owned.values() if t.get('projectId')==p['id'] or
                (not t.get('projectId') and os.path.normcase(os.path.abspath(t['cwd'])) in ident)]))
        if (await identities(rpc))[0]!=active:
            raise RuntimeError('项目读取期间账号已变化')
        row['projects']=catalog
        row['projectChanges']=changes
        self.live.update(projects=catalog,projectChanges=changes)
        if active in self.state['accounts']:
            self.save()
        self.emit()

    async def configure(self,key,group,expiry):
        if expiry:
            date.fromisoformat(expiry)
        row=self.state['accounts'][key]
        row.update(group=group.strip(),expiry=expiry)
        if self.active==key and self.live:
            self.live.update(group=row['group'],expiry=expiry)
        self.save()
        self.emit()

    def remove(self,key):
        if any(not j.get('finished') and key in (j['source'],j['target']) for j in self.state['jobs']):
            raise RuntimeError('请先完成或结束此账号的交接')
        self.removed[key]=self.state['accounts'].pop(key)
        if key==self.active and self.live:
            self.live={k:v for k,v in self.live.items() if k not in ('group','expiry','validation')}
        self.save()
        self.emit()

    async def verify(self,rpc):
        accounts=self.state['accounts']
        checked=time.time()
        results={}
        async def inspect(client,pid):
            active,sessions=membership(await client.call('accountSession/list',{'refreshWorkspaceMetadata':True}))
            self.update_slot(pid,active,sessions)
            if pid==self.pool:
                self.sessions=sessions
                self.checked=True
            for key in accounts.keys() & sessions.keys():results.setdefault(key,'present')
            if active in accounts:
                try:
                    quota=await quota_details(client,sessions[active])
                    if (await identities(client))[0]!=active:
                        raise RuntimeError('账号已变化')
                except (RPCError,ConnectionError,TimeoutError,RuntimeError) as error:
                    if results.get(active)!='online':
                        results[active]='login' if any(v in str(error).lower() for v in ('401','unauthorized','invalid_grant','token_revoked')) else 'unknown'
                else:
                    results[active]='online'
                    accounts[active].update(quota)
                    if pid==self.pool and self.active==active and self.live:
                        self.live.update(quota)
                        self.observe_reset(active,quota)
        for pid,pool in self.pools.items():
            try:
                if pid==self.pool:await inspect(rpc,pid)
                else:
                    async with self.rpc(pool=pid) as client:await inspect(client,pid)
            except (RPCError,OSError,TimeoutError,RuntimeError):
                for key in pool['members']:results.setdefault(key,'unknown')
        for key,row in accounts.items():
            status=results.get(key,'unknown')
            row['validation']={'state':status,'at':checked,'rejected':status=='login'}
            if key==self.active and self.live:self.live['validation']=row['validation']
        self.save()
        self.emit()

    async def capture(self,rpc,source):
        owned=await self.owned_threads(rpc)
        local={t['id']:t for t in await asyncio.to_thread(self.current_tasks,self.sessions[source]) if t['active'] or t.get('questions')}
        for (key,tid),(writer,task) in list(self.writers.items()):
            if key==source and tid in owned and not task.done():
                try:
                    owned[tid]=(await writer.client.call('thread/read',{'threadId':tid}))['thread']
                except ConnectionError:
                    pass
        items=[]
        for tid,t in owned.items():
            flags=(t.get('status') or {}).get('activeFlags',[])
            if tid not in local and (t.get('status') or {}).get('type')!='active':
                continue
            history=(await rpc.call('thread/turns/list',{'threadId':tid,'limit':3,'sortDirection':'desc','itemsView':'full'}))['data']
            recent=history[0] if history else {}
            info=local.get(tid,{})
            questions=[q['text'] for q in info.get('questions',[])]
            wait=bool(flags or questions)
            notes=[]
            unknown=bool(info.get('unsettled'))
            for turn in reversed(history):
                for item in turn.get('items',[]):
                    kind=item['type']
                    if kind=='userMessage':
                        msg=' '.join(p.get('text','') for p in item['content'] if p['type']=='text')
                        if msg and not msg.startswith(('<environment_context>', '# AGENTS.md','<permissions')):
                            notes.append('用户请求：'+msg[:1800])
                    elif kind in ('agentMessage','plan') and item.get('text'):
                        notes.append('进展：'+item['text'][:1300])
                    elif kind in ('commandExecution','fileChange','mcpToolCall','dynamicToolCall') and turn is recent:
                        status=item.get('status')
                        if status in ('inProgress','pending','running',None):
                            unknown=True
                        elif kind=='fileChange':
                            notes.append('已记录的文件变更：'+', '.join(x.get('path','') for x in item.get('changes',[]))[:600])
                        elif kind=='commandExecution':
                            notes.append('已结束命令，退出码 '+str(item.get('exitCode')))
            title=t.get('name') or t.get('preview') or info.get('title') or tid
            goal=(await rpc.call('thread/goal/get',{'threadId':tid})).get('goal')
            text='项目：'+t['cwd']+'\n任务：'+title[:400]
            if goal:text+='\n目标：'+goal['objective'][:2000]
            if notes:text+='\n'+'\n'.join(notes[-7:])
            if questions:text+='\n待答：'+'；'.join(questions)
            items.append(dict(original=tid,cwd=t['cwd'],title=title[:160],summary=text,
                turn=recent.get('id'),wait=wait or unknown,question='；'.join(questions),
                reason='等待确认外部操作结果' if unknown else '等待审批或回答' if wait else '',
                status='saved',messageId=str(uuid.uuid4())))
        focus=await asyncio.to_thread(preferred_thread,self.sessions[source],owned,items)
        if focus:self.state.setdefault('lastThreads',{})[source]=focus
        return items,focus

    def shares_handoff(self,job,key):
        if not key or job['target']!=key:return False
        accounts=self.state['accounts']
        source_group=accounts.get(job['source'],{}).get('group') or ''
        target_group=accounts.get(key,{}).get('group') or ''
        return source_group==target_group and bool(source_group or job.get('continueOnSwitch'))

    def return_thread(self,source,key,tid):
        return next((i['original'] for j in reversed(self.state['jobs']) if j['source']==key and j['target']==source
                     for i in j['items'] if i.get('target')==tid and i.get('recipient')==source),None)

    async def restore_focus(self,rpc,key,job):
        focus=job.get('focus')
        match=next((i for i in job['items'] if focus and i['original']==focus and i.get('recipient')==key),{})
        tid=match.get('target')
        if not tid:
            previous=self.state.get('lastThreads',{}).get(key)
            choices=[t for t in (self.return_thread(job['source'],key,focus) if focus else None,focus,previous) if t]
            if choices:
                visible=await rpc.call('thread/list',{'includedThreadIds':choices,'currentAccountOnly':True})
                allowed={t['id'] for t in visible['data']}
                tid=next((t for t in choices if t in allowed),None)
        self.focus_thread=(key,tid) if tid else None

    @asynccontextmanager
    async def restarting_desktop(self,legacy_home=None):
        self.progress('正在退出 Codex')
        if legacy_home is not None:await close_desktop(legacy_home)
        await close_desktop()
        try:
            yield
        finally:
            self.progress('正在重新打开 Codex')
            await open_desktop()

    async def load_current_window(self,profile):
        if desktop_account_matches(profile) is True:
            await open_desktop()
        else:
            async with self.restarting_desktop():pass

    async def switch(self,rpc,key):
        pending=next((j for j in self.state['jobs'] if not j.get('finished')),None)
        source,profiles=await identities(rpc)
        if not pending and self.pool_home() is not None and key in profiles:
            await self.switch_pool(rpc,self.pool,key)
            return
        if not pending and key not in profiles and (pool:=self.other_pool(key)):
            await self.switch_pool(rpc,pool,key)
            return
        if pending:
            if pending['target']!=key or source not in (key,pending['source']):
                raise RuntimeError('请先完成上次账号切换')
            job=pending
        else:
            if key==source:
                await self.load_current_window(profiles[key])
                return
            if key not in profiles:raise RuntimeError('请先在 Codex 登录该账号')
            self.progress('保存对话')
            await self.refresh(rpc,detail=False)
            items,focus=await self.capture(rpc,source) if source else ([],None)
            job=dict(source=source,target=key,items=items,focus=focus,continueOnSwitch=True,phase='saved',finished=False)
            job['sourcePool']=job['targetPool']=self.pool
            self.state['jobs'].append(job)
            self.save()
        restart=source!=key or job['phase']!='opened'
        if restart:
            await self.stop_runner()
        async with self.restarting_desktop() if restart else nullcontext():
            if source!=key:
                self.progress('切换账号')
                result=await rpc.call('accountSession/switch',dict(sessionId=profiles[key]['session'],
                                       accountId=profiles[key]['workspace'],allowBrowserLogin=True))
                if 'authUrl' in result:await rpc.login(result)
                if (await identities(rpc))[0]!=key:
                    raise RuntimeError('Codex 未切换到目标账号')
                job['phase']='switched'
                self.save()
            self.progress('恢复对话')
            await self.refresh(rpc)
            if not self.live.get('projects'):await self.projects(rpc)
            await self.restore_items(rpc,key,job)
            await self.restore_focus(rpc,key,job)
        job.update(phase='done',finished=True)
        self.save()
        self.emit()

    async def restore_items(self,rpc,key,job):
        for previous in self.state['jobs']:
            same=previous['source']==key and previous.get('sourcePool','default')==self.pool
            if not same and previous.get('targetPool','default')!=self.pool:continue
            for item in previous['items']:
                if item['status'] not in ('saved','held','starting','submitting','prepared'):
                    continue
                if not same and not self.shares_handoff(previous,key):
                    if previous is job:item['status']='held'
                    continue
                if item.get('recipient') and item['recipient']!=key:
                    continue
                await self.resume_item(rpc,key,item,previous['source'])

    async def login_pool(self,rpc,key):
        if key not in self.state['accounts']:raise ValueError('请选择已记录账号')
        pool=self.create_pool(expected=key)
        await self.switch_pool(rpc,pool)

    async def switch_pool(self,rpc,target,expected=None):
        if target not in self.pools:raise ValueError('账号槽不存在')
        if target==self.pool and self.pool_home() is None:
            source,profiles=await identities(rpc)
            if source:await self.load_current_window(profiles[source])
            else:await open_desktop()
            return
        if any(not j.get('finished') for j in self.state['jobs']):raise RuntimeError('请先完成或结束当前账号交接')
        old=self.pool
        expected=expected or self.pools[target].get('expected')
        source_home=self.pool_home()
        target_home=self.pool_home(target)
        source,_=await identities(rpc)
        items,focus=[],None
        if source and (old!=target or (expected and source!=expected)):
            await self.refresh(rpc,record=True,detail=False,expected=source)
            self.progress('保存对话')
            items,focus=await self.capture(rpc,source)
        job=dict(source=source,target=expected,sourcePool=old,targetPool=target,items=items,focus=focus,
                 continueOnSwitch=True,phase='switched',finished=False)
        transition={'target':target,'account':None,'handoff':job}
        if items:
            self.state['poolTransition']=transition
            self.save()
        await self.stop_runner()
        async with self.restarting_desktop(source_home), self.rpc(pool=target) as next_rpc:
            active,sessions=await identities(next_rpc)
            if not active or (expected and expected not in sessions):
                self.progress('在浏览器登录目标账号')
                result=await next_rpc.call('account/login/start',{'type':'chatgpt'})
                await next_rpc.login(result)
                active,sessions=await identities(next_rpc)
            if expected and active!=expected and expected in sessions:
                profile=sessions[expected]
                result=await next_rpc.call('accountSession/switch',dict(sessionId=profile['session'],accountId=profile['workspace'],allowBrowserLogin=True))
                if 'authUrl' in result:await next_rpc.login(result)
                active,sessions=await identities(next_rpc)
            if not active or (expected and active!=expected):raise RuntimeError('登录账号与所选账号不符')
            if target_home and not self.pools[target].get('historyImported'):
                legacy_threads=await self.owned_threads(next_rpc)
            else:
                legacy_threads={}
            job['target']=active
            self.update_slot(target,active,sessions)
            previous=None
            if target_home:
                login=read_account(target_home)
                if not login or login['user_id']+'/'+login['id']!=active:
                    raise RuntimeError('目标账号槽没有可用于桌面的本机登录')
                # The shared desktop always keeps its original project, thread and Electron stores.
                if (CODEX_HOME/'auth.json').is_file():
                    previous=old if source_home is None else 'default'
                    if source_home is None and source:
                        local=read_account(CODEX_HOME)
                        if not local or local['user_id']+'/'+local['id']!=source:
                            raise RuntimeError('当前工作区已更换登录，请重新选择账号')
                    copy_login(CODEX_HOME,self.saved_home(previous))
                elif source_home is None and source:
                    raise RuntimeError('当前 Codex 登录保存在系统钥匙串中，请在 Codex 内切换账号')
            self.progress('切换账号槽')
            transition['account']=active
            self.state['poolTransition']=transition
            self.save()
            was_shared=self.shared
            try:
                if target_home:copy_login(target_home,CODEX_HOME)
                self.pool,self.shared=target,True
                async with self.rpc() as check:
                    if (await identities(check))[0]!=active:raise RuntimeError('Codex 主工作区尚未载入目标登录')
            except BaseException:
                self.pool,self.shared=old,was_shared
                if previous is not None:copy_login(self.saved_home(previous),CODEX_HOME)
                self.state.pop('poolTransition')
                self.save()
                raise
            self.state.update(activePool=target,sharedDesktop=True)
            self.state.pop('poolTransition')
            if items:self.state['jobs'].append(job)
            self.active=self.live=None
            self.sessions={}
            self.checked=False
            self.save()
            if legacy_threads:
                async with self.rpc() as importer:
                    existing=await self.owned_threads(importer)
                    for tid,t in legacy_threads.items():
                        path=t.get('path')
                        if tid not in existing and path and Path(path).is_file():
                            await importer.call('thread/resume',{'threadId':tid,'path':path})
            self.pools[target]['historyImported']=True
            async with self.rpc() as desktop:
                await self.refresh(desktop,record=True,expected=active)
                await self.restore_items(desktop,active,job)
                await self.restore_focus(desktop,active,job)
            job.update(phase='done',finished=True)
            self.save()
            self.emit()

    async def cancel(self,rpc):
        job=next((j for j in self.state['jobs'] if not j.get('finished')),None)
        if not job:return
        for item in job['items']:
            if item['status'] in ('saved','starting','submitting','prepared'):
                item.update(status='review',reason='已结束交接，请在原对话核对进度')
        job.update(phase='cancelled',finished=True)
        self.save()
        self.emit()

    async def resume_item(self,rpc,key,item,source=None):
        if (await identities(rpc))[0]!=key:raise RuntimeError('接续期间账号已变化')
        async with self.handoff_writer(key) as writer:
            await self.restore_item(rpc,key,item,source,writer)

    async def restore_item(self,rpc,key,item,source,writer):
        run=writer.client
        item['recipient']=key
        new_thread=None
        if not item.get('target'):
            returning=self.return_thread(source,key,item['original']) if source!=key else None
            choices=[t for t in (returning,item['original']) if t]
            visible=await rpc.call('thread/list',{'includedThreadIds':choices,'currentAccountOnly':True})
            allowed={t['id'] for t in visible['data']}
            existing=next((t for t in choices if t in allowed),None)
            if not item.get('copy') and existing:
                item['target']=existing
            elif not item.get('copy') and item['status']!='starting':
                item['target']=item['original']
            else:
                if item['wait']:
                    item['status']='waiting'
                    self.save()
                    return
                if item['status']=='starting':
                    item.update(status='review',reason='创建期间中断，请核对目标账号的对话')
                    self.save()
                    return
                item['status']='starting'
                self.save()
                params={'cwd':item['cwd']}
                for p in self.live.get('projects',[]):
                    if os.path.normcase(os.path.abspath(item['cwd'])) in roots_key(p['roots']):
                        params['projectId']=p['id']
                        break
                new_thread=(await run.call('thread/start',params))['thread']
                item['target']=new_thread['id']
            item['status']='prepared'
            self.save()
        tid=item['target']
        if (key,tid) in self.writers:
            item['status']='resumed'
            self.save()
            return
        if item['status']=='submitting':
            turns=(await run.call('thread/turns/list',{'threadId':tid,'limit':4,'sortDirection':'desc','itemsView':'full'}))['data']
            seen=any(i.get('clientId')==item['messageId'] for t in turns for i in t['items'])
            item.update(status='resumed' if seen else 'review',reason='' if seen else '发送期间中断，请核对最后一轮')
            self.save()
            return
        try:
            thread=new_thread or (await run.call('thread/resume',{'threadId':tid}))['thread']
        except RPCError as error:
            if tid!=item['original'] or not any(word in str(error).lower() for word in ('not found','no rollout found','not authorized','forbidden','access denied','permission denied')):
                raise
            item.pop('target')
            item['copy']=True
            self.save()
            return await self.restore_item(rpc,key,item,source,writer)
        if (thread.get('status') or {}).get('type')=='active':
            writer.thread=tid
            writer.turn=next((t['id'] for t in reversed(thread.get('turns') or []) if t['status']=='inProgress'),None)
            item['status']='waiting' if item['wait'] else 'resumed'
        elif item['wait']:
            item['status']='waiting'
        else:
            recent=thread.get('turns') or []
            if tid==item['original'] and recent and (recent[-1]['id']!=item['turn'] or recent[-1]['status']=='completed'):
                item['status']='resumed'
            else:
                prompt='请从最后确认完成的位置继续当前任务，先核对工作区及外部操作结果。'
                if tid!=item['original']:prompt+='\n\n'+item['summary']
                item['status']='submitting'
                self.save()
                await writer.start_turn(tid,item['messageId'],prompt)
                item['status']='resumed'
                self.save()
                if tid!=item['original']:
                    await run.call('thread/name/set',{'threadId':tid,'name':item['title']})
        self.save()

    async def answer(self,rpc,message_id,reply):
        key,_=await identities(rpc)
        if not key or key!=self.active:raise RuntimeError('请刷新当前账号')
        item=next((i for j in reversed(self.state['jobs'])
                   if j['source']==key or self.shares_handoff(j,key)
                   for i in j['items'] if i.get('messageId')==message_id and
                   i.get('recipient')==key and i['status'] in ('waiting','review')),None)
        if not item:raise RuntimeError('这条交接记录不属于当前共享组')
        async with self.handoff_writer(key) as writer:
            await self.submit_answer(writer,item,reply)

    async def submit_answer(self,writer,item,reply):
        run=writer.client
        tid=item.get('target')
        if tid:
            await run.call('thread/resume',{'threadId':tid})
        else:
            project=next((p['id'] for p in self.live.get('projects',[]) if os.path.normcase(os.path.abspath(item['cwd'])) in roots_key(p['roots'])),None)
            created=await run.call('thread/start',{'cwd':item['cwd'],'projectId':project})
            item['target']=tid=created['thread']['id']
            self.save()
        item['status']='submitting'
        item['messageId']=str(uuid.uuid4())
        self.save()
        try:
            await writer.start_turn(tid,item['messageId'],item['summary']+'\n用户答复：'+reply)
        except BaseException:
            item.update(status='review',reason='请核对答复是否已经送达')
            self.save()
            raise
        item['status']='resumed'
        self.save()

    @asynccontextmanager
    async def handoff_writer(self,key):
        client=await self.rpc(self.requests).__aenter__()
        writer=HandoffWriter(client)
        try:
            if (await identities(client))[0]!=key:raise RuntimeError('接续账号已改变')
            yield writer
        finally:
            if writer.thread is None:
                await client.__aexit__(None,None,None)
            else:
                focus=(key,writer.thread)
                async def release():
                    try:
                        await writer.finish()
                    finally:
                        self.writers.pop(focus,None)
                self.writers[focus]=(writer,asyncio.create_task(release()))

    async def wait_for_writer(self,focus):
        entry=self.writers.get(focus)
        if entry:await asyncio.shield(entry[1])

    async def stop_runner(self):
        entries=list(self.writers.values())
        for writer,_ in entries:writer.events.put_nowait(None)
        await asyncio.gather(*(task for _,task in entries))


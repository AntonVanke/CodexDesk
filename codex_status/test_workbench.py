"""Exercise the account boundaries and switch journal without closing a user's desktop."""
import asyncio
import copy
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch
from pathlib import Path
from contextlib import closing

from workspace import Workspace


class Accounts:
    def __init__(self, root):
        self.active='A'
        self.root=str(root)
        self.projects={'A':[{'id':'p','name':'工作目录','roots':[{'path':self.root}]}],'B':[]}
        self.threads={'A':{},'B':{}}
        for name in ('running','approval'):
            self.threads['A'][name]={'id':name,'cwd':self.root,'projectId':'p','name':name,
                'status':{'type':'active','activeFlags':['waitingOnApproval'] if name=='approval' else []}}
        self.turns=[]
        self.fail_after_send=False

    async def __aenter__(self):return self
    async def __aexit__(self,*args):pass

    async def pages(self,method,**params):
        if method=='project/list':return copy.deepcopy(self.projects[self.active])
        if method=='thread/loaded/list':return []
        assert method=='thread/list' and params['currentAccountOnly']
        return copy.deepcopy(list(self.threads[self.active].values()))

    async def call(self,method,params=None):
        p=params or {};actor=self.active;threads=self.threads[actor]
        if method=='accountSession/list':
            return {'activeSessionId':actor,'sessions':[{'sessionId':x,'userId':x,'displayName':x,'selectedWorkspaceAccountId':x,
                'workspaces':[{'accountId':x,'kind':'personal'}]} for x in ('A','B')]}
        if method=='account/read':return {'account':{'planType':'pro'},'userId':actor,'workspaceRouting':{'chatgptAccountId':actor}}
        if method=='account/rateLimits/read':
            return {'accountId':actor,'rateLimits':{'primary':{'usedPercent':12 if actor=='A' else 60,'resetsAt':2000000000,'windowDurationMins':300}},
                    'rateLimitResetCredits':{'availableCount':1,'credits':[{'title':'测试','status':'available'}]}}
        if method=='accountSession/switch':self.active=p['sessionId'];return {}
        if method=='project/import':
            project={'id':'new-project','roots':p['roots'],'name':p['name']}
            self.projects[actor].append(project);return {'project':project}
        if method=='thread/list':return {'data':[t for t in threads.values() if t['id'] in p['includedThreadIds']]}
        if method=='thread/goal/get':return {'goal':None}
        if method=='thread/turns/list':
            tid=p['threadId']
            return {'data':[{'id':'turn','status':'inProgress','items':[{'type':'userMessage','content':[{'type':'text','text':'继续开发'}]}]+
                [{'type':'userMessage','clientId':m,'content':[]} for t,m in self.turns if t==tid]}]}
        if method=='thread/start':
            tid='new-'+str(len(threads));t=threads[tid]={'id':tid,'name':tid,'cwd':self.root,'status':{'type':'idle'},'turns':[]}
            return {'thread':t}
        if method=='thread/name/set':return {}
        if method=='thread/metadata/update':
            threads[p['threadId']]['projectId']=p['projectId'];return {}
        if method=='thread/read':return {'thread':threads[p['threadId']]}
        if method=='thread/resume':
            from native_codex import RPCError
            if p['threadId'] not in threads:raise RPCError('thread not found')
            return {'thread':threads[p['threadId']]}
        if method=='turn/start':
            self.turns.append((p['threadId'],p['clientUserMessageId']))
            if self.fail_after_send:
                self.fail_after_send=False
                raise ConnectionError('响应中断')
            if getattr(self,'handoff_events',None) is not None:
                self.handoff_events.put_nowait({'threadId':p['threadId'],'turn':{'id':'new-turn','status':'completed'}})
            return {'turn':{'id':'new-turn'}}
        raise AssertionError(method)


class SwitchingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name);self.rpc=Accounts(self.root)
        self.primary=self.root/'original'
        self.primary.mkdir()
        p=patch('workspace.CODEX_HOME',self.primary);p.start();self.addCleanup(p.stop)
        for name,mock in [('RPC',lambda _:self.rpc),('close_desktop',AsyncMock()),('open_desktop',AsyncMock()),
                          ('preferred_thread',lambda profile,owned,items:next(iter(owned),None))]:
            p=patch('workspace.'+name,mock);p.start();self.addCleanup(p.stop)
        self.desk=self.reopen()
        self.addAsyncCleanup(self.desk.stop_runner)
        for name in ('B','A'):
            self.rpc.active=name
            await self.desk.refresh(self.rpc,True)
            await self.desk.configure(name+'/'+name,'team','2028-01-01')

    def reopen(self):
        return Workspace(self.root,lambda _:None,lambda _:None,None)

    async def test_round_trip_with_unacknowledged_turn(self):
        self.rpc.fail_after_send=True
        with self.assertRaises(ConnectionError):await self.desk.switch(self.rpc,'B/B')
        self.desk=self.reopen()
        await self.desk.switch(self.rpc,'B/B')
        a,b=self.desk.state['jobs'][0]['items']
        self.assertEqual((a['status'],b['status']),('resumed','waiting'))
        self.assertEqual(len(self.rpc.turns),1)
        self.assertEqual(len(self.rpc.projects['B']),1)
        await self.desk.projects(self.rpc)
        self.assertEqual(len(self.rpc.projects['B']),1)
        await self.desk.answer(self.rpc,b['messageId'],'已核对，请继续')
        self.assertEqual(len(self.rpc.turns),2)
        await self.desk.switch(self.rpc,'A/A')
        self.assertEqual(self.rpc.active,'A')
        self.assertEqual([self.desk.state['accounts'][k]['windows'][0]['remaining'] for k in ('A/A','B/B')],[88,40])

    async def test_private_account_keeps_work_at_source(self):
        await self.desk.configure('B/B','','')
        await self.desk.switch(self.rpc,'B/B')
        self.assertEqual(self.rpc.turns,[])
        self.assertEqual([p['name'] for p in self.rpc.projects['B']],['工作目录'])
        self.assertEqual(self.desk.view()['jobs'],[])
        await self.desk.switch(self.rpc,'A/A')
        self.assertTrue(all(i['recipient']=='A/A' for i in self.desk.state['jobs'][0]['items']))

    async def test_ungrouped_switch_resumes_and_focuses_corresponding_chat(self):
        from desktop_bridge import DesktopBridge
        for key in ('A/A','B/B'):await self.desk.configure(key,'','')
        await self.desk.switch(self.rpc,'B/B')
        job=self.desk.state['jobs'][0]
        run,approval=job['items']
        self.assertEqual((run['status'],approval['status']),('resumed','waiting'))
        self.assertEqual(self.desk.view()['jobs'][0]['source'],'A/A')
        bridge=DesktopBridge.__new__(DesktopBridge)
        bridge.desk=self.desk
        bridge.events=Mock()
        with patch('desktop_bridge.window_confirms_account',side_effect=[False,True]) as confirms, \
                patch('desktop_bridge.return_to_thread',new_callable=AsyncMock) as opened, patch('desktop_bridge.asyncio.sleep',new_callable=AsyncMock):
            await bridge.check_window_account('B/B')
            self.assertEqual(confirms.call_count,2)
            opened.assert_awaited_once_with(run['target'])
        self.rpc.threads['B'][run['target']]['status']={'type':'active'}
        await self.desk.switch(self.rpc,'A/A')
        self.assertEqual(self.desk.focus_thread,('A/A','running'))
        self.assertEqual(self.rpc.turns[0][0],run['target'])

    async def test_restart_brackets_switch_and_reopens_after_failure(self):
        import workspace
        lifecycle=[]
        workspace.close_desktop.side_effect=lambda:lifecycle.append(('close',self.rpc.active))
        workspace.open_desktop.side_effect=lambda:lifecycle.append(('open',self.rpc.active))
        await self.desk.switch(self.rpc,'B/B')
        self.assertEqual(lifecycle,[('close','A'),('open','B')])
        original=self.rpc.call
        async def fail_switch(method,params=None):
            if method=='accountSession/switch':raise ConnectionError('offline')
            return await original(method,params)
        self.rpc.call=fail_switch
        with self.assertRaises(ConnectionError):await self.desk.switch(self.rpc,'A/A')
        self.assertEqual(lifecycle[-2:],[('close','B'),('open','B')])

    async def test_selected_login_restarts_only_on_request(self):
        import workspace
        from native_codex import account_owner_id
        owner_a=account_owner_id({'user':'A','workspace':'A'})
        owner_b=account_owner_id({'user':'B','workspace':'B'})
        field='electron-renderer-content-owner'
        (self.primary/'.codex-global-state.json').write_text(json.dumps({field:owner_b}))
        with patch('native_codex.CODEX_HOME',self.primary):
            await self.desk.refresh(self.rpc)
            self.assertEqual(self.desk.view()['windowAccount'],'B/B')
            workspace.close_desktop.assert_not_awaited()
            await self.desk.switch(self.rpc,'A/A')
            with closing(sqlite3.connect(self.primary/'.codex-global-state.sqlite')) as db:
                db.execute('PRAGMA journal_mode=WAL')
                db.execute('CREATE TABLE settings (scope TEXT, key TEXT, value TEXT, PRIMARY KEY(scope,key))')
                db.execute('INSERT INTO settings VALUES (?,?,?)',('global',field,json.dumps(owner_b)))
                db.commit()
                self.assertEqual(self.desk.view()['windowAccount'],'B/B')
                db.execute("UPDATE settings SET value=? WHERE scope='global' AND key=?",(json.dumps(owner_a),field))
                db.commit()
                self.assertEqual(self.desk.view()['windowAccount'],'A/A')
                self.assertTrue(workspace.desktop_account_matches(self.desk.live))
                db.execute('DELETE FROM settings')
                db.commit()
                self.assertIsNone(self.desk.view()['windowAccount'])
        workspace.close_desktop.assert_awaited_once_with()
        workspace.open_desktop.assert_awaited_once_with()

    async def test_invalid_session_never_closes_desktop(self):
        import workspace
        with self.assertRaisesRegex(RuntimeError,'登录'):await self.desk.switch(self.rpc,'expired')
        workspace.close_desktop.assert_not_awaited()
        self.assertEqual(self.rpc.active,'A')

    async def test_handoff_releases_only_the_finished_chat_before_returning(self):
        from desktop_bridge import DesktopBridge
        desk=self.desk
        clients=[]
        for tid in ('first','second'):
            client=AsyncMock()
            client.__aenter__.return_value=client
            client.call.return_value={'turn':{'id':'turn-'+tid}}
            clients.append(client)
        desk.rpc=Mock(side_effect=clients)
        with patch('workspace.identities',new=AsyncMock(return_value=(desk.active,{}))):
            for tid in ('first','second'):
                async with desk.handoff_writer(desk.active) as writer:
                    await writer.start_turn(tid,'message-'+tid,'继续')
        desk.focus_thread=(desk.active,'first')
        bridge=DesktopBridge.__new__(DesktopBridge)
        bridge.desk=desk
        bridge.events=Mock()
        waiting=asyncio.Event()
        bridge.events.stage.emit.side_effect=lambda text:waiting.set() if text=='正在接续原对话' else None
        async def open_original(tid):
            self.assertEqual(tid,'first')
            clients[0].__aexit__.assert_awaited_once()
            clients[1].__aexit__.assert_not_called()
        with patch('desktop_bridge.window_confirms_account',return_value=True), \
                patch('desktop_bridge.return_to_thread',side_effect=open_original) as opened:
            check=asyncio.create_task(bridge.check_window_account(desk.active))
            await asyncio.wait_for(waiting.wait(),3)
            clients[0].handoff_events.put_nowait({'threadId':'first','turn':{'id':'earlier','status':'completed'}})
            await asyncio.sleep(0)
            opened.assert_not_awaited()
            clients[0].handoff_events.put_nowait({'threadId':'first','turn':{'id':'turn-first','status':'completed'}})
            await asyncio.wait_for(check,3)
            opened.assert_awaited_once()
        clients[1].handoff_events.put_nowait({'threadId':'second','turn':{'id':'turn-second','status':'interrupted'}})
        await asyncio.wait_for(desk.wait_for_writer((desk.active,'second')),2)
        clients[1].__aexit__.assert_awaited_once()
        self.assertEqual(desk.writers,{})

    async def test_switch_during_browser_login_then_cancel(self):
        from desktop_bridge import DesktopBridge
        from native_codex import RPC
        bridge=DesktopBridge.__new__(DesktopBridge)
        bridge.desk=self.desk
        bridge.events=Mock()
        bridge.login_task=bridge.window_check=None
        bridge.usage_wake=asyncio.Event()
        bridge.publish_quota=Mock()
        bridge.check_window_account=AsyncMock()
        self.desk.rpc=lambda *args:self.rpc
        ready=asyncio.Event()
        def show(url):
            if url:ready.set()
        bridge.events.login_link.emit.side_effect=show
        private=Accounts(self.root)
        private.call=AsyncMock(return_value={'loginId':'new','authUrl':'https://example.invalid'})
        private.login=RPC().login
        with patch('workspace.RPC',return_value=private):
            login=asyncio.create_task(bridge.handle_action('pool_create',None))
            await asyncio.wait_for(ready.wait(),2)
            bridge.events.working.emit.assert_not_called()
            await asyncio.wait_for(bridge.handle_action('switch','B/B'),3)
            self.assertEqual(self.desk.active,'B/B')
            self.assertFalse(login.done())
            await bridge.handle_action('pool_cancel',None)
            with self.assertRaises(asyncio.CancelledError):await login
        bridge.events.login_link.emit.assert_called_with(None)
        self.assertIsNone(bridge.login_task)
        self.assertEqual(set(self.desk.pools),{'default'})
        self.assertFalse(list(self.root.glob('login-*')))

    async def test_empty_pool_login_and_return_after_restart(self):
        from workspace import close_desktop, open_desktop
        peer=Accounts(self.root)
        peer.active=None
        async def session_call(original,client,method,params=None):
            if method=='accountSession/list':
                active=client.active
                return {'activeSessionId':active,'sessions':[] if not active else [
                    {'sessionId':active,'userId':active,'displayName':active,'selectedWorkspaceAccountId':active,
                     'workspaces':[{'accountId':active,'kind':'personal'}]}]}
            return await original(method,params)
        from functools import partial
        peer.call=partial(session_call,peer.call,peer)
        self.rpc.call=partial(session_call,self.rpc.call,self.rpc)
        desk=self.desk
        pid=desk.create_pool()
        home=desk.pool_home(pid)
        def api(*args,pool=None):
            path=(desk.pool_home(pool) or self.primary)/'auth.json'
            return peer if (not path.exists() or path.read_text()=='B') else self.rpc
        (self.primary/'auth.json').write_text('A')
        lifecycle=[]
        close_desktop.side_effect=lambda:lifecycle.append(('close',(self.primary/'auth.json').read_text()))
        open_desktop.side_effect=lambda:lifecycle.append(('open',(self.primary/'auth.json').read_text()))
        def local(home=None):
            path=(home or self.primary)/'auth.json'
            if path.exists():
                key=path.read_text()
                return {'id':key,'user_id':key}
        p=patch('workspace.read_account',local);p.start();self.addCleanup(p.stop)
        previous=peer.call
        async def call(method,params=None):
            if method=='account/login/start':return {'loginId':'new','authUrl':'https://example.invalid'}
            return await previous(method,params)
        async def login(result,show_link):
            from native_codex import RPC
            auth=RPC()
            auth.logins[result['loginId']]={'success':True}
            await auth.login(result,show_link)
            peer.active='B'
            (peer.home/'auth.json').write_text('B')
        peer.call=call
        peer.login=login
        desk.rpc=api
        desk.remove('B/B')
        links=[]
        def private(*,home):
            peer.home=home
            return peer
        with patch('workspace.RPC',side_effect=private), patch('native_codex.webbrowser.open') as browser:
            await desk.add_slot(links.append)
        self.assertEqual(links,['https://example.invalid'])
        browser.assert_not_called()
        self.assertEqual((self.primary/'auth.json').read_text(),'A')
        self.assertEqual(desk.pool,'default')
        self.assertEqual(desk.view()['pools'][pid],'B')
        self.assertTrue(desk.view()['accounts']['B/B']['recorded'])
        self.assertEqual(lifecycle,[])
        await desk.switch_pool(self.rpc,pid)
        open_desktop.assert_awaited_with()
        self.assertEqual(desk.active,'B/B')
        self.assertTrue(desk.view()['accounts']['A/A']['signed'])
        await desk.refresh(peer)
        self.assertEqual(desk.active,'B/B')
        self.assertEqual(desk.pools[pid]['members'],['B/B'])
        desk.pools[pid].pop('loginAccount')
        desk.pools[pid]['name']='u'
        desk.save()
        desk=self.reopen()
        self.assertEqual(desk.view()['pools'][pid],'B')
        desk.rpc=api
        await desk.refresh(peer)
        await desk.switch(peer,'A/A')
        self.assertEqual(desk.pool,'default')
        open_desktop.assert_awaited_with()
        self.assertEqual(desk.active,'A/A')
        self.assertEqual(peer.active,'B')
        await desk.switch(self.rpc,'B/B')
        self.assertEqual(desk.pool,pid)
        self.assertEqual((self.primary/'auth.json').read_text(),'B')
        desk.state['accounts']['B/B']['validation']={'state':'login','at':0}
        await desk.verify(peer)
        self.assertEqual([a['validation']['state'] for a in desk.view()['accounts'].values()],['online','online'])
        self.assertEqual(lifecycle,[('close','A'),('open','B'),('close','B'),('open','A'),('close','A'),('open','B')])


if __name__=='__main__':unittest.main()


import asyncio
import tempfile
import unittest
from unittest.mock import patch

from quota_policy import recommendation, reset_detected, reset_snapshot
from workspace import Workspace


def account(remaining,until,now=1000):
    return dict(recorded=True,signed=True,allowed=remaining>0,updated=now,windows=[
        dict(bucket='codex',slot='primary',minutes=300,remaining=remaining,reset=until)],
        available=1,credits=[dict(id='card',status='available',expiresAt=5000)])


class QuotaTests(unittest.IsolatedAsyncioTestCase):
    def test_redeemed_credit_disappears_from_available_list(self):
        before=reset_snapshot(account(27,3000))
        after=reset_snapshot(dict(account(100,6000),available=0,credits=[]))
        self.assertTrue(reset_detected(before,after,1100))
        self.assertFalse(reset_detected(before,dict(after,windows=before['windows']),1100))
        before['expires']['card']=1080
        self.assertFalse(reset_detected(before,after,1100))

    def test_recommendation(self):
        rows={'a':account(0,1800),'b':account(80,1900),'c':account(72,1700)}
        data=dict(active='a',accounts=rows)
        rows['b']['windows'].append(dict(bucket='codex',slot='secondary',minutes=10080,remaining=6,reset=9000))
        self.assertEqual(recommendation(data,1001)[:2],('switch','c'))
        rows.update(b=account(0,1400),c=account(0,2200))
        self.assertEqual(recommendation(data,1001)[:2],('reset','c'))
        rows['c']['credits'][0]['expiresAt']=999
        self.assertEqual(recommendation(data,1001)[:2],('reset','a'))
        rows['b']['windows'][0]['reset']=990
        self.assertEqual(recommendation(data,1001)[0],'check')

    def test_recorded_quota_is_considered_even_after_logout(self):
        rows={'a':account(0,9000),'b':dict(account(84,8000),signed=False)}
        data=dict(active='a',accounts=rows)
        self.assertEqual(recommendation(data,1001)[:2],('login','b'))
        rows['b'].update(signed=True,allowed=None)
        self.assertEqual(recommendation(data,1001)[:2],('switch','b'))
        rows['b']['allowed']=False
        self.assertEqual(recommendation(data,1001)[0],'check')
        rows['b']['updated']=-90000
        self.assertEqual(recommendation(data,1001)[0],'check')

    async def test_one_message_across_polls_and_restart(self):
        calls=[]
        class Server:
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            def watch_turn(self,thread):
                self.done=asyncio.get_running_loop().create_future()
                return self.done
            async def call(self,method,p=None):
                if method=='accountSession/list':
                    return {'activeSessionId':'a','sessions':[dict(sessionId='a',userId='u',selectedWorkspaceAccountId='w',
                        workspaces=[dict(accountId='w')])]}
                if method=='thread/start':
                    assert p['ephemeral'] and p['sandbox']=='read-only'
                    return {'thread':{'id':'probe'}}
                if method=='turn/start':
                    calls.append(p)
                    self.done.set_result({'id':'turn','status':'completed'})
                    return {'turn':{'id':'turn'}}
                raise AssertionError(method)
        with tempfile.TemporaryDirectory() as folder,patch('workspace.RPC',Server):
            key='u/w'
            desk=Workspace(folder,lambda _:None,lambda _:None,None)
            desk.active=key
            desk.observe_reset(key,account(0,1050))
            fresh=account(100,9000,1060)
            desk.observe_reset(key,dict(fresh,allowed=None))
            self.assertIsNone(desk.activation_task)
            desk.observe_reset(key,fresh)
            desk.observe_reset(key,fresh)
            await desk.activation_task
            self.assertEqual(desk.state['quotaCycles'][key]['event']['status'],'done')
            restored=Workspace(folder,lambda _:None,lambda _:None,None)
            restored.active=key
            restored.observe_reset(key,fresh)
            self.assertIsNone(restored.activation_task)
            self.assertEqual(len(calls),1)
            self.assertEqual(calls[0]['threadId'],'probe')

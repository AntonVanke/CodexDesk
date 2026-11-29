import time


def codex_windows(row):
    return [w for w in row.get('windows',[]) if w.get('bucket')=='codex' and w.get('remaining') is not None]


def limits(row):
    windows=codex_windows(row)
    return min((w['remaining'] for w in windows),default=None)


def usable_cards(row,now):
    available=row.get('available') or 0
    cards=[c for c in row.get('credits',[]) if c.get('status')=='available']
    valid=[c for c in cards if c.get('resetType','codexRateLimits')=='codexRateLimits' and
           (not c.get('expiresAt') or c['expiresAt']>now)]
    return min(available,len(valid)+max(0,available-len(cards))), min(
        (c['expiresAt'] for c in valid if c.get('expiresAt')),default=float('inf'))


def recommendation(data,now=None):
    now=time.time() if now is None else now
    accounts=data['accounts']
    active=data['active']
    if active not in accounts:return None

    def status(key,row):
        windows=codex_windows(row)
        if not row.get('updated'):return 'unknown'
        if key!=active:
            if now-row['updated']>86400:return 'unknown'
            if any(w['remaining']==0 and (w.get('reset') or 0)>now for w in windows):return 'empty'
            if any(w.get('reset') and w['reset']<=now for w in windows) or not windows:return 'unknown'
            if limits(row)>0 and row.get('allowed') is False:return 'unknown'
        if row.get('allowed') is False or limits(row)==0:return 'empty'
        return 'available' if windows else 'unknown'

    if status(active,accounts[active])!='empty':return None
    rows={k:a for k,a in accounts.items() if k==active or a.get('recorded')}
    candidates=[k for k,a in rows.items() if status(k,a)=='available']
    if candidates:
        best=max(candidates,key=lambda k:(bool(rows[k].get('signed')),limits(rows[k]),rows[k]['updated'],k))
        kind='switch' if rows[best].get('signed') else 'login'
        return kind,best,f"最紧额度窗口剩余 {limits(rows[best])}%"
    if any(status(k,a)=='unknown' for k,a in rows.items()):
        return 'check',None,'其他账号的额度需要重新核对'
    def recovery(row):
        return max((w['reset'] for w in codex_windows(row) if w['remaining']==0 and w.get('reset')),default=0)
    reset=[k for k,a in rows.items() if (k==active or a.get('signed')) and usable_cards(a,now)[0]]
    if reset:
        best=max(reset,key=lambda k:(recovery(rows[k]),-usable_cards(rows[k],now)[1],rows[k]['updated'],k))
        return 'reset',best,f"可用重置卡 {usable_cards(rows[best],now)[0]} 张"
    waiting=[k for k,a in rows.items() if recovery(a)>now]
    if waiting:
        best=min(waiting,key=lambda k:recovery(rows[k]))
        when=time.strftime('%m/%d %H:%M',time.localtime(recovery(rows[best])))
        return 'wait',best,when+' 自然恢复'
    return 'check',None,'暂无可用重置卡'


def reset_snapshot(quota):
    return dict(allowed=quota.get('allowed'),available=quota.get('available'),
                cards={c['id']:c['status'] for c in quota.get('credits',[]) if c.get('id')},
                expires={c['id']:c.get('expiresAt') for c in quota.get('credits',[]) if c.get('id') and c['status']=='available'},
                windows={str(w.get('minutes') or w['slot']):[w['remaining'],w.get('reset')] for w in codex_windows(quota)})


def reset_detected(previous,current,now):
    if not previous:return False
    if any(old in ('available','redeeming') and current['cards'].get(key)=='redeemed'
           for key,old in previous['cards'].items()):return True
    if previous['allowed'] is False and current['allowed'] is True:return True
    count=previous.get('available')
    redeemed=(count is not None and current.get('available') is not None and current['available']<count
              and not any(expiry and expiry<=now and key not in current['cards'] for key,expiry in previous.get('expires',{}).items()))
    for key,(remaining,_) in current['windows'].items():
        if key in previous['windows']:
            before,deadline=previous['windows'][key]
            if remaining>before and (before==0 or redeemed or (deadline and deadline<=now)):
                return True
    return False

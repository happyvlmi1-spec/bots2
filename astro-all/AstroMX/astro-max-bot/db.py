# -*- coding: utf-8 -*-
import os,sqlite3,threading,time
PATH='astro_max.db'; LOCK=threading.RLock(); LOCAL=threading.local()
def set_path(p):
 global PATH; PATH=p; LOCAL.c=None
def conn():
 c=getattr(LOCAL,'c',None)
 if c is None:
  c=sqlite3.connect(PATH,timeout=30,check_same_thread=False); c.row_factory=sqlite3.Row
  c.executescript('PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA busy_timeout=30000; PRAGMA foreign_keys=ON;'); LOCAL.c=c
 return c
def init():
 os.makedirs(os.path.dirname(os.path.abspath(PATH)),exist_ok=True)
 with LOCK,conn() as c:
  c.executescript("""
  CREATE TABLE IF NOT EXISTS users(user_id INTEGER PRIMARY KEY,username TEXT,name TEXT,birth_year INTEGER,birth_month INTEGER,birth_day INTEGER,birth_hour REAL,time_known INTEGER DEFAULT 1,ut_offset REAL,lat REAL,lon REAL,city TEXT,tz TEXT,daily_optin INTEGER DEFAULT 1,daily_hour INTEGER,referred_by INTEGER,referral_credits INTEGER DEFAULT 0,streak_count INTEGER DEFAULT 0,streak_best INTEGER DEFAULT 0,streak_last TEXT,signday_free_used INTEGER DEFAULT 0,signday_last TEXT,react_stage INTEGER DEFAULT 0,week_last TEXT,week_free_last TEXT,blocked INTEGER DEFAULT 0,banned INTEGER DEFAULT 0,created_at INTEGER,last_active INTEGER);
  CREATE TABLE IF NOT EXISTS partners(id INTEGER PRIMARY KEY AUTOINCREMENT,owner_id INTEGER,name TEXT,birth_year INTEGER,birth_month INTEGER,birth_day INTEGER,birth_hour REAL,ut_offset REAL,lat REAL,lon REAL,city TEXT,tz TEXT,created_at INTEGER);
  CREATE TABLE IF NOT EXISTS compat_results(owner_id INTEGER,other_id INTEGER,other_name TEXT,score INTEGER,created_at INTEGER,PRIMARY KEY(owner_id,other_id));
  CREATE TABLE IF NOT EXISTS unlocks(user_id INTEGER,kind TEXT,ref TEXT,created_at INTEGER,PRIMARY KEY(user_id,kind,ref));
  CREATE TABLE IF NOT EXISTS subscriptions(user_id INTEGER PRIMARY KEY,until INTEGER);
  CREATE TABLE IF NOT EXISTS ai_cache(cache_key TEXT PRIMARY KEY,value TEXT,updated_at INTEGER);
  CREATE TABLE IF NOT EXISTS feature_daily(user_id INTEGER,feature TEXT,day TEXT,count INTEGER DEFAULT 0,PRIMARY KEY(user_id,feature,day));
  CREATE TABLE IF NOT EXISTS main_partners(owner_id INTEGER PRIMARY KEY,partner_id INTEGER);
  CREATE TABLE IF NOT EXISTS pending_compat(user_id INTEGER PRIMARY KEY,other_id INTEGER,created_at INTEGER);
  CREATE TABLE IF NOT EXISTS daily_deliveries(user_id INTEGER,day TEXT,PRIMARY KEY(user_id,day));
  """)
  have={r['name'] for r in c.execute('PRAGMA table_info(users)')}
  cols={'referral_credits':'INTEGER DEFAULT 0','streak_count':'INTEGER DEFAULT 0','streak_best':'INTEGER DEFAULT 0','streak_last':'TEXT','signday_free_used':'INTEGER DEFAULT 0','signday_last':'TEXT','react_stage':'INTEGER DEFAULT 0','week_last':'TEXT','week_free_last':'TEXT'}
  for name,ddl in cols.items():
   if name not in have:c.execute('ALTER TABLE users ADD COLUMN '+name+' '+ddl)
def upsert_user(uid,username=None,name=None,ref=None):
 now=int(time.time())
 with LOCK,conn() as c:
  if c.execute('SELECT 1 FROM users WHERE user_id=?',(uid,)).fetchone():
   c.execute('UPDATE users SET username=COALESCE(?,username),name=COALESCE(?,name),last_active=?,blocked=0,react_stage=0 WHERE user_id=?',(username,name,now,uid));return {'created':False,'referred_by':None}
  valid=ref if ref and ref!=uid and c.execute('SELECT 1 FROM users WHERE user_id=?',(ref,)).fetchone() else None
  c.execute('INSERT INTO users(user_id,username,name,referred_by,created_at,last_active) VALUES(?,?,?,?,?,?)',(uid,username,name,valid,now,now));return {'created':True,'referred_by':valid}
def get_user(uid):
 r=conn().execute('SELECT * FROM users WHERE user_id=?',(uid,)).fetchone();return dict(r) if r else None
def set_birth(uid,y,m,d,h,off,lat,lon,city,tz=None,known=True):
 with LOCK,conn() as c:c.execute('UPDATE users SET birth_year=?,birth_month=?,birth_day=?,birth_hour=?,time_known=?,ut_offset=?,lat=?,lon=?,city=?,tz=? WHERE user_id=?',(y,m,d,h,1 if known else 0,off,lat,lon,city,tz,uid))
def birth(uid):
 u=get_user(uid)
 if not u or u['birth_year'] is None:return None
 return {'year':u['birth_year'],'month':u['birth_month'],'day':u['birth_day'],'hour':u['birth_hour'] or 12.0,'time_known':bool(u['time_known']),'ut_offset':u['ut_offset'] or 0,'lat':u['lat'],'lon':u['lon']}
def add_partner(uid,name,y,m,d,h,off,lat,lon,city,tz=None):
 with LOCK,conn() as c:return c.execute('INSERT INTO partners(owner_id,name,birth_year,birth_month,birth_day,birth_hour,ut_offset,lat,lon,city,tz,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(uid,name,y,m,d,h,off,lat,lon,city,tz,int(time.time()))).lastrowid
def partners(uid):return [dict(r) for r in conn().execute('SELECT * FROM partners WHERE owner_id=? ORDER BY id DESC',(uid,))]
def partner(pid):
 r=conn().execute('SELECT * FROM partners WHERE id=?',(pid,)).fetchone();return dict(r) if r else None
def partner_birth(p):return {'year':p['birth_year'],'month':p['birth_month'],'day':p['birth_day'],'hour':p['birth_hour'] or 12,'ut_offset':p['ut_offset'] or 0,'lat':p['lat'],'lon':p['lon'],'time_known':True}
def save_compat(uid,pid,name,score):
 with LOCK,conn() as c:c.execute('INSERT OR REPLACE INTO compat_results VALUES(?,?,?,?,?)',(uid,pid,name,int(score),int(time.time())))
def toggle_daily(uid):
 u=get_user(uid);v=0 if u and u['daily_optin'] else 1
 with LOCK,conn() as c:c.execute('UPDATE users SET daily_optin=? WHERE user_id=?',(v,uid))
 return bool(v)
def daily(hour,default):return [r[0] for r in conn().execute('SELECT user_id FROM users WHERE daily_optin=1 AND birth_year IS NOT NULL AND COALESCE(daily_hour,?)=? AND blocked=0 AND banned=0',(default,hour))]
def targets():return [r[0] for r in conn().execute('SELECT user_id FROM users WHERE blocked=0 AND banned=0')]
def stats():return {'users':conn().execute('SELECT COUNT(*) FROM users').fetchone()[0],'partners':conn().execute('SELECT COUNT(*) FROM partners').fetchone()[0]}
def integrity():return conn().execute('PRAGMA integrity_check').fetchone()[0]
def backup(folder='backups'):
 os.makedirs(folder,exist_ok=True);p=os.path.join(folder,'astro-max-'+time.strftime('%Y%m%d-%H%M%S')+'.db');t=sqlite3.connect(p);conn().backup(t);t.close();return p


def has_unlock(uid,kind,ref='self'):
 return bool(conn().execute('SELECT 1 FROM unlocks WHERE user_id=? AND kind=? AND ref=?',(uid,kind,str(ref))).fetchone())
def grant_unlock(uid,kind,ref='self'):
 with LOCK,conn() as c:c.execute('INSERT OR IGNORE INTO unlocks(user_id,kind,ref,created_at) VALUES(?,?,?,?)',(uid,kind,str(ref),int(time.time())))
def _legacy_sub(uid):
 # Общая база: Telegram-бот хранит подписку в users.sub_until — учитываем её.
 try:
  r=conn().execute('SELECT sub_until FROM users WHERE user_id=?',(uid,)).fetchone()
  return int(r[0] or 0) if r and r[0] else 0
 except Exception:
  return 0
def is_sub(uid):
 r=conn().execute('SELECT until FROM subscriptions WHERE user_id=?',(uid,)).fetchone();return max(int(r[0]or 0) if r else 0,_legacy_sub(uid))>int(time.time())
def grant_sub(uid,days=30):
 with LOCK,conn() as c:
  old=c.execute('SELECT until FROM subscriptions WHERE user_id=?',(uid,)).fetchone();base=max(int(time.time()),int(old[0]) if old else 0,_legacy_sub(uid));until=base+int(days)*86400;c.execute('INSERT OR REPLACE INTO subscriptions(user_id,until) VALUES(?,?)',(uid,until))
  try:c.execute('UPDATE users SET sub_until=? WHERE user_id=? AND COALESCE(sub_until,0)< ?',(until,uid,until))
  except Exception:pass
 return until


def cache_get(key):
 r=conn().execute('SELECT value FROM ai_cache WHERE cache_key=?',(key,)).fetchone();return r[0] if r else None
def cache_set(key,value):
 with LOCK,conn() as c:c.execute('INSERT OR REPLACE INTO ai_cache(cache_key,value,updated_at) VALUES(?,?,?)',(key,value,int(time.time())))
def feature_count(uid,feature,day):
 r=conn().execute('SELECT count FROM feature_daily WHERE user_id=? AND feature=? AND day=?',(uid,feature,day)).fetchone();return int(r[0]) if r else 0
def feature_inc(uid,feature,day):
 with LOCK,conn() as c:c.execute('INSERT INTO feature_daily(user_id,feature,day,count) VALUES(?,?,?,1) ON CONFLICT(user_id,feature,day) DO UPDATE SET count=count+1',(uid,feature,day))
def feature_dec(uid,feature,day):
 with LOCK,conn() as c:c.execute('UPDATE feature_daily SET count=MAX(0,count-1) WHERE user_id=? AND feature=? AND day=?',(uid,feature,day))
def set_main_partner(uid,pid):
 with LOCK,conn() as c:c.execute('INSERT OR REPLACE INTO main_partners(owner_id,partner_id) VALUES(?,?)',(uid,pid))
def get_main_partner(uid):
 r=conn().execute('SELECT partner_id FROM main_partners WHERE owner_id=?',(uid,)).fetchone();return partner(r[0]) if r else None
def referrals(uid):return conn().execute('SELECT COUNT(*) FROM users WHERE referred_by=?',(uid,)).fetchone()[0]
def sub_until(uid):
 r=conn().execute('SELECT until FROM subscriptions WHERE user_id=?',(uid,)).fetchone();return max(int(r[0]) if r else 0,_legacy_sub(uid))


def set_daily_hour(uid,hour):
 with LOCK,conn() as c:c.execute('UPDATE users SET daily_hour=? WHERE user_id=?',(int(hour),uid))
def set_daily_optin(uid,value):
 with LOCK,conn() as c:c.execute('UPDATE users SET daily_optin=? WHERE user_id=?',(1 if value else 0,uid))
def top_referrals(limit=10):return [dict(r) for r in conn().execute('SELECT user_id,name,username,(SELECT COUNT(*) FROM users x WHERE x.referred_by=users.user_id) referral_count FROM users ORDER BY referral_count DESC,last_active DESC LIMIT ?',(limit,))]
def compat_top(uid,limit=10):return [dict(r) for r in conn().execute('SELECT * FROM compat_results WHERE owner_id=? ORDER BY score DESC,created_at DESC LIMIT ?',(uid,limit))]
def set_banned(uid,value):
 with LOCK,conn() as c:c.execute('UPDATE users SET banned=? WHERE user_id=?',(1 if value else 0,uid))
def delete_user(uid):
 with LOCK,conn() as c:
  for table,col in [('partners','owner_id'),('compat_results','owner_id'),('unlocks','user_id'),('subscriptions','user_id'),('feature_daily','user_id'),('main_partners','owner_id')]:c.execute('DELETE FROM '+table+' WHERE '+col+'=?',(uid,))
  c.execute('DELETE FROM users WHERE user_id=?',(uid,))


def touch_streak(uid,today,milestones=(3,7,14,30,60,100,200,365)):
 import datetime as _dt
 with LOCK,conn() as c:
  u=c.execute('SELECT streak_count,streak_best,streak_last FROM users WHERE user_id=?',(uid,)).fetchone()
  if not u:return {'count':0,'best':0,'advanced':False,'milestone':0}
  cnt=int(u['streak_count']or 0);best=int(u['streak_best']or 0);last=u['streak_last']
  if last==today:return {'count':cnt,'best':best,'advanced':False,'milestone':0}
  yesterday=(_dt.date.fromisoformat(today)-_dt.timedelta(days=1)).isoformat()
  cnt=cnt+1 if last==yesterday else 1;best=max(best,cnt)
  c.execute('UPDATE users SET streak_count=?,streak_best=?,streak_last=? WHERE user_id=?',(cnt,best,today,uid))
  return {'count':cnt,'best':best,'advanced':True,'milestone':cnt if cnt in milestones else 0}
def streak_info(uid):
 u=get_user(uid)or{};return {'count':int(u.get('streak_count')or 0),'best':int(u.get('streak_best')or 0),'last':u.get('streak_last')}
def add_referral_credit(uid,amount=1):
 with LOCK,conn() as c:c.execute('UPDATE users SET referral_credits=COALESCE(referral_credits,0)+? WHERE user_id=?',(int(amount),uid))
def referral_credits(uid):
 u=get_user(uid)or{};return int(u.get('referral_credits')or 0)
def signday_free_window(uid,days=7):
 u=get_user(uid)or{};created=int(u.get('created_at')or 0);return bool(created and int(time.time())<created+int(days)*86400)
def signday_used_free(uid):
 u=get_user(uid)or{};return bool(u.get('signday_free_used'))
def mark_signday_free(uid):
 with LOCK,conn() as c:c.execute('UPDATE users SET signday_free_used=1 WHERE user_id=?',(uid,))
def use_feature_today(uid,feature,day,limit):
 with LOCK,conn() as c:
  r=c.execute('SELECT count FROM feature_daily WHERE user_id=? AND feature=? AND day=?',(uid,feature,day)).fetchone();n=int(r[0]) if r else 0
  if n>=int(limit):return False
  c.execute('INSERT INTO feature_daily(user_id,feature,day,count) VALUES(?,?,?,1) ON CONFLICT(user_id,feature,day) DO UPDATE SET count=count+1',(uid,feature,day));return True
def set_pending_compat(uid,other):
 with LOCK,conn() as c:c.execute('INSERT OR REPLACE INTO pending_compat(user_id,other_id,created_at) VALUES(?,?,?)',(uid,other,int(time.time())))
def pop_pending_compat(uid):
 with LOCK,conn() as c:
  r=c.execute('SELECT other_id FROM pending_compat WHERE user_id=?',(uid,)).fetchone();c.execute('DELETE FROM pending_compat WHERE user_id=?',(uid,));return int(r[0]) if r else None
def ensure_user_partner(owner,other):
 ou=get_user(other)
 if not ou or ou.get('birth_year') is None:return None
 for p in partners(owner):
  if p['birth_year']==ou['birth_year'] and p['birth_month']==ou['birth_month'] and p['birth_day']==ou['birth_day'] and p['name']==(ou.get('name')or 'Друг'):return p['id']
 return add_partner(owner,ou.get('name')or 'Друг',ou['birth_year'],ou['birth_month'],ou['birth_day'],ou.get('birth_hour')or 12,ou.get('ut_offset')or 0,ou.get('lat'),ou.get('lon'),ou.get('city'),ou.get('tz'))
def mark_daily(uid,day):
 with LOCK,conn() as c:c.execute('INSERT OR IGNORE INTO daily_deliveries(user_id,day) VALUES(?,?)',(uid,day));c.execute('UPDATE users SET signday_last=? WHERE user_id=?',(day,uid))
def daily_done(uid,day):return bool(conn().execute('SELECT 1 FROM daily_deliveries WHERE user_id=? AND day=?',(uid,day)).fetchone())
def daily_due(hour,default,day,free_days=7):
 now=int(time.time());cut=now-int(free_days)*86400
 rows=conn().execute("SELECT u.user_id FROM users u WHERE u.daily_optin=1 AND u.birth_year IS NOT NULL AND COALESCE(u.blocked,0)=0 AND COALESCE(u.banned,0)=0 AND COALESCE(u.daily_hour,?)<=? AND NOT EXISTS(SELECT 1 FROM daily_deliveries d WHERE d.user_id=u.user_id AND d.day=?) AND (u.created_at>=? OR EXISTS(SELECT 1 FROM unlocks k WHERE k.user_id=u.user_id AND k.kind='natal' AND k.ref='self') OR EXISTS(SELECT 1 FROM subscriptions s WHERE s.user_id=u.user_id AND s.until>?) OR EXISTS(SELECT 1 FROM users r WHERE r.referred_by=u.user_id))",(default,hour,day,cut,now)).fetchall();return [r[0] for r in rows]
def inactive_users(days,stage):
 cutoff=int(time.time())-int(days)*86400;return [r[0] for r in conn().execute('SELECT user_id FROM users WHERE birth_year IS NOT NULL AND COALESCE(blocked,0)=0 AND COALESCE(banned,0)=0 AND COALESCE(react_stage,0)<? AND COALESCE(last_active,0)<=?',(int(stage),cutoff))]
def set_react_stage(uid,stage):
 with LOCK,conn() as c:c.execute('UPDATE users SET react_stage=? WHERE user_id=?',(int(stage),uid))
def weekly_paid_users(week):return [r[0] for r in conn().execute("SELECT u.user_id FROM users u WHERE u.birth_year IS NOT NULL AND u.daily_optin=1 AND COALESCE(u.blocked,0)=0 AND COALESCE(u.banned,0)=0 AND COALESCE(u.week_last,'')<>? AND EXISTS(SELECT 1 FROM unlocks k WHERE k.user_id=u.user_id AND k.kind='natal' AND k.ref='self')",(week,))]
def weekly_free_users(week,limit=500):
 since=int(time.time())-14*86400;return [r[0] for r in conn().execute("SELECT u.user_id FROM users u WHERE u.birth_year IS NOT NULL AND u.daily_optin=1 AND COALESCE(u.blocked,0)=0 AND COALESCE(u.banned,0)=0 AND COALESCE(u.last_active,0)>=? AND COALESCE(u.week_free_last,'')<>? AND NOT EXISTS(SELECT 1 FROM unlocks k WHERE k.user_id=u.user_id AND k.kind='natal' AND k.ref='self') LIMIT ?",(since,week,int(limit)))]
def set_week_last(uid,week,free=False):
 col='week_free_last' if free else 'week_last'
 with LOCK,conn() as c:c.execute('UPDATE users SET '+col+'=? WHERE user_id=?',(week,uid))


def spend_credits_for_unlock(uid,kind,ref,cost):
 ref=str(ref);cost=int(cost)
 with LOCK,conn() as c:
  c.execute('BEGIN IMMEDIATE')
  if c.execute('SELECT 1 FROM unlocks WHERE user_id=? AND kind=? AND ref=?',(uid,kind,ref)).fetchone():return {'ok':False,'reason':'already'}
  cur=c.execute('UPDATE users SET referral_credits=COALESCE(referral_credits,0)-? WHERE user_id=? AND COALESCE(referral_credits,0)>=?',(cost,uid,cost))
  if not cur.rowcount:return {'ok':False,'reason':'no_credits','credits':referral_credits(uid)}
  c.execute('INSERT INTO unlocks(user_id,kind,ref,created_at) VALUES(?,?,?,?)',(uid,kind,ref,int(time.time())))
  return {'ok':True,'credits':referral_credits(uid)}

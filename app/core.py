import json
import math
import sqlite3
import uuid
from datetime import datetime, date, timedelta
from pathlib import Path
from .security import private_directory,valid_video_id

MIN_QUALIFYING_VIDEO_SECONDS=20*60
MIN_WATCH_RATIO=.95
DAILY_QUALIFIED_GOAL=2
GROWTH_TO_MATURE_DAYS=365*2

DEFAULTS = dict(operator='', mode='local', credentials='', log_id='', log_sheet='日志',
                summary_id='', summary_sheet='10月', date_row=1, category_row=2,
                name_col=1, first_person_row=5, reflection_header='认识', daily_goal=2,
                monthly_goal=50, theme='sage', avatar='🌱', avatar_path='', sidebar_collapsed=False, mood='平静', categories=[],
                download_dir='', download_quality='1080', ffmpeg_path='', watch_download=False, auto_install_ffmpeg=True, ad_block=False,
                ad_block_page_script=False,
                ad_domains=[],
                screenshot_dir='', screenshot_interval=0,
                log_header_row=1, category_sheet='分类', category_col=1, oauth_client_file='',oauth_connected=False,oauth_email='')
HEADERS = ['登记时间','登记人','视频标题','视频链接','视频总时长','观看时长','分类','个人观后感','完播率','记录ID','完成确认']

class Store:
    def __init__(self, root):
        self.root = private_directory(root)
        self.db = sqlite3.connect(self.root / 'records.sqlite', timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''CREATE TABLE IF NOT EXISTS records (
          id TEXT PRIMARY KEY, payload TEXT NOT NULL, config TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'pending', error TEXT NOT NULL DEFAULT '');
          CREATE TABLE IF NOT EXISTS local_log(id TEXT PRIMARY KEY, payload TEXT);
          CREATE TABLE IF NOT EXISTS local_summary(key TEXT PRIMARY KEY, count INTEGER, reflection TEXT);
          CREATE TABLE IF NOT EXISTS local_applied(id TEXT PRIMARY KEY);''')
        self.db.execute('CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
    def save_state(self,key,value):
        with self.db: self.db.execute('INSERT OR REPLACE INTO state VALUES(?,?)',(key,json.dumps(value,ensure_ascii=False)))
    def load_state(self,key,default=None):
        row=self.db.execute('SELECT value FROM state WHERE key=?',(key,)).fetchone()
        return json.loads(row[0]) if row else default
    def has_record(self,record_id):
        return bool(self.db.execute('SELECT 1 FROM records WHERE id=?',(record_id,)).fetchone())
    def config(self):
        p = self.root / 'settings.json'
        cfg = DEFAULTS | (json.loads(p.read_text('utf-8')) if p.exists() else {})
        # Disable removed filtering for existing installations as well.
        if cfg.get('ad_block') or cfg.get('ad_block_page_script') or cfg.get('ad_domains'):
            cfg.update(ad_block=False,ad_block_page_script=False,ad_domains=[])
            self.save_config(cfg)
        return cfg
    def save_config(self, cfg):
        p = self.root / 'settings.tmp'
        p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), 'utf-8')
        p.replace(self.root / 'settings.json')
    def add(self, record, cfg):
        if not record['operator'].strip() or not record['category'].strip():
            raise ValueError('请填写登记人和分类')
        if not all(isinstance(record[k],(int,float)) and math.isfinite(record[k]) for k in ('duration','watched')) or record['duration'] <= 0 or not 0 <= record['watched'] <= record['duration']:
            raise ValueError('视频时长或观看时长无效')
        record = dict(record, id=record.get('session_id') or str(uuid.uuid4()), timestamp=datetime.now().astimezone().isoformat(timespec='seconds'))
        record['ratio'] = record['watched'] / record['duration']
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO records(id,payload,config) VALUES(?,?,?)',
                            (record['id'], json.dumps(record,ensure_ascii=False), json.dumps(cfg,ensure_ascii=False)))
        return record
    def records(self):
        return [dict(json.loads(r['payload']), status=r['status'], error=r['error'], mode=json.loads(r['config'])['mode']) for r in self.db.execute('SELECT * FROM records ORDER BY rowid DESC')]
    def remap_failed_records(self, cfg):
        """Explicitly retarget failed online records, retaining identity and payload."""
        if cfg.get('mode')!='google':
            raise ValueError('请先在设置中选择 google 模式并保存正确的表格配置。')
        keys=('log_id','log_sheet','log_header_row','summary_id','summary_sheet',
              'date_row','category_row','name_col','first_person_row','reflection_header',
              'credentials','oauth_client_file')
        current=DEFAULTS | cfg
        if any(not str(current[k]).strip() for k in ('log_id','log_sheet','summary_id','summary_sheet')):
            raise ValueError('请先填写并保存日志表和汇总表的 ID、工作表名称。')
        changed=0
        with self.db:
            for row in self.db.execute("SELECT id,config FROM records WHERE status='pending' AND error!=''").fetchall():
                original=json.loads(row['config'])
                if original.get('mode')!='google': continue
                original.update({key:current[key] for key in keys})
                self.db.execute('UPDATE records SET config=? WHERE id=?',
                                (json.dumps(original,ensure_ascii=False),row['id']))
                changed+=1
        return changed
    def categories(self):
        return sorted({r['category'] for r in self.records()})
    def stats(self, operator, mode, month=None):
        today = date.today(); month = month or today.strftime('%Y-%m')
        rows = [r for r in self.records() if r['operator']==operator and r['mode']==mode]
        monthly = [r for r in rows if r['timestamp'].startswith(month)]
        qualified=[r for r in rows if is_qualified_record(r)]
        days={}; reflections_by_day={}; all_by_day={}
        for r in qualified:
            key=r['timestamp'][:10]
            all_by_day[key]=all_by_day.get(key,0)+1
            if r['reflection'].strip(): reflections_by_day[key]=reflections_by_day.get(key,0)+1
        for r in monthly:
            key=r['timestamp'][:10]
            days[key]=days.get(key,0)+(1 if is_qualified_record(r) else 0)
        goal_days={key:count>=DAILY_QUALIFIED_GOAL and reflections_by_day.get(key,0)>=1
                   for key,count in days.items()}
        # Two long, 95%-watched videos plus at least one reflection earn a full
        # nutrition day. Partial days still grow slowly; short videos earn none.
        credits={}
        for key,count in all_by_day.items():
            video_credit=min(count,DAILY_QUALIFIED_GOAL)/DAILY_QUALIFIED_GOAL
            credits[key]=video_credit*(1.0 if reflections_by_day.get(key,0)>=1 else .5)
        nutrition=sum(credits.values())
        growth_days=max(0,nutrition)
        level=growth_level(growth_days)
        tree_size=growth_size(growth_days)
        recent=sum(credits.get((today-timedelta(days=offset)).isoformat(),0) for offset in range(7))
        health=round(min(100,recent/7*100))
        return dict(total=len(monthly), qualified=sum(is_qualified_record(r) for r in monthly),
                    reflections=sum(bool(r['reflection'].strip()) for r in monthly), days=days,
                    goal_days=goal_days, level=level, health=health,
                    nutrition_days=round(growth_days,2), age_years=round(growth_days/365,1),
                    growth_size=tree_size, growth_percent=round(min(100,growth_days/GROWTH_TO_MATURE_DAYS*100),1))

def is_qualified_record(record):
    return (record.get('duration',0)>=MIN_QUALIFYING_VIDEO_SECONDS and
            (record.get('ratio',0)>=MIN_WATCH_RATIO or record.get('completion_confirmed',False)))

def growth_level(nutrition_days):
    """Map 730 ideal nutrition days (two years) across five visible stages."""
    if not isinstance(nutrition_days,(int,float)) or not math.isfinite(nutrition_days) or nutrition_days<0:
        raise ValueError('成长养分必须是非负有限数值')
    return min(5,1+int(min(nutrition_days,GROWTH_TO_MATURE_DAYS)*4/GROWTH_TO_MATURE_DAYS))

def growth_stage(nutrition_days):
    """Translate nourishment-backed biological age to a broad tree life stage."""
    if not isinstance(nutrition_days,(int,float)) or not math.isfinite(nutrition_days) or nutrition_days<0:
        raise ValueError('成长养分必须是非负有限数值')
    if nutrition_days < 30: return '幼苗'
    if nutrition_days < GROWTH_TO_MATURE_DAYS: return '树苗'
    if nutrition_days < 10*365: return '青年树'
    if nutrition_days < 80*365: return '成树'
    return '古树'

def growth_size(nutrition_days):
    """Visual size grows to maturity in two nourished years and continues for decades."""
    if not isinstance(nutrition_days,(int,float)) or not math.isfinite(nutrition_days) or nutrition_days<0:
        raise ValueError('成长养分必须是非负有限数值')
    mature=min(nutrition_days,GROWTH_TO_MATURE_DAYS)/GROWTH_TO_MATURE_DAYS
    decades=1-math.exp(-max(0,nutrition_days-GROWTH_TO_MATURE_DAYS)/(365*45))
    return round(.3+.7*mature+1.3*decades,3)

class Tracker:
    _pending_duration=None
    """Unique played intervals per viewing session; seeks and repeated segments do not inflate coverage."""
    def __init__(self):
        self.video=''; self.title=''; self.duration=0.; self.intervals=[]; self.last=None; self.registered=False; self.round_id=str(uuid.uuid4()); self.position=0; self.ad_showing=False
    def reset(self):
        self._pending_duration=None
        self.intervals=[]; self.last=None; self.registered=False; self.round_id=str(uuid.uuid4()); self.position=0; self.ad_showing=False
    def snapshot(self):
        return dict(video=self.video,title=self.title,duration=self.duration,intervals=self.intervals,registered=self.registered,round_id=self.round_id,position=self.position)
    def restore(self,value):
        if not isinstance(value,dict) or not valid_video_id(value.get('video')): raise ValueError('保存的视频记录无效')
        duration=value.get('duration',0); position=value.get('position',0)
        if not all(isinstance(v,(float,int)) and math.isfinite(v) and 0<=v<=31_536_000 for v in (duration,position)):
            raise ValueError('保存的播放位置无效')
        spans=value.get('intervals',[])
        if not isinstance(spans,list) or len(spans)>100000: raise ValueError('观看记录过大或无效')
        for span in spans:
            if not isinstance(span,(list,tuple)) or len(span)!=2 or not all(isinstance(v,(float,int)) and math.isfinite(v) for v in span) or not 0<=span[0]<=span[1]<=duration:
                raise ValueError('保存的观看区间无效')
        for key in ('video','title','duration','intervals','registered','round_id','position'):
            if key in value: setattr(self,key,value[key])
        # JSON restores interval pairs as lists; normalize them so new tuple spans
        # can be sorted and merged safely after playback resumes.
        self.intervals=self.merge_intervals(spans)
        self.last=None
    @staticmethod
    def merge_intervals(spans):
        merged=[]
        for a,b in sorted((float(a),float(b)) for a,b in spans):
            if b<=a: continue
            if merged and a<=merged[-1][1]: merged[-1]=(merged[-1][0],max(b,merged[-1][1]))
            else: merged.append((a,b))
        return merged
    def can_auto_register(self,operator,category):
        return bool(not self.registered and self.video and self.video!='local-demo' and self.duration>0 and self.watched/self.duration>=.95 and operator.strip() and category.strip())
    @property
    def watched(self):
        return min(self.duration,math.fsum(b-a for a,b in self.intervals))
    def sample(self, s):
        if not s or not s.get('id'):
            self.last=None; return
        if s['id'] != self.video:
            self.video=s['id']; self.reset(); self.duration=0
        self.title=s.get('title','')
        self.ad_showing=bool(s.get('adShowing',False))
        duration=float(s.get('duration',0))
        if not math.isfinite(duration) or duration<=0 or (self.ad_showing and self.duration>0):
            self._pending_duration=None
            self.last=None
            return
        if self.duration and abs(duration-self.duration)>1:
            if self._pending_duration is None or abs(duration-self._pending_duration)>1:
                self._pending_duration=duration
                self.last=None
                return
        self._pending_duration=None
        if self.duration and duration < self.duration-1:
            # A different media stream cannot establish coverage of this video.
            self.intervals=[]; self.last=None
        elif duration<self.duration:
            self.intervals=self.merge_intervals((a,min(b,duration)) for a,b in self.intervals)
        self.duration=duration
        p=float(s['position']); now=float(s['clock'])
        # Arm a fresh round only on a replay near the beginning, never on ads
        # or a stationary completed frame. Restored completed drafts work too.
        if (self.registered and not self.ad_showing and s.get('playing')
                and not s.get('seeking') and self.duration>0
                and p<=min(5.,self.duration*.05)):
            self.reset()
        if self.last and not self.ad_showing and self.duration > 0:
            old=self.last; dt=(now-old['clock'])/1000; delta=p-old['position']
            if old['playing'] and s['playing'] and not s.get('seeking') and not old.get('seeking') and 0<dt<=2 and 0<delta<=dt*old.get('rate',1)+.35:
                self.intervals=self.merge_intervals(self.intervals+[(max(0,old['position']),min(p,self.duration))])
        self.last=None if self.ad_showing else s
        self.position=p

def day_value(v, year=None):
    if isinstance(v, (int,float)): return (datetime(1899,12,30)+timedelta(days=v)).date().isoformat()
    if isinstance(v,(datetime,date)): return v.date().isoformat() if isinstance(v,datetime) else v.isoformat()
    s=str(v).strip()
    for fmt in ('%Y-%m-%d','%Y/%m/%d','%m/%d/%Y','%Y年%m月%d日'):
        try: return datetime.strptime(s,fmt).date().isoformat()
        except ValueError: pass
    # Yearless month/day headers belong to the record's year, including retries.
    # Keep explicit years intact and validate leap days in the actual target year.
    if year is not None:
        for fmt in ('%Y-%m-%d','%Y-%m/%d','%Y-%m月%d日'):
            try: return datetime.strptime(f'{year}-{s}',fmt).date().isoformat()
            except ValueError: pass
    return None

def locate(values,cfg,record,date_merges=None):
    def cell(r,c): return values[r-1][c-1] if r<=len(values) and c<=len(values[r-1]) else ''
    rows=[r for r in range(cfg['first_person_row'],len(values)+1) if str(cell(r,cfg['name_col'])).strip()==record['operator'].strip()]
    if len(rows)!=1: raise ValueError('汇总表姓名缺失或重复，请检查姓名列与起始行')
    current=None; counts=[]; notes=[]; merge_end=None
    boundaries={m.get('startColumnIndex',0)+1:m['endColumnIndex'] for m in (date_merges or [])
                if m.get('startRowIndex',0)<=cfg['date_row']-1<m['endRowIndex']}
    width=max(map(len,values),default=0)
    for c in range(1,width+1):
        if merge_end is not None and c>merge_end:
            current=None; merge_end=None
        raw=cell(cfg['date_row'],c)
        if c in boundaries:
            current=None; merge_end=boundaries[c]
        if raw!='' and raw is not None: current=day_value(raw,year=int(record['timestamp'][:4]))
        if current==record['timestamp'][:10]:
            label=str(cell(cfg['category_row'],c)).strip()
            if label==record['category']: counts.append(c)
            if label==cfg['reflection_header']: notes.append(c)
    if len(counts)!=1 or (record['reflection'] and len(notes)!=1):
        raise ValueError('日期/分类/认识栏匹配不唯一；请检查完整日期、表头行和分类')
    return rows[0],counts[0],notes[0] if notes else None

def log_values(r):
    return [r[k] for k in ('timestamp','operator','title','url','duration','watched','category','reflection','ratio','id')]+['是（用户确认已观看至少95%）' if r.get('completion_confirmed') else '否']

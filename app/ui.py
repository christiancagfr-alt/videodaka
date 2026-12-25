import calendar
import json
import shutil
import platform
import subprocess
import weakref
import time
from datetime import date
from pathlib import Path
from PySide6.QtCore import Qt, QUrl, QTimer, QThread, Signal, QDate, QRectF, QSize
from PySide6.QtGui import QColor, QTextCharFormat, QPainter, QPen, QShortcut, QKeySequence, QPixmap, QIcon, QPainterPath, QImageReader, QLinearGradient
from PySide6.QtWidgets import (QApplication,QMainWindow,QWidget,QVBoxLayout,QHBoxLayout,QLabel,
    QPushButton,QLineEdit,QTextEdit,QComboBox,QProgressBar,QSplitter,QTabWidget,QCalendarWidget,
    QDialog,QFormLayout,QSpinBox,QDialogButtonBox,QFileDialog,QMessageBox,QTableWidget,QTableWidgetItem,QScrollArea,QGridLayout,QFrame,QStackedWidget,QCheckBox,QPlainTextEdit,QHeaderView)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWebEngineCore import QWebEngineProfile,QWebEnginePage,QWebEngineSettings
from .core import (Store,Tracker,DEFAULTS,MIN_QUALIFYING_VIDEO_SECONDS,
                   MIN_WATCH_RATIO,DAILY_QUALIFIED_GOAL,GROWTH_TO_MATURE_DAYS,is_qualified_record,growth_stage)
from .sync import sync_pending,sync_status_message,GoogleSheets
from .downloads import DownloadDialog
from .capture import CAPTURE_VIDEO_RECT_SCRIPT,seek_video_script
from .playlists import Playlists
from .classification import classify, CoverReader, engine
from .security import safe_error,is_youtube_url,is_youtube_video_url,validate_sample,valid_video_id

_BACKGROUND_WORKERS=set()

def retain_background_worker(worker):
    _BACKGROUND_WORKERS.add(worker)
    ref=weakref.ref(worker)
    worker.finished.connect(lambda:_BACKGROUND_WORKERS.discard(ref()))

class BrowserPage(QWebEnginePage):
    def __init__(self,*args): super().__init__(*args); self.allow_local_demo=False
    def acceptNavigationRequest(self,url,kind,is_main_frame):
        if url.scheme() in ('http','https'): return True
        if self.allow_local_demo and url.scheme()=='data':
            return True
        return url.toString()=='about:blank'

class QComboBox(QComboBox):
    def __init__(self,*args): super().__init__(*args); self.setFocusPolicy(Qt.StrongFocus)
    def wheelEvent(self,event):
        if self.hasFocus(): super().wheelEvent(event)
        else: event.ignore()

class QSpinBox(QSpinBox):
    def __init__(self,*args): super().__init__(*args); self.setFocusPolicy(Qt.StrongFocus)
    def wheelEvent(self,event):
        if self.hasFocus(): super().wheelEvent(event)
        else: event.ignore()

def category_color(name):
    import hashlib
    hue=int(hashlib.sha256(name.encode('utf-8')).hexdigest()[:8],16)%360
    return QColor.fromHsv(hue,135,210)

def avatar_image(pixmap,size=256,circular=False):
    if pixmap.isNull(): return pixmap
    side=min(pixmap.width(),pixmap.height())
    square=pixmap.copy((pixmap.width()-side)//2,(pixmap.height()-side)//2,side,side)
    square=square.scaled(size,size,Qt.IgnoreAspectRatio,Qt.SmoothTransformation)
    if not circular: return square
    result=QPixmap(size,size); result.fill(Qt.transparent)
    painter=QPainter(result); painter.setRenderHint(QPainter.Antialiasing)
    clip=QPainterPath(); clip.addEllipse(QRectF(0,0,size,size)); painter.setClipPath(clip)
    painter.drawPixmap(0,0,square); painter.end()
    return result

class Worker(QThread):
    result=Signal(object)
    def __init__(self,root,cfg=None,retry_cfg=None): super().__init__(); self.root=root; self.cfg=cfg; self.retry_cfg=retry_cfg
    def run(self):
        store=Store(self.root)
        try:
            if self.retry_cfg is not None: store.remap_failed_records(self.retry_cfg)
            result=GoogleSheets(self.cfg).categories(self.cfg) if self.cfg else sync_pending(store)
            self.result.emit((True,result))
        except Exception as e: self.result.emit((False,safe_error(e)))
        finally: store.db.close()

class OAuthWorker(QThread):
    result=Signal(object)
    def __init__(self,path): super().__init__(); self.path=path
    def run(self):
        try:
            from .oauth import login
            client_id,email=login(self.path)
            self.result.emit((True,(self.path,client_id,email)))
        except Exception as e: self.result.emit((False,safe_error(e)))

class UpdateWorker(QThread):
    result=Signal(object)
    def run(self):
        try:
            from .updates import latest_release
            self.result.emit((True,latest_release()))
        except Exception as e: self.result.emit((False,safe_error(e)))

class DownloadUpdateWorker(QThread):
    result=Signal(object)
    def __init__(self,release): super().__init__(); self.release=release
    def run(self):
        try:
            from .updates import download_installer
            self.result.emit((True,download_installer(self.release)))
        except Exception as e: self.result.emit((False,safe_error(e)))

class Settings(QDialog):
    def __init__(self,cfg,parent,embedded=False):
        super().__init__(parent); self.owner=parent; self.setWindowTitle('设置与表格映射'); self.resize(600,720); self.fields={}
        layout=QVBoxLayout(self)
        if embedded:
            back=QPushButton('← 返回播放与登记'); back.setObjectName('secondary'); back.clicked.connect(lambda:parent.select_page(0)); layout.addWidget(back); self.back_to_player=back
        else: self.back_to_player=None
        scroll=QScrollArea(); scroll.setWidgetResizable(True); body=QWidget(); form=QFormLayout(body); scroll.setWidget(body); layout.addWidget(scroll)
        labels={'operator':'登记人姓名','mode':'同步模式','credentials':'Google 桌面应用 OAuth JSON','log_id':'日志表 ID','log_sheet':'日志工作表','summary_id':'汇总表 ID','summary_sheet':'汇总工作表', 'date_row':'日期表头行（完整日期或月日）','category_row':'分类表头行','name_col':'姓名列（A=1）','first_person_row':'人员起始行','reflection_header':'观后感栏标题','daily_goal':'每日合格目标','monthly_goal':'月度合格目标','theme':'主题','avatar':'头像符号 / Emoji','mood':'今日心情','log_header_row':'日志表头行','category_sheet':'分类来源工作表（可空）','category_col':'分类来源列'}
        for k,label in labels.items():
            if k=='avatar': k='avatar_path'; label='头像图片'
            sections={'operator':'登记人设置','credentials':'Google 账号连接','log_id':'谷歌表格绑定','date_row':'表格字段映射','daily_goal':'日历与成长目标','theme':'外观与个人资料','watch_download':'下载设置','log_header_row':'日志与分类字段映射'}
            if k in sections:
                heading=QLabel(sections[k]); heading.setStyleSheet('font-size:18px;font-weight:600;padding:18px 0 8px;'); form.addRow(heading)
            v=cfg[k]
            if k=='watch_download':
                widget=QCheckBox('播放时自动下载当前视频'); widget.setChecked(bool(v))
            elif k=='auto_install_ffmpeg':
                widget=QCheckBox('缺少 FFmpeg 时自动安装'); widget.setChecked(bool(v))
            elif k in ('mode','theme','download_quality'):
                widget=QComboBox()
                if k=='mode': widget.addItems(['local','google'])
                elif k=='download_quality': widget.addItems(['720','1080','1440','2160','best'])
                else:
                    for name,code in [('清新绿','sage'),('清新红','rose'),('暗黑','dark')]: widget.addItem(name,code)
                    widget.setCurrentIndex(max(0,widget.findData({'light':'sage'}.get(v,v))))
                if k!='theme': widget.setCurrentText(v)
            elif isinstance(v,int):
                widget=QSpinBox()
                if k=='daily_goal': widget.setRange(DAILY_QUALIFIED_GOAL,DAILY_QUALIFIED_GOAL); label='每日合格长视频目标（固定）'
                else: widget.setRange(1,10000)
                widget.setValue(DAILY_QUALIFIED_GOAL if k=='daily_goal' else v)
            else: widget=QLineEdit(str(v))
            self.fields[k]=widget
            if k in ('credentials','avatar_path'):
                widget.setReadOnly(True); widget.setPlaceholderText('未选择 OAuth 桌面应用文件')
                row=QWidget(); line=QHBoxLayout(row); line.setContentsMargins(0,0,0,0); line.addWidget(widget,1)
                choose=QPushButton('选择图片…' if k=='avatar_path' else '选择 OAuth 文件…'); choose.setObjectName('primary'); choose.clicked.connect(self.choose_avatar if k=='avatar_path' else self.choose); line.addWidget(choose)
                if k=='credentials':
                    authorize=QPushButton('连接 Google 账号'); authorize.clicked.connect(self.owner.authorize_google); line.addWidget(authorize); self.authorize_button=authorize
                if k=='avatar_path': widget.setPlaceholderText('上传 PNG / JPG / WebP 图片')
                form.addRow(label if k=='avatar_path' else '桌面应用 OAuth 配置',row)
                if k=='credentials':
                    self.google_status=QLabel(('已连接 Google 账号：'+cfg.get('oauth_email','')) if cfg.get('oauth_connected') else '尚未连接 Google 账号')
                    self.google_status.setWordWrap(True); form.addRow('账号状态',self.google_status)
            elif k in ('download_dir','ffmpeg_path'):
                row=QWidget(); line=QHBoxLayout(row); line.setContentsMargins(0,0,0,0); line.addWidget(widget,1)
                choose=QPushButton('选择…'); choose.clicked.connect(lambda checked=False,key=k:self.choose_download_path(key)); line.addWidget(choose); form.addRow(label,row)
            elif k in ('watch_download','auto_install_ffmpeg'):
                form.addRow(widget)
            else: form.addRow(label,widget)
        section=QLabel('下载设置'); section.setStyleSheet('font-size:18px;font-weight:600;padding:18px 0 8px;'); form.addRow(section)
        download_button=QPushButton('打开独立下载设置…'); download_button.clicked.connect(parent.open_download_settings); form.addRow(download_button)
        download_status=QLabel('选择边看边下载、画质、保存目录及缺少 FFmpeg 时的安装方式。'); download_status.setWordWrap(True); form.addRow(download_status)
        hint=QLabel('选择桌面应用 OAuth JSON，点击连接并在浏览器中选择 Google 邮箱。令牌保存到系统凭据库。该 Google 账号须能访问目标表格。'); hint.setWordWrap(True); form.addRow(hint)
        screenshot=QPushButton('截图设置…'); screenshot.clicked.connect(parent.open_screenshot_settings); form.addRow(screenshot)
        buttons=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText('保存设置'); buttons.button(QDialogButtonBox.Cancel).setText('恢复已保存设置')
        if embedded:
            self.setWindowFlags(Qt.Widget); buttons.accepted.connect(parent.save_settings_page); buttons.rejected.connect(parent.reload_settings_page)
        else: buttons.accepted.connect(self.accept); buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
    def choose(self):
        path,_=QFileDialog.getOpenFileName(self,'选择 Google 桌面应用 OAuth 配置','','JSON (*.json)')
        if path:
            try:
                from .oauth import oauth_client_id
                oauth_client_id(path)
            except (OSError,ValueError) as e:
                QMessageBox.warning(self,'文件不可用',str(e)); return
            self.fields['credentials'].setText(path); self.fields['credentials'].setToolTip(path)
    def choose_download_path(self,key):
        path=QFileDialog.getExistingDirectory(self,'选择下载目录') if key=='download_dir' else QFileDialog.getOpenFileName(self,'选择 FFmpeg','','FFmpeg (ffmpeg.exe ffmpeg)')[0]
        if path: self.fields[key].setText(path)
    def choose_avatar(self):
        path,_=QFileDialog.getOpenFileName(self,'选择头像图片','','图片 (*.png *.jpg *.jpeg *.webp *.bmp)')
        if not path: return
        reader=QImageReader(path); reader.setAutoTransform(True)
        if Path(path).stat().st_size>20*1024*1024:
            QMessageBox.warning(self,'图片过大','请选择小于 20 MB 的头像'); return
        dimensions=reader.size()
        if not dimensions.isValid() or dimensions.width()*dimensions.height()>40_000_000:
            QMessageBox.warning(self,'图片过大','请选择总像素不超过 4000 万的头像'); return
        reader.setAllocationLimit(128)
        pixmap=QPixmap.fromImage(reader.read())
        if pixmap.isNull(): QMessageBox.warning(self,'无法读取','请选择有效的图片文件。'); return
        # Copy into app storage so moving the source image will not break the avatar.
        import uuid
        destination=self.owner.store.root/'avatars'; destination.mkdir(exist_ok=True)
        target=destination/(uuid.uuid4().hex+'.png')
        if not avatar_image(pixmap).save(str(target),'PNG'):
            QMessageBox.warning(self,'保存失败','头像文件无法保存。'); return
        self.fields['avatar_path'].setText(str(target.resolve()))
    def values(self):
        result={}
        for k,w in self.fields.items():
            if isinstance(w,QSpinBox): result[k]=w.value()
            elif isinstance(w,QCheckBox): result[k]=w.isChecked()
            elif k=='theme': result[k]=w.currentData()
            elif isinstance(w,QComboBox): result[k]=w.currentText()
            elif isinstance(w,QPlainTextEdit): result[k]=w.toPlainText()
            else: result[k]=w.text().strip()
        return result

class HabitCalendar(QCalendarWidget):
    def __init__(self):
        super().__init__(); self.days={}; self.goal=2
        self.day_colors=('#397c5c','#a84450','#42454b')
        self.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
        self.setHorizontalHeaderFormat(QCalendarWidget.ShortDayNames)
        self.setGridVisible(False)
    def set_day_colors(self,qualified,missed,future):
        self.day_colors=(qualified,missed,future); self.updateCells()
    def paintCell(self,p,rect,d):
        p.save(); p.setRenderHint(QPainter.Antialiasing)
        if d.month()!=self.monthShown(): p.restore(); return
        qualified,missed,future=self.day_colors
        color=qualified if self.days.get(d.toString('yyyy-MM-dd'),0)>=self.goal else missed if d<=QDate.currentDate() else future
        center=rect.center(); size=min(26,rect.height()-5)
        p.setPen(Qt.NoPen); p.setBrush(QColor(color)); p.drawEllipse(QRectF(center.x()-size/2,center.y()-size/2,size,size))
        if d==QDate.currentDate():
            p.setBrush(Qt.NoBrush); p.setPen(QPen(QColor('#d9eade'),1.5)); p.drawEllipse(QRectF(center.x()-size/2-2,center.y()-size/2-2,size+4,size+4))
        p.setPen(QColor('#ffffff')); p.drawText(rect,Qt.AlignCenter,str(d.day())); p.restore()

class Sapling(QWidget):
    def __init__(self): super().__init__(); self.health=100; self.level=1; self.age_days=0; self.growth_size=.3; self.setMinimumSize(130,150)
    def paintEvent(self,event):
        p=QPainter(self); p.setRenderHint(QPainter.Antialiasing); p.translate(self.width()/2,self.height()-20)
        scale=min(self.width()/170,self.height()/180); p.scale(scale,scale)
        age=max(0,self.age_days); maturity=min(age/GROWTH_TO_MATURE_DAYS,1); later=max(0,(self.growth_size-1)/1.3)
        leaves=min(36,2+round(8*maturity+26*later)); stem=35+92*maturity
        trunk_width=2.4+4.2*later; leaf_scale=.72+.34*maturity+.38*later
        shadow=QLinearGradient(-40,0,40,0); shadow.setColorAt(0,QColor('#15171a')); shadow.setColorAt(.5,QColor('#101113')); shadow.setColorAt(1,QColor('#202226'))
        p.setPen(Qt.NoPen); p.setBrush(shadow); p.drawEllipse(QRectF(-42,-4,84,12))
        p.setPen(QPen(QColor('#668840'),trunk_width,Qt.SolidLine,Qt.RoundCap)); trunk=QPainterPath(); trunk.moveTo(0,-28); trunk.cubicTo(-5,-40,6,-stem,0,-28-stem); p.drawPath(trunk)
        for i in range(leaves):
            y=-42-i*(stem-10)/max(1,leaves-1); side=1 if i%2 else -1
            branch_len=20+12*maturity+17*later
            p.setPen(QPen(QColor('#6e9750'),1.1+later,Qt.SolidLine,Qt.RoundCap)); p.drawLine(0,y,side*branch_len,y-13-7*later)
            p.save(); p.translate(side*(branch_len-2),y-14-7*later); p.rotate(side*30); p.scale(leaf_scale,leaf_scale)
            leaf=QPainterPath(); leaf.moveTo(-19,0); leaf.cubicTo(-8,-17,14,-13,23,0); leaf.cubicTo(10,13,-10,14,-19,0)
            gradient=QLinearGradient(0,-12,0,12); gradient.setColorAt(0,QColor('#a1d66a' if self.health>=60 else '#c0aa66')); gradient.setColorAt(.45,QColor('#659d3c')); gradient.setColorAt(1,QColor('#2d612b'))
            p.setPen(QPen(QColor('#47702f'),.6)); p.setBrush(gradient); p.drawPath(leaf)
            p.setPen(QPen(QColor('#b5cf80'),.7)); p.drawLine(-16,0,20,0)
            for vx in (-8,0,8): p.drawLine(vx,0,vx+5,-6); p.drawLine(vx,0,vx+5,6)
            p.restore()
        pot=QPainterPath(); pot.moveTo(-27,-28); pot.lineTo(27,-28); pot.lineTo(20,1); pot.quadTo(0,8,-20,1); pot.closeSubpath()
        clay=QLinearGradient(-28,0,28,0); clay.setColorAt(0,QColor('#86503a')); clay.setColorAt(.3,QColor('#d59b73')); clay.setColorAt(1,QColor('#95563e'))
        p.setPen(Qt.NoPen); p.setBrush(clay); p.drawPath(pot); p.drawRoundedRect(QRectF(-30,-35,60,11),3,3)
        p.setBrush(QColor('#51382b')); p.drawEllipse(QRectF(-26,-36,52,9)); p.setBrush(QColor('#997451'))
        for sx in (-18,-9,2,13): p.drawEllipse(QRectF(sx,-33,2,1))

class Chart(QWidget):
    def __init__(self):
        super().__init__(); self.days={}; self.series={}; self.month=date.today().strftime('%Y-%m'); self.setMinimumHeight(125)
        self.text_color=QColor('#71877a'); self.grid_color=QColor('#d5e0d8')
    def paintEvent(self,event):
        p=QPainter(self); p.setRenderHint(QPainter.Antialiasing); p.setPen(self.text_color); p.drawText(10,20,'每日合格数量')
        n=calendar.monthrange(int(self.month[:4]),int(self.month[5:]))[1]; w=self.width()-60; h=self.height()-95
        series=self.series or {'合格总数':self.days}; peak=max(2,max((v for days in series.values() for v in days.values()),default=0))
        p.setPen(self.grid_color); p.drawLine(35,55+h,35+w,55+h)
        for tick in range(peak+1):
            if peak>10 and tick%max(1,peak//5): continue
            p.setPen(self.text_color); p.drawText(5,int(60+h-tick*h/peak),str(tick))
        x=15
        for name,days in series.items():
            color=category_color(name); p.setPen(color); p.drawText(x,40,name); x+=p.fontMetrics().horizontalAdvance(name)+25
            vals=[days.get(f'{self.month}-{i:02}',0) for i in range(1,n+1)]; p.setPen(QPen(color,2))
            limit=date.today().day if self.month==date.today().strftime('%Y-%m') else n
            for i in range(1,limit): p.drawLine(35+(i-1)*w/(n-1),55+h-vals[i-1]*h/peak,35+i*w/(n-1),55+h-vals[i]*h/peak)
        p.drawText(15,self.height()-5,'1'); p.drawText(self.width()-30,self.height()-5,str(n))

class ReviewChart(QWidget):
    def __init__(self,kind):
        super().__init__(); self.kind=kind; self.rows=[]; self.month=date.today().strftime('%Y-%m'); self.setMinimumHeight(250)
        self.text_color=QColor('#71877a'); self.axis_color=QColor('#d5e0d8'); self.accent_color=QColor('#397c5c')
    def paintEvent(self,event):
        p=QPainter(self); p.setRenderHint(QPainter.Antialiasing); p.setPen(self.text_color)
        if not self.rows:
            p.drawText(self.rect(),Qt.AlignCenter,'本月暂无登记数据，完成观看后在这里复盘。'); return
        if self.kind=='categories':
            counts={}
            for row in self.rows: counts[row['category']]=counts.get(row['category'],0)+1
            counts=sorted(counts.items(),key=lambda x:-x[1]); colors=['#65b885','#65add0','#d5aa66','#b68aca','#cf737c']
            if len(counts)>7: counts=counts[:6]+[('其他',sum(n for _,n in counts[6:]))]
            size=min(self.height()-50,self.width()*.42); x=20; y=(self.height()-size)/2; angle=90*16
            for i,(name,n) in enumerate(counts):
                span=round(n/len(self.rows)*360*16); p.setPen(Qt.NoPen); p.setBrush(category_color(name)); p.drawPie(QRectF(x,y,size,size),angle,-span); angle-=span
                p.setPen(self.text_color); p.drawText(int(size+45),30+i*24,f'{name}  {n} 次 · {n/len(self.rows):.0%}')
        else:
            n=calendar.monthrange(int(self.month[:4]),int(self.month[5:]))[1]; w=self.width()-70; h=self.height()-60; last=None
            p.setPen(self.axis_color); p.drawLine(45,25+h,45+w,25+h)
            for percent in (0,50,100):
                yy=25+h-percent*h/100; p.drawText(2,int(yy+5),f'{percent}%')
            for day in range(1,n+1):
                records=[r for r in self.rows if r['timestamp'][8:10]==f'{day:02}']
                if not records: last=None; continue
                rate=sum(is_qualified_record(r) for r in records)/len(records); x=45+(day-1)*w/(n-1); y=25+h-rate*h
                p.setPen(QPen(self.accent_color,2))
                if last: p.drawLine(*last,x,y)
                p.setBrush(self.accent_color); p.drawEllipse(QRectF(x-4,y-4,8,8)); last=(x,y)
            p.drawText(45,self.height()-8,'1 日'); p.drawText(self.width()-55,self.height()-8,f'{n} 日')

class Window(QMainWindow):
    def __init__(self,root,offline=False):
        super().__init__(); self.store=Store(root); self.cfg=self.store.config(); self.tracker=Tracker(); self.worker=None; self.oauth_worker=None; self.offline=offline
        self.remove_legacy_extension_source()
        self.setWindowTitle('静心 · 视频学习与灵修'); self.resize(1420,930)
        icon=QIcon(str(Path(__file__).resolve().parents[1]/'assets'/'devotionflow.png'))
        self.setWindowIcon(icon)
        outer=QWidget(); layout=QVBoxLayout(outer); self.setCentralWidget(outer)
        bar=QHBoxLayout(); brand=QLabel(); brand.setPixmap(QPixmap(str(Path(__file__).resolve().parents[1]/'assets'/'devotionflow.png')).scaled(40,40,Qt.KeepAspectRatio,Qt.SmoothTransformation)); bar.addWidget(brand); title=QLabel('静心片刻，让所见成为成长'); title.setStyleSheet('font-size:20px;font-weight:600'); bar.addWidget(title); bar.addStretch()
        for title,callback in [('打开 YouTube',self.open_youtube),('切换主题',self.toggle_theme),('设置',self.settings),('重试同步',lambda:self.sync(manual=True)),('检查更新',lambda:self.check_for_updates(manual=True))]:
            b=QPushButton(title); b.clicked.connect(callback); bar.addWidget(b)
            if title=='检查更新': self.update_button=b
        layout.addLayout(bar); self.banner=QLabel(); layout.addWidget(self.banner)
        split=QSplitter(); layout.addWidget(split,1); left=QWidget(); ll=QVBoxLayout(left); nav=QHBoxLayout()
        self.browser=QWebEngineView(); self.profile=QWebEngineProfile('devotion',self.browser)
        self.profile.setPersistentStoragePath(str(Path(root).resolve()/'browser'))
        self.profile.setCachePath(str(Path(root).resolve()/'browser-cache'))
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.ForcePersistentCookies)
        self.profile.setHttpAcceptLanguage('zh-CN,zh;q=0.9,en;q=0.7')
        self.browser.setPage(BrowserPage(self.profile,self.browser))
        for attribute in (QWebEngineSettings.LocalContentCanAccessFileUrls,QWebEngineSettings.LocalContentCanAccessRemoteUrls,QWebEngineSettings.JavascriptCanAccessClipboard,QWebEngineSettings.JavascriptCanPaste):
            self.browser.settings().setAttribute(attribute,False)
        self.address=QLineEdit('https://www.youtube.com'); self.address.returnPressed.connect(self.navigate)
        for title,fn in [('←',self.browser.back),('↻',self.browser.reload)]:
            b=QPushButton(title); b.clicked.connect(fn); nav.addWidget(b)
        nav.addWidget(self.address); ll.addLayout(nav); ll.addWidget(self.browser); split.addWidget(left)
        self.browser.urlChanged.connect(lambda u:self.address.setText(u.toString() if u.scheme() in ('http','https') else 'https://www.youtube.com'))
        tabs=QTabWidget(); split.addWidget(tabs); split.setSizes([940,450]); tabs.setMinimumWidth(390)
        watch=QWidget(); form=QVBoxLayout(watch); tabs.addTab(watch,'观看登记')
        self.title=QLabel('打开视频，开始今天的学习'); self.title.setWordWrap(True); self.title.setStyleSheet('font-size:21px;font-weight:600'); form.addWidget(self.title)
        self.metrics=QLabel('等待视频'); form.addWidget(self.metrics); self.progress=QProgressBar(); form.addWidget(self.progress)
        self.category=QComboBox(); self.category.setEditable(True); form.addWidget(QLabel('视频分类')); form.addWidget(self.category)
        refresh=QPushButton('读取在线历史分类'); refresh.clicked.connect(self.categories); form.addWidget(refresh); self.category_refresh_button=refresh
        self.reflection=QTextEdit(); self.reflection.setPlaceholderText('今天有哪些触动？记录你的认识与感想（选填）'); form.addWidget(self.reflection)
        self.submit=QPushButton(self.registration_button_text()); self.submit.setMinimumHeight(46); self.submit.clicked.connect(self.register); form.addWidget(self.submit)
        self.status=QLabel('登记后先保存本地，再同步。'); self.status.setWordWrap(True); form.addWidget(self.status); form.addStretch()
        habit=QWidget(); hl=QVBoxLayout(habit); tabs.addTab(habit,'成长看板')
        self.tree=QLabel(); self.tree.setWordWrap(True); self.tree.setStyleSheet('font-size:22px'); hl.addWidget(self.tree)
        moodrow=QHBoxLayout(); self.mood=QComboBox(); self.mood.addItems(['平静','感恩','喜悦','疲惫','低落']); self.mood.setCurrentText(self.cfg['mood']); self.mood.currentTextChanged.connect(self.save_mood); moodrow.addWidget(QLabel('今日心情')); moodrow.addWidget(self.mood); hl.addLayout(moodrow)
        self.calendar=HabitCalendar(); self.calendar.currentPageChanged.connect(self.refresh); hl.addWidget(self.calendar)
        self.summary=QLabel(); self.summary.setWordWrap(True); hl.addWidget(self.summary); self.chart=Chart(); hl.addWidget(self.chart); hl.addStretch()
        # Present the journal, calendar and growth together, as in the reference.
        tabs.removeTab(tabs.indexOf(habit))
        dashboard=QWidget(); dl=QVBoxLayout(dashboard); dl.setContentsMargins(16,8,8,8); dl.setSpacing(14)
        heading=QLabel('灵修成长看板'); heading.setObjectName('heading'); dl.addWidget(heading)
        self.welcome=QLabel(); self.welcome.setObjectName('welcome'); dl.addWidget(self.welcome)
        def card(title):
            box=QFrame(); box.setObjectName('card'); content=QVBoxLayout(box); content.setContentsMargins(16,12,16,12)
            label=QLabel(title); label.setObjectName('eyebrow'); content.addWidget(label); return box,content
        grid=QGridLayout(); grid.setSpacing(12); dl.addLayout(grid)
        calbox,cl=card('习惯日历  /  HABIT TRACKER'); cl.addWidget(self.calendar); self.calendar.setMinimumWidth(270); self.calendar.setFixedHeight(235); grid.addWidget(calbox,0,0)
        plantbox,pl=card('小树成长'); self.plant=Sapling(); pl.addWidget(self.plant); pl.addWidget(self.tree); self.tree.setStyleSheet('font-size:12px;'); self.healthbar=QProgressBar(); self.healthbar.setFixedHeight(7); self.healthbar.setTextVisible(False); pl.addWidget(self.healthbar); grid.addWidget(plantbox,0,1)
        analysis,al=card('月度数据  /  MONTHLY ANALYTICS'); self.statline=QLabel(); self.statline.setObjectName('statline'); al.addWidget(self.statline); al.addWidget(self.chart); al.addWidget(self.summary); dl.addWidget(analysis)
        goals,gl=card('今日目标'); self.dailybar=QProgressBar(); gl.addWidget(self.dailybar); mr=QHBoxLayout(); mr.addWidget(QLabel('此刻的心情')); mr.addWidget(self.mood); gl.addLayout(mr); dl.addWidget(goals)
        dl.addStretch(); split.addWidget(dashboard); tabs.setParent(None)
        journal, jl=card('观看笔记  /  JOURNAL'); jl.addWidget(self.title); jl.addWidget(self.metrics); jl.addWidget(self.progress)
        cr=QHBoxLayout(); cr.addWidget(QLabel('分类')); cr.addWidget(self.category,1); cr.addWidget(refresh); jl.addLayout(cr)
        self.category_hint=QLabel('未识别时请手动选择分类')
        self.category_hint.setWordWrap(True)
        jl.addWidget(self.category_hint)
        self.category.lineEdit().textEdited.connect(self.manual_category)
        self.category.activated.connect(self.manual_category)
        self._category_locked=False
        self._ocr_worker=None
        self._ocr_engine=engine()
        self._ocr_attempt=0
        self._ocr_time=0
        self.reflection.setFixedHeight(75); jl.addWidget(self.reflection)
        self.completion_confirm_checkbox=QCheckBox('我已实际观看至少 95%（包括从记忆点续播）')
        self.completion_confirm_checkbox.setToolTip('勾选后按你的确认计入达标；软件仍会如实保存检测到的观看时长。')
        self.completion_confirm_checkbox.setVisible(False)
        self.completion_confirm_checkbox.toggled.connect(self.manual_confirmation_changed)
        jl.addWidget(self.completion_confirm_checkbox)
        actions=QHBoxLayout(); self.submit.setObjectName('primary'); actions.addWidget(self.submit,1); jl.addLayout(actions); jl.addWidget(self.status); ll.addWidget(journal)
        self.browser.setMinimumHeight(300); ll.setStretch(1,1)
        split.setSizes([790,610]); dashboard.setMinimumWidth(560); self.resize(1480,960)
        self._probe_pending=False
        self._last_tracking_ui_update=0.0
        self.browser.loadStarted.connect(self.loading_started)
        self.browser.loadFinished.connect(self.loaded)
        self.browser_status=QLabel('内嵌 YouTube · 可搜索、登录及播放'); ll.insertWidget(1,self.browser_status)
        self.build_pages(layout,bar,split,left,ll,nav,journal,jl,dashboard,analysis,goals,brand)
        self.manual_register_pending=False
        self.probe=Path(__file__).with_name('probe.js').read_text('utf-8'); self.timer=QTimer(self); self.timer.timeout.connect(self.poll); self.timer.start(500)
        self._sync_manual_requested=False
        self.retry=QTimer(self); self.retry.timeout.connect(self.sync); self.retry.start(60000)
        self.apply_theme(); self.refresh()
        for label in self.findChildren(QLabel): label.setTextFormat(Qt.PlainText)
        self.resume_position=None; self.draft_loading=False
        self.download_dialog=DownloadDialog(self)
        self.update_worker=None; self.update_download_worker=None
        self._screenshot_pending=False
        self.screenshot_timer=QTimer(self); self.screenshot_timer.timeout.connect(self.capture_scheduled_screenshot)
        if self.cfg.get('screenshot_interval',0): self.screenshot_timer.start(self.cfg['screenshot_interval']*1000)
        self.draft_timer=QTimer(self); self.draft_timer.setSingleShot(True); self.draft_timer.timeout.connect(self.save_draft)
        self.reflection.textChanged.connect(self.schedule_draft); self.category.currentTextChanged.connect(self.schedule_draft)
        self.autosave=QTimer(self); self.autosave.timeout.connect(self.save_draft); self.autosave.start(1000)
        if offline: self.demo()
        else:
            saved=self.store.load_state('last:'+self.draft_scope())
            if saved and valid_video_id(saved):
                choice=QMessageBox(self); choice.setWindowTitle('继续上次观看？')
                choice.setText('检测到上次未完成的视频。要继续上次的视频和观看进度吗？')
                choice.setInformativeText('选择“回到 YouTube 首页”不会清除已保存的进度、分类和观后感。')
                resume=choice.addButton('继续上次视频',QMessageBox.AcceptRole)
                home=choice.addButton('回到 YouTube 首页',QMessageBox.DestructiveRole)
                choice.setDefaultButton(home); choice.exec()
                if choice.clickedButton() is resume:
                    self.restore_draft(saved); self.browser.setUrl(QUrl('https://www.youtube.com/watch?v='+saved))
                    self.status.setText('已恢复上次视频与观看进度。')
                else: self.browser.setUrl(QUrl('https://www.youtube.com/?hl=zh-CN'))
            else: self.browser.setUrl(QUrl('https://www.youtube.com/?hl=zh-CN'))
            QTimer.singleShot(3500,self.check_for_updates)
    def draft_scope(self): return self.cfg['mode']+':'+self.cfg['operator']
    def schedule_draft(self,*args):
        if not self.draft_loading: self.draft_timer.start(350)
    def save_draft(self):
        if self.draft_loading or not self.tracker.video or self.tracker.video=='local-demo': return
        from datetime import datetime
        self.store.save_state('draft:'+self.draft_scope()+':'+self.tracker.video,dict(tracker=self.tracker.snapshot(),category=self.category.currentText(),reflection=self.reflection.toPlainText(),saved_at=datetime.now().astimezone().isoformat(timespec='seconds')))
        self.store.save_state('last:'+self.draft_scope(),self.tracker.video)
    def restore_draft(self,video):
        saved=self.store.load_state('draft:'+self.draft_scope()+':'+video)
        if not isinstance(saved,dict): saved={}
        category=saved.get('category')
        category=category.strip() if isinstance(category,str) else ''
        reflection=saved.get('reflection')
        self._category_locked=False
        self._ocr_attempt=0
        self._ocr_time=0
        self.draft_loading=True; self.tracker=Tracker(); self.tracker.video=video
        self.category.setCurrentText(category)
        self.reflection.setPlainText(reflection if isinstance(reflection,str) else '')
        self._category_locked=bool(self.category.currentText().strip())
        self.category_hint.setText('已保留草稿分类' if self._category_locked else '未识别时请手动选择分类')
        self.resume_position=None
        if saved:
            try:
                if not isinstance(saved.get('tracker'),dict) or saved['tracker'].get('video')!=video:
                    raise ValueError('草稿视频不匹配')
                self.tracker.restore(saved['tracker'])
            except (ValueError,TypeError,KeyError):
                self.status.setText('无法恢复播放进度，已保留本视频的分类和笔记。')
            else:
                self.tracker.registered=self.tracker.registered or self.store.has_record(self.tracker.round_id)
                t=self.tracker
                at_end=t.duration>0 and t.position>=max(t.duration*.95,t.duration-3)
                self.resume_position=0 if t.registered or at_end else t.position
        self.draft_loading=False
    def manual_category(self,*args):
        self._category_locked=True
        self.category_hint.setText('已手动选择，当前视频不再自动修改')

    def suggest_category(self,data):
        if self._category_locked or data.get('adShowing') or self.tracker.registered: return
        title=data.get('classificationTitle') or data.get('title','')
        category=classify(title,data.get('channel',''))
        if category:
            self.category.setCurrentText(category)
            self.category_hint.setText('根据频道自动选择' if category=='新时代报道' else '根据标题自动选择')
            return
        if self.category.currentText() or not self._ocr_engine or self._ocr_attempt>=3: return
        if self._ocr_worker and self._ocr_worker.isRunning(): return
        now=time.monotonic()
        if now<self._ocr_time: return
        frame=None
        if self._ocr_attempt:
            rect=data.get('videoRect')
            if not self.browser.isVisible() or not isinstance(rect,list) or len(rect)!=4: return
            if not all(isinstance(v,int) and abs(v)<20000 for v in rect): return
            area=QRectF(*rect).toRect().intersected(self.browser.rect())
            if area.width()<160 or area.height()<90: return
            frame=self.browser.grab(area).toImage()
        self._ocr_attempt+=1
        self._ocr_time=now+5
        worker=CoverReader(data['id'],frame)
        self._ocr_worker=worker
        worker.result.connect(self.cover_category)
        retain_background_worker(worker)
        worker.start()

    def cover_category(self,key,source,category):
        if self._category_locked or self.category.currentText() or self.tracker.registered: return
        if key!=self.current_page_video_id() or key!=self.tracker.video: return
        self.category.setCurrentText(category)
        self.category_hint.setText('根据'+source+'文字自动选择')

    def screenshot(self):
        self.capture_video_frame(automatic=False)
    def capture_scheduled_screenshot(self):
        self.capture_video_frame(automatic=True)
    def capture_video_frame(self,automatic):
        if self._screenshot_pending: return
        if not is_youtube_url(self.browser.url().toString()):
            if not automatic: self.status.setText('请先在 YouTube 打开一个视频，再进行截图。')
            return
        self._screenshot_pending=True
        self.browser.page().runJavaScript(CAPTURE_VIDEO_RECT_SCRIPT,lambda rect:self.save_video_frame(rect,automatic))
    def save_video_frame(self,rect,automatic):
        if isinstance(rect,str):
            try: rect=json.loads(rect)
            except (TypeError,json.JSONDecodeError): rect=None
        if not isinstance(rect,dict) or not all(isinstance(rect.get(k),(int,float)) for k in ('x','y','w','h')):
            self._screenshot_pending=False
            if not automatic:
                detail=rect.get('message','') if isinstance(rect,dict) else ''
                self.status.setText('没有找到可截取的视频画面。请确认视频已开始播放后重试；若播放器刚打开，可等待几秒。'+(('（'+detail+'）') if detail else ''))
            return
        if automatic and not rect.get('playing'):
            self._screenshot_pending=False; return
        QTimer.singleShot(120,lambda:self._save_video_frame_now(rect,automatic))
    def _save_video_frame_now(self,rect,automatic):
        self._screenshot_pending=False
        viewport=self.browser
        pixmap=viewport.grab()
        scale=pixmap.width()/max(1,viewport.width())
        x=max(0,round(rect['x']*scale)); y=max(0,round(rect['y']*scale))
        w=min(pixmap.width()-x,round(rect['w']*scale)); h=min(pixmap.height()-y,round(rect['h']*scale))
        if w<=0 or h<=0:
            if not automatic: self.status.setText('视频区域当前不可见，无法截图。')
            return
        image=pixmap.copy(x,y,w,h)
        from datetime import datetime
        directory=Path(self.cfg.get('screenshot_dir') or (self.store.root/'screenshots')).expanduser()
        try:
            directory.mkdir(parents=True,exist_ok=True)
            video_id=(self.tracker.video or 'youtube')[:128]
            stamp=datetime.now().astimezone().strftime('%Y%m%d-%H%M%S-%f')
            path=directory/f'{stamp}-{video_id}.png'
            if not image.save(str(path),'PNG'): raise OSError('PNG 保存失败')
            self.status.setText(('定时截图已保存：' if automatic else '视频截图已保存：')+str(path))
        except OSError as error: self.status.setText('截图保存失败：'+safe_error(error))
    def open_screenshot_settings(self):
        dialog=QDialog(self); dialog.setWindowTitle('截图设置'); dialog.resize(540,220); form=QVBoxLayout(dialog)
        enabled=QCheckBox('播放期间定时自动截取视频画面'); enabled.setChecked(bool(self.cfg.get('screenshot_interval',0))); form.addWidget(enabled)
        seconds=QComboBox(); seconds.addItems(['5','10','15','30','60']); seconds.setCurrentText(str(self.cfg.get('screenshot_interval') or 5)); form.addWidget(QLabel('截取间隔（秒）')); form.addWidget(seconds)
        row=QHBoxLayout(); path=QLineEdit(self.cfg.get('screenshot_dir') or str(self.store.root/'screenshots')); choose=QPushButton('选择目录…')
        choose.clicked.connect(lambda:self.choose_screenshot_directory(path)); row.addWidget(QLabel('保存目录')); row.addWidget(path,1); row.addWidget(choose); form.addLayout(row)
        hint=QLabel('手动截图按钮会直接保存当前 YouTube 视频区域，不包含网页周围内容或播放器控件。定时截图仅在播放时保存。'); hint.setWordWrap(True); form.addWidget(hint)
        buttons=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel); buttons.accepted.connect(lambda:self.save_screenshot_settings(dialog,enabled,seconds,path)); buttons.rejected.connect(dialog.reject); form.addWidget(buttons); dialog.exec()
    def choose_screenshot_directory(self,line):
        selected=QFileDialog.getExistingDirectory(self,'选择截图保存目录',line.text())
        if selected: line.setText(selected)
    def save_screenshot_settings(self,dialog,enabled,seconds,path):
        directory=path.text().strip()
        if not directory: QMessageBox.warning(dialog,'截图设置','请选择截图保存目录。'); return
        interval=int(seconds.currentText()) if enabled.isChecked() else 0
        self.cfg.update(screenshot_dir=directory,screenshot_interval=interval); self.store.save_config(self.cfg)
        if interval: self.screenshot_timer.start(interval*1000)
        else: self.screenshot_timer.stop()
        dialog.accept(); self.status.setText('截图设置已保存。'+(f'播放时每 {interval} 秒自动截图。' if interval else '自动截图已关闭；仍可手动截图。'))
    def open_downloads(self): self.download_dialog.download_current(self.browser.url().toString())
    def open_download_settings(self):
        self.download_dialog.open_settings()
    def authorize_google(self):
        if self.oauth_worker and self.oauth_worker.isRunning():
            self.settings_page.google_status.setText('授权请求仍在处理中。浏览器显示授权完成后，请回到此窗口等待账号验证结果，不要重复点击。')
            return
        path=self.settings_page.fields['credentials'].text().strip()
        try:
            from .oauth import oauth_client_id
            oauth_client_id(path)
        except (OSError,ValueError) as e:
            QMessageBox.warning(self,'Google 登录设置',str(e)); return
        self.status.setText('正在打开默认浏览器，请登录并批准 DevotionFlow 访问 Google Sheets。')
        self.settings_page.google_status.setText('正在等待 Google 授权，最长约 5 分钟。浏览器显示授权结果后，请回到此处等待应用验证令牌；请勿重复发起授权。')
        self.settings_page.authorize_button.setEnabled(False); self.settings_page.authorize_button.setText('授权处理中…')
        self.cfg.update(credentials=path,oauth_client_file=path); self.store.save_config(self.cfg)
        self.category_refresh_button.setEnabled(False)
        self.oauth_worker=OAuthWorker(path); self.oauth_worker.result.connect(self.google_authorized); retain_background_worker(self.oauth_worker); self.oauth_worker.start()
    def check_for_updates(self,manual=False):
        if self.update_worker and self.update_worker.isRunning(): return
        if not manual and self.cfg.get('last_update_check')==date.today().isoformat(): return
        if not manual:
            self.cfg['last_update_check']=date.today().isoformat(); self.store.save_config(self.cfg)
        self._manual_update_check=manual
        self.update_worker=UpdateWorker(); self.update_worker.result.connect(self.update_checked); retain_background_worker(self.update_worker); self.update_worker.start()
    def update_checked(self,result):
        ok,value=result; manual=self._manual_update_check
        if not ok:
            if manual: QMessageBox.warning(self,'检查更新','暂时无法检查更新：'+str(value))
            return
        if not value:
            if manual:
                from .updates import VERSION
                QMessageBox.information(self,'检查更新',f'当前已是最新版本（{VERSION}）。')
            return
        from .updates import VERSION
        answer=QMessageBox.question(self,'发现新版本',f'当前版本：{VERSION}\n发现版本：{value["version"]}\n\n现在从官方发布源下载并启动安装程序吗？',QMessageBox.Yes|QMessageBox.No,QMessageBox.Yes)
        if answer==QMessageBox.Yes:
            self.status.setText(f'正在下载 DevotionFlow {value["version"]} 安装包并验证 SHA-256…')
            self.update_download_worker=DownloadUpdateWorker(value)
            self.update_download_worker.result.connect(self.update_downloaded)
            retain_background_worker(self.update_download_worker); self.update_download_worker.start()
    def update_downloaded(self,result):
        ok,value=result
        if not ok:
            self.status.setText('更新下载失败：'+str(value))
            QMessageBox.warning(self,'更新下载失败',str(value)); return
        try:
            if platform.system()=='Windows':
                subprocess.Popen([str(value),'/CLOSEAPPLICATIONS','/RESTARTAPPLICATIONS'],close_fds=True)
                QApplication.quit()
            elif platform.system()=='Darwin':
                subprocess.Popen(['open',str(value)],close_fds=True)
                QMessageBox.information(self,'安装包已打开','新版已下载并通过 SHA-256 校验。请在打开的磁盘映像中将 DevotionFlow 拖入“应用程序”并替换旧版。')
                self.status.setText('新版安装包已下载并打开。')
            else:
                QMessageBox.information(self,'更新安装包已下载',f'安装包已通过 SHA-256 校验：\n{value}')
        except OSError as e:
            QMessageBox.warning(self,'启动安装程序失败',safe_error(e))
    def google_authorized(self,result):
        ok,value=result
        self.category_refresh_button.setEnabled(True)
        self.settings_page.authorize_button.setEnabled(True); self.settings_page.authorize_button.setText('连接 Google 账号')
        if not ok:
            message=str(value)
            self.settings_page.google_status.setText('Google 授权未完成：'+message+'。可以检查登录邮箱及授权页面，再重新尝试。')
            self.status.setText('Google 授权失败：'+message); return
        path,client_id,email=value
        self.cfg.update(mode='google',credentials=path,oauth_client_file=path,oauth_connected=True,oauth_email=email)
        self.settings_page.fields['credentials'].setText(path)
        self.settings_page.fields['mode'].setCurrentText('google'); self.store.save_config(self.cfg); self.refresh()
        self.settings_page.google_status.setText('已连接 Google 账号：'+email+'（登录令牌已从系统凭据库读回验证）')
        self.status.setText('已连接 Google 账号：'+email+'。该账号须有目标表格访问权限。'); self.sync()
    def build_pages(self,layout,bar,split,left,ll,nav,journal,jl,dashboard,analysis,goals,brand):
        self.fullscreen_active=False
        # A persistent browser stays alive while other pages are selected.
        layout.removeItem(bar); bar.setParent(None)
        self.topbar=QWidget(); self.topbar.setLayout(bar); layout.insertWidget(0,self.topbar)
        self.avatar=QPushButton(); self.avatar.setFixedSize(48,42); self.avatar.clicked.connect(lambda:self.select_page(1)); bar.addWidget(self.avatar)
        self.brand_icon=brand
        self.sidebar_toggle=QPushButton('☰'); self.sidebar_toggle.setToolTip('收起 / 展开导航栏'); self.sidebar_toggle.clicked.connect(self.toggle_sidebar); bar.insertWidget(0,self.sidebar_toggle)
        layout.removeWidget(split)
        body=QHBoxLayout(); layout.addLayout(body,1)
        self.sidebar=QFrame(); self.sidebar.setFixedWidth(175); sl=QVBoxLayout(self.sidebar); sl.setContentsMargins(8,20,8,12)
        sl.addWidget(QLabel('DEVOTION FLOW')); sl.addSpacing(24); self.nav_buttons=[]
        self.pages=QStackedWidget(); body.addWidget(self.sidebar); body.addWidget(self.pages,1)
        for i,name in enumerate(['▶  播放与登记','▦  日历与小树','◷  数据分析','⚙  系统设置','◴  播放历史','▤  登记记录']):
            button=QPushButton(name); button.setCheckable(True); button.setMinimumHeight(48); button.clicked.connect(lambda checked=False,index=i:self.select_page(index)); sl.addWidget(button); self.nav_buttons.append(button)
        sl.addStretch(); sl.addWidget(QLabel('专注每一次成长'))
        dashboard.setMinimumWidth(0); dashboard.setParent(None); split.setParent(self.pages); self.pages.addWidget(split)
        # Quick log goes beside the full-height browser, rather than below it.
        ll.removeWidget(journal); split.addWidget(journal); journal.setMinimumWidth(290); journal.setMaximumWidth(370); self.quicklog=journal
        self.reflection.setMinimumHeight(120); self.reflection.setMaximumHeight(220); jl.addStretch(1)
        controls=QHBoxLayout()
        self.list_button=QPushButton('我的播放列表')
        self.list_next=QPushButton('下一条')
        self.list_stop=QPushButton('退出顺播')
        for button in (self.list_button,self.list_next,self.list_stop): controls.addWidget(button)
        jl.addLayout(controls)
        self.playlists=Playlists(self)
        self.list_button.clicked.connect(self.playlists.show)
        self.list_next.clicked.connect(self.playlists.advance)
        self.list_stop.clicked.connect(self.playlists.stop)
        self.browser.urlChanged.connect(self.playlist_navigation)
        split.setSizes([1000,320]); self.browser.setMinimumHeight(0)
        ll.removeItem(nav); nav.setParent(None)
        self.player_nav=QWidget(); self.player_nav.setLayout(nav); ll.insertWidget(0,self.player_nav)
        full=QPushButton('全屏  F11'); full.clicked.connect(self.toggle_fullscreen); nav.addWidget(full)
        for name,callback in [('截图',self.screenshot),('下载设置',self.open_download_settings),('下载当前视频',self.open_downloads)]:
            button=QPushButton(name); button.clicked.connect(callback); nav.addWidget(button)
        exitbutton=QPushButton('退出全屏  Esc',self.browser); exitbutton.clicked.connect(self.exit_fullscreen); exitbutton.move(18,18); exitbutton.hide(); self.exitbutton=exitbutton
        self.browser.settings().setAttribute(QWebEngineSettings.FullScreenSupportEnabled,True)
        self.browser.page().fullScreenRequested.connect(self.web_fullscreen)
        self.f11=QShortcut(QKeySequence('F11'),self); self.f11.activated.connect(self.toggle_fullscreen)
        self.esc=QShortcut(QKeySequence('Escape'),self); self.esc.activated.connect(self.exit_fullscreen)
        dashboard.layout().removeWidget(analysis); analysis.setParent(None)
        self.pages.addWidget(dashboard); self.calendar.setFixedHeight(360); self.plant.setMinimumHeight(260)
        self.day_details=QLabel(); self.day_details.setWordWrap(True); dashboard.layout().insertWidget(3,self.day_details)
        # Day details are summarized here; full rows remain on history pages.
        self.calendar.selectionChanged.connect(self.selected_day)
        analytics=QWidget(); av=QVBoxLayout(analytics); title=QLabel('数据分析与复盘'); title.setObjectName('heading'); av.addWidget(title)
        monthbar=QHBoxLayout(); monthbar.addWidget(QLabel('查看月份')); self.analytics_month=QComboBox(); self.analytics_month.currentTextChanged.connect(self.refresh_analytics); monthbar.addWidget(self.analytics_month); monthbar.addStretch(); av.addLayout(monthbar)
        av.addWidget(analysis); self.chart.setMinimumHeight(250)
        charts=QHBoxLayout(); self.category_chart=ReviewChart('categories'); self.trend_chart=ReviewChart('trend')
        for title,widget in [('分类占比（登记次数）',self.category_chart),('每日合格长视频占比（时长≥20分钟且观看≥95%）',self.trend_chart)]:
            box=QFrame(); box.setObjectName('card'); bv=QVBoxLayout(box); bv.addWidget(QLabel(title)); bv.addWidget(widget); charts.addWidget(box)
        av.addLayout(charts)
        self.pages.addWidget(analytics)
        self.settings_page=Settings(self.cfg,self,embedded=True); self.pages.addWidget(self.settings_page)
        self.playback_history_page=self.history_page('播放历史','播放历史显示已保存的观看登记；双击视频可重新打开。',False)
        self.registration_history_page=self.history_page('登记记录','登记内容、同步状态与失败原因。双击视频可重新打开。',True)
        self.pages.addWidget(self.playback_history_page); self.pages.addWidget(self.registration_history_page)
        self.select_page(0)
        self.sidebar.setVisible(not self.cfg['sidebar_collapsed'])
    def make_history_table(self,headers):
        table=QTableWidget(0,len(headers)); table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QTableWidget.NoEditTriggers); table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setAlternatingRowColors(False); table.setSortingEnabled(False)
        table.setShowGrid(False); table.verticalHeader().setVisible(False)
        table.setWordWrap(False); table.setTextElideMode(Qt.ElideRight)
        header=table.horizontalHeader(); header.setStretchLastSection(False)
        for column in range(len(headers)):
            header.setSectionResizeMode(column,QHeaderView.ResizeToContents)
        if len(headers)>1: header.setSectionResizeMode(1,QHeaderView.Stretch)
        return table
    def history_page(self,title,description,registration):
        page=QWidget(); layout=QVBoxLayout(page); heading=QLabel(title); heading.setObjectName('heading'); layout.addWidget(heading)
        note=QLabel(description); note.setWordWrap(True); layout.addWidget(note)
        if registration:
            retry=QPushButton('按当前设置重新登记失败记录')
            retry.setToolTip('对所有登记人失败的在线记录使用已保存的表格设置重试，保留原日期、姓名、内容和记录 ID。')
            retry.clicked.connect(self.retry_failed_records); layout.addWidget(retry)
        headers=['登记时间','视频标题','分类','观看比例','观看时长','视频链接']
        if registration: headers+=['完成确认','同步状态','错误信息']
        table=self.make_history_table(headers); table.cellDoubleClicked.connect(lambda row,col:self.open_table_video(table,row)); layout.addWidget(table)
        table.setColumnHidden(5,True)  # Keep the URL available for double-click navigation without letting it dominate the layout.
        setattr(self,'registration_history' if registration else 'playback_history',table)
        back=QPushButton('返回播放与登记'); back.clicked.connect(lambda:self.select_page(0)); layout.addWidget(back)
        return page
    def open_table_video(self,table,row):
        item=table.item(row,table.columnCount()-1 if table is self.registration_history else 5)
        url=item.text().strip() if item else ''
        if not url.startswith(('https://www.youtube.com/watch?','https://youtu.be/')):
            # Compact views keep the URL in UserRole on the title cell.
            title_item=table.item(row,1)
            url=title_item.data(Qt.UserRole) if title_item else ''
        if url:
            self.select_page(0); self.browser.setUrl(QUrl(url))
    def populate_table(self,table,rows,kind):
        table.setRowCount(len(rows))
        for i,r in enumerate(rows):
            base=[r.get('timestamp',''),r.get('title',''),r.get('category',''),f"{r.get('ratio',0):.1%}",f"{r.get('watched',0)/60:.1f} 分钟"]
            if kind=='playback': values=base+[r.get('url','')]
            elif kind=='registration': values=base+[r.get('url',''),'是' if r.get('completion_confirmed') else '否',r.get('status',''),r.get('error','')]
            elif kind=='analytics': values=[r.get('timestamp','')[:10],r.get('title',''),r.get('category',''),f"{r.get('ratio',0):.1%}",f"{r.get('watched',0)/60:.1f} 分钟",'是' if is_qualified_record(r) else '否',r.get('status','')]
            else: values=[r.get('timestamp',''),r.get('title',''),r.get('category',''),f"{r.get('ratio',0):.1%}",r.get('status','')]
            for j,value in enumerate(values):
                cell=QTableWidgetItem(str(value))
                if j==1: cell.setToolTip(str(value))
                table.setItem(i,j,cell)
            title_column=1 if kind!='day' else 1
            if table.item(i,title_column): table.item(i,title_column).setData(Qt.UserRole,r.get('url',''))
        table.resizeColumnsToContents()
    def playback_rows(self):
        rows=self.store.records(); seen={r.get('url','') for r in rows}
        prefix='draft:'+self.draft_scope()+':'
        for key,value in self.store.db.execute('SELECT key,value FROM state').fetchall():
            if not key.startswith(prefix): continue
            try:
                draft=json.loads(value); tracker=draft.get('tracker',{}); video=tracker.get('video','')
                url='https://www.youtube.com/watch?v='+video
                if not valid_video_id(video) or url in seen or tracker.get('registered'): continue
                duration=float(tracker.get('duration',0)); spans=tracker.get('intervals',[])
                watched=sum(float(b)-float(a) for a,b in spans)
                rows.append(dict(timestamp=draft.get('saved_at',''),title=tracker.get('title','（未命名视频）'),
                    category=draft.get('category',''),ratio=watched/duration if duration else 0,watched=watched,
                    duration=duration,url=url,status='未完成草稿',error='',completion_confirmed=False))
                seen.add(url)
            except (ValueError,TypeError,KeyError): continue
        return rows
    def toggle_sidebar(self):
        self.cfg['sidebar_collapsed']=not self.cfg['sidebar_collapsed']; self.sidebar.setVisible(not self.cfg['sidebar_collapsed']); self.store.save_config(self.cfg)
    def select_page(self,index):
        self.pages.setCurrentIndex(index)
        for i,button in enumerate(self.nav_buttons): button.setChecked(i==index)
    def remove_legacy_extension_source(self):
        """Remove only the app-managed source copy; avoid the unstable Qt extension API."""
        had_legacy_config='browser_extension_dir' in self.cfg or 'browser_extension_name' in self.cfg
        relative=self.cfg.pop('browser_extension_dir',None)
        self.cfg.pop('browser_extension_name',None)
        if relative:
            root=self.store.root.resolve(); managed=(root/str(relative)).resolve()
            try:
                managed.relative_to((root/'extensions').resolve())
                if managed.is_dir(): shutil.rmtree(managed,ignore_errors=True)
            except ValueError: pass
        if had_legacy_config: self.store.save_config(self.cfg)
    def save_settings_page(self):
        self.save_draft(); old_scope=self.draft_scope()
        try: values=self.settings_page.values()
        except ValueError as exc:
            QMessageBox.warning(self,'设置无效',str(exc)); return
        self.cfg.update(values); self.cfg['daily_goal']=DAILY_QUALIFIED_GOAL
        self.store.save_config(self.cfg); self.apply_theme(); self.refresh(); self.banner.setText('设置已保存。')
        if old_scope!=self.draft_scope() and self.tracker.video: self.restore_draft(self.tracker.video)
    def reload_settings_page(self):
        for key,widget in self.settings_page.fields.items():
            value=self.cfg[key]
            if isinstance(widget,QSpinBox): widget.setValue(value)
            elif isinstance(widget,QCheckBox): widget.setChecked(bool(value))
            elif isinstance(widget,QComboBox):
                if key=='theme': widget.setCurrentIndex(max(0,widget.findData({'light':'sage'}.get(value,value))))
                else: widget.setCurrentText(value)
            elif isinstance(widget,QPlainTextEdit): widget.setPlainText('\n'.join(value if isinstance(value,list) else []))
            else: widget.setText(str(value))
    def toggle_fullscreen(self):
        if self.fullscreen_active: self.exit_fullscreen()
        else: self.enter_fullscreen()
    def enter_fullscreen(self):
        if self.fullscreen_active: return
        self.was_maximized=self.isMaximized(); self.fullscreen_active=True; self.select_page(0)
        for widget in (self.topbar,self.sidebar,self.banner,self.quicklog,self.player_nav,self.browser_status): widget.hide()
        self.showFullScreen(); self.exitbutton.show(); self.exitbutton.raise_()
    def exit_fullscreen(self):
        if not self.fullscreen_active: return
        self.browser.page().runJavaScript('if(document.fullscreenElement) document.exitFullscreen();')
        self.fullscreen_active=False; self.exitbutton.hide()
        for widget in (self.topbar,self.sidebar,self.banner,self.quicklog,self.player_nav,self.browser_status): widget.show()
        self.sidebar.setVisible(not self.cfg['sidebar_collapsed'])
        if self.was_maximized: self.showMaximized()
        else: self.showNormal()
    def web_fullscreen(self,request):
        request.accept()
        if request.toggleOn(): self.enter_fullscreen()
        else: self.exit_fullscreen()
    def selected_day(self):
        day=self.calendar.selectedDate().toString('yyyy-MM-dd'); stats=self.store.stats(self.cfg['operator'],self.cfg['mode'],day[:7]); count=stats['days'].get(day,0)
        done=stats['goal_days'].get(day,False)
        note_count=sum(1 for r in self.store.records() if r['operator']==self.cfg['operator'] and r['mode']==self.cfg['mode'] and r['timestamp'].startswith(day) and is_qualified_record(r) and r['reflection'].strip())
        missing='还需至少一篇观后感' if count>=DAILY_QUALIFIED_GOAL and note_count==0 else f'还差 {max(0,DAILY_QUALIFIED_GOAL-count)} 部合格长视频'
        self.day_details.setText(f'{day} · 合格长视频 {count} 部 · '+('今日目标已达成（含观后感）。' if done else missing+'。'))
        rows=[r for r in self.store.records() if r['operator']==self.cfg['operator'] and r['mode']==self.cfg['mode'] and r['timestamp'].startswith(day)]
    def refresh_analytics(self,*args):
        month=self.analytics_month.currentText()
        if not month: return
        stats=self.store.stats(self.cfg['operator'],self.cfg['mode'],month)
        self.statline.setText(f'{month}    {stats["total"]} 次观看登记     {stats["qualified"]} 部合格长视频     {stats["reflections"]} 篇感想')
        self.chart.days=stats['days']; self.chart.month=month; self.chart.update()
        rows=[r for r in self.store.records() if r['operator']==self.cfg['operator'] and r['mode']==self.cfg['mode'] and r['timestamp'].startswith(month)]
        self.chart.series={}
        for r in rows:
            days=self.chart.series.setdefault(r['category'],{}); day=r['timestamp'][:10]; days[day]=days.get(day,0)+is_qualified_record(r)
        self.chart.update()
        for widget in (self.category_chart,self.trend_chart): widget.rows=rows; widget.month=month; widget.update()
        self.summary.setText('统计包含本地已保存、尚待同步的登记。无登记日期不计算达标率。')
    def apply_theme(self):
        theme=self.cfg.get('theme','sage')
        if theme=='light': theme='sage'
        dark=theme=='dark'
        palettes={
            'sage':dict(bg='#f1f5f1',panel='#ffffff',fg='#24352d',border='#d5e0d8',accent='#397c5c',selected='#dcece1',muted='#71877a'),
            'rose':dict(bg='#fbf1f1',panel='#ffffff',fg='#432e32',border='#ead4d7',accent='#bd5967',selected='#f5dfe2',muted='#94757a'),
            'dark':dict(bg='#141518',panel='#202226',fg='#eeeeef',border='#34373d',accent='#65b885',selected='#315c48',muted='#98a0aa')}
        p=palettes.get(theme,palettes['sage']); bg,panel,fg,border,accent,selected,muted=(p[k] for k in ('bg','panel','fg','border','accent','selected','muted'))
        self.calendar.set_day_colors(accent,'#a84450' if theme!='dark' else '#8b4c54','#42454b' if theme=='dark' else '#637068')
        for chart in (self.chart,self.category_chart,self.trend_chart):
            chart.text_color=QColor(muted); chart.axis_color=QColor(border) if hasattr(chart,'axis_color') else chart.text_color
            chart.grid_color=QColor(border) if hasattr(chart,'grid_color') else chart.text_color
            chart.accent_color=QColor(accent) if hasattr(chart,'accent_color') else chart.text_color
            chart.update()
        self.setStyleSheet(f'''QWidget {{background:{bg};color:{fg};font-family:"Microsoft YaHei UI";font-size:12px;}}
        QFrame#card {{background:{panel};border:1px solid {border};border-radius:12px;}}
        QFrame#card QLabel {{background:transparent;}}
        QLabel#heading {{font-size:24px;font-weight:700;}} QLabel#welcome {{font-size:15px;padding:4px 0 8px;}}
        QLabel#eyebrow {{font-size:11px;color:{muted};}} QLabel#statline {{font-size:18px;font-weight:600;}}
        QLineEdit,QTextEdit,QComboBox,QSpinBox,QTableWidget {{background:{panel};color:{fg};border:1px solid {border};border-radius:6px;padding:5px;selection-background-color:{selected};selection-color:{fg};gridline-color:{border};}}
        QTableWidget::item {{background:{panel};color:{fg};padding:7px 8px;border:0;border-bottom:1px solid {border};}}
        QTableWidget::item:selected {{background:{selected};color:{fg};}}
        QHeaderView::section {{background:{selected};color:{fg};border:0;border-bottom:1px solid {border};padding:8px;font-weight:600;}}
        QPushButton {{background:{panel};border:1px solid {border};border-radius:7px;padding:8px 12px;}}
        QPushButton:hover {{border-color:{accent};}} QPushButton#primary {{background:{accent};color:white;border:0;font-weight:600;}}
        QPushButton:checked {{background:{selected};color:{fg};border-color:{accent};}} QToolTip {{background:{panel};color:{fg};border:1px solid {border};padding:12px;}}
        QProgressBar {{border:0;background:{border};border-radius:4px;text-align:center;min-height:8px;}}
        QProgressBar::chunk {{background:{accent};border-radius:4px;}}
        QCalendarWidget QToolButton {{color:{fg};background:{panel};border:0;padding:4px;}}
        QCalendarWidget QWidget#qt_calendar_navigationbar {{background:{panel};}}
        QCalendarWidget QAbstractItemView {{background:{panel};selection-background-color:transparent;}}
        QSplitter::handle {{background:{border};width:1px;}} QScrollArea {{border:0;}}
        ''')
        header=QTextCharFormat(); header.setBackground(QColor(panel)); header.setForeground(QColor(fg)); self.calendar.setHeaderTextFormat(header)
    def open_youtube(self):
        self.save_draft()
        self.tracker=Tracker(); self.submit.setEnabled(False); self.browser.setUrl(QUrl('https://www.youtube.com/?hl=zh-CN'))
    def registration_button_text(self):
        return '确认登记并同步表格' if self.cfg.get('mode')=='google' else '确认登记并保存本地记录'
    def loading_started(self):
        # A navigation can discard a pending JavaScript callback. Reset here so
        # the new page is still probed, while keeping at most one request/page.
        self._probe_pending=False
        self.browser_status.setText('正在加载 YouTube…')
        self.submit.setEnabled(False)
    def current_page_video_id(self):
        url=self.browser.url().toString()
        if not is_youtube_video_url(url): return ''
        from urllib.parse import parse_qs,urlsplit
        parsed=urlsplit(url)
        if parsed.path=='/watch':
            values=parse_qs(parsed.query).get('v',[])
            return values[0] if len(values)==1 else ''
        parts=parsed.path.split('/')
        return parts[2] if len(parts)==3 and parts[1]=='shorts' else ''
    def current_video_is_registerable(self):
        t=self.tracker
        if t.video=='local-demo': return self.cfg.get('mode')=='local' and t.duration>0
        page_video=self.current_page_video_id()
        return bool(page_video and page_video==t.video and t.duration>0)
    def update_registration_enabled(self):
        self.submit.setEnabled(self.current_video_is_registerable() and not self.tracker.registered)
    def toggle_theme(self):
        order=['sage','rose','dark']; self.cfg['theme']=order[(order.index(self.cfg['theme'])+1)%len(order)] if self.cfg['theme'] in order else 'sage'; self.store.save_config(self.cfg); self.apply_theme()
        self.settings_page.fields['theme'].setCurrentIndex(max(0,self.settings_page.fields['theme'].findData(self.cfg['theme'])))
    def loaded(self,ok):
        if self.browser.url().scheme() not in ('http','https'):
            if self.tracker.video=='local-demo': self.browser.page().allow_local_demo=False
            self.browser_status.setText('本地演示 · 点击顶部“打开 YouTube”进入真实网页'); return
        self.browser_status.setText('YouTube 已加载 · 在页面中搜索或打开视频' if ok else '网页加载失败，请检查网络后点击 ↻ 重试')
    def navigate(self):
        url=QUrl.fromUserInput(self.address.text())
        if url.scheme() in ('http','https'): self.browser.setUrl(url)
    def demo(self):
        self.browser.page().allow_local_demo=True
        self.browser.setHtml('<html><body style="background:#132338;color:#e1ecef;font:22px sans-serif;padding:70px"><h1>静心 · 本地演示</h1><p>先验证登记与成长数据，再连接你的表格。</p><p>示例视频为 100 秒，已观看 95 秒。</p><p>点击右侧登记按钮即可查看本地模拟同步结果。</p></body></html>')
        self.tracker=Tracker(); self.tracker.video='local-demo'; self.tracker.title='每日灵修 · 本地示例'; self.tracker.duration=100; self.tracker.intervals=[(0,95)]; self.show_tracking()
    def playlist_navigation(self, url):
        if self.playlists.active and self.current_page_video_id()!=self.playlists.active:
            self.playlists.stop()
    def poll(self):
        if self.tracker.video=='local-demo' and self.browser.url().scheme() not in ('http','https'): return
        if not is_youtube_url(self.browser.url().toString()): self.submit.setEnabled(False); return
        if self.tracker.video!='local-demo' and self.current_page_video_id()!=self.tracker.video:
            self.submit.setEnabled(False)
        if self._probe_pending: return
        self._probe_pending=True
        self.browser.page().runJavaScript(self.probe,self.probe_finished)
    def probe_finished(self,result):
        self._probe_pending=False
        self.receive(result)
    def receive(self,result):
        try:
            data=json.loads(result) if result else None
            if not is_youtube_url(self.browser.url().toString()): self.submit.setEnabled(False); return
            data=validate_sample(data)
            if data and data['id']!=self.current_page_video_id(): return
            if data and data['id']!=self.tracker.video:
                self.manual_register_pending=False; self.completion_confirm_checkbox.setChecked(False)
                self.completion_confirm_checkbox.setVisible(False); self.submit.setText(self.registration_button_text())
                self.save_draft(); self.restore_draft(data['id'])
            if data: self.suggest_category(data)
            if data and self.playlists.active==data['id'] and self.playlists.starting:
                self.resume_position=None
                self.playlists.sample(data)
                return
            if data and self.resume_position is not None:
                position=self.resume_position
                if data['duration']>0 and not data.get('adShowing') and data.get('ready',True):
                    self.resume_position=None
                    self.browser.page().runJavaScript(seek_video_script(position,replay=position==0))
                return
            self.tracker.sample(data)
            if data and self.playlists.active and not data.get('ended'):
                self.playlists.sample(data)
            if data and self.playlists.active and data.get('ended') and not data.get('adShowing'):
                self.show_tracking(refresh_aggregates=False)
                self.playlists.sample(data)
                return
            if data or self.current_video_is_registerable():
                # Progress only needs a light paint twice per second; rescanning
                # all saved records and recalculating tree statistics on every
                # 500 ms probe made the player window sluggish as history grew.
                now=time.monotonic()
                if now-self._last_tracking_ui_update>=1.0:
                    self.show_tracking(refresh_aggregates=False)
                    self._last_tracking_ui_update=now
            if data and self.cfg.get('watch_download'):
                self.download_dialog.queue_current('https://www.youtube.com/watch?v='+data['id'])
            elif not data:
                self.update_registration_enabled()
        except (ValueError,TypeError,KeyError):
            self.update_registration_enabled()
    def show_tracking(self,refresh_aggregates=True):
        t=self.tracker; ratio=t.watched/t.duration if t.duration else 0
        self.title.setText(t.title or '已识别视频，正在读取标题…'); self.progress.setValue(int(ratio*100))
        n=sum(r['url'].endswith(t.video) for r in self.store.records()) if refresh_aggregates else 0
        qualification='合格长视频' if t.duration>=MIN_QUALIFYING_VIDEO_SECONDS else '短视频仅登记、不计成长养分'
        ad_notice=' · 广告时段不计入进度' if getattr(t,'ad_showing',False) else ''
        count_notice=f'已登记 {n} 次 · ' if refresh_aggregates else ''
        self.metrics.setText(f'观看 {t.watched:.1f} / {t.duration:.1f} 秒 · {ratio:.1%}{ad_notice}\n{count_notice}{qualification}需观看≥{MIN_WATCH_RATIO:.0%}')
        self.update_registration_enabled()
        needs_confirmation=bool(t.duration>0 and ratio<MIN_WATCH_RATIO and not t.registered)
        self.completion_confirm_checkbox.setVisible(needs_confirmation)
        if needs_confirmation:
            self.submit.setText('确认达标并登记' if self.completion_confirm_checkbox.isChecked() else '按未达标登记')
            self.completion_confirm_checkbox.setToolTip(f'软件当前记录 {ratio:.1%}。如果你从上次记忆点续播、实际已经看满 95%，请勾选；否则直接登记会保留为未达标。检测时长始终如实保存。')
        else:
            self.submit.setText(self.registration_button_text())
        if refresh_aggregates: self.update_avatar_status()
        elif t.ad_showing: self.status.setText('YouTube 正在播放广告；广告时段不会计入观看进度。')
        elif self.status.text().startswith('YouTube 正在播放广告；'):
            self.status.setText('已识别视频，正在记录正片播放进度。')
        if t.can_auto_register(self.cfg['operator'],self.category.currentText()): self.register(automatic=True)
        elif ratio>=MIN_WATCH_RATIO and not t.registered and t.video!='local-demo':
            self.status.setText('短视频达到观看门槛，将正常登记但不计成长养分。' if t.duration<MIN_QUALIFYING_VIDEO_SECONDS else '已达到观看门槛，填写登记人和分类后将自动登记。')
    def manual_confirmation_changed(self,checked):
        ratio=self.tracker.watched/self.tracker.duration if self.tracker.duration else 0
        self.submit.setText('确认达标并登记' if checked else ('按未达标登记' if ratio<MIN_WATCH_RATIO else self.registration_button_text()))
    def settings(self):
        self.select_page(3)
    def save_mood(self,value):
        self.cfg['mood']=value; self.store.save_config(self.cfg)
        self.settings_page.fields['mood'].setText(value); self.refresh()
    def register(self,checked=False,automatic=False):
        t=self.tracker
        if t.registered: return
        if not self.current_video_is_registerable():
            self.status.setText('尚未检测到当前视频的有效时长，请等视频信息加载后再登记。')
            self.update_registration_enabled()
            return
        if t.video=='local-demo' and self.cfg['mode']!='local': QMessageBox.warning(self,'演示数据','请先在设置中切换为 local 模式。'); return
        completion_confirmed=False
        ratio=t.watched/t.duration if t.duration else 0
        if ratio<MIN_WATCH_RATIO and not automatic:
            completion_confirmed=self.completion_confirm_checkbox.isChecked()
        try:
            self.store.add(dict(session_id=t.round_id,operator=self.cfg['operator'],title=t.title,url='https://www.youtube.com/watch?v='+t.video,duration=t.duration,watched=t.watched,category=self.category.currentText().strip(),reflection=self.reflection.toPlainText().strip(),completion_confirmed=completion_confirmed),self.cfg)
        except ValueError as e: QMessageBox.warning(self,'无法登记',str(e)); return
        t.registered=True
        self.manual_register_pending=False; self.completion_confirm_checkbox.setChecked(False); self.completion_confirm_checkbox.setVisible(False); self.submit.setText(self.registration_button_text())
        self.save_draft()
        self.reflection.clear(); self.refresh(); self.submit.setEnabled(False)
        confirmation='（已按你的确认计入达标，实际计时仍单独保留）' if completion_confirmed else ''
        underqualified='（本软件记录低于 95%，已保存为未达标观看记录）' if ratio<MIN_WATCH_RATIO and not completion_confirmed and not automatic else ''
        saved='达到 95%，已自动登记。' if automatic else '登记已保存到本地。'+confirmation+underqualified
        if self.cfg.get('mode')=='google': saved+=' 正在同步 Google Sheets。'
        self.status.setText(saved+'本轮已完成；重播回到开头后自动开始下一轮，观看达标会再次登记。')
        self.sync(manual=not automatic)
    def retry_failed_records(self):
        if getattr(self,'worker',None) and self.worker.isRunning():
            self.banner.setText('正在同步或读取分类，请完成后再重新登记。'); return
        if self.cfg.get('mode')!='google':
            self.banner.setText('请先在系统设置中选择 google 模式，并保存正确的表格配置。'); return
        failed=[r for r in self.store.records() if r['mode']=='google' and r['status']=='pending' and r['error']]
        if not failed:
            self.banner.setText('没有需要重新登记的失败在线记录。'); return
        self.banner.setText(f'正在按已保存的当前表格设置重新登记 {len(failed)} 条失败记录…')
        self.sync(manual=True,retry_cfg=dict(self.cfg))
    def sync(self,manual=False,retry_cfg=None):
        self._sync_manual_requested=self._sync_manual_requested or manual
        if self.worker and self.worker.isRunning(): return
        self.worker=Worker(self.store.root,retry_cfg=retry_cfg); self.worker.result.connect(self.synced); self.worker.start()
    def synced(self,result):
        ok,value=result
        manual=self._sync_manual_requested; self._sync_manual_requested=False
        # Periodic retry is deliberately quiet: background errors remain in
        # the history details, while the journal panel stays focused on use.
        if manual and self.cfg.get('mode')=='local':
            message='登记已保存在本地记录中；本地模式不会写入 Google Sheets。'
        else: message=sync_status_message(ok,value,manual)
        if message:
            self.status.setText(message)
            self.banner.setText(message)
        self.refresh()
    def categories(self):
        if self.cfg['mode']=='local': self.status.setText('本地模式使用本地历史分类，也可直接输入分类。'); return
        if getattr(self,'oauth_worker',None) and self.oauth_worker.isRunning():
            self.status.setText('Google 授权仍在收尾，请等应用提示“已连接 Google 账号”后再读取分类。'); return
        if self.worker and self.worker.isRunning(): return
        self.worker=Worker(self.store.root,self.cfg.copy()); self.worker.result.connect(self.got_categories); self.worker.start()
    def got_categories(self,result):
        ok,value=result
        if ok: self.cfg['categories']=value; self.store.save_config(self.cfg); self.refresh(); self.status.setText('分类已刷新。')
        else: self.status.setText('分类读取失败：'+str(value))
    def refresh(self,*args):
        self.banner.setText(('本地模拟 · 不写入 Google Sheets' if self.cfg['mode']=='local' else '在线同步 · 将写入已配置的 Google Sheets')+'    登记人：'+(self.cfg['operator'] or '请在设置中填写'))
        selected=self.category.currentText(); self.category.clear(); self.category.addItems(sorted(set(self.cfg['categories']+self.store.categories()))); self.category.setCurrentText(selected)
        month=f'{self.calendar.yearShown():04}-{self.calendar.monthShown():02}'; stats=self.store.stats(self.cfg['operator'],self.cfg['mode'],month)
        stage=growth_stage(stats['nutrition_days'])
        self.tree.setText(f"{stage} · 成长等级 {stats['level']}  ·  {'健康成长' if stats['health']>=60 else '需要你的照料'}\n生命年龄 {stats['age_years']} 年 · 约 2 年进入成树期，此后仍持续长高、增粗、长叶\n健康值 {stats['health']} / 100")
        self.welcome.setText(f"欢迎回来，{self.cfg['operator'] or '朋友'}  ·  {month}")
        self.plant.level=stats['level']; self.plant.health=stats['health']; self.plant.age_days=stats['nutrition_days']; self.plant.growth_size=stats['growth_size']; self.plant.update(); self.healthbar.setValue(stats['health'])
        self.statline.setText(f"{stats['total']} 次观看登记     {stats['qualified']} 部合格长视频     {stats['reflections']} 篇感想")
        today=date.today(); today_stats=self.store.stats(self.cfg['operator'],self.cfg['mode']); daily=today_stats['days'].get(today.isoformat(),0)
        reflective=any(r['operator']==self.cfg['operator'] and r['mode']==self.cfg['mode'] and r['timestamp'].startswith(today.isoformat()) and is_qualified_record(r) and r['reflection'].strip() for r in self.store.records())
        progress=min(daily,DAILY_QUALIFIED_GOAL)/DAILY_QUALIFIED_GOAL
        if daily>=DAILY_QUALIFIED_GOAL and not reflective: progress=.9
        goal_text=f'今日合格长视频 {daily} / {DAILY_QUALIFIED_GOAL}'
        if daily>=DAILY_QUALIFIED_GOAL and not reflective: goal_text+=' · 还需观后感'
        elif today_stats['goal_days'].get(today.isoformat(),False): goal_text+=' · 已达标'
        self.dailybar.setValue(round(progress*100)); self.dailybar.setFormat(goal_text)
        self.calendar.days=stats['days']; self.calendar.goal=DAILY_QUALIFIED_GOAL; self.calendar.updateCells()
        extra='还需至少一篇合格视频观后感' if daily>=DAILY_QUALIFIED_GOAL and not reflective else f'今日还差 {max(0,DAILY_QUALIFIED_GOAL-daily)} 部合格长视频'
        self.summary.setText(f"本月登记 {stats['total']} 次观看 · 合格长视频 {stats['qualified']} 部 · {stats['reflections']} 篇观后感\n{extra}；每日 2 部 20 分钟以上并观看达 95%，至少 1 篇观后感才算达标。短视频仍登记计数但不提供成长养分。\n所选月合格长视频额度剩余 {max(0,self.cfg['monthly_goal']-stats['qualified'])} 部。")
        for d in range(1,calendar.monthrange(self.calendar.yearShown(),self.calendar.monthShown())[1]+1):
            q=QDate(self.calendar.yearShown(),self.calendar.monthShown(),d); fmt=QTextCharFormat()
            if q<=QDate.currentDate(): fmt.setBackground(QColor('#277c60' if stats['goal_days'].get(q.toString('yyyy-MM-dd'),False) else '#984f59')); fmt.setForeground(QColor('white'))
            self.calendar.setDateTextFormat(q,fmt)
        self.chart.days=stats['days']; self.chart.month=month; self.chart.update()
        rows=self.store.records()
        self.populate_table(self.playback_history,self.playback_rows(),'playback')
        self.populate_table(self.registration_history,rows,'registration')
        pixmap=QPixmap(self.cfg['avatar_path']) if self.cfg['avatar_path'] else QPixmap()
        self.avatar.setIcon(QIcon(avatar_image(pixmap,128,circular=True))); self.avatar.setIconSize(QSize(34,34)); self.avatar.setText('' if not pixmap.isNull() else self.cfg['operator'][:1] or '我')
        self.avatar.setStyleSheet('padding:3px;border-radius:21px;')
        self.update_avatar_status()
        current=self.analytics_month.currentText(); months=sorted({date.today().strftime('%Y-%m')}|{r['timestamp'][:7] for r in rows},reverse=True)
        self.analytics_month.blockSignals(True); self.analytics_month.clear(); self.analytics_month.addItems(months); self.analytics_month.setCurrentText(current if current in months else months[0]); self.analytics_month.blockSignals(False)
        self.refresh_analytics(); self.selected_day()
    def update_avatar_status(self):
        import html
        t=self.tracker; stats=self.store.stats(self.cfg['operator'],self.cfg['mode']); daily=stats['days'].get(date.today().isoformat(),0)
        ratio=t.watched/t.duration if t.duration else 0
        state='本轮已登记' if t.registered else '正在播放' if t.last and t.last.get('playing') else '暂停或等待视频'
        stage=growth_stage(stats['nutrition_days'])
        self.avatar.setToolTip(f"<b>{html.escape(self.cfg['operator'] or '未设置登记人')}</b><br>当前视频：{html.escape(t.title or '尚未播放')}<br>观看进度：{ratio:.1%}（{t.watched:.0f} / {t.duration:.0f} 秒）<br>播放状态：{state}<br>今日合格长视频：{daily} / {DAILY_QUALIFIED_GOAL}<br>心情：{html.escape(self.cfg['mood'])}<br>小树：{stage} · Lv.{stats['level']} · 生态年龄 {stats['age_years']} 年<br>健康值：{stats['health']} / 100<br>成熟后枝干与树冠仍持续生长；达标需每天 2 部 20 分钟以上视频、观看 95% 且至少 1 篇观后感；短视频不增加养分")
    def closeEvent(self,event):
        if self.download_dialog.process.state()!=self.download_dialog.process.ProcessState.NotRunning:
            self.download_dialog.stop()
            self.download_dialog.process.waitForFinished(1500)
        if self.worker and self.worker.isRunning(): self.status.setText('正在完成同步，请稍后关闭。'); event.ignore(); return
        self.save_draft(); self.autosave.stop(); self.draft_timer.stop()
        self.timer.stop(); self.retry.stop(); self.screenshot_timer.stop(); self.browser.setPage(QWebEnginePage(self.browser)); self.store.db.close(); event.accept()


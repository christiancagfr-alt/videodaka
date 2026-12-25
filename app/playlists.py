"""Local ordered YouTube playlists, independent of Google Sheets."""
from urllib.parse import urlsplit, parse_qs

from PySide6.QtCore import Qt, QUrl
from PySide6.QtWebEngineCore import QWebEngineSettings
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QPushButton,
    QListWidget, QListWidgetItem, QComboBox, QInputDialog, QLabel, QPlainTextEdit,
    QMessageBox, QAbstractItemView)
from .security import is_youtube_video_url, valid_video_id


def video_id(link):
    try:
        u = urlsplit(link.strip())
        if u.scheme == 'https' and u.netloc.lower() == 'youtu.be':
            key = u.path.strip('/')
        elif is_youtube_video_url(link.strip()):
            key = parse_qs(u.query)['v'][0] if u.path == '/watch' else u.path.split('/')[2]
        else:
            return ''
        return key if valid_video_id(key) else ''
    except (ValueError, KeyError):
        return ''


class Playlists(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.setWindowTitle('我的播放列表')
        self.resize(620, 560)
        self.active = ''
        self.starting = False
        self.gesture_required = None
        self.state = owner.store.load_state('youtube-playlists-v1', None) or {
            'lists': {'我的收藏': []}, 'selected': '我的收藏'}
        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        layout.addLayout(header)
        self.names = QComboBox()
        self.names.addItems(self.state['lists'])
        self.names.setCurrentText(self.state['selected'])
        self.names.currentTextChanged.connect(self.switch)
        header.addWidget(self.names, 1)
        self.buttons(header, [('新建', self.create), ('重命名', self.rename), ('删除列表', self.delete)])
        self.view = QListWidget()
        self.view.itemDoubleClicked.connect(lambda item: self.play(self.view.row(item)))
        layout.addWidget(self.view, 1)
        self.row(layout, [('上移', lambda: self.move(-1)), ('下移', lambda: self.move(1)),
                          ('移除', self.remove), ('添加当前视频', self.add_current),
                          ('从历史多选', self.history)])
        self.links = QPlainTextEdit()
        self.links.setPlaceholderText('粘贴多个 YouTube 视频链接，每行一个，按粘贴顺序添加')
        self.links.setFixedHeight(78)
        layout.addWidget(self.links)
        self.note = QLabel('列表自动保存在本机。双击视频可从该条开始播放。')
        self.note.setTextFormat(Qt.PlainText)
        layout.addWidget(self.note)
        self.row(layout, [('批量添加链接', self.paste), ('从头顺播', lambda: self.play(0)),
                          ('从选中项播放', lambda: self.play(self.view.currentRow()))])
        self.draw(0)

    @staticmethod
    def buttons(row, actions):
        for label, fn in actions:
            button = QPushButton(label)
            button.setAutoDefault(False)
            button.clicked.connect(lambda checked=False, callback=fn: callback())
            row.addWidget(button)

    def row(self, layout, actions):
        row = QHBoxLayout()
        layout.addLayout(row)
        self.buttons(row, actions)

    @property
    def items(self):
        return self.state['lists'][self.state['selected']]

    def index(self):
        return next((i for i, item in enumerate(self.items) if item['id'] == self.active), -1)

    def save(self):
        self.owner.store.save_state('youtube-playlists-v1', self.state)

    def draw(self, selected):
        self.view.clear()
        for i, item in enumerate(self.items):
            marker = '▶ ' if item['id'] == self.active else ''
            self.view.addItem(f"{marker}{i+1}. {item['title']}")
        self.view.setCurrentRow(min(selected, len(self.items)-1))
        i = self.index()
        self.owner.list_next.setEnabled(0 <= i < len(self.items)-1)
        self.owner.list_stop.setEnabled(i >= 0)
        self.owner.list_button.setText(f'播放列表 {i+1}/{len(self.items)}' if i >= 0 else '我的播放列表')

    def switch(self, name):
        if not name:
            return
        self.release_playback()
        self.state['selected'] = name
        self.save()
        self.draw(0)
        self.note.setText('已切换列表，点击顺播开始播放。')

    def edit_name(self, rename):
        old = self.state['selected']
        name, ok = QInputDialog.getText(self, '播放列表', '列表名称', text=old if rename else '')
        name = name.strip()
        if not ok or not name or (rename and name == old):
            return
        lists = self.state['lists']
        if name in lists:
            self.note.setText('已有同名列表，请换一个名称。')
            return
        if rename:
            lists[name] = lists.pop(old)
            self.state['selected'] = name
            self.names.blockSignals(True)
            self.names.setItemText(self.names.currentIndex(), name)
            self.names.blockSignals(False)
            self.save()
        else:
            lists[name] = []
            self.names.addItem(name)
            self.names.setCurrentText(name)

    def create(self):
        self.edit_name(False)

    def rename(self):
        self.edit_name(True)

    def delete(self):
        if QMessageBox.question(self, '删除播放列表', '删除当前列表及其中的条目？观看记录会保留。') != QMessageBox.Yes:
            return
        del self.state['lists'][self.state['selected']]
        self.names.removeItem(self.names.currentIndex())
        if not self.state['lists']:
            self.state['lists']['我的收藏'] = []
            self.names.addItem('我的收藏')

    def add(self, pairs):
        seen = {x['id'] for x in self.items}
        before = len(seen)
        for key, title in pairs:
            if valid_video_id(key) and key not in seen:
                self.items.append({'id': key, 'title': title or key})
                seen.add(key)
        self.save()
        self.draw(before)
        self.note.setText(f'新增 {len(seen)-before} 条，已跳过重复视频。')

    def paste(self):
        links = self.links.toPlainText().split()
        self.add([(video_id(link), '') for link in links])
        invalid = [link for link in links if not video_id(link)]
        self.links.setPlainText('\n'.join(invalid))
        if invalid:
            self.note.setText(self.note.text()+f' 还有 {len(invalid)} 个链接未识别，请检查。')

    def add_current(self):
        key = self.owner.current_page_video_id()
        if not key:
            self.note.setText('请先打开一个 YouTube 视频。')
            return
        tracker = self.owner.tracker
        self.add([(key, tracker.title if tracker.video == key else '')])

    def history(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('勾选视频，按显示顺序添加')
        dialog.resize(540, 420)
        layout = QVBoxLayout(dialog)
        choices = QListWidget()
        choices.setSelectionMode(QAbstractItemView.NoSelection)
        layout.addWidget(choices)
        seen = {x['id'] for x in self.items}
        for record in self.owner.playback_rows():
            key = video_id(record['url'])
            if not key or key in seen:
                continue
            seen.add(key)
            item = QListWidgetItem(record['title'] or key, choices)
            item.setData(Qt.UserRole, key)
            item.setCheckState(Qt.Unchecked)
        if not choices.count():
            self.note.setText('历史中没有可添加的视频，可直接粘贴链接。')
            return
        self.row(layout, [('取消', dialog.reject), ('添加勾选的视频', dialog.accept)])
        if dialog.exec():
            rows = (choices.item(i) for i in range(choices.count()))
            self.add([(r.data(Qt.UserRole), r.text()) for r in rows if r.checkState() == Qt.Checked])

    def move(self, offset):
        i = self.view.currentRow()
        j = i + offset
        if i >= 0 and 0 <= j < len(self.items):
            self.items.insert(j, self.items.pop(i))
            self.save()
            self.draw(j)

    def remove(self):
        i = self.view.currentRow()
        if i >= 0:
            if self.items.pop(i)['id'] == self.active:
                self.release_playback()
            self.save()
            self.draw(i)

    def release_playback(self):
        if self.gesture_required is not None:
            self.owner.browser.settings().setAttribute(
                QWebEngineSettings.PlaybackRequiresUserGesture, self.gesture_required)
            self.gesture_required = None
        self.active = ''
        self.starting = False

    def stop(self):
        self.release_playback()
        self.draw(self.view.currentRow())

    def play(self, i):
        if not 0 <= i < len(self.items):
            self.note.setText('请先添加或选中视频。')
            return
        self.owner.save_draft()
        if self.gesture_required is None:
            settings = self.owner.browser.settings()
            self.gesture_required = settings.testAttribute(QWebEngineSettings.PlaybackRequiresUserGesture)
            settings.setAttribute(QWebEngineSettings.PlaybackRequiresUserGesture, False)
        self.active = self.items[i]['id']
        self.starting = True
        self.started_playing = False
        self.draw(i)
        self.hide()
        self.owner.select_page(0)
        self.owner.browser.setUrl(QUrl('https://www.youtube.com/watch?v='+self.active))

    def advance(self):
        i = self.index()
        if i < 0:
            return
        if i+1 < len(self.items):
            self.play(i+1)
        else:
            self.stop()
            self.owner.browser_status.setText('播放列表已播完')

    def sample(self, data):
        if not self.active or data['id'] != self.active or data.get('adShowing'):
            return
        if self.starting and data['duration'] > 0 and data.get('ready'):
            self.starting = False
            item = self.items[self.index()]
            if data.get('title') and item['title'] == self.active:
                item['title'] = data['title']
                self.save()
                self.draw(self.index())
            self.owner.browser.page().runJavaScript("""
                (() => {
                  const v = document.querySelector('#movie_player video.html5-main-video') || document.querySelector('video');
                  if (v && !document.querySelector('.ad-showing')) {
                    v.currentTime = 0;
                    v.play().catch(() => {});
                  }
                })()""")
        elif not self.starting and data.get('playing') and not data.get('seeking') and not data.get('ended'):
            self.started_playing = True
        elif not self.starting and self.started_playing and data.get('ended') is True:
            self.started_playing = False
            self.advance()

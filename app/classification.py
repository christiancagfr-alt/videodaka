"""Classify only strong YouTube signals, using optional local Chinese OCR."""
import os
import re
import shutil
import sys
import subprocess
from pathlib import Path
from PySide6.QtCore import QThread, Signal, QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage
from .security import valid_video_id


LABELS = (
    ('精彩片段', r'精彩片段'),
    ('生命经历', r'基督徒的?[經经][歷历][見见][證证]|生命[經经][歷历]'),
    ('电影', r'福音[電电]影'),
    ('信仰求真', r'信仰求真'),
    ('新时代报道', r'新[時时]代[報报][道導导]'),
    ('朗诵视频', r'朗[誦诵]|全能神[話话][語语]朗'),
    ('诗歌舞蹈', r'[詩诗]歌|舞蹈|歌舞|[讚赞]美[詩诗]'),
)


def classify(title='', channel='', visual=''):
    def compact(value):
        return re.sub(r'\s+', '', value) if isinstance(value, str) else ''
    title, channel = map(compact, (title, channel))
    if re.search('新[時时]代', channel):
        return '新时代报道'
    for label, pattern in LABELS:
        if re.search(pattern, title) or (label=='朗诵视频' and re.search('朗[讀读]', title)):
            return label
    # Match label lines, not words buried in dialogue. Allow a short
    # publisher prefix or a book title following the label.
    lines = [compact(line).strip('【】《》·|：:') for line in visual.splitlines()] if isinstance(visual,str) else []
    for label, pattern in LABELS:
        for line in lines:
            if re.match(r'^(?:全能神教[會会]|基督教|教[會会]|中文|(?:全能)?神[話话][語语]?)?(?:'+pattern+r')', line):
                return label
    return ''


def ocr(image, exe):
    if image.isNull() or image.width()*image.height()>8000000:
        return ''
    # Sparse thumbnail labels and large title cards need different segmentation.
    for width, languages, mode in [(1000, 'chi_tra+chi_sim', '11'), (480, 'chi_sim+chi_tra', '6')]:
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        image.scaledToWidth(width, Qt.SmoothTransformation).save(buffer, 'PNG')
        result = subprocess.run([exe, 'stdin', 'stdout', '-l', languages, '--psm', mode],
                                input=bytes(buffer.data()), capture_output=True, timeout=10,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        text = result.stdout.decode('utf8', 'replace')
        if classify(visual=text):
            return text
    return ''


def engine():
    if getattr(sys, 'frozen', False):
        bundled = Path(sys._MEIPASS)/'ocr/tesseract.exe'
        if bundled.is_file():
            return str(bundled)
    path = Path(os.environ.get('ProgramFiles', 'C:/Program Files'))/'Tesseract-OCR/tesseract.exe'
    return str(path) if path.is_file() else shutil.which('tesseract')


class CoverReader(QThread):
    result = Signal(str, str, str)

    def __init__(self, key, frame=None):
        super().__init__()
        self.key, self.frame = key, frame

    def run(self):
        import requests
        try:
            if not valid_video_id(self.key) or not engine():
                return
            image = self.frame
            if image is None:
                with requests.get(f'https://i.ytimg.com/vi/{self.key}/hqdefault.jpg',
                                  timeout=(3, 5), stream=True, allow_redirects=False) as response:
                    if response.status_code != 200:
                        return
                    image = QImage.fromData(response.raw.read(1500000), 'JPEG')
            category = classify(visual=ocr(image, engine()))
            if category:
                self.result.emit(self.key, '视频画面' if self.frame is not None else '封面', category)
        except (OSError, subprocess.SubprocessError, requests.RequestException):
            return

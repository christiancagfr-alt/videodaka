import tempfile
import unittest
from unittest.mock import Mock, patch
from PySide6.QtWidgets import QApplication, QPushButton
from app.core import Store
from app.playlists import Playlists, video_id


class PlaylistTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_order_and_playback(self):
        from PySide6.QtWidgets import QWidget
        owner = QWidget()
        with tempfile.TemporaryDirectory() as root:
            owner.store = Store(root)
            self.addCleanup(owner.store.db.close)
            owner.list_button, owner.list_next, owner.list_stop = [QPushButton() for _ in range(3)]
            owner.save_draft, owner.select_page, owner.browser, owner.browser_status = [Mock() for _ in range(4)]
            p = Playlists(owner)
            p.links.setPlainText('https://youtu.be/one\nhttps://www.youtube.com/watch?v=two&list=a\nhttps://youtu.be/one\nhttps://bad.example/watch?v=evil')
            p.paste()
            self.assertIn('bad.example', p.links.toPlainText())
            p.view.setCurrentRow(1)
            p.move(-1)
            p = Playlists(owner)
            self.assertEqual([x['id'] for x in p.items], ['two','one'])
            p.play(0)
            p.sample(dict(id='two',duration=60,ready=True))
            p.sample(dict(id='two',ended=True))
            self.assertEqual(p.active,'two')
            p.sample(dict(id='two',playing=True,position=0.5))
            for extra in [dict(adShowing=True,ended=True),dict(ended=False),dict(id='other',ended=True)]:
                p.sample(dict(id='two') | extra)
            self.assertEqual(owner.browser.setUrl.call_count,1)
            p.sample(dict(id='two',ended=True))
            self.assertEqual(p.active,'one')
            p.sample(dict(id='one',duration=60,ready=True))
            p.sample(dict(id='one',playing=True,position=0.2))
            p.sample(dict(id='one',ended=True))
            self.assertFalse(p.active)
            self.assertEqual(owner.browser.setUrl.call_count,2)
            owner.store.db.close()

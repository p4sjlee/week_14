import os
import tempfile
import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest

from nook import NoteRepository

APP = str(Path(__file__).with_name("nook_streamlit.py"))


class StreamlitUiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "notes.db")
        os.environ["NOOK_DB"] = self.db  # 앱이 시작할 때 읽는다
        self.at = AppTest.from_file(APP, default_timeout=10).run()

    def tearDown(self):
        os.environ.pop("NOOK_DB", None)
        self.tmp.cleanup()

    # ── 헬퍼 ──
    def button(self, label):
        for b in self.at.button:
            if b.label == label:
                return b
        self.fail(f"버튼 없음: {label!r} (현재: {[b.label for b in self.at.button]})")

    def db_notes(self):
        with NoteRepository(self.db) as repo:
            return repo.list()

    def new_note(self):
        self.button("＋ 새 노트").click()
        self.at.run()

    # ── 테스트 ──
    def test_starts_without_error_and_shows_hint(self):
        self.assertFalse(self.at.exception)
        self.assertIn("노트를 선택하거나", self.at.info[0].value)

    def test_create_note_shows_editor(self):
        self.new_note()
        self.assertFalse(self.at.exception)
        self.assertEqual(len(self.db_notes()), 1)
        self.assertEqual(self.at.text_input(key="title_1").value, "")
        self.assertEqual(self.at.text_area(key="content_1").value, "")

    def test_edit_autosaves_to_db(self):
        self.new_note()
        self.at.text_input(key="title_1").set_value("프로젝트 회의").run()
        self.at.text_area(key="content_1").set_value("# 안건\n- 일정 정리").run()

        note = self.db_notes()[0]
        self.assertEqual(note.title, "프로젝트 회의")
        self.assertEqual(note.content, "# 안건\n- 일정 정리")
        self.assertIn("저장됨", " ".join(c.value for c in self.at.caption))

    def test_preview_renders_markdown_content(self):
        self.new_note()
        self.at.text_area(key="content_1").set_value("**굵게**").run()
        self.assertTrue(any("**굵게**" in m.value for m in self.at.markdown))

    def test_sidebar_lists_and_selects_notes(self):
        with NoteRepository(self.db) as repo:
            repo.create("장보기", "우유")
            repo.create("공부", "rust")
        self.at.run()
        self.assertEqual({"장보기", "공부"} <= {b.label for b in self.at.sidebar.button}, True)

        self.at.button(key="select_1").click().run()
        self.assertEqual(self.at.text_input(key="title_1").value, "장보기")
        self.assertEqual(self.at.text_area(key="content_1").value, "우유")

    def test_search_filters_list(self):
        with NoteRepository(self.db) as repo:
            repo.create("프로젝트 회의", "일정")
            repo.create("장보기", "우유")
        self.at.run()
        self.at.sidebar.text_input(key="search").set_value("프로젝").run()

        labels = [b.label for b in self.at.sidebar.button]
        self.assertIn("프로젝트 회의", labels)
        self.assertNotIn("장보기", labels)

        self.at.sidebar.text_input(key="search").set_value("zzzz").run()
        self.assertIn("검색 결과가 없습니다", [c.value for c in self.at.sidebar.caption])

    def test_special_characters_in_search_do_not_crash(self):
        self.at.sidebar.text_input(key="search").set_value('" AND ( foo*').run()
        self.assertFalse(self.at.exception)

    def test_delete_requires_confirmation(self):
        self.new_note()
        self.button("🗑 삭제").click().run()
        self.assertTrue(self.at.warning)
        self.assertEqual(len(self.db_notes()), 1)  # 아직 안 지워짐

        self.button("취소").click().run()
        self.assertEqual(len(self.db_notes()), 1)

        self.button("🗑 삭제").click().run()
        self.button("삭제 확인").click().run()
        self.assertEqual(self.db_notes(), [])
        self.assertIn("노트를 선택하거나", self.at.info[0].value)

    def test_note_deleted_elsewhere_does_not_crash(self):
        self.new_note()
        with NoteRepository(self.db) as repo:  # CLI/앱이 지운 상황
            repo.delete(1)
        self.at.run()
        self.assertFalse(self.at.exception)
        self.assertIn("노트를 선택하거나", self.at.info[0].value)


if __name__ == "__main__":
    unittest.main()
import io
import tempfile
import unittest
from pathlib import Path

from nook import (
    Console, Draft, Editor, MarkdownExporter, Note, NookCLI, NookError,
    NoteFormatter, NoteRepository, TextWidth,
)


# ───────────── 테스트 더블 ─────────────

class FakeEditor(Editor):
    """호출된 Draft를 기록하고, 지정한 결과(없으면 입력 그대로)를 돌려준다."""

    def __init__(self, result=None):
        self.result = result
        self.received = None
        self.calls = 0

    def edit(self, draft):
        self.calls += 1
        self.received = draft
        return self.result if self.result is not None else draft


class FakeStdin(io.StringIO):
    def __init__(self, text="", tty=True):
        super().__init__(text)
        self._tty = tty

    def isatty(self):
        return self._tty


# ───────────── 저장소 ─────────────

class NoteRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.repo = NoteRepository()  # :memory:

    def tearDown(self):
        self.repo.close()

    def test_create_returns_note(self):
        note = self.repo.create("제목", "본문")
        self.assertIsInstance(note, Note)
        self.assertEqual((note.id, note.title, note.content), (1, "제목", "본문"))

    def test_crud_and_search(self):
        note = self.repo.create()
        self.repo.update(note.id, "Hello", "rust sqlite note")

        self.assertEqual(len(self.repo.list()), 1)
        self.assertEqual(len(self.repo.search("sqli")), 1)  # 접두사 검색
        self.assertEqual(self.repo.search("nothing"), [])

        self.repo.delete(note.id)
        self.assertEqual(self.repo.list(), [])
        self.assertEqual(self.repo.search("sqli"), [])  # FTS 인덱스도 정리됨

    def test_missing_note_raises(self):
        for call in (
            lambda: self.repo.get(999),
            lambda: self.repo.update(999, "", ""),
            lambda: self.repo.delete(999),
        ):
            with self.assertRaises(NookError):
                call()

    def test_korean_prefix_search(self):
        self.repo.create("프로젝트 회의", "다음 주 일정 정리")
        self.repo.create("장보기", "우유, 계란, 빵")
        self.assertEqual([n.title for n in self.repo.search("프로젝")], ["프로젝트 회의"])
        self.assertEqual([n.title for n in self.repo.search("프로젝트 일정")], ["프로젝트 회의"])
        self.assertEqual(self.repo.search("로젝트"), [])  # 중간 글자는 못 찾음 (문서화된 한계)

    def test_special_chars_do_not_break_fts(self):
        self.repo.create("a", "b")
        for q in ['"', "foo*", "AND OR", "(", "a:b", "' --"]:
            self.repo.search(q)  # 예외 없이 동작해야 함
        self.assertEqual(self.repo.search("   "), [])

    def test_update_reflected_in_search(self):
        note = self.repo.create("old", "alpha")
        self.repo.update(note.id, "new", "beta")
        self.assertEqual(self.repo.search("alpha"), [])
        self.assertEqual(len(self.repo.search("beta")), 1)

    def test_list_limit_and_order(self):
        for t in ("a", "b", "c"):
            self.repo.create(t)
        self.assertEqual([n.title for n in self.repo.list(limit=2)], ["c", "b"])

    def test_context_manager_and_file_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "deep" / "notes.db"  # 폴더가 없어도 생성돼야 함
            with NoteRepository(path) as repo:
                repo.create("persist", "me")
            with NoteRepository(path) as repo:
                self.assertEqual(repo.list()[0].title, "persist")

    def test_note_is_immutable(self):
        note = self.repo.create("a", "b")
        with self.assertRaises(Exception):
            note.title = "changed"


# ───────────── Draft / 표시 / 내보내기 ─────────────

class DraftTests(unittest.TestCase):
    def test_from_text(self):
        self.assertEqual(Draft.from_text("제목\n\n본문 1\n본문 2\n"), Draft("제목", "본문 1\n본문 2"))
        self.assertEqual(Draft.from_text("제목만"), Draft("제목만", ""))
        self.assertEqual(Draft.from_text("\n\n본문"), Draft("", "본문"))

    def test_roundtrip(self):
        d = Draft("T", "a\nb")
        self.assertEqual(Draft.from_text(d.to_text()), d)

    def test_is_empty(self):
        self.assertTrue(Draft().is_empty)
        self.assertFalse(Draft(content="x").is_empty)


class TextWidthTests(unittest.TestCase):
    def test_width_counts_wide_chars_twice(self):
        self.assertEqual(TextWidth.of("abc"), 3)
        self.assertEqual(TextWidth.of("가나"), 4)

    def test_truncate(self):
        s = TextWidth.truncate("가나다라마바사", 7)
        self.assertLessEqual(TextWidth.of(s), 7)
        self.assertTrue(s.endswith("…"))
        self.assertEqual(TextWidth.truncate("abc", 10), "abc")

    def test_pad(self):
        self.assertEqual(TextWidth.of(TextWidth.pad("가", 6)), 6)


class NoteFormatterTests(unittest.TestCase):
    def setUp(self):
        self.fmt = NoteFormatter(terminal_width=lambda: 80)
        self.note = Note(1, "제목", "# 본문\n- 항목", 0, 0)

    def test_empty_table(self):
        self.assertEqual(self.fmt.table([]), ["노트가 없습니다."])

    def test_table_row_contains_fields(self):
        (line,) = self.fmt.table([self.note])
        self.assertIn("제목", line)
        self.assertNotIn("#", line)  # 마크다운 기호 제거된 미리보기

    def test_empty_title_placeholder(self):
        (line,) = self.fmt.table([Note(2, "", "", 0, 0)])
        self.assertIn("(제목 없음)", line)
        self.assertIn("(내용 없음)", line)

    def test_detail(self):
        lines = self.fmt.detail(self.note)
        self.assertEqual(lines[0], "# 제목")
        self.assertEqual(lines[-1], "# 본문\n- 항목")


class MarkdownExporterTests(unittest.TestCase):
    def test_safe_filename(self):
        self.assertEqual(MarkdownExporter.safe_filename('a/b:c*?"'), "a_b_c___")
        self.assertEqual(MarkdownExporter.safe_filename(""), "untitled")

    def test_export(self):
        with tempfile.TemporaryDirectory() as tmp, NoteRepository() as repo:
            repo.create("a/b", "body")
            count = MarkdownExporter(repo).export(Path(tmp) / "out")
            files = list((Path(tmp) / "out").glob("*.md"))
            self.assertEqual(count, 1)
            self.assertEqual(files[0].read_text(encoding="utf-8"), "# a/b\n\nbody\n")


# ───────────── CLI (의존성 주입으로 end-to-end) ─────────────

class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "sub" / "notes.db")
        self.editor = FakeEditor()

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv, stdin=None, answer="y"):
        out, err = io.StringIO(), io.StringIO()
        console = Console(
            stdin=stdin or FakeStdin(),
            stdout=out,
            stderr=err,
            ask=lambda _prompt: answer,
        )
        cli = NookCLI(console=console, editor=self.editor, formatter=NoteFormatter(lambda: 100))
        code = cli.run(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_add_list_show_search_rm(self):
        code, out, _ = self.run_cli("add", "-t", "장보기", "-c", "우유 계란")
        self.assertEqual(code, 0)
        self.assertIn("#1", out)

        self.assertIn("장보기", self.run_cli("ls")[1])
        self.assertIn("우유 계란", self.run_cli("show", "1")[1])
        self.assertIn("장보기", self.run_cli("search", "우")[1])
        self.assertIn("검색 결과가 없습니다", self.run_cli("search", "zzz")[1])

        self.assertEqual(self.run_cli("rm", "1", "-y")[0], 0)
        self.assertIn("노트가 없습니다", self.run_cli("ls")[1])
        self.assertEqual(self.editor.calls, 0)  # -c 로 넣었으니 에디터는 열리지 않음

    def test_add_from_piped_stdin(self):
        self.run_cli("add", "-t", "pipe", stdin=FakeStdin("piped body\n", tty=False))
        self.assertIn("piped body", self.run_cli("show", "1")[1])
        self.assertEqual(self.editor.calls, 0)

    def test_add_opens_editor_when_no_content(self):
        self.editor.result = Draft("from editor", "typed")
        self.run_cli("add")
        self.assertEqual(self.editor.calls, 1)
        self.assertIn("typed", self.run_cli("show", "1")[1])

    def test_add_with_edit_flag_prefills_draft(self):
        self.editor.result = Draft("t", "edited")
        self.run_cli("add", "-t", "t", "-c", "orig", "--edit")
        self.assertEqual(self.editor.received, Draft("t", "orig"))
        self.assertIn("edited", self.run_cli("show", "1")[1])

    def test_add_empty_editor_cancels(self):
        self.editor.result = Draft()
        _, out, _ = self.run_cli("add")
        self.assertIn("취소", out)
        self.assertIn("노트가 없습니다", self.run_cli("ls")[1])

    def test_no_args_lists(self):
        self.run_cli("add", "-t", "x", "-c", "y")
        code, out, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("x", out)

    def test_missing_note_exit_code(self):
        code, _, err = self.run_cli("show", "42")
        self.assertEqual(code, 1)
        self.assertIn("찾을 수 없습니다", err)

    def test_edit_saves_changes(self):
        self.run_cli("add", "-t", "before", "-c", "old")
        self.editor.result = Draft("after", "new body")
        code, out, _ = self.run_cli("edit", "1")
        self.assertEqual(code, 0)
        self.assertEqual(self.editor.received, Draft("before", "old"))
        shown = self.run_cli("show", "1")[1]
        self.assertIn("after", shown)
        self.assertIn("new body", shown)

    def test_edit_unchanged(self):
        self.run_cli("add", "-t", "t", "-c", "c")
        _, out, _ = self.run_cli("edit", "1")  # FakeEditor가 입력을 그대로 반환
        self.assertIn("변경 사항이 없습니다", out)

    def test_rm_declined_keeps_note(self):
        self.run_cli("add", "-t", "keep", "-c", "me")
        _, out, _ = self.run_cli("rm", "1", answer="n")
        self.assertIn("취소", out)
        self.assertIn("keep", self.run_cli("ls")[1])

    def test_rm_confirmed_deletes(self):
        self.run_cli("add", "-t", "bye", "-c", "x")
        self.run_cli("rm", "1", answer="y")
        self.assertIn("노트가 없습니다", self.run_cli("ls")[1])

    def test_export_command(self):
        self.run_cli("add", "-t", "a/b", "-c", "body")
        outdir = Path(self.tmp.name) / "export"
        _, out, _ = self.run_cli("export", str(outdir))
        self.assertIn("1개", out)
        self.assertEqual(len(list(outdir.glob("*.md"))), 1)

    def test_aliases(self):
        self.run_cli("new", "-t", "a", "-c", "b")
        self.assertIn("a", self.run_cli("cat", "1")[1])
        self.assertIn("a", self.run_cli("s", "a")[1])


if __name__ == "__main__":
    unittest.main()
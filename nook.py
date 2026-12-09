#!/usr/bin/env python3
"""Nook CLI (OOP 버전) - 로컬 우선 노트 앱, 표준 라이브러리만 사용.

Tauri 앱/Rust 서버와 같은 SQLite 스키마를 사용하므로, NOOK_DB가 같은 파일을
가리키면 노트를 공유할 수 있습니다.

    nook.py add -t "장보기" -c "우유, 계란"
    nook.py ls | show 3 | edit 3 | search 프로젝 | rm 3 | export ./md
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unicodedata
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence, TextIO

DEFAULT_DB = "./notes.db"
# DEFAULT_DB = Path.home() / "./notes.db"


class NookError(Exception):
    """사용자에게 메시지로 보여줄 수 있는 오류."""


# ═════════════════════════════ 도메인 ═════════════════════════════

@dataclass(frozen=True)
class Note:
    """노트 한 건. 불변 객체라 수정은 저장소를 통해서만 이뤄진다."""

    id: int
    title: str
    content: str
    created_at: int
    updated_at: int

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Note":
        return cls(**dict(row))

    @property
    def display_title(self) -> str:
        return self.title or "(제목 없음)"


@dataclass
class Draft:
    """에디터에서 편집하는 임시 텍스트. 첫 줄=제목, 빈 줄, 나머지=본문."""

    title: str = ""
    content: str = ""

    @property
    def is_empty(self) -> bool:
        return not self.title and not self.content

    def to_text(self) -> str:
        return f"{self.title}\n\n{self.content}"

    @classmethod
    def from_text(cls, text: str) -> "Draft":
        first, _, rest = text.partition("\n")
        if rest.startswith("\n"):
            rest = rest[1:]
        return cls(title=first.strip(), content=rest.rstrip("\n"))

    @classmethod
    def from_note(cls, note: Note) -> "Draft":
        return cls(note.title, note.content)


# ═════════════════════════════ 저장소 ═════════════════════════════

class NoteRepository:
    """SQLite 기반 노트 저장소. `with` 문으로 쓰면 연결이 자동으로 닫힌다."""

    SCHEMA = """
    CREATE TABLE IF NOT EXISTS notes (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        title      TEXT    NOT NULL DEFAULT '',
        content    TEXT    NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')),
        updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now'))
    );
    CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
        title, content, content='notes', content_rowid='id'
    );
    CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN
        INSERT INTO notes_fts(rowid, title, content) VALUES (new.id, new.title, new.content);
    END;
    CREATE TRIGGER IF NOT EXISTS notes_ad AFTER DELETE ON notes BEGIN
        INSERT INTO notes_fts(notes_fts, rowid, title, content)
        VALUES ('delete', old.id, old.title, old.content);
    END;
    CREATE TRIGGER IF NOT EXISTS notes_au AFTER UPDATE ON notes BEGIN
        INSERT INTO notes_fts(notes_fts, rowid, title, content)
        VALUES ('delete', old.id, old.title, old.content);
        INSERT INTO notes_fts(rowid, title, content) VALUES (new.id, new.title, new.content);
    END;
    """
    COLS = "id, title, content, created_at, updated_at"
    MEMORY = ":memory:"

    def __init__(self, path: "str | os.PathLike[str]" = MEMORY) -> None:
        self._path = str(path)
        self._conn = self._open()

    # ── 수명 주기 ──
    def _open(self) -> sqlite3.Connection:
        is_file = self._path != self.MEMORY
        if is_file:
            Path(self._path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self._path, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        if is_file:
            conn.execute("PRAGMA journal_mode = WAL")  # 앱/서버와 같은 파일을 써도 안전
        try:
            conn.executescript(self.SCHEMA)
        except sqlite3.OperationalError as e:
            conn.close()
            raise NookError(f"DB 초기화 실패 (SQLite FTS5 지원 필요): {e}") from e
        return conn

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "NoteRepository":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ── CRUD ──
    def create(self, title: str = "", content: str = "") -> Note:
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO notes (title, content) VALUES (?, ?)", (title, content)
            )
        return self.get(cur.lastrowid)

    def get(self, note_id: int) -> Note:
        row = self._conn.execute(
            f"SELECT {self.COLS} FROM notes WHERE id = ?", (note_id,)
        ).fetchone()
        if row is None:
            raise NookError(f"노트를 찾을 수 없습니다: {note_id}")
        return Note.from_row(row)

    def list(self, limit: Optional[int] = None) -> list[Note]:
        sql = f"SELECT {self.COLS} FROM notes ORDER BY updated_at DESC, id DESC"
        params: tuple = ()
        if limit:
            sql += " LIMIT ?"
            params = (limit,)
        return [Note.from_row(r) for r in self._conn.execute(sql, params)]

    def update(self, note_id: int, title: str, content: str) -> Note:
        with self._conn:
            cur = self._conn.execute(
                "UPDATE notes SET title = ?, content = ?, "
                "updated_at = strftime('%s','now') WHERE id = ?",
                (title, content, note_id),
            )
        if cur.rowcount == 0:
            raise NookError(f"노트를 찾을 수 없습니다: {note_id}")
        return self.get(note_id)

    def delete(self, note_id: int) -> None:
        with self._conn:
            cur = self._conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
        if cur.rowcount == 0:
            raise NookError(f"노트를 찾을 수 없습니다: {note_id}")

    # ── 검색 ──
    @staticmethod
    def build_fts_query(query: str) -> str:
        """단어마다 따옴표 + 접두사 검색 처리해 FTS5 문법 오류를 막는다."""
        return " ".join('"{}"*'.format(w.replace('"', '""')) for w in query.split())

    def search(self, query: str) -> list[Note]:
        fts = self.build_fts_query(query)
        if not fts:
            return []
        rows = self._conn.execute(
            "SELECT n.id, n.title, n.content, n.created_at, n.updated_at "
            "FROM notes_fts f JOIN notes n ON n.id = f.rowid "
            "WHERE notes_fts MATCH ? ORDER BY rank",
            (fts,),
        )
        return [Note.from_row(r) for r in rows]


# ═════════════════════════════ 에디터 ═════════════════════════════

class Editor(ABC):
    """Draft를 받아 사용자가 편집한 Draft를 돌려주는 인터페이스."""

    @abstractmethod
    def edit(self, draft: Draft) -> Draft: ...


class ExternalEditor(Editor):
    """$VISUAL / $EDITOR 로 지정한 외부 에디터를 임시 파일로 연다."""

    FALLBACKS = ("xed", "vim", "vi", "notepad")

    def _command(self) -> str:
        cmd = os.environ.get("VISUAL") or os.environ.get("EDITOR")
        if cmd:
            return cmd
        found = next((e for e in self.FALLBACKS if shutil.which(e)), None)
        if not found:
            raise NookError("에디터를 찾을 수 없습니다. EDITOR 환경변수를 설정하세요.")
        return found

    def edit(self, draft: Draft) -> Draft:
        command = self._command()
        with tempfile.NamedTemporaryFile(
            "w+", suffix=".md", delete=False, encoding="utf-8"
        ) as f:
            f.write(draft.to_text())
            path = f.name
        try:
            subprocess.run(f'{command} "{path}"', shell=True, check=True)
            return Draft.from_text(Path(path).read_text(encoding="utf-8"))
        except subprocess.CalledProcessError as e:
            raise NookError(f"에디터가 오류로 종료되었습니다 (코드 {e.returncode})") from e
        finally:
            os.unlink(path)


# ═════════════════════════════ 표시 ═════════════════════════════

class TextWidth:
    """터미널 표시 폭 계산. 한글 같은 전각 문자는 2칸."""

    @staticmethod
    def of(s: str) -> int:
        return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)

    @classmethod
    def truncate(cls, s: str, width: int) -> str:
        if cls.of(s) <= width:
            return s
        out, used = [], 0
        for ch in s:
            w = cls.of(ch)
            if used + w > width - 1:
                break
            out.append(ch)
            used += w
        return "".join(out) + "…"

    @classmethod
    def pad(cls, s: str, width: int) -> str:
        return s + " " * max(0, width - cls.of(s))


class NoteFormatter:
    """노트를 사람이 읽을 문자열로 바꾼다. 출력은 하지 않는다."""

    TITLE_WIDTH = 22

    def __init__(self, terminal_width: Optional[Callable[[], int]] = None) -> None:
        self._terminal_width = terminal_width or (
            lambda: shutil.get_terminal_size((100, 24)).columns
        )

    @staticmethod
    def time(unix_sec: int) -> str:
        return datetime.fromtimestamp(unix_sec).strftime("%Y-%m-%d %H:%M")

    @staticmethod
    def preview(content: str) -> str:
        return re.sub(r"[#*`>\-\n]", " ", content).strip()

    def table(self, notes: Sequence[Note]) -> list[str]:
        if not notes:
            return ["노트가 없습니다."]
        preview_w = max(10, self._terminal_width() - (4 + 2 + 16 + 2 + self.TITLE_WIDTH + 2))
        lines = []
        for n in notes:
            title = TextWidth.truncate(n.display_title, self.TITLE_WIDTH)
            prev = TextWidth.truncate(self.preview(n.content) or "(내용 없음)", preview_w)
            lines.append(
                f"{n.id:>4}  {self.time(n.updated_at)}  "
                f"{TextWidth.pad(title, self.TITLE_WIDTH)}  {prev}"
            )
        return lines

    def detail(self, n: Note) -> list[str]:
        return [
            f"# {n.display_title}",
            f"[#{n.id}] 생성 {self.time(n.created_at)} · 수정 {self.time(n.updated_at)}",
            "",
            n.content,
        ]


class MarkdownExporter:
    """모든 노트를 폴더에 .md 파일로 내보낸다."""

    def __init__(self, repo: NoteRepository) -> None:
        self._repo = repo

    @staticmethod
    def safe_filename(title: str) -> str:
        name = re.sub(r'[\\/:*?"<>|\n\r\t]', "_", title).strip().strip(".")
        return name[:60] or "untitled"

    @staticmethod
    def body(n: Note) -> str:
        return f"# {n.title}\n\n{n.content}\n" if n.title else f"{n.content}\n"

    def export(self, directory: "str | os.PathLike[str]") -> int:
        out = Path(directory).expanduser()
        out.mkdir(parents=True, exist_ok=True)
        notes = self._repo.list()
        for n in notes:
            path = out / f"{n.id:04d}-{self.safe_filename(n.title)}.md"
            path.write_text(self.body(n), encoding="utf-8")
        return len(notes)


# ═════════════════════════════ 입출력 ═════════════════════════════

class Console:
    """입출력을 한곳에 모아 테스트에서 쉽게 바꿔 끼울 수 있게 한다."""

    def __init__(
        self,
        stdin: Optional[TextIO] = None,
        stdout: Optional[TextIO] = None,
        stderr: Optional[TextIO] = None,
        ask: Callable[[str], str] = input,
    ) -> None:
        self._stdin = stdin or sys.stdin
        self._stdout = stdout or sys.stdout
        self._stderr = stderr or sys.stderr
        self._ask = ask

    def print(self, text: str = "") -> None:
        print(text, file=self._stdout)

    def print_lines(self, lines: Iterable[str]) -> None:
        for line in lines:
            self.print(line)

    def error(self, text: str) -> None:
        print(text, file=self._stderr)

    @property
    def has_piped_input(self) -> bool:
        return not self._stdin.isatty()

    def read_stdin(self) -> str:
        return self._stdin.read().rstrip("\n")

    def confirm(self, prompt: str) -> bool:
        return self._ask(f"{prompt} [y/N] ").strip().lower() == "y"


@dataclass
class Context:
    """명령 실행에 필요한 협력 객체 묶음."""

    repo: NoteRepository
    console: Console
    editor: Editor
    formatter: NoteFormatter


# ═════════════════════════════ 명령 ═════════════════════════════

class Command(ABC):
    """CLI 서브커맨드 하나. 하위 클래스가 이름/인자/동작을 정의한다."""

    name: str = ""
    aliases: tuple[str, ...] = ()
    help: str = ""

    def configure(self, parser: argparse.ArgumentParser) -> None:
        """서브파서에 인자를 등록한다. 인자가 없으면 오버라이드하지 않아도 된다."""

    @abstractmethod
    def run(self, ctx: Context, args: argparse.Namespace) -> None: ...


class AddCommand(Command):
    name, aliases, help = "add", ("new",), "노트 추가"

    def configure(self, p):
        p.add_argument("-t", "--title", help="제목")
        p.add_argument("-c", "--content", help="본문 (생략하면 stdin 또는 에디터)")
        p.add_argument("-e", "--edit", action="store_true", help="항상 에디터로 작성")

    def run(self, ctx, args):
        draft = Draft(args.title or "", args.content or "")
        if args.content is None and ctx.console.has_piped_input and not args.edit:
            draft.content = ctx.console.read_stdin()
        elif args.content is None or args.edit:
            draft = ctx.editor.edit(draft)
            if draft.is_empty:
                ctx.console.print("내용이 비어 있어 취소했습니다.")
                return
        note = ctx.repo.create(draft.title, draft.content)
        ctx.console.print(f"노트 #{note.id} 생성됨")


class ListCommand(Command):
    name, aliases, help = "list", ("ls",), "노트 목록 (최근 수정순)"

    def configure(self, p):
        p.add_argument("-n", "--limit", type=int, help="최대 개수")

    def run(self, ctx, args):
        ctx.console.print_lines(ctx.formatter.table(ctx.repo.list(args.limit)))


class ShowCommand(Command):
    name, aliases, help = "show", ("cat",), "노트 보기"

    def configure(self, p):
        p.add_argument("id", type=int)

    def run(self, ctx, args):
        ctx.console.print_lines(ctx.formatter.detail(ctx.repo.get(args.id)))


class EditCommand(Command):
    name, help = "edit", "에디터로 노트 수정"

    def configure(self, p):
        p.add_argument("id", type=int)

    def run(self, ctx, args):
        note = ctx.repo.get(args.id)
        before = Draft.from_note(note)
        after = ctx.editor.edit(before)
        if after == before:
            ctx.console.print("변경 사항이 없습니다.")
            return
        ctx.repo.update(note.id, after.title, after.content)
        ctx.console.print(f"노트 #{note.id} 저장됨")


class SearchCommand(Command):
    name, aliases, help = "search", ("s",), "제목+본문 전문 검색 (접두사 일치)"

    def configure(self, p):
        p.add_argument("query", nargs="+")

    def run(self, ctx, args):
        notes = ctx.repo.search(" ".join(args.query))
        if not notes:
            ctx.console.print("검색 결과가 없습니다.")
            return
        ctx.console.print_lines(ctx.formatter.table(notes))


class RemoveCommand(Command):
    name, aliases, help = "rm", ("delete",), "노트 삭제"

    def configure(self, p):
        p.add_argument("id", type=int)
        p.add_argument("-y", "--yes", action="store_true", help="확인 없이 삭제")

    def run(self, ctx, args):
        note = ctx.repo.get(args.id)
        if not args.yes and not ctx.console.confirm(
            f"#{note.id} '{note.display_title}' 삭제할까요?"
        ):
            ctx.console.print("취소했습니다.")
            return
        ctx.repo.delete(note.id)
        ctx.console.print(f"노트 #{note.id} 삭제됨")


class ExportCommand(Command):
    name, help = "export", "모든 노트를 .md 파일로 내보내기"

    def configure(self, p):
        p.add_argument("dir", help="출력 폴더")

    def run(self, ctx, args):
        count = MarkdownExporter(ctx.repo).export(args.dir)
        ctx.console.print(f"{count}개 노트를 {Path(args.dir).expanduser()} 에 내보냈습니다.")


# ═════════════════════════════ 앱 ═════════════════════════════

class NookCLI:
    """명령 등록, 인자 파싱, 실행, 오류 처리를 담당하는 진입점."""

    COMMANDS: tuple[type[Command], ...] = (
        AddCommand, ListCommand, ShowCommand, EditCommand,
        SearchCommand, RemoveCommand, ExportCommand,
    )

    def __init__(
        self,
        console: Optional[Console] = None,
        editor: Optional[Editor] = None,
        formatter: Optional[NoteFormatter] = None,
    ) -> None:
        self.console = console or Console()
        self.editor = editor or ExternalEditor()
        self.formatter = formatter or NoteFormatter()
        self._commands = [cls() for cls in self.COMMANDS]

    def build_parser(self) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(prog="nook", description="Nook - 로컬 우선 노트 CLI")
        parser.add_argument(
            "--db",
            default=os.environ.get("NOOK_DB", str(DEFAULT_DB)),
            help=f"DB 파일 경로 (기본: $NOOK_DB 또는 {DEFAULT_DB})",
        )
        sub = parser.add_subparsers(dest="cmd")
        for command in self._commands:
            sp = sub.add_parser(command.name, aliases=list(command.aliases), help=command.help)
            command.configure(sp)
            sp.set_defaults(command=command)
        return parser

    def run(self, argv: Optional[Sequence[str]] = None) -> int:
        args = self.build_parser().parse_args(argv)
        if not args.cmd:  # 인자 없이 실행하면 목록
            args.command, args.limit = ListCommand(), None
        try:
            with NoteRepository(args.db) as repo:
                ctx = Context(repo, self.console, self.editor, self.formatter)
                args.command.run(ctx, args)
        except NookError as e:
            self.console.error(f"오류: {e}")
            return 1
        except (KeyboardInterrupt, EOFError):
            self.console.error("\n취소했습니다.")
            return 130
        return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    return NookCLI().run(argv)


if __name__ == "__main__":
    sys.exit(main())
"""Nook - Streamlit 웹 UI

nook.py(CLI)의 NoteRepository를 그대로 재사용한다. 같은 DB 스키마이므로
NOOK_DB가 같은 파일을 가리키면 CLI/Tauri 앱과 노트를 공유한다.

    streamlit run nook_streamlit.py
    NOOK_DB=./data/notes.db streamlit run nook_streamlit.py
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime

import streamlit as st

from nook import DEFAULT_DB, NookError, NoteFormatter, NoteRepository

DB_PATH = os.environ.get("NOOK_DB", str(DEFAULT_DB))

st.set_page_config(page_title="Nook", page_icon="📝", layout="wide")


# ───────────── 저장소 ─────────────

@contextmanager
def open_repo():
    """요청(rerun)마다 연결을 열고 닫는다.

    Streamlit은 rerun을 다른 스레드에서 실행할 수 있고 sqlite3 연결은 만든
    스레드에서만 쓸 수 있으므로, 연결을 캐시하지 않는 것이 가장 안전하다.
    노트 앱 규모에서는 연결 비용이 무시할 만하다.
    """
    repo = NoteRepository(DB_PATH)
    try:
        yield repo
    finally:
        repo.close()


# ───────────── 콜백 (rerun 전에 실행됨) ─────────────

def select_note(note_id: int) -> None:
    st.session_state.selected_id = note_id
    st.session_state.confirm_delete = False


def create_note() -> None:
    with open_repo() as repo:
        note = repo.create()
    st.session_state.search = ""  # 새 노트가 목록에 보이도록 검색 해제
    select_note(note.id)


def autosave(note_id: int) -> None:
    """입력창을 벗어나거나 Ctrl+Enter를 누르면 호출되어 자동 저장한다."""
    title = st.session_state[f"title_{note_id}"]
    content = st.session_state[f"content_{note_id}"]
    try:
        with open_repo() as repo:
            repo.update(note_id, title, content)
        st.session_state.saved_at = datetime.now()
        st.session_state.save_error = None
    except NookError as e:
        st.session_state.save_error = str(e)


def ask_delete() -> None:
    st.session_state.confirm_delete = True


def cancel_delete() -> None:
    st.session_state.confirm_delete = False


def delete_note(note_id: int) -> None:
    with open_repo() as repo:
        repo.delete(note_id)
    st.session_state.selected_id = None
    st.session_state.confirm_delete = False


# ───────────── 상태 초기화 ─────────────

st.session_state.setdefault("selected_id", None)
st.session_state.setdefault("confirm_delete", False)
st.session_state.setdefault("saved_at", None)
st.session_state.setdefault("save_error", None)

formatter = NoteFormatter()


# ───────────── 사이드바: 검색 + 목록 ─────────────

with st.sidebar:
    st.title("📝 Nook")
    st.button("＋ 새 노트", on_click=create_note, type="primary", width="stretch")
    query = st.text_input("검색", key="search", placeholder="검색...", label_visibility="collapsed")

    with open_repo() as repo:
        notes = repo.search(query) if query.strip() else repo.list()

    if not notes:
        st.caption("검색 결과가 없습니다" if query.strip() else "노트가 없습니다")

    for n in notes:
        st.button(
            n.display_title,
            key=f"select_{n.id}",
            on_click=select_note,
            args=(n.id,),
            help=formatter.preview(n.content)[:80] or "(내용 없음)",
            type="primary" if n.id == st.session_state.selected_id else "secondary",
            width="stretch",
        )

    st.divider()
    st.caption(f"DB: {DB_PATH}")


# ───────────── 본문: 에디터 + 미리보기 ─────────────

note = None
if st.session_state.selected_id is not None:
    try:
        with open_repo() as repo:
            note = repo.get(st.session_state.selected_id)
    except NookError:  # 다른 곳(CLI/앱)에서 지워진 경우
        st.session_state.selected_id = None

if note is None:
    st.info("왼쪽에서 노트를 선택하거나 새로 만들어 보세요.")
    st.stop()

title_col, status_col = st.columns([4, 1], vertical_alignment="center")
title_col.text_input(
    "제목",
    value=note.title,
    key=f"title_{note.id}",
    placeholder="제목",
    label_visibility="collapsed",
    on_change=autosave,
    args=(note.id,),
)
with status_col:
    if st.session_state.save_error:
        st.error(st.session_state.save_error)
    elif st.session_state.saved_at:
        st.caption(f"✅ 저장됨 {st.session_state.saved_at:%H:%M:%S}")
    else:
        st.caption("변경 시 자동 저장")

st.caption(f"생성 {formatter.time(note.created_at)} · 수정 {formatter.time(note.updated_at)}")

edit_col, preview_col = st.columns(2)
edit_col.text_area(
    "본문",
    value=note.content,
    key=f"content_{note.id}",
    height=480,
    placeholder="마크다운으로 작성해 보세요... (입력 후 바깥을 클릭하거나 Ctrl+Enter로 저장)",
    label_visibility="collapsed",
    on_change=autosave,
    args=(note.id,),
)
with preview_col.container(height=480, border=True):
    st.markdown(st.session_state[f"content_{note.id}"] or "*미리보기가 여기에 표시됩니다*")

st.divider()
if st.session_state.confirm_delete:
    st.warning(f"'{note.display_title}' 노트를 삭제할까요? 되돌릴 수 없습니다.")
    yes, no, _ = st.columns([1, 1, 6])
    yes.button("삭제 확인", on_click=delete_note, args=(note.id,), type="primary")
    no.button("취소", on_click=cancel_delete)
else:
    st.button("🗑 삭제", on_click=ask_delete)
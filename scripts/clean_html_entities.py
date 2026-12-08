"""
기존 DB 행사 정보에 남은 HTML 기호(&lt; &middot; &#39; 등)를 원래 글자로 바꾼다.

배경: docs/ai/handoff/youngsun_data_quality.md
- 새로 수집되는 자료는 collectors/common.py의 unescape_text로 이미 정리된다.
- 그 수정 전에 들어온 행 가운데, 이후 수집에서 다시 받지 않는 행(대부분 끝난 행사)은 기호가 그대로 남아 있다.
  예: "사진전 &lt;우리는 자연스러웠고 거침없었다&gt;" → "사진전 <우리는 자연스러웠고 거침없었다>"
- 이 기호 때문에 AI 답변 검증이 맞는 인용을 무효 처리한 사례가 있었다 (평가 문항 q02).

실행 (저장소 맨 위 폴더, 가상환경 켠 상태, .env 또는 backend/.env에 Supabase DATABASE_URL 필요):
  python scripts/clean_html_entities.py           # 미리 보기만 (DB 변경 없음)
  python scripts/clean_html_entities.py --apply   # 실제로 고침 (한 번에, 실패하면 전부 되돌림)

고친 뒤: 행사명이 바뀌면 AI 색인 조각도 바뀐다. 다음 매일 수집의 'AI 책장 갱신'(증분 색인)이
바뀐 조각만 다시 색인한다. 바로 반영하려면 Actions → ai-maintenance → reindex를 Run workflow로 실행.
"""

from __future__ import annotations

import html
import os
import re
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[1]
for env in (ROOT / ".env", ROOT / "backend" / ".env"):
    load_dotenv(env)

FIELDS = ("title", "place", "description", "cost")
ENTITY = re.compile(r"&(#\d+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);")


def unescape_text(value: str) -> str:
    """backend/app/collectors/common.py의 unescape_text와 같은 규칙 (두 번 감싸인 기호까지 푼다)."""
    for _ in range(2):
        value = html.unescape(value)
    return value


def find_changes(conn) -> list[tuple[int, str, str, str, str]]:
    cols = ", ".join(FIELDS)
    where = " OR ".join(f"{f} LIKE '%&%;%'" for f in FIELDS)
    rows = conn.execute(text(f"SELECT activity_id, source, {cols} FROM activities WHERE {where} ORDER BY activity_id")).mappings()
    changes = []
    for row in rows:
        for f in FIELDS:
            old = row[f]
            if old and ENTITY.search(old):
                new = unescape_text(old)
                if new != old:
                    changes.append((row["activity_id"], row["source"], f, old, new))
    return changes


def main() -> None:
    apply = "--apply" in sys.argv[1:]
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        sys.exit("DATABASE_URL이 없어요. Supabase 연결 주소가 .env에 있어야 해요. 없으면 DB 권한이 있는 팀원에게 실행을 부탁하세요.")

    engine = create_engine(url, pool_pre_ping=True)
    with engine.begin() as conn:  # --apply면 한 묶음으로 고치고, 중간에 실패하면 전부 되돌린다
        changes = find_changes(conn)
        rows = sorted({c[0] for c in changes})
        print(f"HTML 기호가 남은 칸: {len(changes)}개 (행사 {len(rows)}건)\n")
        for aid, source, field, old, new in changes:
            print(f"#{aid} [{source}] {field}")
            print(f"   전: {old[:90]}")
            print(f"   후: {new[:90]}")
        if not changes:
            print("고칠 칸이 없어요.")
            return
        if not apply:
            print("\n미리 보기만 했어요. 내용이 맞으면 --apply를 붙여 다시 실행하세요.")
            return
        updated = 0
        for aid, _source, field, old, new in changes:
            # 그사이 다른 곳에서 바뀐 칸은 건드리지 않도록, 읽은 값과 같을 때만 고친다
            res = conn.execute(
                text(f"UPDATE activities SET {field} = :new WHERE activity_id = :aid AND {field} = :old"),
                {"new": new, "aid": aid, "old": old},
            )
            updated += res.rowcount
        print(f"\n{updated}개 칸을 고쳤어요. 다음 매일 수집 때 바뀐 행사의 AI 색인도 다시 만들어져요.")


if __name__ == "__main__":
    main()

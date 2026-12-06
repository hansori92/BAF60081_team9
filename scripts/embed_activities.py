"""내보낸 행사 JSON을 A~E 설정으로 색인한다. --fake는 인터넷 없이 실행한다."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.ai.chunking import CONFIGS
from app.ai.embed import FakeEmbedder, get_embedder
from app.ai.indexer import index_activities
from app.ai.store import MemoryStore


def main():
    parser = argparse.ArgumentParser(description="행사 JSON으로 검색 실험용 색인 만들기")
    parser.add_argument("--json", required=True, type=Path)
    parser.add_argument("--config", choices=[*CONFIGS, "all"], default="A")
    parser.add_argument("--out", type=Path, help="결과 .npz 파일. all이면 각 설정 이름으로 저장")
    parser.add_argument("--fake", action="store_true")
    args = parser.parse_args()
    raw = json.loads(args.json.read_text(encoding="utf-8"))
    activities = []
    for row in raw:
        activity = dict(row.get("activity", row))
        activity.pop("detail", None)
        activity.update(row.get("detail") or {})
        activities.append(activity)
    embedder = FakeEmbedder() if args.fake else get_embedder()
    for config in CONFIGS if args.config == "all" else [args.config]:
        path = args.out or ROOT / "eval" / "index" / f"{config}.npz"
        if args.config == "all":
            path = path.parent / f"{config}.npz" if path.suffix == ".npz" else path / f"{config}.npz"
        store = MemoryStore.load(path) if path.exists() else MemoryStore()
        result = index_activities(activities, store, embedder, config)
        # JSON에서 삭제된 행사도 로컬 색인에 남기지 않는다.
        keep = {a["activity_id"] for a in activities}
        stale = {hit.activity_id for hit in store.search(config, [0.0]*768, None, store.count(config))} - keep
        for aid in stale:
            result["deleted"] += store.delete_missing(config, aid, [])
        store.save(path)
        print(json.dumps(dict(config=config, path=str(path), **result), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

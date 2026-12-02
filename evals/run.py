"""Golden-set evaluation (Phase 5, D-040): recall@k for hybrid, dense and sparse search.

Each golden answer is an exact substring of the parsed text of its file; it is resolved to the
answer blocks at run time, so the set survives reparsing. A question is a hit when any of the top
k results is in the answer's file, same unit, and its block range covers an answer block.

    uv run --all-groups python -m evals.run            # needs DATABASE_URL, QDRANT_*, VOYAGE_*
    uv run --all-groups python -m evals.run --modes sparse
"""

import argparse
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from shared.catalog import DEFAULT_WORKSPACE
from shared.locator import Locator
from shared.search import Hit, Mode, SearchService

GOLDEN = Path(__file__).with_name("golden.json")


@dataclass
class Question:
    id: str
    question: str
    file: str
    answer: str
    doc_id: str | None = None
    answers: set[tuple[str, int]] = field(default_factory=set)  # (unit_id, block_no)


@dataclass
class ModeResult:
    mode: str
    hits: dict[str, int | None]  # question id -> rank of the first correct hit (1-based)
    fallbacks: list[str] = field(default_factory=list)  # questions answered BM25-only

    @property
    def recall(self) -> int:
        return sum(1 for r in self.hits.values() if r is not None)


def load_golden(path: Path = GOLDEN) -> list[Question]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return [Question(q["id"], q["question"], q["file"], q["answer"]) for q in data["questions"]]


def resolve(questions: list[Question], database_url: str, workspace: str = "default") -> None:
    """Fill each question's doc_id and answer blocks from Neon."""
    from shared.db import transaction

    with transaction(database_url, 10000) as cur:
        for q in questions:
            cur.execute(
                """
                SELECT d.doc_id, u.unit_id, b.block_no
                FROM documents d
                JOIN document_versions v ON v.doc_id = d.doc_id AND v.version = d.latest_version
                JOIN blocks b ON b.doc_id = coalesce(v.dedup_of_doc_id, v.doc_id)
                             AND b.version = coalesce(v.dedup_of_version, v.version)
                JOIN units u ON u.doc_id = b.doc_id AND u.version = b.version AND u.ord = b.unit_ord
                WHERE d.workspace_id = %(ws)s AND d.path = %(path)s AND d.deleted_at IS NULL
                  AND strpos(b.text, %(answer)s) > 0
                """,
                {"ws": workspace, "path": q.file, "answer": q.answer},
            )
            for row in cur.fetchall():
                q.doc_id = row["doc_id"]
                q.answers.add((row["unit_id"], row["block_no"]))


def is_correct(q: Question, hit: Hit) -> bool:
    if q.doc_id is None or hit.doc_id != q.doc_id:
        return False
    loc = Locator.parse(hit.locator)
    first = loc.block_no or 0
    last = hit.blocks[1] if hit.blocks else first
    return any(unit == loc.unit and first <= block <= last for unit, block in q.answers)


def evaluate(
    service: SearchService, questions: list[Question], modes: list[str], k: int = 5
) -> list[ModeResult]:
    out = []
    for mode in modes:
        ranks: dict[str, int | None] = {}
        fallbacks: list[str] = []
        for q in questions:
            result = service.semantic(q.question, mode=cast(Mode, mode), top_k=k)
            if result.note:
                fallbacks.append(q.id)
            ranks[q.id] = next((i for i, h in enumerate(result.hits, 1) if is_correct(q, h)), None)
        out.append(ModeResult(mode, ranks, fallbacks))
    return out


def report(results: list[ModeResult], questions: list[Question]) -> str:
    lines = ["question  " + "  ".join(f"{r.mode:>7}" for r in results)]
    for q in questions:
        cells = [str(r.hits[q.id]) if r.hits[q.id] else "-" for r in results]
        lines.append(f"{q.id:<9} " + "  ".join(f"{c:>7}" for c in cells))
    lines.append("recall@k  " + "  ".join(f"{r.recall:>4}/{len(questions):<2}" for r in results))
    return "\n".join(lines)


def make_service() -> SearchService:
    from api.search_tools import make_search_factory
    from shared.config import Settings

    return make_search_factory(Settings(), query_wait_s=120)(DEFAULT_WORKSPACE)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--modes", default="hybrid,dense,sparse")
    parser.add_argument("--k", type=int, default=5)
    args = parser.parse_args(argv)
    from shared.config import Settings

    settings = Settings()
    if settings.database_url is None:
        raise SystemExit("DATABASE_URL is required")
    questions = load_golden()
    resolve(questions, settings.database_url.get_secret_value())
    missing = [q.id for q in questions if not q.answers]
    if missing:
        print("answers not found (file missing or not parsed):", missing)
    results = evaluate(make_service(), questions, args.modes.split(","), args.k)
    print(report(results, questions))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

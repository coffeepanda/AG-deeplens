from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from aethergraph import NodeContext, graph_fn


# ---------------------------------------------------------------------------
# 1) KB ingest for Deeplens docs
# ---------------------------------------------------------------------------
PATH = Path(__file__).parent.parent

@graph_fn(
    name="deeplens_kb_ingest",
    as_agent={
        "id": "deeplens_kb_ingest_agent",
        "title": "Deeplens KB Ingest",
        "short_description": "Ingest Deeplens documentation into the KB.",
        "description": (
            "Scans a local Deeplens docs directory (HTML/MD/RST/TXT) "
            "and ingests files into the KnowledgeBackend so they can be "
            "used for code generation and QA."
        ),
        "icon": "book-open",
        "color": "violet",
        "session_kind": "chat",
        "mode": "chat_v1",
        "memory_level": "user",
    },
)
async def deeplens_kb_ingest(
    message: str = "Ingest the Deeplens documentation into the KB.",
    files: list[Any] | None = None,
    context_refs: list[str] | None = None,
    session_id: str | None = None,
    user_meta: dict[str, Any] | None = None,
    *,
    context: NodeContext,
):
    """
    Ingest Deeplens docs from a local directory into the KB.

    Assumptions:
        - You have already downloaded / built the Deeplens docs locally
          (e.g. via `sphinx-build` or `wget` of the HTML pages).
        - `docs_root` points to the root of that directory.
    """

    corpus_id: str = "deeplens-docs"
    kb_namespace: str = "proj:deeplens"
    docs_root: str = str(PATH / "deeplens_docs")

    kb = context.kb()
    chan = context.channel()

    root = Path(docs_root).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        await chan.send_text(
            f"[Deeplens KB ingest] docs_root does not exist or is not a directory: {root}"
        )
        return {
            "corpus_id": corpus_id,
            "kb_namespace": kb_namespace,
            "added": 0,
            "chunks": 0,
            "docs_root": str(root),
            "warning": "docs_root_missing",
        }

    exts = {".md", ".rst", ".txt", ".html", ".htm"}
    docs: list[dict[str, Any]] = []

    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in exts:
            continue

        rel = path.relative_to(root)
        docs.append(
            {
                "path": str(path),
                "labels": {
                    "format": path.suffix.lstrip(".").lower(),
                    "source": "deeplens-docs",
                    "project": kb_namespace,
                    "rel_path": str(rel),
                },
            }
        )

    if not docs:
        await chan.send_text(
            f"[Deeplens KB ingest] No supported files found under {root}"
        )
        return {
            "corpus_id": corpus_id,
            "kb_namespace": kb_namespace,
            "added": 0,
            "chunks": 0,
            "docs_root": str(root),
            "warning": "no_docs_found",
        }

    await chan.send_text(
        f"[Deeplens KB ingest] Ingesting {len(docs)} files from {root} "
        f"into corpus='{corpus_id}', namespace='{kb_namespace}'…"
    )

    result = await kb.upsert_docs(
        corpus_id=corpus_id,
        docs=docs,
        kb_namespace=kb_namespace,
    )

    await chan.send_text(
        f"[Deeplens KB ingest] Done. corpus={corpus_id} "
        f"namespace={kb_namespace} added_docs={result['added']} "
        f"chunks={result['chunks']}"
    )

    return {
        "corpus_id": corpus_id,
        "kb_namespace": kb_namespace,
        "docs_root": str(root),
        "added": result.get("added", 0),
        "chunks": result.get("chunks", 0),
    }



if __name__ == "__main__":
    from aethergraph.runner import run_async 

    PATH = Path(__file__).parent.parent

    async def main():
        result = await deeplens_kb_ingest(
            corpus_id="deeplens-docs",
            kb_namespace="proj:deeplens",
            docs_root=str(PATH / "deeplens_docs"),
        )
        print("Ingest result:", result)
    asyncio.run(main())
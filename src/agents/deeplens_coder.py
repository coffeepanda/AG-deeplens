import re
from pathlib import Path
from typing import Any
import os

from aethergraph import NodeContext, graph_fn
from aethergraph.runtime import list_ext_context_services

# ---------------------------------------------------------------------------
# Config: where aider should work for Deeplens
# ---------------------------------------------------------------------------

DEEPLENS_REPO_ROOT = os.getenv(
    "AG_DEEPLENS_REPO_ROOT",
    str(Path(__file__).resolve().parents[2] / "playgrounds" / "deeplens-playground"),
)

DEEPLENS_TARGET_SCRIPT = "examples/deeplens_task.py"
DEEPLENS_FOCUS_FILES = [DEEPLENS_TARGET_SCRIPT]

# KB config for Deeplens docs
DEEPLENS_KB_CORPUS_ID = "deeplens-docs"
DEEPLENS_KB_NAMESPACE = "proj:deeplens"

# Thresholds for UI behavior
SHORT_INLINE_LINES = 120   # full code inline if <= this many lines
PREVIEW_LINES = 40         # for long scripts, inline preview lines


def _extract_python_code_block(text: str) -> str:
    """
    Extract the first ```python ... ``` block if present; otherwise return
    the whole text.

    Not currently used when delegating to aider (since code comes from files),
    but kept for future hybrid flows.
    """
    fence = "```"
    if fence not in text:
        return text.strip()

    for lang in ("```python", "```py"):
        start = text.find(lang)
        if start != -1:
            start += len(lang)
            end = text.find("```", start)
            if end == -1:
                end = len(text)
            return text[start:end].strip()

    start = text.find(fence)
    if start == -1:
        return text.strip()
    start += len(fence)
    end = text.find(fence, start)
    if end == -1:
        end = len(text)
    return text[start:end].strip()


@graph_fn(
    name="deeplens_code_agent",
    inputs=["message", "files", "context_refs", "session_id", "user_meta"],
    outputs=["code", "execution_result"],
    as_agent={
        "id": "deeplens_code_agent",
        "title": "Deeplens Code Runner",
        "short_description": "Turn Deeplens tasks into runnable Python code.",
        "description": (
            "Given a natural-language task involving the Deeplens library, "
            "this agent delegates to an external coding agent (aider) to "
            "write a Python script using Deeplens APIs and executes it in the "
            "configured execution sandbox."
        ),
        "icon": "cpu",
        "color": "emerald",
        "session_kind": "chat",
        "mode": "chat_v1",
        "memory_level": "session",
        "memory_scope": "session.deeplens",
    },
)
async def deeplens_code_agent(
    message: str,
    files: list[dict[str, Any]] | None = None,
    context_refs: list[dict[str, Any]] | None = None,
    session_id: str | None = None,
    user_meta: dict[str, Any] | None = None,
    *,
    context: NodeContext,
):
    """
    Deeplens integration agent:

    1) Interprets the user `message` as a Deeplens-related coding task.
    2) Uses KB to retrieve Deeplens docs snippets relevant to the task.
    3) Delegates code generation to an external coding agent (aider) via
       `context.aider()`, running inside a Deeplens playground repo.
    4) Reads the generated/modified Python file and shows it to the user
       (inline if short, as a downloadable file if long).
    5) Executes that script via `context.execute`.
    6) Returns both the code and the execution result.
    """
    logger = context.logger()
    mem = context.memory()
    chan = context.ui_session_channel()
    aider = context.aider()
    kb = context.kb()

    # ----------------------------------------------------------
    # Phase 1: record user task + planning phase
    # ----------------------------------------------------------
    try:
        await mem.record_chat_user(
            message,
            data={
                "session_id": session_id,
                "user_meta": user_meta,
                "files": files,
                "context_refs": context_refs,
            },
            tags=["deeplens.task"],
        )
    except Exception:
        logger.warning("deeplens_code_agent: failed to record user task", exc_info=True)

    try:
        await chan.send_phase(
            phase="planning",
            status="running",
            label="Understanding task",
            detail="Analyzing your Deeplens task and retrieving documentation…",
        )
    except Exception:
        logger.debug("deeplens_code_agent: failed to send planning phase", exc_info=True)

    # ----------------------------------------------------------
    # Phase 1.5: KB search for Deeplens docs (simple, direct RAG)
    # ----------------------------------------------------------
    doc_snippet_block = ""
    try:
        hits = await kb.search(
            corpus_id=DEEPLENS_KB_CORPUS_ID,
            query=message,
            top_k=3,
            kb_namespace=DEEPLENS_KB_NAMESPACE,
            mode="hybrid",  # hybrid works well for doc style text
        )
        if hits:
            snippets: list[str] = []
            for i, h in enumerate(hits, start=1):
                # `h.text` is the chunk text from KBSearchHit
                txt = (getattr(h, "text", "") or "").strip()
                if not txt:
                    continue
                # Keep it short-ish so we don't drown aider
                if len(txt) > 500:
                    txt = txt[:500] + " …"
                title = getattr(h, "meta", {}).get("title") if hasattr(h, "meta") else None
                header = f"[Snippet {i}]"
                if title:
                    header += f" (from: {title})"
                snippets.append(f"{header}\n{txt}")
            doc_snippet_block = "\n\n".join(snippets)
            logger.info(
                "deeplens_code_agent: KB search returned %d hits for query=%r",
                len(hits),
                message,
            )
        else:
            logger.info("deeplens_code_agent: KB search returned no hits for query=%r", message)
    except Exception:
        logger.warning("deeplens_code_agent: KB search error", exc_info=True)
        doc_snippet_block = ""

    await chan.send_text(doc_snippet_block)

    # ----------------------------------------------------------
    # Build task text for aider (user message + doc snippets)
    # ----------------------------------------------------------
    task_text_parts: list[str] = []

    task_text_parts.append(
        "You are editing a Deeplens playground repository. "
        "Implement the following Deeplens-related task as a complete, "
        "runnable Python script in this repo.\n"
    )

    if doc_snippet_block:
        task_text_parts.append(
            "Here are relevant excerpts from the Deeplens documentation. "
            "Treat these APIs and patterns as ground truth when possible:\n\n"
            f"{doc_snippet_block}\n"
        )

    task_text_parts.append(
        "User task (what the script should accomplish):\n"
        f"{message}"
    )

    task_text = "\n\n".join(task_text_parts)

    try:
        await chan.send_phase(
            phase="planning",
            status="done",
            label="Understanding task",
            detail="Task understood and related documentation retrieved. Delegating to aider…",
        )
    except Exception:
        logger.debug("deeplens_code_agent: failed to finish planning phase", exc_info=True)

    # ----------------------------------------------------------
    # Phase 2: delegate to aider to modify the repo
    # ----------------------------------------------------------
    try:
        await chan.send_phase(
            phase="delegating",
            status="running",
            label="Delegating to aider",
            detail="Calling aider to write or update a Deeplens script in the playground repo…",
        )
    except Exception:
        logger.debug("deeplens_code_agent: failed to send delegating phase", exc_info=True)

    extra_instructions = (
        "Requirements:\n"
        f"- You MUST create or modify exactly one script at `{DEEPLENS_TARGET_SCRIPT}`.\n"
        "- Do not edit or create any other files unless absolutely necessary.\n"
        "- Use the installed `deeplens` library correctly according to its APIs.\n"
        "- The script must be self-contained and runnable (include imports, main section, etc.).\n"
        "- Print or log key results (metrics, summary info, filenames of any plots).\n"
        "- Do NOT call `plt.show()` or open any GUI windows.\n"
        "- Always save figures to an `out/` directory using `plt.savefig(...)`, e.g. "
        "  `os.makedirs('out', exist_ok=True); plt.savefig('out/spot_diagram.png'); plt.close()`.\n"
        "- If you generate tabular data (e.g. rays, PSF samples, metrics over wavelength), "
        "  save them as CSV files under `out/`, e.g. `out/metrics.csv`.\n"
        "- Make minimal changes outside the new/updated script."
    )

    result = await aider.generate_blocking(
        task=task_text,
        repo_root=DEEPLENS_REPO_ROOT,
        files=DEEPLENS_FOCUS_FILES,  # ["examples/deeplens_task.py"]
        extra_instructions=extra_instructions,
        timeout_s=600.0,
    )

    try:
        await chan.send_phase(
            phase="delegating",
            status="done",
            label="Delegating to aider",
            detail="aider finished editing the Deeplens playground repo. Inspecting changes…",
        )
    except Exception:
        logger.debug("deeplens_code_agent: failed to finish delegating phase", exc_info=True)

    # --- keep aider logs backend-only (no UI spam) ---
    if getattr(result, "stdout", None):
        logger.info("deeplens_code_agent: aider stdout tail:\n%s", result.stdout[-2000:])
    if getattr(result, "stderr", None):
        logger.info("deeplens_code_agent: aider stderr:\n%s", result.stderr)

    # ----------------------------------------------------------
    # Phase 3: read the generated code from the target script
    # ----------------------------------------------------------
    target_rel = DEEPLENS_TARGET_SCRIPT
    file_path = Path(DEEPLENS_REPO_ROOT).resolve() / target_rel

    code = ""
    if file_path.exists():
        code = file_path.read_text(encoding="utf-8", errors="ignore")

        lines = code.splitlines()
        n_lines = len(lines)

        if n_lines <= SHORT_INLINE_LINES:
            # Short script: show full code inline
            await chan.send_text(
                f"Generated/updated Deeplens script `{target_rel}`:\n\n"
                "```python\n"
                f"{code}\n"
                "```"
            )
        else:
            # Long script: show preview + attach full file
            preview = "\n".join(lines[:PREVIEW_LINES])
            await chan.send_text(
                f"Generated/updated Deeplens script `{target_rel}` (preview):\n\n"
                "```python\n"
                f"{preview}\n"
                "# ... (truncated)\n"
                "```"
            )

            try:
                await chan.send_file(
                    file_bytes=code.encode("utf-8"),
                    filename=os.path.basename(target_rel),
                    title=f"Deeplens script: {target_rel}",
                    channel=None,
                )
            except Exception:
                logger.warning(
                    "deeplens_code_agent: failed to send script file %s to UI",
                    target_rel,
                    exc_info=True,
                )
    else:
        await chan.send_text(
            f"aider was instructed to write `{target_rel}`, but the file "
            "does not exist after the run. Please inspect the playground repo or aider logs."
        )

    # ----------------------------------------------------------
    # Phase 4: execute code via context.execute
    # ----------------------------------------------------------
    exec_result: Any = None
    if code:
        try:
            await chan.send_phase(
                phase="executing",
                status="running",
                label="Running script",
                detail="Executing the generated Deeplens script in the sandbox…",
            )
        except Exception:
            logger.debug("deeplens_code_agent: failed to send executing phase", exc_info=True)

        try:
            exec_result = await context.execute(
                code=code,
                language="python",
                timeout_s=180.0,
            )
        except Exception:
            logger.error("deeplens_code_agent: execution error", exc_info=True)
            await chan.send_text(
                "An error occurred while executing the generated script. "
                "Please check the execution logs for details."
            )

        try:
            await chan.send_phase(
                phase="executing",
                status="done",
                label="Running script",
                detail="Execution finished.",
            )
        except Exception:
            logger.debug("deeplens_code_agent: failed to finish executing phase", exc_info=True)

    # ----------------------------------------------------------
    # Phase 5: log assistant/code into memory
    # ----------------------------------------------------------
    try:
        await mem.record_chat_assistant(
            f"[Deeplens code]\n{code[:2000]}",
            data={"session_id": session_id},
            tags=["deeplens.code"],
        )
    except Exception:
        logger.warning("deeplens_code_agent: failed to record assistant code", exc_info=True)

    return {
        "code": code,
        "execution_result": exec_result,
    }

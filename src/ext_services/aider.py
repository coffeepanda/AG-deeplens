from __future__ import annotations

import asyncio
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

from aethergraph import Service 

class Materials(Service):
    def __init__(self, table: Dict[str, Dict[float, float]]):
        super().__init__()
        self._table = table                 # shared mutable

    # FAST sync read (eventual consistency; no lock)
    def get_n(self, name: str, wl: float) -> float:
        d = self._table.get(name, {})
        if not d:
            raise KeyError(name)
        wl0 = min(d.keys(), key=lambda x: abs(x - wl))
        return float(d[wl0])

    # Write path: async + guarded with a mutex; no need to use _lock if you run graphs sequentially
    async def add_sample(self, name: str, wl: float, n: float) -> None:
        async with self._lock:
            self._table.setdefault(name, {})[float(wl)] = float(n)
            
@dataclass
class AiderRunResult:
    returncode: int
    stdout: str
    stderr: str
    changed_files: list[str]
    last_generated_file: str | None
    meta: dict[str, Any]


class AiderService(Service):
    """
    Thin wrapper around the `aider` CLI.

    Assumptions:
    - `aider` is installed and available on PATH (or a configured executable).
    - `repo_root` points to an existing git repo.
    """

    def __init__(
        self,
        aider_executable: str = "aider",
        default_model: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__()
        self._aider_executable = aider_executable
        self._default_model = default_model
        self._base_env = dict(env or os.environ)

    async def generate(
        self,
        task: str,
        *,
        repo_root: str,
        files: list[str] | None = None,
        extra_instructions: str | None = None,
        timeout_s: float = 600.0,
    ) -> AiderRunResult:
        """
        Run aider on the given repo with a one-shot task.

        Strategy:
        - cd into repo_root
        - run: aider [opts] <files...> --message "<task + extra_instructions>"
        - after it exits, use `git status --porcelain` to detect changed files.
        """
        repo_path = Path(repo_root).resolve()
        if not repo_path.exists():
            raise FileNotFoundError(f"Repo root does not exist: {repo_root}")

        # Build aider command
        cmd: list[str] = [self._aider_executable]

        # Non-interactive, single message mode (aider has flags like --message; adjust as needed)
        # Most recent aider supports `--message` to send a single instruction and exit.
        cmd.extend(["--yes"])  # auto-confirm suggestions, no interactive prompts

        if self._default_model:
            cmd.extend(["--model", self._default_model])

        # Add files to focus on, if provided
        if files:
            # relative paths from repo root
            rel_files = [str(Path(f)) for f in files]
            cmd.extend(rel_files)

        # Build the message
        full_msg = task.strip()
        if extra_instructions:
            full_msg += "\n\nAdditional instructions:\n" + extra_instructions.strip()

        cmd.extend(["--message", full_msg])

        # Run aider
        proc_env = dict(self._base_env)
        # You can inject AIDER_ env vars here if needed

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(repo_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=proc_env,
        )

        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(),
                timeout=timeout_s,
            )
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise TimeoutError(f"aider run timed out after {timeout_s} seconds")

        stdout = stdout_bytes.decode("utf-8", errors="ignore")
        stderr = stderr_bytes.decode("utf-8", errors="ignore")

        # Git status to find changed files
        changed_files: list[str] = []
        try:
            status_proc = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=str(repo_path),
                capture_output=True,
                text=True,
                check=False,
            )
            for line in status_proc.stdout.splitlines():
                # format: "XY path"
                parts = line.strip().split(maxsplit=1)
                if len(parts) == 2:
                    _, path = parts
                    changed_files.append(path)
        except Exception:
            pass

        # Heuristic: guess the "main" file as the latest added/modified python file
        last_generated_file: str | None = None
        py_files = [f for f in changed_files if f.endswith(".py")]
        if py_files:
            # You could sort by mtime; for now just pick the last one
            last_generated_file = py_files[-1]

        meta: dict[str, Any] = {
            "returncode": proc.returncode,
            "stdout": stdout,
            "stderr": stderr,
        }

        return AiderRunResult(
            returncode=proc.returncode,
            stdout=stdout,
            stderr=stderr,
            changed_files=changed_files,
            last_generated_file=last_generated_file,
            meta=meta,
        )


    async def generate_blocking(
        self,
        task: str,
        *,
        repo_root: str,
        files: list[str] | None = None,
        extra_instructions: str | None = None,
        timeout_s: float = 600.0,
    ) -> AiderRunResult:
        """
        Run aider on the given repo with a one-shot task.

        Strategy:
        - cd into repo_root
        - run: aider [opts] <files...> --message "<task + extra_instructions>"
        - after it exits, use `git status --porcelain` to detect changed files.
        """
        repo_path = Path(repo_root).resolve()
        if not repo_path.exists():
            raise FileNotFoundError(f"Repo root does not exist: {repo_root}")

        # Build aider command
        cmd: list[str] = [self._aider_executable]

        cmd.extend(["--yes"])  # auto-confirm suggestions, no interactive prompts

        if self._default_model:
            cmd.extend(["--model", self._default_model])

        if files:
            rel_files = [str(Path(f)) for f in files]
            cmd.extend(rel_files)

        full_msg = task.strip()
        if extra_instructions:
            full_msg += "\n\nAdditional instructions:\n" + extra_instructions.strip()

        cmd.extend(["--message", full_msg])

        proc_env = dict(self._base_env)

        # --- sync helper to run in a thread ---
        def _run_aider_sync() -> tuple[int, str, str]:
            try:
                completed = subprocess.run(
                    cmd,
                    cwd=str(repo_path),
                    env=proc_env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout_s,
                )
                return completed.returncode, completed.stdout, completed.stderr
            except subprocess.TimeoutExpired as e:
                # If you want, you can surface this more nicely to the caller
                return (
                    -1,
                    e.stdout or "",
                    (e.stderr or "") + f"\n[timeout after {timeout_s} seconds]",
                )

        # Run in a background thread instead of asyncio.create_subprocess_exec
        returncode, stdout, stderr = await self.run_blocking(_run_aider_sync)

        # --- now do your git-status / changed-files logic here as before ---
        changed_files: list[str] = []
        last_generated: str | None = None

        # Example: run git status the same way (also via run_blocking)
        def _git_status_sync() -> list[str]:
            try:
                r = subprocess.run(
                    ["git", "status", "--porcelain"],
                    cwd=str(repo_path),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                if r.returncode != 0:
                    return []
                files: list[str] = []
                for line in r.stdout.splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    # format: "XY path"
                    parts = line.split(maxsplit=1)
                    if len(parts) == 2:
                        files.append(parts[1])
                return files
            except Exception:
                return []

        changed_files = await self.run_blocking(_git_status_sync)

        # You may have your own heuristic for "last_generated_file"
        if changed_files:
            last_generated = changed_files[-1]

        meta: dict[str, Any] = {
            "cmd": cmd,
            "repo_root": str(repo_path),
        }

        return AiderRunResult(
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
            changed_files=changed_files,
            last_generated_file=last_generated,
            meta=meta,
        )
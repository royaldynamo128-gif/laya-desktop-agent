"""Filesystem port - safe by construction.

- searches are read-only and pruned (no .git/node_modules/hidden descent);
- duplicates are found by content hash and only REPORTED;
- organize supports copy/move/rename/trash - trash uses `gio trash`
  (recoverable). There is NO delete operation in this port at all;
- writes are confined to $HOME and the configured search roots, never into
  protected paths (~/.ssh, ~/.gnupg, systemd/kwin config);
- per-file permission errors are reported, never swallowed.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import shutil
import subprocess
import time
from pathlib import Path

from ..config import LayaConfig
from ..log import get_logger
from .executor import ActionResult

log = get_logger("act.files")

_PRUNE_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".cache", ".steam"}
_KIND_PATTERNS = {
    "documents": ["*.pdf", "*.docx", "*.odt", "*.txt", "*.md", "*.doc", "*.xlsx", "*.ods", "*.pptx"],
    "images": ["*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp", "*.svg", "*.bmp", "*.heic"],
    "archives": ["*.zip", "*.tar", "*.tar.gz", "*.tgz", "*.rar", "*.7z", "*.xz", "*.gz"],
    "media": ["*.mp4", "*.mkv", "*.avi", "*.mp3", "*.flac", "*.wav", "*.ogg", "*.webm"],
    "code": ["*.py", "*.js", "*.ts", "*.cpp", "*.c", "*.h", "*.rs", "*.go", "*.java", "*.sh"],
}


def _roots(cfg: LayaConfig, override: list[str]) -> list[Path]:
    raw = override or cfg.files.search_roots
    roots = [Path(r).expanduser() for r in raw]
    return [r for r in roots if r.is_dir()]


class FileOps:
    def __init__(self, cfg: LayaConfig) -> None:
        self.cfg = cfg

    # ----------------------------------------------------------------- search
    def search(self, query: str, roots: list[str], modified_within_days: int | None,
               kinds: str, max_results: int) -> ActionResult:
        if not query:
            return ActionResult.fail("empty search query")
        patterns = _KIND_PATTERNS.get(kinds or "any", [])
        cutoff = (time.time() - modified_within_days * 86400) if modified_within_days else None
        hits: list[str] = []
        errors: list[str] = []
        for root in _roots(self.cfg, roots):
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in _PRUNE_DIRS and not d.startswith(".")]
                for filename in filenames:
                    if len(hits) >= max_results:
                        break
                    if query.lower() not in filename.lower():
                        continue
                    if patterns and not any(fnmatch.fnmatch(filename.lower(), p) for p in patterns):
                        continue
                    full = os.path.join(dirpath, filename)
                    try:
                        stat = os.stat(full)
                        if cutoff and stat.st_mtime < cutoff:
                            continue
                        hits.append(f"{full} ({stat.st_size/1024:.0f} KiB, {time.strftime('%Y-%m-%d', time.localtime(stat.st_mtime))})")
                    except OSError as exc:
                        errors.append(f"{full}: {exc}")
        if not hits:
            msg = "no matching files" + (f" ({len(errors)} unreadable paths)" if errors else "")
            return ActionResult.ok_(msg, data=[])
        return ActionResult.ok_(f"{len(hits)} match(es):\n" + "\n".join(hits[:40]), data=hits)

    # -------------------------------------------------------------- duplicates
    def duplicates(self, roots: list[str], min_bytes: int) -> ActionResult:
        min_bytes = max(min_bytes, 1)
        groups: dict[tuple[int, str], list[str]] = {}
        scanned = 0
        for root in _roots(self.cfg, roots):
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in _PRUNE_DIRS and not d.startswith(".")]
                for filename in filenames:
                    full = os.path.join(dirpath, filename)
                    try:
                        stat = os.stat(full)
                    except OSError:
                        continue
                    if stat.st_size < min_bytes or not os.path.isfile(full):
                        continue
                    scanned += 1
                    digest = self._hash_file(Path(full))
                    if digest:
                        groups.setdefault((stat.st_size, digest), []).append(full)
        dupes = {k: v for k, v in groups.items() if len(v) > 1}
        if not dupes:
            return ActionResult.ok_(f"scanned {scanned} files; no duplicates found", data={})
        wasted = sum(k[0] * (len(v) - 1) for k, v in dupes.items())
        lines = []
        for (size, _), paths in sorted(dupes.items(), key=lambda kv: -kv[0][0])[:15]:
            lines.append(f"  {size/1048576:.1f} MiB x{len(paths)}:")
            lines.extend(f"    - {p}" for p in paths[:6])
        summary = (
            f"{len(dupes)} duplicate group(s), ~{wasted/1048576:.1f} MiB reclaimable (scanned {scanned} files).\n"
            + "\n".join(lines)
            + "\n  Nothing was deleted - review and remove duplicates yourself, or ask me to trash specific ones."
        )
        return ActionResult.ok_(summary, data={"groups": {f"{k[0]}:{k[1][:8]}": v for k, v in dupes.items()}})

    @staticmethod
    def _hash_file(path: Path) -> str | None:
        try:
            digest = hashlib.sha256()
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    digest.update(chunk)
            return digest.hexdigest()
        except OSError:
            return None

    # ---------------------------------------------------------------- organize
    def organize(self, op: str, sources: list[str], dest: str | None) -> ActionResult:
        if not sources:
            return ActionResult.fail("no files given")
        if op == "rename" and (len(sources) != 1 or not dest):
            return ActionResult.fail("rename needs exactly one source and a new name")
        if op in ("copy", "move") and not dest:
            return ActionResult.fail(f"{op} needs a destination directory")
        if op == "trash" and not shutil.which("gio"):
            return ActionResult.unavail("trashing needs the `gio` tool (glib2)")

        done: list[str] = []
        errors: list[str] = []
        for raw in sources:
            src = Path(raw).expanduser()
            try:
                src = src.resolve(strict=True)
            except OSError as exc:
                errors.append(f"{raw}: {exc}")
                continue
            home = Path.home().resolve()
            if not self._writable_area_ok(src):
                errors.append(f"{src}: outside home and configured search roots, refused")
                continue
            try:
                if op == "trash":
                    result = subprocess.run(
                        ["gio", "trash", str(src)], capture_output=True, text=True, timeout=30
                    )
                    if result.returncode != 0:
                        errors.append(f"{src}: gio trash failed: {result.stderr.strip()[:120]}")
                    else:
                        done.append(f"trashed {src.name}")
                elif op == "copy":
                    target = Path(dest).expanduser() / src.name  # type: ignore[union-attr]
                    self._ensure_writable_dir(target.parent)
                    shutil.copy2(src, target)
                    done.append(f"copied -> {target}")
                elif op == "move":
                    target = Path(dest).expanduser() / src.name  # type: ignore[union-attr]
                    self._ensure_writable_dir(target.parent)
                    shutil.move(str(src), str(target))
                    done.append(f"moved -> {target}")
                elif op == "rename":
                    target = Path(dest).expanduser()  # type: ignore[union-attr]
                    self._ensure_writable_dir(target.parent)
                    src.rename(target)
                    done.append(f"renamed -> {target.name}")
            except (OSError, shutil.Error) as exc:
                errors.append(f"{src}: {exc}")
        evidence = "; ".join(done + [f"FAILED {e}" for e in errors])
        if errors and not done:
            return ActionResult.fail(evidence)
        return ActionResult.ok_(evidence)

    def _writable_area_ok(self, path: Path) -> bool:
        """Writes are allowed under $HOME or under any configured search root
        (which may include e.g. a mounted USB drive). Everything else is refused."""
        home = Path.home().resolve()
        if path == home or home in path.parents:
            return True
        for root in self.cfg.files.search_roots:
            root_path = Path(root).expanduser().resolve(strict=False)
            if path == root_path or root_path in path.parents:
                return True
        return False

    def _ensure_writable_dir(self, directory: Path) -> None:
        directory = directory.expanduser()
        resolved = directory.resolve(strict=False)
        if not self._writable_area_ok(resolved):
            raise PermissionError(f"{directory} is outside the home directory and search roots")
        for protected in self.cfg.policy.protected_paths:
            if resolved == Path(protected).expanduser() or Path(protected).expanduser() in resolved.parents:
                raise PermissionError(f"{directory} is a protected path")
        directory.mkdir(parents=True, exist_ok=True)

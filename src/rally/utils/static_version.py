"""Static asset versioning for cache busting.

Browsers (Safari in particular) heuristically cache files under /static and
keep serving stale copies after a deploy, and a tab restored from the
back/forward cache never asks the server at all. Every page therefore asks for
each file by a URL that carries a hash of that file's own content
(``static_url('dialogs.js')`` → ``/static/dialogs.js?v=<hash>``), so a URL
changes exactly when its file does (#366).

Hashes are cached in memory keyed on each file's modification time and size:
a page load does not reread every file, and a dev server picks up an edit
without a restart.
"""

import hashlib
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent.parent
STATIC_DIR = BASE_DIR / "static"

# Resolved file path -> (mtime_ns, size, hash).
_hash_cache: dict[Path, tuple[int, int, str]] = {}


def _file_hash(file_path: Path) -> str:
    """Return a short content hash of ``file_path``, recomputed only when it changes."""
    stat = file_path.stat()
    cached = _hash_cache.get(file_path)
    if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2]
    digest = hashlib.md5(file_path.read_bytes()).hexdigest()[:12]
    _hash_cache[file_path] = (stat.st_mtime_ns, stat.st_size, digest)
    return digest


def static_url(path: str) -> str:
    """Return ``/static/<path>?v=<hash of that file>``.

    Raises ``FileNotFoundError`` for a path that is not a file under
    ``static/`` (a typo, a directory, or one that leads outside it), so a bad
    reference in a template fails loudly instead of serving a URL that 404s.
    """
    static_root = STATIC_DIR.resolve()
    file_path = (static_root / path).resolve()
    if not file_path.is_relative_to(static_root) or not file_path.is_file():
        raise FileNotFoundError(f"no static file {path!r} under {STATIC_DIR}")
    relative = file_path.relative_to(static_root).as_posix()
    return f"/static/{relative}?v={_file_hash(file_path)}"

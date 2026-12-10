"""Local staging operations. Not a network service or production publisher."""
import hashlib
import os
import secrets
import stat
from contextlib import contextmanager
from pathlib import Path
import fcntl

ALLOWED = frozenset({"index.html", "premium-header.css", "premium-header.js", "premium-theme.css"})
MAX_BYTES = 2 * 1024 * 1024

class Stage:
    def __init__(self, root: Path):
        self.root = Path(root)
        if not self.root.is_absolute() or self.root.resolve() != self.root:
            raise ValueError("absolute non-symlink staging path required")
        if self.root == Path("/") or self.root.is_relative_to("/var/www") or self.root.is_relative_to("/root"):
            raise ValueError("production or privileged path forbidden")

    @contextmanager
    def _directory(self):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            st = os.fstat(fd)
            if st.st_uid != os.geteuid() or st.st_mode & 0o022:
                raise PermissionError("staging directory must be privately writable")
            yield fd
        finally:
            os.close(fd)

    @staticmethod
    def _name(name):
        if name not in ALLOWED:
            raise ValueError("file not allowed")

    @staticmethod
    def _read(fd, name):
        f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(f, "rb") as stream:
            st = os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise ValueError("regular unlinked-to-other-files file required")
            data = stream.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("file too large")
            return data

    def read(self, name):
        self._name(name)
        with self._directory() as fd:
            data = self._read(fd, name)
        return {"content": data.decode("utf-8"), "sha256": hashlib.sha256(data).hexdigest()}

    def replace(self, name, content, expected_sha256):
        self._name(name)
        data = content.encode("utf-8")
        if len(data) > MAX_BYTES:
            raise ValueError("file too large")
        with self._directory() as fd:
            fcntl.flock(fd, fcntl.LOCK_EX)
            old = self._read(fd, name)
            if hashlib.sha256(old).hexdigest() != expected_sha256:
                raise ValueError("stale hash")
            tmp = ".stage-" + secrets.token_hex(16)
            f = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            try:
                with os.fdopen(f, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
                os.fsync(fd)
            finally:
                try:
                    os.unlink(tmp, dir_fd=fd)
                except FileNotFoundError:
                    pass
        return {"sha256": hashlib.sha256(data).hexdigest()}

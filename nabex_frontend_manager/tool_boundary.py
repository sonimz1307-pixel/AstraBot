"""Transport-independent tool boundary. No network listener or production writes."""
from dataclasses import dataclass
import hashlib
import difflib
import json
import logging
from .stage import Stage, ALLOWED, MAX_BYTES

audit = logging.getLogger("nabex.frontend.audit")

@dataclass(frozen=True)
class Principal:
    subject: str
    scopes: frozenset[str]

class FrontendTools:
    def __init__(self, stage: Stage):
        self.stage = stage

    @staticmethod
    def _require(principal, scope):
        if not isinstance(principal, Principal) or not principal.subject or scope not in principal.scopes:
            raise PermissionError("insufficient permissions")

    def _execute(self, principal, scope, operation, name, action):
        actor = "unauthenticated"
        if isinstance(principal, Principal) and isinstance(principal.subject, str):
            actor = hashlib.sha256(principal.subject.encode()).hexdigest()
        event = {"operation": operation, "actor": actor,
                 "file": name if isinstance(name, str) and name in ALLOWED else None}
        try:
            self._require(principal, scope)
            result = action()
        except Exception as exc:
            event["outcome"] = "denied" if isinstance(exc, (PermissionError, ValueError)) else "error"
            audit.warning("%s", json.dumps(event))
            raise
        event["outcome"] = "success"
        audit.warning("%s", json.dumps(event))
        return result

    def list_files(self, principal):
        return self._execute(principal, "frontend:read", "list", None, lambda: sorted(ALLOWED))

    def read_file(self, principal, name):
        return self._execute(principal, "frontend:read", "read", name, lambda: self.stage.read(name))

    def preview_file(self, principal, name, content, expected_sha256):
        def preview():
            data = content.encode("utf-8")
            if len(data) > MAX_BYTES:
                raise ValueError("replacement too large")
            old = self.stage.read(name)
            if old["sha256"] != expected_sha256:
                raise ValueError("stale hash")
            # Bound comparison work and response size for untrusted input.
            before = old["content"].splitlines(keepends=True)
            after = content.splitlines(keepends=True)
            if len(before) + len(after) > 4000:
                raise ValueError("too many lines for diff")
            diff = "".join(difflib.unified_diff(before, after,
                           fromfile=name + ":current", tofile=name + ":proposed"))
            if len(diff.encode("utf-8")) > 256 * 1024:
                raise ValueError("diff too large")
            return {"diff": diff, "current_sha256": old["sha256"],
                    "proposed_sha256": hashlib.sha256(data).hexdigest()}
        return self._execute(principal, "frontend:read", "preview", name, preview)

    def stage_file(self, principal, name, content, expected_sha256):
        return self._execute(principal, "frontend:write", "stage", name,
                             lambda: self.stage.replace(name, content, expected_sha256))

# Principal must only be constructed by a trusted, verified authentication adapter.
# No client-provided subject/scopes may be passed through directly.

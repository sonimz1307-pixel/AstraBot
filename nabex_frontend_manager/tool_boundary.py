"""Transport-independent tool boundary. No network listener or production writes."""
from dataclasses import dataclass
import hashlib
import json
import logging
from .stage import Stage, ALLOWED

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

    def stage_file(self, principal, name, content, expected_sha256):
        return self._execute(principal, "frontend:write", "stage", name,
                             lambda: self.stage.replace(name, content, expected_sha256))

# Principal must only be constructed by a trusted, verified authentication adapter.
# No client-provided subject/scopes may be passed through directly.

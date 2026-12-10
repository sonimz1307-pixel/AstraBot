"""Transport-independent tool boundary. No network listener or production writes."""
from dataclasses import dataclass
from .stage import Stage, ALLOWED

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

    def list_files(self, principal):
        self._require(principal, "frontend:read")
        return sorted(ALLOWED)

    def read_file(self, principal, name):
        self._require(principal, "frontend:read")
        return self.stage.read(name)

    def stage_file(self, principal, name, content, expected_sha256):
        self._require(principal, "frontend:write")
        return self.stage.replace(name, content, expected_sha256)

# Principal must only be constructed by a trusted, verified authentication adapter.
# No client-provided subject/scopes may be passed through directly.

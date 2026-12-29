"""Read-only preflight for the registered WorkOS OAuth staging client."""
import json
import os
import sys
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import jwt

from analytics.remote_mcp import MCP_RESOURCE_PATH, SCOPE, https_url

MAX_DOCUMENT_BYTES = 64 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _fetch_json(url):
    request = Request(url, headers={"Accept": "application/json"})
    with build_opener(_NoRedirect()).open(request, timeout=5) as response:
        payload = response.read(MAX_DOCUMENT_BYTES + 1)
    if len(payload) > MAX_DOCUMENT_BYTES:
        raise ValueError("Metadata response is too large")
    return json.loads(payload)


def _document(fetch, url, label):
    try:
        document = fetch(url)
    except (OSError, ValueError):
        raise ValueError(f"{label} did not return valid JSON over HTTPS") from None
    if not isinstance(document, dict):
        raise ValueError(f"{label} must be a JSON object")
    return document


def _url(label, value):
    try:
        if not isinstance(value, str):
            raise ValueError
        return urlsplit(https_url(value))
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a valid HTTPS URL") from None


def _contains(document, field, value):
    values = document.get(field)
    return isinstance(values, list) and value in values


def check_metadata(issuer, resource, jwks_url, *, fetch=_fetch_json):
    """Check public discovery and JWKS without starting an OAuth exchange."""
    issuer_url = _url("NABEX_OAUTH_ISSUER", issuer)
    resource_url = _url("NABEX_OAUTH_RESOURCE", resource)
    _url("NABEX_OAUTH_JWKS", jwks_url)
    if issuer_url.query:
        raise ValueError("NABEX_OAUTH_ISSUER must omit the query string")
    if resource_url.path != MCP_RESOURCE_PATH or resource_url.query:
        raise ValueError("NABEX_OAUTH_RESOURCE must use the exact /mcp path with no query")

    resource_metadata_url = urlunsplit(resource_url._replace(
        path="/.well-known/oauth-protected-resource" + resource_url.path
    ))
    metadata = _document(fetch, resource_metadata_url, "Protected resource metadata")
    if metadata.get("resource") != resource:
        raise ValueError("Protected resource metadata does not match NABEX_OAUTH_RESOURCE")
    if metadata.get("authorization_servers") != [issuer]:
        raise ValueError("Protected resource metadata does not advertise the exact configured issuer")
    if not _contains(metadata, "scopes_supported", SCOPE):
        raise ValueError("Protected resource metadata does not advertise analytics:read")
    if not _contains(metadata, "bearer_methods_supported", "header"):
        raise ValueError("Protected resource metadata does not advertise bearer header support")

    issuer_metadata_url = urlunsplit(issuer_url._replace(
        path="/.well-known/oauth-authorization-server" + issuer_url.path.rstrip("/")
    ))
    metadata = _document(fetch, issuer_metadata_url, "OAuth authorization server metadata")
    if metadata.get("issuer") != issuer:
        raise ValueError("OAuth authorization server metadata does not match NABEX_OAUTH_ISSUER")
    _url("authorization_endpoint", metadata.get("authorization_endpoint", ""))
    _url("token_endpoint", metadata.get("token_endpoint", ""))
    if not _contains(metadata, "code_challenge_methods_supported", "S256"):
        raise ValueError("OAuth provider does not advertise PKCE S256")
    if not _contains(metadata, "token_endpoint_auth_methods_supported", "client_secret_post"):
        raise ValueError("OAuth provider does not advertise client_secret_post for the registered client")
    if "jwks_uri" in metadata and metadata["jwks_uri"] != jwks_url:
        raise ValueError("OAuth authorization server metadata does not match NABEX_OAUTH_JWKS")

    jwks = _document(fetch, jwks_url, "JWKS")
    try:
        keys = jwt.PyJWKSet.from_dict(jwks).keys
    except (jwt.PyJWTError, TypeError, ValueError):
        raise ValueError("JWKS does not contain a usable signing key") from None
    if not any(key.key_type == "RSA" and key.algorithm_name == "RS256"
               and key.public_key_use in (None, "sig") for key in keys):
        raise ValueError("JWKS does not contain a usable RS256 signing key")


def main():
    try:
        check_metadata(os.environ["NABEX_OAUTH_ISSUER"], os.environ["NABEX_OAUTH_RESOURCE"],
                       os.environ["NABEX_OAUTH_JWKS"])
    except KeyError as error:
        print(f"Missing environment variable {error.args[0]}", file=sys.stderr)
        return 1
    except ValueError as error:
        print(f"OAuth metadata check failed: {error}", file=sys.stderr)
        return 1
    print("OAuth metadata and signing key check passed. A staging token exchange is still required.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

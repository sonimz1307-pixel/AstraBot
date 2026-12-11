"""WorkOS Connect access-token validation; never accepts ordinary session tokens."""
import asyncio
import logging
from urllib.parse import urlsplit

import jwt
from mcp.server.auth.provider import AccessToken

logger = logging.getLogger("uvicorn.error")


def _reject(reason):
    logger.info("NABEX frontend OAuth rejected: %s", reason)
    return None


class WorkOSVerifier:
    def __init__(self, issuer, resource, organization, client_id, subjects):
        for value in (issuer, resource):
            u = urlsplit(value)
            if u.scheme != "https" or not u.hostname or u.username or u.password or u.query or u.fragment:
                raise ValueError("fixed HTTPS URLs required")
        if urlsplit(issuer).path not in ("", "/"):
            raise ValueError("issuer must be an origin")
        if not organization or not subjects or any(not isinstance(s, str) or not s for s in subjects):
            raise ValueError("explicit organization and subject allowlist required")
        if not isinstance(client_id, str) or not client_id.startswith("client_") or len(client_id) <= len("client_"):
            raise ValueError("explicit WorkOS OAuth client ID required")

        # Preserve the exact issuer advertised by WorkOS discovery. OIDC/JWT issuer
        # comparison is exact: adding a trailing slash changes the issuer identifier.
        self.issuer = issuer
        self.resource = resource
        self.organization = organization
        self.client_id = client_id
        self.subjects = frozenset(subjects)
        self.keys = jwt.PyJWKClient(self.issuer.rstrip("/") + "/oauth2/jwks", timeout=5)

    async def verify_token(self, token: str):
        if not isinstance(token, str) or len(token) > 16384:
            return _reject("token-format")
        try:
            return await asyncio.to_thread(self._verify, token)
        except jwt.InvalidAudienceError:
            return _reject("audience")
        except jwt.InvalidIssuerError:
            return _reject("issuer")
        except jwt.ExpiredSignatureError:
            return _reject("expired")
        except jwt.MissingRequiredClaimError:
            return _reject("required-claim")
        except jwt.PyJWKClientError:
            return _reject("signing-key")
        except jwt.InvalidTokenError:
            return _reject("invalid-token")
        except Exception:
            # Keep unexpected failures closed, without logging exception details.
            return _reject("verification-error")

    def _verify(self, token):
        header = jwt.get_unverified_header(token)
        # WorkOS Connect tokens from older environments may omit the optional typ header.
        # The exact issuer, audience, RS256 signature, organization, client, subject
        # and scope checks below still distinguish the resource access token.
        if header.get("alg") != "RS256" or header.get("typ") not in (None, "at+jwt"):
            return _reject("token-header")
        key = self.keys.get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            issuer=self.issuer,
            audience=self.resource,
            options={"require": ["iss", "aud", "exp", "sub", "iat", "client_id"]},
        )
        if claims["client_id"] != self.client_id:
            return _reject("oauth-client")
        subject = claims["sub"]
        if subject not in self.subjects:
            return _reject("subject")
        if claims.get("org_id") != self.organization:
            return _reject("organization")
        raw = claims.get("scope")
        if not isinstance(raw, str):
            return _reject("scope-format")
        scopes = sorted(set(raw.split()) & {"frontend:read", "frontend:write"})
        if "frontend:read" not in scopes:
            return _reject("read-scope")
        return AccessToken(
            token=token,
            client_id=subject,
            scopes=scopes,
            expires_at=int(claims["exp"]),
            resource=self.resource,
        )

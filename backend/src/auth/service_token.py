"""A revocable Slack service credential, scoped to the Slack routes only.

The API reads a SHA-256 digest file for every request, so replacing or removing
it revokes the previous credential immediately. No browser user or session is
created, and this credential cannot access conversations or proposal routes.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import logging
import os
from pathlib import Path
import re
import secrets
import tempfile

from fastapi import HTTPException, Request

log = logging.getLogger("vault.auth")


def require_slack_service(request: Request) -> str:
    authorization = request.headers.get("authorization", "")
    scheme, _, token = authorization.partition(" ")
    expected = ""
    name = os.environ.get("VAULT_SLACK_TOKEN_HASH_FILE", "")
    try:
        if name:
            expected = Path(name).read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        pass
    valid = (
        scheme.lower() == "bearer"
        and 32 <= len(token) <= 256
        and re.fullmatch(r"[0-9a-f]{64}", expected) is not None
        and hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), expected)
    )
    if not valid:
        raise HTTPException(401, detail={"code": "invalid_service_token",
                                        "message": "Service authentication required."})
    request.state.service_identity = "slack"
    log.info("Service request identity=slack method=%s", request.method)
    return "slack"


def _write_private(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".token-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as output:
            output.write(content + "\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def issue(token_file: Path, digest_file: Path) -> None:
    if token_file.resolve() == digest_file.resolve():
        raise ValueError("Token and digest files must be different")
    token = secrets.token_urlsafe(32)
    _write_private(token_file, token)
    _write_private(digest_file, hashlib.sha256(token.encode()).hexdigest())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("issue", "revoke"))
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--digest-file", required=True, type=Path)
    args = parser.parse_args()
    if args.action == "issue":
        if args.token_file is None:
            parser.error("issue requires --token-file")
        issue(args.token_file, args.digest_file)
        print("Service credential written. Restart vault-slack to load it.")
    else:
        _write_private(args.digest_file, "")
        print("Slack service credential revoked.")


if __name__ == "__main__":
    main()

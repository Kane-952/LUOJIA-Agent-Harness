"""Generate a local demo token and its server-side identity mapping."""

import hashlib
import json
import secrets

if __name__ == "__main__":
    token = secrets.token_hex(32)
    key = hashlib.sha256(token.encode()).hexdigest()
    print("Bearer token:", token)
    print(
        "PRINCIPALS_JSON="
        + json.dumps({key: {"user": "demo-admin", "departments": ["academic"], "admin": True}})
    )

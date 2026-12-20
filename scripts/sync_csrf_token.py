#!/usr/bin/env python3
"""
Role: Safe CSRF Token Renderer for Nginx & Bootstrap UI (`scripts/sync_csrf_token.py`).
Purpose: Substitutes the checked-in placeholder CSRF token (`antigravity_secret_csrf_token_12345`)
  in `config/nginx.conf` and `src/bootstrap.js` with the active runtime `CSRF_TOKEN` from `.env`
  when installing into `/etc/nginx/conf.d/antigravity-web.conf` and `/var/www/html/bootstrap.js`,
  preventing 401 Unauthorized responses on `:8081` whenever operators use a custom random token.
How It Is Used: Invoked by `scripts/install.sh` during Nginx setup and tested by `tests/test_autonomy_kg_hooks.py`.
"""
import argparse
import os
import pathlib
import re
import sys

sys.dont_write_bytecode = True

DEFAULT_PLACEHOLDER = "antigravity_secret_csrf_token_12345"
# Strict token character set preventing Nginx config or JS string breakout.
SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9._-]{8,256}$")


def validate_csrf_token(token: str) -> str:
    tok = (token or "").strip()
    if not tok:
        return DEFAULT_PLACEHOLDER
    if not SAFE_TOKEN_RE.match(tok):
        raise ValueError(
            "CSRF_TOKEN must be 8-256 characters matching [A-Za-z0-9._-] "
            "(no spaces, quotes, semicolons, or newlines)."
        )
    return tok


def render_with_csrf(template_text: str, token: str) -> str:
    safe_tok = validate_csrf_token(token)
    return template_text.replace(DEFAULT_PLACEHOLDER, safe_tok)


def sync_files(
    *,
    token: str,
    nginx_src: pathlib.Path,
    nginx_dst: pathlib.Path,
    bootstrap_src: pathlib.Path,
    bootstrap_dst: pathlib.Path,
) -> dict:
    safe_tok = validate_csrf_token(token)
    nginx_out = render_with_csrf(nginx_src.read_text(encoding="utf-8"), safe_tok)
    bootstrap_out = render_with_csrf(bootstrap_src.read_text(encoding="utf-8"), safe_tok)

    nginx_dst.parent.mkdir(parents=True, exist_ok=True)
    bootstrap_dst.parent.mkdir(parents=True, exist_ok=True)
    nginx_dst.write_text(nginx_out, encoding="utf-8")
    bootstrap_dst.write_text(bootstrap_out, encoding="utf-8")
    os.chmod(nginx_dst, 0o644)
    os.chmod(bootstrap_dst, 0o644)

    return {
        "nginx_replacements": nginx_out.count(safe_tok),
        "bootstrap_replacements": bootstrap_out.count(safe_tok),
        "uses_default_placeholder": safe_tok == DEFAULT_PLACEHOLDER,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync runtime CSRF_TOKEN into Nginx and bootstrap.js")
    parser.add_argument("--token", default=os.environ.get("CSRF_TOKEN", DEFAULT_PLACEHOLDER))
    parser.add_argument("--nginx-src", required=True)
    parser.add_argument("--nginx-dst", required=True)
    parser.add_argument("--bootstrap-src", required=True)
    parser.add_argument("--bootstrap-dst", required=True)
    args = parser.parse_args()

    sync_files(
        token=args.token,
        nginx_src=pathlib.Path(args.nginx_src),
        nginx_dst=pathlib.Path(args.nginx_dst),
        bootstrap_src=pathlib.Path(args.bootstrap_src),
        bootstrap_dst=pathlib.Path(args.bootstrap_dst),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

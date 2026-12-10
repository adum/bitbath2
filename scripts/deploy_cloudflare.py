"""Deploy the built site and its D1 migrations to the production Worker."""

import json
from pathlib import Path
import secrets
import subprocess


SITE = Path(__file__).resolve().parents[1] / "site"


def wrangler(*args, **kwargs):
    return subprocess.run(
        ["node", "node_modules/wrangler/bin/wrangler.js", *args],
        cwd=SITE, check=True, text=True, **kwargs,
    )


def main():
    wrangler("d1", "migrations", "apply", "DB", "--remote")
    wrangler("deploy")

    # Generate the signing key once. Existing player API keys depend on it.
    bindings = json.loads(wrangler("secret", "list", "--format", "json", stdout=subprocess.PIPE).stdout)
    if not any(binding["name"] == "BITBATH_KEY_SECRET" for binding in bindings):
        wrangler("secret", "put", "BITBATH_KEY_SECRET", input=secrets.token_hex(32))


if __name__ == "__main__":
    main()

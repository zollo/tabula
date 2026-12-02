"""Write the OpenAPI spec to a file.

    python -m app.openapi_export ../docs/openapi.json [--version X.Y.Z]

CI checks that docs/openapi.json is current, and attaches a versioned copy to every
GitHub release.
"""
from __future__ import annotations

from zollo_platform.openapi_export import cli


def main() -> None:
    cli(app_target="app.main:app")


if __name__ == "__main__":
    main()

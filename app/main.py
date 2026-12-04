"""Entry point: python -m app.main"""

import uvicorn

from .config import settings


def main() -> None:
    uvicorn.run("app.web:app", host="0.0.0.0", port=settings.port, log_level="warning", proxy_headers=True)


if __name__ == "__main__":
    main()

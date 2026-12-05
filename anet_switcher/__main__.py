"""python -m anet_switcher"""

import uvicorn

from anet_switcher.config import load_config
from anet_switcher.main import app


def main() -> None:
    cfg = load_config()
    uvicorn.run(app, host=cfg["api_host"], port=int(cfg["api_port"]), log_level="info")


if __name__ == "__main__":
    main()

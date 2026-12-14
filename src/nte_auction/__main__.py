# -*- coding: utf-8 -*-
"""支持 `python -m nte_auction` 启动桌面程序。"""

from .agent.app import main

if __name__ == "__main__":
    raise SystemExit(main())

"""支持 ``python -m nte_auction``：启动 P6 桌面 UI。"""

from __future__ import annotations


def main() -> int:
    from nte_auction.ui.entry import main as desktop_main

    return desktop_main()


if __name__ == "__main__":
    raise SystemExit(main())

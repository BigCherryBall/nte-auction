"""OCR 文本规范化、整页拼接与按区域筛选 token 的小工具。

这些函数只依赖 ``ocr`` 里的轻量类型，不做识别也不读截图。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from nte_auction.perception.ocr import OcrRegion, OcrToken

_WHITESPACE_RE: re.Pattern[str] = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    """NFKC 规范化 + 把连续空白折叠为一个空格 + 去首尾空白。"""
    normalized: str = unicodedata.normalize("NFKC", text)
    return _WHITESPACE_RE.sub(" ", normalized).strip()


def compact_text(text: str) -> str:
    """NFKC 规范化 + 删除全部空白；用于文案/数字的容错匹配。"""
    normalized: str = unicodedata.normalize("NFKC", text)
    return _WHITESPACE_RE.sub("", normalized)


def ordered_tokens(tokens: Sequence[OcrToken]) -> tuple[OcrToken, ...]:
    """按阅读顺序排序 token：先按纵坐标中心分带，再按 x0；不修改入参。

    同排 token 的 y0 可能差几像素（如「218022109070」与后面的「#39」），
    只按 y0 会把同一排的前后 token 颠倒；这里用 16px 的纵带归并同排。
    """
    ordered: list[OcrToken] = sorted(
        tokens,
        key=lambda token: (int(token.center_y // 16.0), token.x0, token.y0),
    )
    return tuple(ordered)


def tokens_compact(tokens: Sequence[OcrToken]) -> str:
    """把页面 token 按阅读顺序拼成一个去空白字符串。"""
    return compact_text("".join(token.text for token in ordered_tokens(tokens)))


def tokens_raw_compact(tokens: Sequence[OcrToken]) -> str:
    """按阅读顺序拼接 token 原文并只删空白（不做 NFKC，保留原标点字形）。

    昵称等展示型字段用它：例如游戏里就是全角「（」时不要被改成半角「(」。
    """
    return _WHITESPACE_RE.sub("", "".join(token.text for token in ordered_tokens(tokens)))


def token_in_region(token: OcrToken, region: OcrRegion) -> bool:
    """token 的中心点是否落在半开矩形 region 内。"""
    center_x: float = (token.x0 + token.x1) / 2.0
    center_y: float = (token.y0 + token.y1) / 2.0
    return region.x0 <= center_x < region.x1 and region.y0 <= center_y < region.y1


def tokens_in_region(tokens: Sequence[OcrToken], region: OcrRegion) -> tuple[OcrToken, ...]:
    """返回中心点落在 region 内的 token（按 y/x 排序）。"""
    selected: list[OcrToken] = [
        token for token in ordered_tokens(tokens) if token_in_region(token, region)
    ]
    return tuple(selected)


def region_text(tokens: Sequence[OcrToken], region: OcrRegion) -> str:
    """把 region 内的 token 文本按阅读顺序拼接（去空白、NFKC）。"""
    return compact_text("".join(token.text for token in tokens_in_region(tokens, region)))

"""静态界面网络的只读观察接口。

阶段 1 只提供只读观察，不驱动任何业务流、不发送输入：

- ``observe_local(frame, ocr)``：只对静态锚点指定的局部区域做 rec-only OCR，
  用于未来过渡等待的快速页面识别；不要求整帧 stable（仍要求窗口正常且前台）。
- ``observe_full(screen)``：使用已有全图 OCR token 拼接文本匹配兜底锚点，供
  超时后的异常识别/诊断使用。

匹配规则：
- 页面按其 ``layer`` 从高到低匹配，弹层/弹窗优先于底层页面；
- 同一页面多个锚点按 ``priority`` 从高到低尝试；
- 最高层同时命中多个不同页面时结果判为冲突，返回 ``None``（fail-closed）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PIL import Image

from nte_auction.perception.frame import Frame
from nte_auction.perception.ocr import OcrReader, OcrRegion
from nte_auction.perception.textutil import compact_text, tokens_compact

from .catalog import PAGE_GRAPH
from .model import (
    ObservationMode,
    PageAnchor,
    PageGraph,
    PageId,
    PageSpec,
    PageVisit,
)

if TYPE_CHECKING:
    from nte_auction.perception.hud import ScreenRead


class PageNetworkObserver:
    """基于不可变 ``PageGraph`` 的只读页面观察器。"""

    _graph: PageGraph

    def __init__(self, graph: PageGraph = PAGE_GRAPH) -> None:
        if not isinstance(graph, PageGraph):
            raise ValueError("graph 必须是 PageGraph")
        self._graph = graph

    @property
    def graph(self) -> PageGraph:
        return self._graph

    def observe_local(self, frame: Frame, ocr: OcrReader) -> PageVisit | None:
        """只匹配局部锚点；适合过渡等待时的快速轮询。"""
        if not isinstance(frame, Frame):
            raise ValueError("frame 必须是 Frame")
        if not isinstance(ocr, OcrReader):
            raise ValueError("ocr 必须是 OcrReader")
        if not frame.quality.window_ok or not frame.quality.foreground:
            return None

        cache: dict[OcrRegion, str] = {}
        best_layer: int = -1
        matches: list[PageVisit] = []
        pages: list[PageSpec] = sorted(
            self._graph.pages.values(),
            key=lambda page: (-page.layer, page.page_id.value),
        )
        for page in pages:
            if best_layer >= 0 and page.layer < best_layer:
                break
            anchors: list[PageAnchor] = sorted(
                page.anchors,
                key=lambda anchor: (-anchor.priority, anchor.anchor_id),
            )
            for anchor in anchors:
                if not anchor.local_conditions:
                    continue
                visit: PageVisit | None = self._match_local(
                    page, anchor, frame.image, ocr, cache
                )
                if visit is None:
                    continue
                if best_layer < 0:
                    best_layer = page.layer
                if page.layer == best_layer:
                    matches.append(visit)
                break
        return self._resolve(matches)

    def observe_full(self, screen: ScreenRead) -> PageVisit | None:
        """使用全图 OCR token 兜底识别；不重新截屏、不触发额外 OCR。"""
        full_text: str = tokens_compact(screen.tokens)
        best_layer: int = -1
        matches: list[PageVisit] = []
        pages: list[PageSpec] = sorted(
            self._graph.pages.values(),
            key=lambda page: (-page.layer, page.page_id.value),
        )
        for page in pages:
            if best_layer >= 0 and page.layer < best_layer:
                break
            anchors: list[PageAnchor] = sorted(
                page.anchors,
                key=lambda anchor: (-anchor.priority, anchor.anchor_id),
            )
            for anchor in anchors:
                if not anchor.full_conditions:
                    continue
                visit: PageVisit | None = self._match_full(page, anchor, full_text)
                if visit is None:
                    continue
                if best_layer < 0:
                    best_layer = page.layer
                if page.layer == best_layer:
                    matches.append(visit)
                break
        return self._resolve(matches)

    @staticmethod
    def _read_region(
        image: Image.Image,
        ocr: OcrReader,
        region: OcrRegion,
        cache: dict[OcrRegion, str],
    ) -> str:
        cached: str | None = cache.get(region)
        if cached is not None:
            return cached
        text: str = compact_text(ocr.read_region(image, region))
        cache[region] = text
        return text

    @classmethod
    def _match_local(
        cls,
        page: PageSpec,
        anchor: PageAnchor,
        image: Image.Image,
        ocr: OcrReader,
        cache: dict[OcrRegion, str],
    ) -> PageVisit | None:
        evidence: list[str] = []
        for condition in anchor.local_conditions:
            text: str = cls._read_region(image, ocr, condition.region, cache)
            if not condition.matcher.matches(text):
                return None
            evidence.append(condition.condition_id)
        for exclusion in anchor.local_exclusions:
            text = cls._read_region(image, ocr, exclusion.region, cache)
            if exclusion.matcher.matches(text):
                return None
        return PageVisit(
            page_id=page.page_id,
            anchor_id=anchor.anchor_id,
            mode=ObservationMode.LOCAL,
            evidence=tuple(evidence),
        )

    @staticmethod
    def _match_full(
        page: PageSpec, anchor: PageAnchor, full_text: str
    ) -> PageVisit | None:
        evidence: list[str] = []
        for condition in anchor.full_conditions:
            if not condition.matcher.matches(full_text):
                return None
            evidence.append(condition.condition_id)
        compact_full: str = compact_text(full_text)
        for excluded in anchor.exclude_texts:
            if compact_text(excluded) in compact_full:
                return None
        return PageVisit(
            page_id=page.page_id,
            anchor_id=anchor.anchor_id,
            mode=ObservationMode.FULL,
            evidence=tuple(evidence),
        )

    @staticmethod
    def _resolve(matches: list[PageVisit]) -> PageVisit | None:
        if not matches:
            return None
        page_ids: set[PageId] = {visit.page_id for visit in matches}
        if len(page_ids) != 1:
            return None
        return matches[0]


__all__: list[str] = ["PageNetworkObserver"]

"""Resolution strategies, and what each one costs in tokens.

Three strategies are compared, as the decision brief requires:

``edge1536``  longest edge capped at 1536 -- the Phase 0 proposal
``edge3072``  longest edge capped at 3072 -- does more detail find small faces?
``tiles4``    four overlapping quadrants, each analysed separately and merged

The token model follows Google's published rule: an image with both sides at
or below 384 px costs 258 tokens; anything larger is divided into tiles whose
size derives from the image's own shorter side, and each tile costs 258.

That rule has a consequence worth stating plainly, because it decides whether
``edge3072`` is worth testing at all: **the crop unit scales with the image, so
the tile count is almost scale-invariant.** A 1536x1152 image and a 3072x2304
image both come to four tiles. If that holds in practice, higher-resolution
analysis is nearly free and only ``tiles4`` costs real money. The benchmark
does not assume it: ``tokens_in`` is read back from each response's usage
metadata and compared against this estimate, and the report prints both.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from PIL import Image

TOKENS_PER_TILE = 258
SMALL_IMAGE_EDGE = 384


def estimate_image_tokens(width: int, height: int) -> int:
    """Google's documented tiling rule. Verified against their worked example:
    960x540 -> crop unit 360 -> 3 x 2 = 6 tiles."""
    if width <= SMALL_IMAGE_EDGE and height <= SMALL_IMAGE_EDGE:
        return TOKENS_PER_TILE
    crop_unit = max(1, int(math.floor(min(width, height) / 1.5)))
    tiles_x = max(1, math.ceil(width / crop_unit))
    tiles_y = max(1, math.ceil(height / crop_unit))
    return tiles_x * tiles_y * TOKENS_PER_TILE


@dataclass
class Tile:
    image: Image.Image
    #: Where this tile sits in the full-resolution original, so that boxes the
    #: model returns in tile coordinates can be mapped back.
    offset_x: float
    offset_y: float
    scale_x: float
    scale_y: float

    def geometry(self, index: int = 0):
        """Runtime description of this tile's placement.

        Handed to providers so a simulated one can place simulated answers in
        the right coordinates. It describes the cut, not the content, so it
        carries no ground truth.
        """
        from .providers.base import TileGeometry
        return TileGeometry(self.offset_x, self.offset_y, self.scale_x, self.scale_y,
                            self.image.size[0], self.image.size[1], index)

    def to_original(self, box) -> tuple[float, float, float, float]:
        x1, y1, x2, y2 = box
        return (self.offset_x + x1 * self.scale_x, self.offset_y + y1 * self.scale_y,
                self.offset_x + x2 * self.scale_x, self.offset_y + y2 * self.scale_y)


def _resized(image: Image.Image, max_edge: int) -> Tile:
    width, height = image.size
    longest = max(width, height)
    if longest <= max_edge:
        return Tile(image, 0.0, 0.0, 1.0, 1.0)
    ratio = max_edge / float(longest)
    new_size = (max(1, int(round(width * ratio))), max(1, int(round(height * ratio))))
    resized = image.resize(new_size, Image.LANCZOS)
    return Tile(resized, 0.0, 0.0, width / new_size[0], height / new_size[1])


def _quadrants(image: Image.Image, overlap: float = 0.15,
               max_edge: int = 1536) -> list[Tile]:
    width, height = image.size
    step_x, step_y = width / 2.0, height / 2.0
    pad_x, pad_y = step_x * overlap, step_y * overlap
    tiles: list[Tile] = []
    for row in (0, 1):
        for column in (0, 1):
            left = max(0.0, column * step_x - pad_x)
            top = max(0.0, row * step_y - pad_y)
            right = min(float(width), (column + 1) * step_x + pad_x)
            bottom = min(float(height), (row + 1) * step_y + pad_y)
            crop = image.crop((int(left), int(top), int(right), int(bottom)))
            inner = _resized(crop, max_edge)
            tiles.append(Tile(inner.image, left, top, inner.scale_x, inner.scale_y))
    return tiles


STRATEGIES = {
    "edge1536": lambda image: [_resized(image, 1536)],
    "edge3072": lambda image: [_resized(image, 3072)],
    "tiles4": lambda image: _quadrants(image, overlap=0.15, max_edge=1536),
}


def prepare(image: Image.Image, strategy: str) -> list[Tile]:
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown strategy {strategy!r}; known: {sorted(STRATEGIES)}")
    return STRATEGIES[strategy](image)


def estimate_strategy_tokens(width: int, height: int, strategy: str) -> int:
    """Estimated image tokens for one photograph under one strategy."""
    probe = Image.new("RGB", (width, height))
    return sum(estimate_image_tokens(*tile.image.size) for tile in prepare(probe, strategy))

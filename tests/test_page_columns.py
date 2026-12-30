"""A scanned page with several columns is cut into them in reading order."""

import pytest


def test_columns_are_cut_from_left_to_right():
    np = pytest.importorskip("numpy")
    Image = pytest.importorskip("PIL.Image")

    from kamcorpus.sources import reocr_ia

    def shades(columns, layout, width):
        """The grey of each column cut out: every column is printed darker than the one to its left."""
        a = np.full((1000, width), 255, dtype=np.uint8)
        w = width // columns
        for c in range(columns):
            a[60:940:3, c * w + 30:(c + 1) * w - 30] = a[61:940:3, c * w + 30:(c + 1) * w - 30] = 150 - 40 * c
        tiles, _ = reocr_ia.split_page_images(Image.fromarray(a).convert("RGB"), layout)
        return [int(np.asarray(t.convert("L"))[:, t.width // 2].min()) for _, t in tiles]

    assert shades(3, "3col", 1200) == [150, 110, 70]
    assert shades(4, "4col", 1600) == [150, 110, 70, 30]
    assert shades(2, "4col", 800) == [150, 110]            # a single page, not a double spread

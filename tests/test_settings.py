# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
import json
from typing import Any

import pytest

from unstapled.settings import (
    Color,
    ExactSize,
    Loading,
    NewDocument,
    PageSize,
    SaveAs,
    ScanSettings,
    Side,
    Sides,
)


@pytest.mark.parametrize(
    "bad",
    [
        {"resolution": 200},
        {"rotate": 45},
        {"longest_sheet": 400},
        {"color": Color.BLACK_AND_WHITE, "save_as": SaveAs.JPG},
    ],
)
def test_bad_settings_are_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        ScanSettings(**bad)


@pytest.mark.parametrize(
    "inches", [(1.9, 11), (8.8, 11), (8.5, 1.9), (8.5, 34.1), (float("nan"),) * 2]
)
def test_exact_size_limits(inches: tuple[float, float]) -> None:
    with pytest.raises(ValueError):
        ExactSize(inches[0] * 25.4, inches[1] * 25.4)


def test_exact_size_allows_its_limits() -> None:
    ExactSize(2 * 25.4, 2 * 25.4)
    ExactSize(8.7 * 25.4, 34 * 25.4)


def test_survives_json() -> None:
    settings = ScanSettings(
        color=Color.GRAY,
        sides=Sides.ONE,
        page_size=PageSize.AUTO_LENGTH,
        exact_size=ExactSize(160.02, 431.8),
        loading=Loading.FACE_DOWN,
        rotate=90,
        save_as=SaveAs.PNG,
        new_document=NewDocument.SHEET,
        keep_raw=True,
    )
    assert ScanSettings.from_dict(json.loads(json.dumps(settings.to_dict()))) == settings
    assert ScanSettings.from_dict({}) == ScanSettings()
    # Files from before page_size existed.
    assert ScanSettings.from_dict({"exact_size": None}).page_size is PageSize.AUTO_CROP
    legal = {"exact_size": {"width": 215.9, "length": 355.6}}
    assert ScanSettings.from_dict(legal) == ScanSettings(exact_size=ExactSize(215.9, 355.6))


@pytest.mark.parametrize(
    ("rotate", "opposite", "front", "back"),
    [(0, True, 0, 0), (90, True, 90, 270), (180, True, 180, 180), (270, True, 270, 90)]
    + [(90, False, 90, 90)],
)
def test_backs_turn_the_other_way(rotate: int, opposite: bool, front: int, back: int) -> None:
    settings = ScanSettings(rotate=rotate, turn_backs_opposite=opposite)
    assert settings.rotation_for(Side.FRONT) == front
    assert settings.rotation_for(Side.BACK) == back

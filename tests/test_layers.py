"""Texts and artwork over the video: when they are there, and which changes make sense."""
import copy

import pytest

from postman import layers
from postman.layers import ART, SHORTEST, TEXT

HOOK = {"text": "Night Bus", **TEXT}


@pytest.mark.parametrize("start, end, shown", [
    (None, None, (0, 450)), (30, 90, (30, 90)), (30, None, (30, 450)), (None, 90, (0, 90)),
    (None, "drop", (0, 166)), ("drop", None, (166, 450)), (0, 450, (0, 450)),
    (100, 100, (100, 100 + SHORTEST)), (100, 20, (100, 100 + SHORTEST)),       # the wrong way round: never to nothing
    ("drop", 90, (166, 166 + SHORTEST)), (400, 900, (400, 450)),               # the video is shorter since
    (900, 1000, (450 - SHORTEST, 450)), (449, None, (450 - SHORTEST, 450)), (-5, -1, (0, SHORTEST))])
def test_when_it_is_there(start, end, shown):
    assert layers.span({"from": start, "to": end}, 450, 166) == shown


@pytest.mark.parametrize("drop", [None, 0])
def test_without_a_drop_to_wait_for_it_is_as_if_nothing_was_said(drop):
    assert layers.span({"to": "drop"}, 450, drop) == layers.span({"from": "drop"}, 450, drop) == (0, 450)
    assert layers.span({"from": "drop", "to": 90}, 450, drop) == (0, 90)


def test_what_nobody_said_means_all_the_time():
    assert layers.span({}, 450, 166) == (0, 450) == layers.span(ART, 450, 166) == layers.span(TEXT, 450, 166)
    assert layers.span({}, 3, None) == (0, 3)            # and nothing is ever longer than the video


def test_the_first_text_is_always_there():
    more = {"id": "t2", "text": "out now", "from": 60}
    for plan in ({}, {"hook": None, "texts": None}, {"texts": []}):
        assert layers.texts(plan) == [{"id": "hook", "text": "", **TEXT}]
    first, second = layers.texts({"hook": HOOK, "texts": [more]})
    assert first == {"id": "hook", **HOOK} and second == {**TEXT, **more}


def test_words_from_before_1_2():
    """They only know a style, a place, and whether they go at the drop."""
    old = {"text": "wait for it", "style": "big_center", "pos": "center"}
    whole = {"id": "hook", **TEXT, **old}
    assert layers.texts({"hook": old}) == layers.texts({"hook": {**old, "until": "end"}}) == [whole]
    assert layers.texts({"hook": {**old, "until": "drop"}}) == [{**whole, "to": "drop"}]


def test_a_change_leaves_the_rest_alone():
    before, art = copy.deepcopy(HOOK), {**ART, "layout": "poster"}
    assert layers.changed(HOOK, {"x": .2, "y": .9, "size": 2, "turn": -15}) == {**HOOK, "x": .2, "y": .9, "size": 2, "turn": -15}
    assert layers.changed(HOOK, {"text": "two\nlines", "color": "#FF00aa", "from": 12, "to": "drop"}) == {
        **HOOK, "text": "two\nlines", "color": "#FF00aa", "from": 12, "to": "drop"}
    assert layers.changed(art, {"mixed": True, "size": 1.4}) == {**art, "mixed": True, "size": 1.4}
    moved = layers.changed(HOOK, {"x": .1, "y": .1, "color": "#000000", "to": 40})
    assert layers.changed(moved, {"x": None, "y": None, "color": None, "to": None}) == HOOK        # back to how it starts out
    assert HOOK == before


@pytest.mark.parametrize("wrong", [
    {}, None, "x", ["x"], {"nonsense": 1}, {"id": "t2"}, {"x": -.1}, {"y": 1.01}, {"x": "left"}, {"x": True}, {"size": .1}, {"size": 5.1},
    {"size": None}, {"turn": 181}, {"turn": None}, {"size": float("nan")}, {"x": float("inf")}, {"from": -1}, {"to": 3.5}, {"to": True},
    {"from": "end"}, {"color": "red"}, {"color": "#fff"}, {"color": "#ff0000;x"}, {"color": 5}, {"pos": "left"}, {"pos": None},
    {"style": "comic"}, {"style": None}, {"text": None}, {"text": 5}, {"layout": "poster"}, {"mixed": True}, {"text": "fine", "x": 7}])
def test_what_makes_no_sense_for_a_text(wrong):
    with pytest.raises(ValueError):
        layers.changed(HOOK, wrong, styles=("outline", "neon"), layouts=("none", "poster"))


@pytest.mark.parametrize("wrong", [{"layout": "sideways"}, {"layout": None}, {"mixed": "yes"}, {"mixed": 1}, {"text": "x"}, {"pos": "top"},
                                   {"color": "#ff0000"}, {"style": "neon"}, {"own": True}, {"size": 9}, {"from": -4}])
def test_what_makes_no_sense_for_the_artwork(wrong):
    with pytest.raises(ValueError):
        layers.changed(ART, wrong, styles=("outline", "neon"), layouts=("none", "poster"))


def test_only_the_styles_and_layouts_there_are():
    assert layers.changed(HOOK, {"style": "neon"}, styles=("outline", "neon"))["style"] == "neon"
    assert layers.changed(ART, {"layout": "poster"}, layouts=("none", "poster"))["layout"] == "poster"


def test_the_ending_comes_in_with_the_artwork():
    under = {**TEXT, "text": "out now", "pos": "below", "from": "art"}
    plan = {"frames": 450, "drop_frame": 166, "cover": {**ART, "layout": "endcard", "from": 330}}
    assert layers.when(under, plan) == (330, 450) == layers.when(plan["cover"], plan)
    assert layers.when(under, {**plan, "cover": {**plan["cover"], "from": 300}}) == (300, 450)       # it goes along
    assert layers.when(under, {**plan, "cover": {**plan["cover"], "layout": "none"}}) == (330, 450)  # and stays when that is taken off
    assert layers.when(under, {**plan, "cover": ART}) == layers.when(under, {"frames": 450, "cover": {"layout": "center"}}) == (0, 450)
    assert layers.when({**TEXT, "to": "art"}, plan) == (0, 330)
    with pytest.raises(ValueError):
        layers.changed(plan["cover"], {"from": "art"})                 # it can not wait for itself


def test_what_1_6_added():
    assert layers.changed(HOOK, {"anim": "type", "pos": "above", "from": "art"})["anim"] == "type"
    assert [layers.softens({**ART, "layout": x}) for x in ("none", "corner", "center", "endcard", "poster")] == [False, False, True, True, False]
    assert layers.softens(layers.changed({**ART, "layout": "poster"}, {"soft": True}))
    assert not layers.softens({**ART, "layout": "center", "soft": False}) and layers.softens({"layout": "center"})
    for thing, wrong in ((HOOK, {"anim": "explode"}), (HOOK, {"anim": None}), (HOOK, {"soft": True}), (ART, {"soft": "yes"}), (ART, {"anim": "pop"})):
        with pytest.raises(ValueError):
            layers.changed(thing, wrong)

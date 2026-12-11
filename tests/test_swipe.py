from watchlist2streaming.swipe import SwipeDeck


def test_swipe_deck():
    deck = SwipeDeck.new(["a", "b", "c", "a"], shuffle=False)
    assert deck.keys == ["a", "b", "c"]
    assert deck.current == "a"
    deck.answer(True)
    deck.answer(False)
    deck.undo()
    assert deck.current == "b"
    deck.answer(True)
    deck.answer(False)
    assert deck.finished and deck.current is None
    deck.answer(True)  # ignored when finished
    assert deck.yes == ["a", "b"]


def test_swipe_deck_shuffles_reproducibly():
    keys = [str(i) for i in range(30)]
    one = SwipeDeck.new(keys, seed=1).keys
    assert sorted(one) == sorted(keys) and one != keys
    assert SwipeDeck.new(keys, seed=1).keys == one

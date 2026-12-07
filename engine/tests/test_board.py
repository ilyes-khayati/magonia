from engine.assistant import Scripted, answer
from engine.board import ROOM, Pinned, block, check, given
from engine.window import tokens


def test_failed_answers_are_never_given_and_items_are_numbered():
    board = [
        Pinned("Trend 1: NDVI", "NDVI fell 0.02 per year", "computed"),
        Pinned("Magon: drought?", "An answer whose checks failed", "failed"),
        Pinned("Note", "I think the orchard was irrigated in 2019", "note"),
    ]
    shown = given(board, "Did NDVI fall?")
    assert [(b.n, b.trust) for b in shown] == [(1, "computed"), (2, "note")]
    text = block(shown)
    assert "[B2] Note (the researcher's own note: quote it as theirs" in text
    assert "checks failed" not in text


def test_a_large_board_gives_the_items_closest_to_the_question():
    board = [Pinned(f"Card {i}", f"rainfall total {i}", "computed") for i in range(12)]
    board.append(Pinned("Lag", "olive NDVI follows SPEI with a two-month lag", "computed"))
    shown = given(board, "What lag between SPEI and olive NDVI?", limit=3)
    assert len(shown) == 3 and any(b.title == "Lag" for b in shown)


def test_the_board_takes_only_its_share_of_the_model_window():
    # eight long pinned answers took half the window, and the question with the workspace's
    # facts was dropped (demo, 1 Dec)
    long = "NDVI fell after the dry spring. " * 150  # about 1,600 tokens
    board = [Pinned(f"Magon: answer {i}", long, "checked") for i in range(8)]
    board.append(Pinned("Lag", "olive NDVI follows SPEI with a two-month lag", "computed"))
    shown = given(board, "What lag between SPEI and olive NDVI?")
    assert "Lag" in [b.title for b in shown] and len(shown) < 9
    assert sum(tokens(f"{b.title} {b.text}") + 15 for b in shown) <= ROOM


def test_citations_to_items_not_given_are_removed():
    shown = given([Pinned("Trend", "NDVI fell", "computed")], "trend")
    text, cited, removed = check("NDVI fell [B1], as your note said [B4].", shown)
    assert text == "NDVI fell [B1], as your note said." and cited == [1] and removed == [4]


def test_magon_cites_the_board_and_cannot_invent_items():
    model = Scripted("Your trend card shows NDVI falling 0.02 per year [B1][B3].")
    board = [Pinned("Trend 1: NDVI", "NDVI fell 0.02 per year since 2010", "computed")]
    events = list(answer(model, [{"role": "user", "content": "Is NDVI falling?"}], board=board))
    assert any(e["type"] == "board" for e in events)
    final = events[-1]
    assert final["board_cited"] == [1] and final["board_removed"] == [3]
    assert "[B3]" not in final["text"]
    assert "[B1] Trend 1: NDVI (computed in this workspace)" in model.seen[-1]["content"]


def test_a_card_whose_result_changed_is_given_with_both_and_a_warning():
    # #170: a live card that no longer finds what was pinned is not cited as if it did
    items = given(
        [Pinned("Lags", "When pinned: r = 0.70. Now: r = 0.64.", "changed", "2026-11-01")],
        "what lag matters?",
    )
    assert len(items) == 1
    said = block(items)
    assert "changed since it was pinned" in said and "Now: r = 0.64." in said


def test_the_note_rule_is_given_only_with_a_note():
    # said always, the model called its own sentences "your note" (demo, 5 Dec)
    card = Pinned("Trend 1: NDVI", "NDVI fell 0.02 per year", "computed", n=1)
    note = Pinned("Note", "I think the orchard was irrigated", "note", n=2)
    assert "your note says" not in block([card])
    assert "your note says" in block([card, note])

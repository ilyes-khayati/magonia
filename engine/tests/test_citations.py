from engine import citations
from engine.citations import check, numbers
from engine.literature import Paper


def paper(surname, year):
    return Paper(
        id="W1",
        title="t",
        authors=[f"A. {surname}", "B. Other", "C. Third"],
        year=year,
        venue=None,
        doi=None,
        abstract=None,
        open_access_url=None,
        cited_by=0,
        countries=[],
    )


THREE = [paper("Sghaier", 2022), paper("Crespo", 2025), paper("Daiz", 2026)]


def test_citation_groups_are_read():
    assert numbers("1") == [1]
    assert numbers("1, 3") == [1, 3]
    assert numbers("2-4") == [2, 3, 4]
    assert numbers("2–3, 5") == [2, 3, 5]


def test_valid_citations_are_kept_in_order_of_use():
    result = check("Drought lowers NDVI [2]. Irrigation helps [1, 3].", THREE)
    assert result.text == "Drought lowers NDVI [2]. Irrigation helps [1, 3]."
    assert result.cited == [2, 1, 3]
    assert result.removed == []


def test_invented_citation_is_removed_and_reported():
    result = check("Olive NDVI lags drought by two months [7].", THREE)
    assert result.text == "Olive NDVI lags drought by two months."
    assert result.removed == [7]
    assert result.cited == []


def test_mixed_group_keeps_only_the_real_papers():
    result = check("Several studies agree [1, 9, 3].", THREE)
    assert result.text == "Several studies agree [1, 3]."
    assert result.removed == [9]


def test_answer_without_any_search_can_cite_nothing():
    result = check("As shown before [1], drought matters [2].", [])
    assert result.text == "As shown before, drought matters."
    assert result.removed == [1, 2]


def test_author_year_mentions_are_flagged_unless_retrieved():
    result = check("This agrees with (Crespo et al., 2025) but not (Smith et al., 2019).", THREE)
    assert result.unverified == ["(Smith et al., 2019)"]


def test_a_cited_page_is_kept_only_if_a_passage_came_from_it():
    papers = [Paper("W1", "A", ["A. Sghaier"], 2022, None, None, None, None, 0, [])] * 2
    result = check("Lost NDVI [1, p. 6]; also [1 p.9] and [2, pp. 3-4].", papers, {1: {6}})
    assert result.text == "Lost NDVI [1, p. 6]; also [1] and [2]."
    assert result.pages_removed == ["[1, p. 9]", "[2, p. 3]"]


def test_a_sentence_naming_a_paper_found_is_cited_by_its_number():
    # a bare surname with no year and no "et al" ("Daiz showed it too") is not a citation
    # since 18 Nov: surnames that are also words were taken for citations (see below); such
    # a sentence is still checked, as a sentence that cites nothing
    result = check(
        "Sghaier et al., 2022 assessed drought in arid groves. As Crespo et al. (2025) found, "
        "irrigation helps. Daiz showed it too. Smith et al. (2019) disagree. Drought lowers "
        "NDVI [1].",
        THREE,
    )
    assert result.text == (
        "Sghaier et al., 2022 assessed drought in arid groves [1]. As Crespo et al. (2025) "
        "found, irrigation helps [2]. Daiz showed it too. Smith et al. (2019) disagree. "
        "Drought lowers NDVI [1]."
    )
    assert result.cited == [1, 2]


def test_a_name_on_a_line_of_its_own_gets_its_number_at_the_end_of_the_line():
    # "Gupta et al [1]., 2021" and "[1, p [1]. 17]": the dot of "et al." or "p." was taken for
    # the end of a line that had none (demo of 1 Dec)
    one = [paper("Crespo", 2025)]
    assert check("1. **Crespo et al., 2025**\n- NDVI fell [1].", one).text == (
        "1. **Crespo et al., 2025** [1]\n- NDVI fell [1]."
    )
    assert check("1. **Crespo et al., 2025** [1]:\n- NDVI fell [1].", one).text == (
        "1. **Crespo et al., 2025** [1]:\n- NDVI fell [1]."
    )


def test_a_surname_shared_by_two_papers_needs_its_year():
    two = [paper("Sghaier", 2022), paper("Sghaier", 2024)]
    assert check("Sghaier et al. found a fall.", two).text == "Sghaier et al. found a fall."
    assert check("Sghaier et al. (2024) found a fall.", two).text.endswith("fall [2].")


def test_a_surname_that_is_also_a_word_is_not_taken_for_a_citation():
    # review of 18 Nov: "the long-term trend" was cited to a paper by Long, "rice paddies" to
    # one by Rice
    from types import SimpleNamespace

    papers = [
        SimpleNamespace(authors=["Wei Long"], year=2019),
        SimpleNamespace(authors=["Ana Rice"], year=2020),
    ]
    assert citations.by_name(
        "The long-term trend in your NDVI is not significant.", papers
    ).endswith("significant.")
    assert "[" not in citations.by_name("Rice paddies differ from olive groves.", papers)
    assert citations.by_name("As Long et al., 2019 showed, NDVI rises.", papers).endswith("[1].")

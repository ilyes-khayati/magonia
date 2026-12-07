from engine.assistant import Scripted, answer
from engine.standing import only_instruction, standing_instruction


def test_standing_instructions_are_found_in_the_researchers_words():
    assert standing_instruction("From now on, answer in French") == "Answer in French."
    assert standing_instruction("from now on cite the page of every passage.") == (
        "Cite the page of every passage."
    )
    assert standing_instruction("Make yourself more concise please") == "Be more concise please."
    assert standing_instruction("Always give the period of each study") == (
        "Always give the period of each study."
    )
    assert standing_instruction("never use bullet points") == "Never use bullet points."
    assert standing_instruction("I want you to keep answers under 150 words") == (
        "Keep answers under 150 words."
    )
    assert standing_instruction("Remember to mention the sensor") == "Mention the sensor."
    assert standing_instruction("Thanks, that helps. From now on, compare with Sfax.") == (
        "Compare with Sfax."
    )
    assert standing_instruction("Answer in English only") == "Answer in English only."
    assert standing_instruction("Make yourself more concise, I'm busy") == "Be more concise."
    assert standing_instruction("always cite pages, thanks!") == "Always cite pages."


def test_questions_and_ordinary_requests_are_not_instructions():
    for message in (
        "Can you always cite pages?",
        "What does drought do to olive NDVI?",
        "Add a trend analysis",
        "From now on",
        "always",
        "Is NDVI always lower in July?",
    ):
        assert standing_instruction(message) is None, message


def test_mago_proposes_the_instruction_and_does_not_claim_to_save_it():
    model = Scripted("Understood: save it below and I will answer in French.")
    events = list(answer(model, [{"role": "user", "content": "From now on, answer in French"}]))
    [proposal] = [e["proposal"] for e in events if e["type"] == "proposal"]
    assert proposal == {
        "kind": "instruction",
        "label": "instruction",
        "title": "Answer in French.",
        "why": "Kept for every question in this workspace; edit it on the Library page.",
        "text": "Answer in French.",
    }
    # nothing else was asked: code answers, and the model is not called (demo, 5 Dec)
    assert model.seen == []
    [final] = [e for e in events if e["type"] == "check"]
    assert final["text"].startswith("Noted: answer in French. Save it below")


def test_an_instruction_given_with_a_question_is_left_to_the_model():
    model = Scripted("La NDVI est basse en juillet.")
    question = "Explain why NDVI is low in July. From now on, answer in French."
    events = list(answer(model, [{"role": "user", "content": question}]))
    assert any(e["type"] == "proposal" for e in events)
    assert "a button to save it" in model.seen[-1]["content"]


def test_a_message_that_only_gives_an_instruction_is_told_apart():
    assert only_instruction("From now on, cite the page of every passage.")
    assert only_instruction("going forward answer in French")
    for message in (
        "Why is NDVI low in July? From now on, answer in French.",
        "From now on, answer in French. Then tell me why NDVI is low in July.",
        "Is NDVI always lower in July?",
        "What does drought do to olive NDVI?",
        "I'd like you to correlate NDVI with SPEI-3",
    ):
        assert not only_instruction(message), message

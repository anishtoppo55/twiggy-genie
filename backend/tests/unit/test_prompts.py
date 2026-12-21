from datetime import UTC, datetime

from app.agent.prompts import PSEUDO_TOOLS, system_prompt

PROFILE = {"city": "Pune", "diet": "nonveg", "allergens": [], "default_budget_inr": None}


def test_unavailable_dish_is_a_question_not_a_refusal():
    # Regression: evals #15/#29 ("chicken biryani for two" in Delhi/Pune, where none exists) ended with
    # final_answer kind=refuse while offering alternatives, so the customer could never pick one.
    p = system_prompt(PROFILE, datetime(2026, 12, 21, 12, tzinfo=UTC))
    assert "Not being available is not a refusal: use ask_user" in p
    assert '"refuse" (only when what they asked for conflicts\n  with their diet or allergies' in p
    final = next(t for t in PSEUDO_TOOLS if t["name"] == "final_answer")
    assert "use ask_user instead" in final["description"]


def test_hinglish_guidance():
    p = system_prompt(PROFILE, datetime(2026, 12, 21, 12, tzinfo=UTC))
    assert "Hinglish in, Hinglish out" in p
    assert '"300 ke andar"' in p and 'spice_level "spicy"' in p  # Hinglish attributes map to filters
    assert "you still can't place orders" in p

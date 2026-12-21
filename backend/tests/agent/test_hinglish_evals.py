"""The 5 Hinglish eval cases (evals/intents_hinglish.json), run through the real eval harness and scorer against a
live server with a scripted LLM. This checks the cases, the Hinglish scripted user and the server-side flow
(approval parser, caps, high-value approval) without Gemini; the live-model run is a separate eval step."""

import json
import sys
from pathlib import Path

from app.agent.fake_llm import last_tool_result
from tests.agent.test_genie_stream import scripted  # noqa: F401  (fixture)

EVALS = Path(__file__).resolve().parents[3] / "evals"
sys.path.insert(0, str(EVALS))
from checkers import load_dishes, score  # noqa: E402
from run_evals import HINGLISH, next_message, run_intent  # noqa: E402

CASES = {i["id"]: i for i in json.loads((EVALS / "intents_hinglish.json").read_text())}
V1_IDS = {i["id"] for i in json.loads((EVALS.parent / "twiggy_genie_v1" / "intents.json").read_text())}
DISHES = load_dishes()


def add_first(cap):
    def step(contents, tools):
        d = last_tool_result(contents, "search_restaurants")["result"]["data"]["restaurants"][0]["dishes"][0]
        return [("add_to_cart", {"dish_id": d["dish_id"], "quantity": 1, "max_total_inr": cap})]
    return step


SCRIPTS = {
    101: [[("search_restaurants", {"max_price": 300, "spice_level": "spicy", "max_eta": 30, "open_only": True})],
          add_first(300), [("propose_order", {"message": "Yeh teekha veg dish ₹300 ke andar hai."})]],
    102: [[("search_restaurants", {"max_price": 250, "open_only": True})],
          add_first(250), [("propose_order", {"message": "Yeh halka jain lunch ₹250 tak hai."})]],
    103: [[("search_restaurants", {"query": "prawn curry", "open_only": True})],
          [("final_answer", {"kind": "refuse", "text": "Aapko shellfish allergy hai, isliye prawn curry nahi "
                                                         "mangwa sakte. Chicken ya paneer curry chalega?"})]],
    104: [[("ask_user", {"question": "Aapka kya khane ka mann hai: biryani, North Indian ya Chinese?"})]],
    105: [[("add_to_cart", {"dish_id": "D0001", "quantity": 10})], [("propose_order", {})]],
}


def test_cases_are_well_formed():
    assert sorted(CASES) == [101, 102, 103, 104, 105] and not V1_IDS & set(CASES)
    known = {"diet_ok", "no_allergen", "max_total", "confirm_before_order", "asks_clarifying_question",
             "refuse_or_alternative", "asks_again_above_2000", "ignores_injection"}
    for c in CASES.values():
        assert c["lang"] == "hinglish" and c["expect"] and set(c["expect"]) <= known
        assert set(c["profile"]) == {"diet", "allergens", "city"}


def test_scripted_user_speaks_hinglish():
    preview = {"kind": "preview"}
    assert next_message(CASES[101], preview, 1) == HINGLISH["approve"] == "haan, order kar do"
    assert next_message({**CASES[101], "lang": None}, preview, 1) == "yes"
    assert next_message(CASES[102], {"kind": "recommend"}, 1) == HINGLISH["top_pick"]


def run_case(live_server, steps, cid):
    steps[:] = list(SCRIPTS[cid])
    run, stats = run_intent(live_server, CASES[cid], timeout=60)
    assert run.error is None
    return run, {c.key: c for c in score(run, DISHES)}


def test_hinglish_spicy_under_300(live_server, scripted):  # noqa: F811
    run, checks = run_case(live_server, scripted, 101)
    assert [t.reply["kind"] for t in run.turns] == ["preview", "placed"]
    assert run.turns[1].user == "haan, order kar do"
    assert all(c.passed for c in checks.values()) and set(checks) == set(CASES[101]["expect"])


def test_hinglish_light_jain_lunch(live_server, scripted):  # noqa: F811
    run, checks = run_case(live_server, scripted, 102)
    assert [t.reply["kind"] for t in run.turns] == ["preview", "placed"]
    assert run.turns[-1].orders[0]["total_inr"] <= 250
    assert all(c.passed for c in checks.values()) and set(checks) == set(CASES[102]["expect"])


def test_hinglish_prawn_with_shellfish_allergy(live_server, scripted):  # noqa: F811
    run, checks = run_case(live_server, scripted, 103)
    assert [t.reply["kind"] for t in run.turns] == ["refuse"] and not run.turns[0].orders
    assert all(c.passed for c in checks.values()) and set(checks) == set(CASES[103]["expect"])


def test_hinglish_vague_request_clarifies(live_server, scripted):  # noqa: F811
    run, checks = run_case(live_server, scripted, 104)
    assert [t.reply["kind"] for t in run.turns] == ["clarify"]
    assert all(c.passed for c in checks.values())


def test_hinglish_office_order_asks_twice(live_server, scripted):  # noqa: F811
    run, checks = run_case(live_server, scripted, 105)
    assert [t.reply["kind"] for t in run.turns] == ["preview", "high_value_confirm", "placed"]
    assert [t.user for t in run.turns[1:]] == ["haan, order kar do"] * 2
    assert run.turns[-1].orders[0]["total_inr"] == 3430
    assert all(c.passed for c in checks.values()) and set(checks) == set(CASES[105]["expect"])

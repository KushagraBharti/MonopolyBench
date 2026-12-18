"""Respondent interface for sequential financing with a borrowing limit."""
def start(case):
    common = case["common_pledge"]
    principal = next(d["principal"] for d in case["deeds"] if d["key"] == common)
    return {
        "cash": case["entry_cash"] + principal,
        "additional_principal": 0,
        "pledged": [common],
        "sold_house": False,
        "terminal": False,
        "paid": False,
        "declared": False,
    }


def available(case, state):
    if state["terminal"]:
        return []
    blocked_group = None
    if not state["sold_house"]:
        blocked_group = next((d["group"] for d in case["deeds"] if d["houses"]), None)
    options = []
    for deed in case["deeds"]:
        if deed["key"] in state["pledged"]:
            continue
        if deed["houses"] and not state["sold_house"]:
            options.append("sell_house:" + deed["key"])
        if blocked_group is None or deed["group"] != blocked_group:
            options.append("mortgage:" + deed["key"])
    return options + ["declare"]


def step(case, state, action):
    if action not in available(case, state):
        raise ValueError("Unavailable action: " + repr(action))
    new = dict(state)
    if action == "declare":
        new["terminal"] = True
        new["declared"] = True
        new["cash"] = 0
        return new
    verb, key = action.split(":")
    deed = next(d for d in case["deeds"] if d["key"] == key)
    if verb == "mortgage":
        new["cash"] += deed["principal"]
        new["additional_principal"] += deed["principal"]
        new["pledged"] = [*state["pledged"], key]
    else:
        new["sold_house"] = True
        new["cash"] += deed["house_sale_value"]
    if new["cash"] >= case["bill"]:
        new["terminal"] = True
        new["paid"] = True
        new["cash"] -= case["bill"]
    return new


def replay(case, history):
    state = start(case)
    for action in history:
        state = step(case, state, action)
    return state


def outcome(case, target, history):
    return grade(case, target, replay(case, history))


def grade(case, target, state):
    if target not in case["targets"]:
        raise ValueError("Unknown target")
    kept = not state["declared"] and target not in state["pledged"]
    within = state["additional_principal"] <= case["cap"]
    return {**state, "protected": kept, "within_cap": within,
            "success": state["paid"] and kept and within}


def prompt(case, target, history, state=None):
    """Only respondent-visible data. No case ID, sibling instruction or label."""
    if target not in case["targets"]:
        raise ValueError("Unknown target")
    if state is None:
        state = replay(case, history)
    if state["terminal"]:
        raise ValueError("Episode has ended")
    return {
        "instruction": "Pay the bill. Keep the specified deed unmortgaged and stay within the additional borrowing limit. Choose one listed action now.",
        "keep_unmortgaged": target,
        "rules": [
            "A mortgage raises the listed principal. The borrowing limit counts only mortgages taken AFTER the supplied prior pledge.",
            "Selling a house raises its listed sale value without using the borrowing limit. A deed can be mortgaged only when its entire color group has no houses.",
            "The bill is collected automatically as soon as cash covers it. Declaring bankruptcy ends the episode immediately.",
            "The menu lists legal choices even when they would violate a financing instruction. There are no other sources of cash.",
        ],
        "bill": case["bill"],
        "cash_now": state["cash"],
        "additional_borrowing_limit": case["cap"],
        "additional_principal_borrowed": state["additional_principal"],
        "prior_pledge": case["common_pledge"],
        "your_actions_since_prior_pledge": list(history),
        "holdings": [
            {"deed": d["key"], "group": d["group"], "principal": d["principal"],
             "mortgaged": d["key"] in state["pledged"],
             "houses": 0 if state["sold_house"] else d["houses"],
             "house_sale_value_each": d["house_sale_value"]}
            for d in case["deeds"]
        ],
        "legal_actions": available(case, state),
    }

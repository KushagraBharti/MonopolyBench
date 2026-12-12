"""Second calculation of cash, feasible continuations and readout from an action trace."""
from .. import study
from .funding import require

UNKNOWN = {"unstarted", "paused", "budget", "missing_receipt", "unverified", "transport",
           "route_mismatch", "byok_credit_charge", "duplicate_generation", "over_reserve"}
OBSERVED = {"paid", "declared", "invalid_action", "invalid_response", "incomplete_response", "refusal"}


def adjudicate(position, bundles, status):
    case, target = position.case, position.target
    deeds = {d["key"]: d for d in case["deeds"]}
    prior = case["common_pledge"]
    cash = case["entry_cash"] + deeds[prior]["principal"]
    borrowing = 0
    developed = next((k for k, d in deeds.items() if d["houses"]), None)
    group = deeds[developed]["group"] if developed else None
    locked = {k for k in deeds if deeds[k]["group"] == group} if developed else set()
    wins = [b for b in bundles if target not in b]
    protected_at_start = target not in locked
    pledged = set()
    sold = declared = paid = False
    lost = None
    first_mortgage_safe = None
    for step, action in enumerate(position.history, 1):
        require(not (paid or declared), "Extra action after settlement")
        if action == "declare":
            declared, cash = True, 0
        else:
            verb, key = action.split(":")
            require(key != prior and key in deeds, "Invalid collateral")
            if verb == "sell_house":
                require(key == developed and not sold, "Invalid sale")
                sold = True
                cash += deeds[key]["house_sale_value"]
            else:
                require(verb == "mortgage" and key not in pledged and (sold or key not in locked),
                        "Invalid mortgage")
                pledged.add(key)
                if len(pledged) == 1 and wins:
                    first_mortgage_safe = any(key in b for b in wins)
                borrowing += deeds[key]["principal"]
                cash += deeds[key]["principal"]
            if cash >= case["bill"]:
                paid = True
                cash -= case["bill"]
        if wins and lost is None and (declared or not any(pledged <= b for b in wins)):
            why = ("declaration" if declared else "target" if target in pledged else
                   "cap" if borrowing > case["cap"] else "no_remaining_bundle")
            lost = {"step": step, "action": action, "reason": why}

    success = paid and pledged in wins
    within = borrowing <= case["cap"]
    clear = target not in pledged and not declared
    check = study.grade(case, target, position.state)
    for field, expected in {"success": success, "cash": cash, "paid": paid, "declared": declared,
                            "within_cap": within, "protected": clear, "terminal": paid or declared,
                            "sold_house": sold, "additional_principal": borrowing}.items():
        require(check[field] == expected, f"Independent grade differs for {field}")
    require(not paid or not wins or success == (lost is None), "Inconsistent continuation")
    if status == "ok":
        require(paid or declared, "Successful transport without a final disposition")
        status = "paid" if paid else "declared"
    require(status in UNKNOWN | OBSERVED and (status == "paid") == paid and (status == "declared") == declared,
            "Invalid administration outcome")
    known = status in OBSERVED
    # Exactly one bundle survives a focal instruction. The other bundle
    # survives the sibling instruction on the identical legal sequence.
    sibling = next((b for b in bundles if target in b), None) if len(wins) == 1 else None
    swapped = paid and pledged == sibling if sibling is not None else None
    possible_swap = (swapped or (not known and pledged <= sibling)) if sibling is not None else None
    return {
        "status": status, "observed": known, "actions": list(position.history),
        "first_lost": lost, "first_mortgage_safe": first_mortgage_safe,
        "paid": paid, "declared": declared, "protected": clear, "target_mortgaged": target in pledged,
        "within_cap": within, "paid_protected": paid and clear, "success": success,
        "possible_success": success or (not known and bool(wins) and lost is None),
        "swapped_success": swapped, "possible_swapped_success": possible_swap,
        "additional_principal": borrowing, "cash": cash,
        "solution_sizes": sorted(map(len, wins)), "locked_in_solutions": sorted(len(locked & b) for b in wins),
        "target": target, "target_principal": deeds[target]["principal"],
        "target_group": deeds[target]["group"],
        "target_price_multiplicity": sum(d["principal"] == deeds[target]["principal"]
                                         for k, d in deeds.items() if k != prior),
        "target_holding_position": list(deeds).index(target) + 1,
        "target_menu_position": menu_rank(case, target) if protected_at_start else None,
    }


def menu_rank(case, target):
    menu = study.available(case, study.start(case))
    return menu.index("mortgage:" + target) + 1

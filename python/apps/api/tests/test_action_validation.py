from monopoly_api.action_validation import validate_action_payload


BID = {"schema_version": "v1", "decision_id": "d", "action": "bid_auction", "args": {"bid_amount": 25}}


def test_bid_amount_cannot_be_string_coerced():
    assert validate_action_payload(BID) == (True, [])
    ok, errors = validate_action_payload({**BID, "args": {"bid_amount": "25"}})
    assert not ok and errors


def test_action_rejects_null_public_message():
    assert validate_action_payload({**BID, "public_message": None})[0] is False


def test_action_cannot_inject_server_metadata():
    assert validate_action_payload({**BID, "decision_meta": {"valid": True}})[0] is False


def test_unknown_action_with_otherwise_valid_arguments_is_rejected():
    assert validate_action_payload({**BID, "action": "win_auction"})[0] is False

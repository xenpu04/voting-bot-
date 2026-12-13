def test_support_request_model_limits():
    from app.main import SupportRequest
    assert SupportRequest(category="Bug",message="Something failed").category=="Bug"

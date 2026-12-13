from app.main import app


def test_no_public_vote_submission_route_exists():
    paths = {route.path for route in app.routes}
    assert "/api/vote" not in paths
    assert "/api/votes/submit" not in paths

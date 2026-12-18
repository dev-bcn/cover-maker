import responses

from src.api_client import SESSIONIZE_BASE_URL, fetch_session_cards, fetch_sponsors


def test_fetch_returns_correct_cards(mock_sessionize_response: dict) -> None:
    api_slug = "test-slug"
    url = f"{SESSIONIZE_BASE_URL}/{api_slug}/view/All"

    with responses.RequestsMock() as rsps:
        rsps.add(responses.GET, url, json=mock_sessionize_response, status=200)

        cards = fetch_session_cards(api_slug)

        assert len(cards) == 3  # Should skip service sessions, but keep plenum/keynote talks
        assert cards[0].session_id == "s1"
        assert cards[0].talk_title == "Single Speaker Talk"
        assert len(cards[0].speakers) == 1
        assert cards[0].speakers[0].full_name == "Speaker One"
        assert cards[0].starts_at == "2026-06-07T12:30:00Z"

        assert cards[1].talk_title == "Dual Speaker Talk"
        assert len(cards[1].speakers) == 2
        assert cards[1].speakers[0].full_name == "Speaker One"
        assert cards[1].speakers[1].full_name == "Speaker Two"
        assert cards[1].starts_at == "2026-06-07T14:00:00Z"

        assert cards[2].talk_title == "Plenum Talk"
        assert len(cards[2].speakers) == 1
        assert cards[2].speakers[0].full_name == "Speaker One"
        assert cards[2].session_id == "s4"


def test_fetch_skips_unconfirmed_speakers(mock_sessionize_response: dict) -> None:
    # If a session has a speaker not in the speaker lookup, it should be skipped
    # (actually handled in the code by the `if speaker_id in speaker_lookup` check)
    api_slug = "test-slug"
    url = f"{SESSIONIZE_BASE_URL}/{api_slug}/view/All"

    # Add a session with an unknown speaker
    mock_sessionize_response["sessions"].append(
        {
            "id": "s6",
            "title": "Unknown Speaker Talk",
            "isServiceSession": False,
            "isPlenumSession": False,
            "speakers": ["unknown-uuid"],
        }
    )

    with responses.RequestsMock() as rsps:
        rsps.add(responses.GET, url, json=mock_sessionize_response, status=200)
        cards = fetch_session_cards(api_slug)

        assert len(cards) == 3


def test_fetch_keeps_video_template_service_sessions() -> None:
    api_slug = "test-slug"
    url = f"{SESSIONIZE_BASE_URL}/{api_slug}/view/All"
    response = {
        "sessions": [
            {
                "id": "900ea84a-15e3-4fb7-8682-7379041009bd",
                "title": "Welcome Session",
                "isServiceSession": True,
                "isPlenumSession": True,
                "speakers": [],
                "startsAt": "2026-06-16T09:30:00",
            },
            {
                "id": "1e108a6d-57c2-4549-acc1-f8f778fe2530",
                "title": "🗣️ Closing Session",
                "isServiceSession": True,
                "isPlenumSession": True,
                "speakers": [],
                "startsAt": "2026-06-17T17:35:00",
            },
            {
                "id": "break-1",
                "title": "Coffee Break",
                "isServiceSession": True,
                "isPlenumSession": True,
                "speakers": [],
            },
        ],
        "speakers": [],
        "categories": [],
    }

    with responses.RequestsMock() as rsps:
        rsps.add(responses.GET, url, json=response, status=200)
        cards = fetch_session_cards(api_slug)

    assert [card.session_id for card in cards] == [
        "900ea84a-15e3-4fb7-8682-7379041009bd",
        "1e108a6d-57c2-4549-acc1-f8f778fe2530",
    ]


def test_fetch_sponsors(monkeypatch) -> None:
    monkeypatch.setenv("API_AUTH_TOKEN", "test-token")
    year = "2026"
    url = f"https://www.devbcn.com/api/sponsors/{year}"
    mock_data = [
        {
            "id": "sponsor-uuid-1",
            "name": "Edpuzzle",
            "category": "Premium Sponsor",
            "image": "https://www.devbcn.com/edpuzzle.svg",
        }
    ]

    with responses.RequestsMock() as rsps:
        # Define a callback to verify headers and return mock data
        def request_callback(request):
            auth_header = request.headers.get("Authorization")
            if auth_header != "Bearer test-token":
                return (401, {}, "Unauthorized")
            import json

            return (200, {"Content-Type": "application/json"}, json.dumps(mock_data))

        rsps.add_callback(
            responses.GET,
            url,
            callback=request_callback,
            content_type="application/json",
        )

        sponsors = fetch_sponsors(year)

        assert len(sponsors) == 1
        assert sponsors[0].id == "sponsor-uuid-1"
        assert sponsors[0].name == "Edpuzzle"
        assert sponsors[0].category == "Premium Sponsor"
        assert sponsors[0].logo_url == "https://www.devbcn.com/edpuzzle.svg"

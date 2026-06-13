import json
import logging
import os
import datetime as dt
import unittest.mock as mock

import pytest
from PIL import Image

from src.generate_cards import (
    _resolve_credentials_path,
    _slugify,
    _speaker_video_filename,
)
from src.image_processor import speaker_display_name_for_card


def test_resolve_credentials_from_base64(monkeypatch, tmp_path) -> None:
    import base64

    fake_creds = json.dumps({"type": "service_account"})
    encoded = base64.b64encode(fake_creds.encode()).decode()

    monkeypatch.setenv("GDRIVE_CREDENTIALS_BASE64", encoded)
    monkeypatch.delenv("GDRIVE_CREDENTIALS_PATH", raising=False)

    result = _resolve_credentials_path()
    assert result is not None
    with open(result) as f:
        assert json.load(f) == {"type": "service_account"}
    os.unlink(result)


def test_resolve_credentials_from_path(monkeypatch) -> None:
    monkeypatch.delenv("GDRIVE_CREDENTIALS_BASE64", raising=False)
    monkeypatch.setenv("GDRIVE_CREDENTIALS_PATH", "/some/path.json")

    assert _resolve_credentials_path() == "/some/path.json"


def test_resolve_credentials_returns_none(monkeypatch) -> None:
    monkeypatch.delenv("GDRIVE_CREDENTIALS_BASE64", raising=False)
    monkeypatch.delenv("GDRIVE_CREDENTIALS_PATH", raising=False)

    assert _resolve_credentials_path() is None


def test_slugify() -> None:
    assert _slugify("Hello World") == "hello-world"
    assert _slugify("Multiple   Spaces   And - Dashes") == "multiple-spaces-and-dashes"
    assert _slugify("Special ! Characters ?") == "special-characters"
    assert _slugify("A" * 100) == "a" * 80


def test_speaker_video_filename_falls_back_to_now(monkeypatch, dummy_card_single) -> None:
    import src.generate_cards

    class FixedDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            return cls(2026, 6, 7, 9, 45)

    monkeypatch.setattr(src.generate_cards.datetime, "datetime", FixedDateTime)
    card = dummy_card_single.__class__(
        talk_title=dummy_card_single.talk_title,
        speakers=dummy_card_single.speakers,
        track=dummy_card_single.track,
        starts_at="not-a-timestamp",
    )

    assert _speaker_video_filename(card) == "07-06-2026-09_45-speaker-one.png"


@pytest.mark.parametrize(
    "session_id",
    [
        "900ea84a-15e3-4fb7-8682-7379041009bd",
        "1e108a6d-57c2-4549-acc1-f8f778fe2530",
    ],
)
def test_speaker_video_filename_uses_hardcoded_keynote_hosts(session_id: str) -> None:
    from src.models import SessionCard, Speaker

    card = SessionCard(
        session_id=session_id,
        talk_title="Some other title",
        speakers=(
            Speaker(id="u1", full_name="Abdel Sghiouar", profile_picture_url=""),
        ),
        starts_at="2026-06-16T09:45:00",
    )

    assert _speaker_video_filename(card) == "16-06-2026-09_45-jonathan-vila-nacho-cougil.png"


@pytest.mark.parametrize(
    ("title", "starts_at"),
    [
        ("Open Sesame to the Monolith: Raiding the Legacy Cave with AI Agents", "2026-06-16T09:45:00"),
        ("7 Ways You Can Build an Amazing Dev Career in the AI Era", "2026-06-17T17:00:00"),
    ],
)
def test_speaker_video_filename_uses_hardcoded_keynote_hosts_for_live_sessions(
    title: str, starts_at: str
) -> None:
    from src.models import SessionCard, Speaker

    card = SessionCard(
        session_id="900ea84a-15e3-4fb7-8682-7379041009bd",
        talk_title=title,
        speakers=(Speaker(id="u1", full_name="Abdel Sghiouar", profile_picture_url=""),),
        starts_at=starts_at,
    )

    filename = _speaker_video_filename(card)
    assert filename.endswith("jonathan-vila-nacho-cougil.png")


def test_speaker_display_name_for_dual_speaker_card(dummy_card_dual) -> None:
    assert speaker_display_name_for_card(dummy_card_dual) == "Speaker One & Speaker Two"


def test_main_with_sessions(tmp_path, monkeypatch, dummy_card_single, dummy_card_dual) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SESSIONIZE_API_SLUG", "test-slug")
    monkeypatch.setattr("sys.argv", ["src/generate_cards.py"])

    import src.generate_cards
    monkeypatch.setattr(src.generate_cards, "load_dotenv", lambda: None)

    cards = [dummy_card_single, dummy_card_dual]
    with mock.patch("src.generate_cards.fetch_session_cards", return_value=cards):
        with mock.patch("src.generate_cards.new_session", return_value=None):
            with mock.patch(
                "src.generate_cards.composite_card", return_value=Image.new("RGB", (100, 100))
            ):
                with mock.patch(
                    "src.generate_cards.composite_speaker_video_card",
                    return_value=Image.new("RGB", (100, 100)),
                ):
                    src.generate_cards.main()

                    video_name = _speaker_video_filename(dummy_card_single)
                    assert os.path.isfile("output/sessions/single-talk.png")
                    assert os.path.isfile("output/sessions/single-talk_original.png")
                    assert os.path.isfile(f"output/video-templates/{video_name}")
                    assert os.path.isfile("output/sessions/dual-talk.png")


def test_main_with_upload(tmp_path, monkeypatch, dummy_card_single) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SESSIONIZE_API_SLUG", "test-slug")
    monkeypatch.delenv("GDRIVE_CREDENTIALS_BASE64", raising=False)
    monkeypatch.setenv("GDRIVE_CREDENTIALS_PATH", "fake-creds.json")
    monkeypatch.setenv("GDRIVE_FOLDER_ID", "fake-folder-id")
    monkeypatch.setattr("sys.argv", ["src/generate_cards.py", "--upload"])

    import src.generate_cards
    monkeypatch.setattr(src.generate_cards, "load_dotenv", lambda: None)

    with mock.patch("src.generate_cards.fetch_session_cards", return_value=[dummy_card_single]):
        with mock.patch("src.generate_cards.new_session", return_value=None):
            with mock.patch(
                "src.generate_cards.composite_card", return_value=Image.new("RGB", (100, 100))
            ):
                with mock.patch(
                    "src.generate_cards.upload_output_folder", return_value=1
                ) as mock_upload:
                    src.generate_cards.main()

                    mock_upload.assert_called_once_with(
                        "fake-creds.json", "fake-folder-id", mock.ANY
                    )


def test_main_upload_failure_is_logged(tmp_path, monkeypatch, caplog, dummy_card_single) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SESSIONIZE_API_SLUG", "test-slug")
    monkeypatch.delenv("GDRIVE_CREDENTIALS_BASE64", raising=False)
    monkeypatch.setenv("GDRIVE_CREDENTIALS_PATH", "fake-creds.json")
    monkeypatch.setenv("GDRIVE_FOLDER_ID", "fake-folder-id")
    monkeypatch.setattr("sys.argv", ["src/generate_cards.py", "--upload"])

    import src.generate_cards
    monkeypatch.setattr(src.generate_cards, "load_dotenv", lambda: None)

    with mock.patch("src.generate_cards.fetch_session_cards", return_value=[dummy_card_single]):
        with mock.patch("src.generate_cards.new_session", return_value=None):
            with mock.patch(
                "src.generate_cards.composite_card", return_value=Image.new("RGB", (100, 100))
            ):
                with mock.patch(
                    "src.generate_cards.upload_output_folder",
                    side_effect=RuntimeError("Drive error"),
                ):
                    with caplog.at_level(logging.ERROR, logger="src.generate_cards"):
                        src.generate_cards.main()

    assert any("Google Drive upload failed" in r.message for r in caplog.records)


def test_main_upload_missing_credentials_is_logged(tmp_path, monkeypatch, caplog) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SESSIONIZE_API_SLUG", "test-slug")
    monkeypatch.delenv("GDRIVE_CREDENTIALS_BASE64", raising=False)
    monkeypatch.delenv("GDRIVE_CREDENTIALS_PATH", raising=False)
    monkeypatch.delenv("GDRIVE_FOLDER_ID", raising=False)
    monkeypatch.setattr("sys.argv", ["src/generate_cards.py", "--upload"])

    import src.generate_cards
    monkeypatch.setattr(src.generate_cards, "load_dotenv", lambda: None)

    with mock.patch("src.generate_cards.fetch_session_cards", return_value=[]):
        with mock.patch("src.generate_cards.new_session", return_value=None):
            with caplog.at_level(logging.ERROR, logger="src.generate_cards"):
                src.generate_cards.main()

    assert any("Upload requires" in r.message for r in caplog.records)


def test_main_no_slug(tmp_path, monkeypatch, caplog) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SESSIONIZE_API_SLUG", raising=False)
    monkeypatch.setattr("sys.argv", ["src/generate_cards.py"])

    import src.generate_cards
    monkeypatch.setattr(src.generate_cards, "load_dotenv", lambda: None)

    with caplog.at_level(logging.ERROR, logger="src.generate_cards"):
        src.generate_cards.main()

    assert any("SESSIONIZE_API_SLUG" in r.message for r in caplog.records)


def test_main_fetch_error(tmp_path, monkeypatch, caplog) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SESSIONIZE_API_SLUG", "test-slug")
    monkeypatch.setattr("sys.argv", ["src/generate_cards.py", "--speakers"])

    import src.generate_cards
    monkeypatch.setattr(src.generate_cards, "load_dotenv", lambda: None)

    with mock.patch("src.generate_cards.fetch_session_cards", side_effect=Exception("API Error")):
        with mock.patch("src.generate_cards.new_session", return_value=None):
            with caplog.at_level(logging.ERROR, logger="src.generate_cards"):
                src.generate_cards.main()

    assert any("Failed to fetch sessions" in r.message for r in caplog.records)


def test_sponsors_only_does_not_require_sessionize_slug(tmp_path, monkeypatch, caplog) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SESSIONIZE_API_SLUG", raising=False)
    monkeypatch.setattr("sys.argv", ["src/generate_cards.py", "--sponsors"])

    import src.generate_cards
    monkeypatch.setattr(src.generate_cards, "load_dotenv", lambda: None)

    with mock.patch("src.generate_cards.fetch_sponsors", return_value=[]) as mock_sponsors:
        src.generate_cards.main()
        mock_sponsors.assert_called_once()

    assert not any("SESSIONIZE_API_SLUG" in r.message for r in caplog.records)


def test_process_sponsors_skips_existing(tmp_path, monkeypatch, caplog) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["src/generate_cards.py", "--sponsors", "--year", "2099"])

    import src.generate_cards
    from src.models import Sponsor

    sponsor = Sponsor(name="Acme Corp", category="Gold", logo_url="http://example.com/logo.png")
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    (output_dir / "sponsor-2099_acme-corp.png").write_bytes(b"fake")

    with mock.patch("src.generate_cards.fetch_sponsors", return_value=[sponsor]):
        with caplog.at_level(logging.DEBUG, logger="src.generate_cards"):
            src.generate_cards._process_sponsors("2099", output_dir)

    assert any("Skipped" in r.message for r in caplog.records)


def test_process_sponsors_logs_error_on_failure(tmp_path, caplog) -> None:
    import src.generate_cards
    from src.models import Sponsor

    sponsor = Sponsor(name="Bad Corp", category="Silver", logo_url="http://bad.example/logo.png")
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    with mock.patch("src.generate_cards.fetch_sponsors", return_value=[sponsor]):
        with mock.patch(
            "src.generate_cards.composite_sponsor_card", side_effect=RuntimeError("render failed")
        ):
            with caplog.at_level(logging.ERROR, logger="src.generate_cards"):
                src.generate_cards._process_sponsors("2026", output_dir)

    assert any("Error generating sponsor card" in r.message for r in caplog.records)


@pytest.mark.parametrize("slug_env_set", [True, False])
def test_process_pdfs_warns_on_missing_cards(tmp_path, monkeypatch, caplog, slug_env_set) -> None:
    import src.generate_cards
    from src.models import SessionCard, Speaker

    card = SessionCard(
        session_id="s3",
        talk_title="My Talk",
        speakers=(Speaker(id="1", full_name="Alice", profile_picture_url=""),),
        track="Test Track",
    )
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    sessions_dir = output_dir / "sessions"
    sessions_dir.mkdir()
    pdf_tracks_dir = output_dir / "pdf-tracks"
    pdf_tracks_dir.mkdir()

    with mock.patch("src.generate_cards.fetch_session_cards", return_value=[card]):
        with caplog.at_level(logging.WARNING, logger="src.generate_cards"):
            src.generate_cards._process_pdfs("slug", sessions_dir, pdf_tracks_dir)

    assert any("incomplete" in r.message for r in caplog.records)

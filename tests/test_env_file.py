from pathlib import Path

import pytest

from top_futures_notification_bot.env_file import EnvFileError, load_env_file


def test_missing_default_file_is_a_noop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    environ: dict[str, str] = {}

    assert load_env_file(environ) is None
    assert environ == {}


def test_loads_values_comments_quotes_and_utf8_bom(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\ufeff# local configuration\n"
        "TELEGRAM_BOT_TOKEN='123456:abc-DEF_ghi'\n"
        'TELEGRAM_CHAT_ID="1998387576"\n'
        "DISPLAY_TIMEZONE=Asia/Bangkok\n",
        encoding="utf-8",
    )
    environ: dict[str, str] = {}

    assert load_env_file(environ, env_file) == env_file.resolve()
    assert environ == {
        "TELEGRAM_BOT_TOKEN": "123456:abc-DEF_ghi",
        "TELEGRAM_CHAT_ID": "1998387576",
        "DISPLAY_TIMEZONE": "Asia/Bangkok",
    }


def test_process_environment_takes_precedence(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("DRY_RUN=false\nTOP_N=3\n", encoding="utf-8")
    environ = {"DRY_RUN": "true"}

    load_env_file(environ, env_file)

    assert environ["DRY_RUN"] == "true"
    assert environ["TOP_N"] == "3"


@pytest.mark.parametrize(
    "content",
    [
        "NOT_AN_ASSIGNMENT\n",
        "lowercase=value\n",
        "DRY_RUN=true\nDRY_RUN=false\n",
        "TOKEN='unterminated\n",
    ],
)
def test_rejects_malformed_files_without_echoing_values(tmp_path: Path, content: str) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(content, encoding="utf-8")

    with pytest.raises(EnvFileError) as exc_info:
        load_env_file({}, env_file)

    assert "unterminated" not in str(exc_info.value)


def test_explicit_missing_file_fails() -> None:
    with pytest.raises(EnvFileError, match="does not exist"):
        load_env_file({}, Path("definitely-missing.env"))

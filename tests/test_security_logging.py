import json
import logging
from pathlib import Path
from unittest.mock import MagicMock

import requests
import yaml
from loguru import logger

from luxmed_sniper import LuxMedSniper, setup_logging


class TestSecurityLogging:
    def test_load_configuration_does_not_log_secrets(self, tmp_path: Path) -> None:
        secret_password = "SUPER_SECRET_LUXMED_PASSWORD"
        secret_pushover = "SECRET_PUSHOVER_TOKEN"
        secret_slack = "xoxb-SECRET-SLACK-TOKEN"

        cfg_path = tmp_path / "config.yaml"
        cfg_path.write_text(
            yaml.safe_dump(
                {
                    "luxmed": {"login": "user@example.com", "password": secret_password},
                    "pushover": {"api_token": secret_pushover, "user_key": "SECRET_USER_KEY"},
                    "slack": {"api_token": secret_slack},
                }
            ),
            encoding="utf-8",
        )

        captured: list[str] = []
        handler_id = logger.add(captured.append, level="DEBUG")
        try:
            LuxMedSniper._load_configuration([str(cfg_path)])
        finally:
            logger.remove(handler_id)

        full_log = "\n".join(captured)
        assert secret_password not in full_log
        assert secret_pushover not in full_log
        assert secret_slack not in full_log
        assert "SECRET_USER_KEY" not in full_log

    def test_login_does_not_log_password_token_or_cookies(self) -> None:
        secret_password = "SUPER_SECRET_LUXMED_PASSWORD"
        secret_jwt = "eyJhbGciOiJIUzI1NiJ9.SECRET_JWT_PAYLOAD.SIGNATURE"
        secret_cookie = "SECRET_SESSION_COOKIE_VALUE"

        sniper = LuxMedSniper.__new__(LuxMedSniper)
        sniper.config = {"luxmed": {"login": "user@example.com", "password": secret_password}}
        sniper.session = requests.Session()

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = json.dumps({"token": secret_jwt})
        mock_response.cookies = requests.cookies.cookiejar_from_dict({"LX_SESSION": secret_cookie})
        sniper.session.post = MagicMock(return_value=mock_response)

        captured: list[str] = []
        handler_id = logger.add(captured.append, level="DEBUG")
        try:
            sniper._log_in()
        finally:
            logger.remove(handler_id)

        full_log = "\n".join(captured)
        assert secret_password not in full_log
        assert secret_jwt not in full_log
        assert secret_cookie not in full_log
        assert sniper.session.headers["authorization-token"] == f"Bearer {secret_jwt}"

    def test_setup_logging_defaults_file_sink_to_info_and_restricts_urllib3(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("LOGURU_LEVEL", raising=False)
        monkeypatch.delenv("LOGURU_FILE_LEVEL", raising=False)

        try:
            setup_logging()
            assert logging.getLogger("urllib3").level == logging.WARNING

            logger.debug("DEBUG_ONLY_MESSAGE_SHOULD_NOT_BE_LOGGED")
            logger.info("INFO_MESSAGE_SHOULD_BE_LOGGED")
        finally:
            logger.remove()

        log_content = (tmp_path / "debug.log").read_text(encoding="utf-8")
        assert "DEBUG_ONLY_MESSAGE_SHOULD_NOT_BE_LOGGED" not in log_content
        assert "INFO_MESSAGE_SHOULD_BE_LOGGED" in log_content

    def test_exception_in_login_does_not_leak_password_or_response_in_traceback(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("LOGURU_LEVEL", raising=False)
        monkeypatch.delenv("LOGURU_FILE_LEVEL", raising=False)

        secret_password = "SUPER_SECRET_TRACEBACK_PASSWORD"
        secret_body = "SECRET_RAW_RESPONSE_BODY_XYZ"

        sniper = LuxMedSniper.__new__(LuxMedSniper)
        sniper.config = {"luxmed": {"login": "user@example.com", "password": secret_password}}
        sniper.session = requests.Session()

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = f'{{"unexpected": "{secret_body}"}}'
        mock_response.cookies = requests.cookies.cookiejar_from_dict({})
        sniper.session.post = MagicMock(return_value=mock_response)

        try:
            setup_logging()
            try:
                sniper._log_in()
            except KeyError:
                logger.exception("Login failed unexpectedly")
        finally:
            logger.remove()

        log_content = (tmp_path / "debug.log").read_text(encoding="utf-8")
        assert "Login failed unexpectedly" in log_content
        assert secret_password not in log_content
        assert secret_body not in log_content
